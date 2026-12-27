import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, NamedTuple

import html2text
from bs4 import BeautifulSoup, NavigableString, Tag
from razdel import sentenize

from autopublisher.config import IMAGEMAGICK_PATH, SOFFICE_PATH, config
from autopublisher.documents.document import (
    HtmlT,
    cd,
    docx2html,
    format_rasp_docx,
    resize_jpeg_on_wide_size,
)
from autopublisher.documents.image import Image
from autopublisher.utils.dt import get_dt_now_string
from autopublisher.utils.file import (
    format_img_name,
    get_file_size_mb,
    get_files_for_extension,
)


log = logging.getLogger(__name__)


IMG_FOR_NEWS_FOLDER = "img"
WIDE_SIDE_IMAGE = 1024
MAX_NEWS_IMAGE_SIZE_MB = 1.5

HTML_P_START = """<p style="text-align: justify; text-indent: 20px;"><span style="font-size: 14pt; line-height: 115%; font-family: 'Times New Roman', 'serif'; color: #000000;">"""  # noqa:E501
HTML_P_END = "</span></p>"

HTML_TAG_RE = re.compile(
    r"</?(?:html|head|body|div|p|br|span|blockquote|table|tr|td|th|"
    r"a|b|strong|i|em|ul|ol|li|hr|h[1-6]|pre|font|style|meta)(?=[\s/>])[^>]*>",
    re.IGNORECASE,
)
HTML_NBSP_RE = re.compile(r"&#(?:160|x0*a0);|\xa0", re.IGNORECASE)
PRESERVED_WHITESPACE_TRIGGER_RE = re.compile(
    r"white-space\s*:|<\s*pre(?=[\s/>])",
    re.IGNORECASE,
)
PRESERVE_SPACES_AND_NEWLINES = frozenset({"pre", "pre-wrap", "break-spaces"})
PRESERVE_NEWLINES_ONLY = frozenset({"pre-line"})
HTML_BLOCK_TAGS = frozenset({
    "address", "article", "aside", "blockquote", "dd", "div", "dl", "dt",
    "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3",
    "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre",
    "section", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
})
LEADING_INDENT_RE = re.compile(r"^[ \t]+")
QUOTED_LEADING_INDENT_RE = re.compile(
    r"^(?P<quote>(?:[ \t]*> ?)+)(?P<indent>[ \t]+)",
)
INDENT_CHARS = " \t\xa0"
QUOTE_PREFIX_RE = re.compile(r"^(?:> ?)+")
SEPARATOR_LINE_RE = re.compile(r"^[\\\-_*=\s]+$")
ESCAPED_END_SEPARATOR_RE = re.compile(r"^\\(?:[-_*=]\s*){2,}$")
MARKER_EDGE_RE = re.compile(r"^[\\\-_*=:\s]+|[\\\-_*=:\s]+$")
QUOTE_EMAIL_PATTERN = (
    r"(?:<[^<>\s]+@[^<>\s]+>|\([^()\s]+@[^()\s]+\)|[\w.+-]+@[\w.-]+\.\w+)"
)
SENDER_QUOTE_VERB_RE = re.compile(
    rf"{QUOTE_EMAIL_PATTERN}\s+"
    r"(?:wrote|writes|написал(?:\(а\)|а)?|пишет)\s*:$",
    re.IGNORECASE,
)
SENDER_QUOTE_EMAIL_COLON_RE = re.compile(
    rf"{QUOTE_EMAIL_PATTERN}\s*:$",
    re.IGNORECASE,
)
QUOTE_WEEKDAY_PREFIX = (
    r"(?:(?:on|в)\s+)?(?:(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"пн|вт|ср|чт|пт|сб|вс|"
    r"понедельник|вторник|сред[ау]|четверг|пятниц[ау]|суббот[ау]|воскресенье)"
    r"\.?,?\s+)?"
)
QUOTE_MONTH_PATTERN = (
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|"
    r"january|february|march|april|june|july|august|september|"
    r"october|november|december|"
    r"янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|окт|ноя|дек)[а-яa-z.]*"
)
QUOTE_NUMERIC_DATE_OR_TIME_PREFIX_RE = re.compile(
    rf"^{QUOTE_WEEKDAY_PREFIX}(?:"
    r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}"
    r"|\d{4}[./-]\d{1,2}[./-]\d{1,2}"
    r"|\d{1,2}:\d{2}"
    r")\b",
    re.IGNORECASE,
)
QUOTE_WORD_MONTH_PREFIX_RE = re.compile(
    rf"^{QUOTE_WEEKDAY_PREFIX}(?:"
    rf"\d{{1,2}}\s+{QUOTE_MONTH_PATTERN}"
    rf"|{QUOTE_MONTH_PATTERN}\s+\d{{1,2}}"
    r")(?=\s|,)",
    re.IGNORECASE,
)
QUOTE_YEAR_OR_TIME_RE = re.compile(r"\b(?:\d{4}|\d{1,2}:\d{2})\b")

FWD_SUBJECT_PREFIX_RE = re.compile(
    r"^\s*(?:(?:re\s*:\s*)*(?:fwd|fw|пересл)\s*:\s*)+",
    re.IGNORECASE,
)
FWD_START_MARKERS = frozenset({
    "пересылаемое сообщение",
    "начало пересылаемого сообщения",
    "переадресованное сообщение",
    "начало переадресованного сообщения",
    "forwarded message",
    "begin forwarded message",
    "исходное сообщение",
    "original message",
})
FWD_END_MARKERS = frozenset({
    "конец пересылаемого сообщения",
    "конец переадресованного сообщения",
    "end forwarded message",
})
FWD_STRONG_HEADER_PREFIXES = (
    "от:",
    "от кого:",
    "отправитель:",
    "кому:",
    "получатель:",
    "копия:",
    "отправлено:",
    "from:",
    "to:",
    "cc:",
    "sent:",
)
FWD_HEADER_PREFIXES = (
    *FWD_STRONG_HEADER_PREFIXES,
    "дата:",
    "тема:",
    "date:",
    "subject:",
)
MIN_TOP_HEADER_FIELDS = 2


class _ParsedLine(NamedTuple):
    text: str
    indented: bool


class PrepareError(Exception):
    pass


def check_rasp_folder(folder: Path) -> None:
    log.info("Check folder %s", folder)
    docxs = [item for item in folder.iterdir() if item.suffix == ".docx"]
    if not docxs:
        raise PrepareError("Can't find word file in mail")
    if len(docxs) > 1:
        raise PrepareError("Too many word files in mail")

    images = []
    for ext in (".jpg", ".png"):
        images += get_files_for_extension(folder, ext)

    if images:
        raise PrepareError("Jpeg or png in rasp mail found!")


def rasp(mail_folder: Path) -> list[Path]:
    rasp_img_name = "rasp_" + get_dt_now_string()
    rasp_img_name = f"{rasp_img_name}.{config.rasp_image_format}"
    rasp_img_path = mail_folder / rasp_img_name

    # rasp folder must contain only one .docx and no jpegs
    check_rasp_folder(mail_folder)

    docxs = get_files_for_extension(mail_folder, ".docx")
    docx_name = docxs[0]
    formatted_docx = format_rasp_docx(docx_name, mail_folder)

    if not formatted_docx.exists():
        raise PrepareError(f"Can't find formatted docx: {formatted_docx}")

    with cd(mail_folder):
        soffice_command = [
            SOFFICE_PATH,
            "--headless",
            "--convert-to", "pdf",
            str(formatted_docx),
        ]
        log.info("RUN: %s", " ".join(soffice_command))
        subprocess.call(soffice_command)  # noqa:S603
        pdf_name = mail_folder / f"{formatted_docx.stem}.pdf"
        if not pdf_name.exists():
            raise PrepareError(
                f"Can't find formatted pdf: {formatted_docx}",
            )

        # previous version of this command:
        # ["convert", "-density", "300", PDF_NAME, "-quality", "100", JPG_NAME]  # noqa:ERA001,E501
        imagemagick_command = [
            IMAGEMAGICK_PATH,
            "-verbose",
            "-density", "150",
            # add "-trim", to remove page fields
            str(pdf_name),
            "-quality", "100",
            "-alpha", "remove",
            # add "-sharpen", "0x1.0", to more image sharpness
            "-colorspace", "sRGB",
            str(rasp_img_path),
        ]
        log.info("RUN: %s", " ".join(imagemagick_command))
        subprocess.call(imagemagick_command)  # noqa:S603
    rasp_images = get_files_for_extension(
        mail_folder, config.rasp_image_format,
    )
    rasp_images.sort()
    log.info("Rasp images: %s", ", ".join(map(str, rasp_images)))

    if not rasp_images:
        raise PrepareError("Can't find rasp images")

    return rasp_images


def prepare_jpegs_for_news(
        *, jpegs: list[Path], jpegs_folder: Path,
) -> list[Path]:
    """jpegs: full-path jpegs"""
    jpegs_for_news = []
    jpegs_folder.mkdir(parents=True)
    formatted_names_jpegs = {
        jpeg: format_img_name(jpeg.name) for jpeg in jpegs
    }
    for jpeg in jpegs:
        size = get_file_size_mb(jpeg)
        new_jpeg = jpegs_folder / formatted_names_jpegs[jpeg]
        if size > MAX_NEWS_IMAGE_SIZE_MB:
            resize_jpeg_on_wide_size(
                jpeg, new_jpeg, WIDE_SIDE_IMAGE,
            )
        else:
            shutil.copyfile(jpeg, new_jpeg)
        jpegs_for_news.append(new_jpeg)
    return jpegs_for_news


def prepare_mainpage_jpeg(image: Image) -> None:
    # TODO: Unused function
    size = get_file_size_mb(image.path)

    if size > 1:
        logging.info("Mainpage image size is greater then 1 MB, resizing...")
        tmp_image_path = image.folder / "resized.jpg"
        resize_jpeg_on_wide_size(image.path, tmp_image_path, WIDE_SIDE_IMAGE)
        shutil.move(tmp_image_path, image.path)


def prepare_html_for_news(mail_folder: Path) -> tuple[str, HtmlT]:
    docxs = get_files_for_extension(mail_folder, ".docx")
    if not docxs:
        raise PrepareError("Can't search news text in mail body")
    if len(docxs) > 1:
        raise PrepareError("Found many docx for one news")
    docx = docxs[0]
    title, html = get_html_news_from_docx(docx)
    return title, html


def prepare_text(text: str) -> tuple[str, list[str]]:
    try:
        title, news_text = text.split("\n", 1)
    except ValueError:
        # Если в тексте один абзац и нет заголовка,
        # вернем пустой тайтл, и возмем заголовок
        # из заголовка письма на уровне выше
        title = ""
        news_text = text
    news_text = news_text.replace("\n", " ")
    sentences = [i.text for i in sentenize(news_text)]
    return title, sentences


def html_from_sentences(sentences: list[str]) -> HtmlT:
    paragraphs = [
        f"{HTML_P_START}{line}{HTML_P_END}"
        for line in sentences
    ]
    return "\n".join(paragraphs)


def get_html_news_from_docx(docx: Path) -> tuple[str, HtmlT]:
    html, messages = docx2html(docx)
    soup = BeautifulSoup(html, "html.parser")
    paragraphs: list[str] = []
    title = None
    for p in soup.find_all("p"):
        string_p = str(p)
        if not title:
            title = p.text
            continue
        string_p = string_p.replace("<p>", HTML_P_START)
        string_p = string_p.replace("</p>", HTML_P_END)
        paragraphs.append(string_p)
    news_html = "\n".join(paragraphs)
    return title, news_html  # type: ignore[return-value]


def _parse_line(raw_line: str) -> _ParsedLine:
    stripped_left = raw_line.lstrip(INDENT_CHARS)
    if stripped_left.startswith(">"):
        unquoted = QUOTE_PREFIX_RE.sub("", stripped_left)
    else:
        unquoted = raw_line
    text = unquoted.strip()
    indented = bool(text) and bool(unquoted) and unquoted[0] in INDENT_CHARS
    return _ParsedLine(text=text, indented=indented)


def _is_separator_line(line: str) -> bool:
    return bool(SEPARATOR_LINE_RE.fullmatch(line))


def _is_escaped_end_separator(line: str) -> bool:
    return bool(ESCAPED_END_SEPARATOR_RE.fullmatch(line))


def _normalize_marker_line(line: str) -> str:
    return MARKER_EDGE_RE.sub("", line).lower()


def _is_fwd_end_marker(line: str) -> bool:
    return _normalize_marker_line(line) in FWD_END_MARKERS


def _is_fwd_start_marker(line: str) -> bool:
    return _normalize_marker_line(line) in FWD_START_MARKERS


def _normalized_header_key(line: str) -> str:
    head, sep, _ = line.partition(":")
    if not sep:
        return ""
    return f"{head.strip('_* ').lower()}:"


def _is_fwd_header_field(line: str) -> bool:
    return _normalized_header_key(line) in FWD_HEADER_PREFIXES


def _is_strong_fwd_header_field(line: str) -> bool:
    return _normalized_header_key(line) in FWD_STRONG_HEADER_PREFIXES


def _has_quote_date_or_time_prefix(line: str) -> bool:
    if QUOTE_NUMERIC_DATE_OR_TIME_PREFIX_RE.match(line):
        return True
    return bool(
        QUOTE_WORD_MONTH_PREFIX_RE.match(line)
        and QUOTE_YEAR_OR_TIME_RE.search(line),
    )


def _is_sender_quote_header_line(line: str) -> bool:
    if "@" not in line:
        return False
    if SENDER_QUOTE_VERB_RE.search(line):
        return True
    return bool(
        SENDER_QUOTE_EMAIL_COLON_RE.search(line)
        and _has_quote_date_or_time_prefix(line),
    )


def _collect_body_lines_from_index(
        parsed_lines: list[_ParsedLine],
        start_index: int,
        *,
        skip_separators: bool,
) -> list[str]:
    body_lines: list[str] = []
    for item in parsed_lines[start_index:]:
        if not item.text:
            continue
        if _is_fwd_end_marker(item.text):
            break
        if body_lines and _is_escaped_end_separator(item.text):
            break
        if skip_separators and _is_separator_line(item.text):
            continue
        body_lines.append(item.text)
    return body_lines


def _find_first_marker_content_index(
        parsed_lines: list[_ParsedLine],
        start_index: int,
) -> int:
    index = start_index
    while index < len(parsed_lines):
        text = parsed_lines[index].text
        if not text:
            index += 1
            continue
        if (
            _is_fwd_start_marker(text)
            or _is_fwd_end_marker(text)
            or _is_escaped_end_separator(text)
        ):
            return index
        if _is_separator_line(text):
            index += 1
            continue
        return index
    return index


def _find_trusted_marker_header_end(
        parsed_lines: list[_ParsedLine],
        start_index: int,
) -> int | None:
    has_strong_header = False
    in_header_field = False
    index = start_index

    while index < len(parsed_lines):
        item = parsed_lines[index]
        if not item.text:
            return index + 1 if has_strong_header else None
        if (
            _is_fwd_start_marker(item.text)
            or _is_fwd_end_marker(item.text)
            or _is_escaped_end_separator(item.text)
        ):
            return index if has_strong_header else None
        if _is_separator_line(item.text):
            in_header_field = False
            index += 1
            continue
        if _is_fwd_header_field(item.text):
            if _is_strong_fwd_header_field(item.text):
                has_strong_header = True
            in_header_field = True
            index += 1
            continue
        if in_header_field and item.indented:
            index += 1
            continue
        break

    return index if has_strong_header else None


def _skip_marker_headers(
        parsed_lines: list[_ParsedLine],
        start_index: int,
) -> int:
    content_index = _find_first_marker_content_index(
        parsed_lines,
        start_index,
    )
    if content_index >= len(parsed_lines):
        return content_index

    first_text = parsed_lines[content_index].text
    if (
        _is_fwd_start_marker(first_text)
        or _is_fwd_end_marker(first_text)
        or _is_escaped_end_separator(first_text)
    ):
        return content_index
    if _is_sender_quote_header_line(first_text):
        return content_index + 1

    header_end = _find_trusted_marker_header_end(
        parsed_lines,
        content_index,
    )
    if header_end is not None:
        return header_end
    return content_index


def _collect_after_explicit_markers(
        parsed_lines: list[_ParsedLine],
) -> list[str]:
    body_lines: list[str] = []
    in_body = False
    index = 0

    while index < len(parsed_lines):
        item = parsed_lines[index]
        if _is_fwd_start_marker(item.text):
            body_lines.clear()
            in_body = True
            index = _skip_marker_headers(parsed_lines, index + 1)
            continue
        if not in_body or not item.text:
            index += 1
            continue
        if _is_fwd_end_marker(item.text):
            if body_lines:
                break
            in_body = False
            index += 1
            continue
        if _is_escaped_end_separator(item.text):
            break
        body_lines.append(item.text)
        index += 1

    return body_lines


def _find_top_header_block_end(
        parsed_lines: list[_ParsedLine],
        start_index: int,
) -> int | None:
    header_count = 0
    has_strong_header = False
    in_header_field = False
    index = start_index

    while index < len(parsed_lines):
        item = parsed_lines[index]
        if not item.text or _is_fwd_end_marker(item.text):
            break
        if _is_fwd_header_field(item.text):
            header_count += 1
            if _is_strong_fwd_header_field(item.text):
                has_strong_header = True
            in_header_field = True
            index += 1
            continue
        if in_header_field and item.indented:
            index += 1
            continue
        break

    if header_count >= MIN_TOP_HEADER_FIELDS and has_strong_header:
        return index
    return None


def find_body_lines_in_fwd_mail(lines: list[str]) -> list[str]:
    parsed_lines = [_parse_line(line) for line in lines]
    if not any(item.text for item in parsed_lines):
        return []

    if any(_is_fwd_start_marker(item.text) for item in parsed_lines):
        return _collect_after_explicit_markers(parsed_lines)

    first_content_index = 0
    while first_content_index < len(parsed_lines):
        text = parsed_lines[first_content_index].text
        if text and not _is_separator_line(text):
            break
        first_content_index += 1

    if first_content_index >= len(parsed_lines):
        return []

    top_header_end = _find_top_header_block_end(
        parsed_lines,
        first_content_index,
    )
    if top_header_end is not None:
        return _collect_body_lines_from_index(
            parsed_lines,
            top_header_end,
            skip_separators=False,
        )

    first_line = parsed_lines[first_content_index].text
    if _is_sender_quote_header_line(first_line):
        body_after_sender = _collect_body_lines_from_index(
            parsed_lines,
            first_content_index + 1,
            skip_separators=False,
        )
        if body_after_sender:
            return body_after_sender

    return _collect_body_lines_from_index(
        parsed_lines,
        first_content_index,
        skip_separators=True,
    )


def is_html_body(body: HtmlT, content_type: str | None = None) -> bool:
    if content_type:
        normalized = content_type.strip().lower()
        if normalized == "text/plain":
            return False
        if normalized == "text/html":
            return True
    return bool(HTML_TAG_RE.search(body))


def _get_element_white_space(tag: Tag, inherited: str) -> str:
    mode = "pre" if tag.name == "pre" else inherited
    raw_style = tag.get("style")
    if not isinstance(raw_style, str):
        return mode
    for declaration in raw_style.split(";"):
        prop, sep, value = declaration.partition(":")
        if not sep or prop.strip().lower() != "white-space":
            continue
        cleaned = value.strip().lower()
        if cleaned.endswith("!important"):
            cleaned = cleaned[: -len("!important")].strip()
        if cleaned:
            mode = cleaned
    return mode


def _preserve_leading_indent(segment: str) -> str:
    quoted_match = QUOTED_LEADING_INDENT_RE.match(segment)
    if quoted_match:
        quote = quoted_match.group("quote")
        separator = "" if quote.endswith(" ") else " "
        indent = "\xa0" * len(quoted_match.group("indent"))
        return quote + separator + indent + segment[quoted_match.end():]
    return LEADING_INDENT_RE.sub(
        lambda match: "\xa0" * len(match.group(0)),
        segment,
    )


def _rewrite_preserved_text_node(
        soup: BeautifulSoup,
        child: NavigableString,
        *,
        preserve_spaces: bool,
        at_line_start: bool,
) -> bool:
    normalized = str(child).replace("\r\n", "\n").replace("\r", "\n")
    new_nodes: list[NavigableString | Tag] = []
    line_start = at_line_start

    for idx, raw_segment in enumerate(normalized.split("\n")):
        if idx > 0:
            new_nodes.append(soup.new_tag("br"))
            line_start = True
        if raw_segment:
            segment = (
                _preserve_leading_indent(raw_segment)
                if preserve_spaces and line_start
                else raw_segment
            )
            new_nodes.append(NavigableString(segment))
            line_start = False

    if new_nodes:
        child.replace_with(*new_nodes)
    else:
        child.extract()
    return line_start


def _walk_preserved_whitespace(
        soup: BeautifulSoup,
        container: Tag,
        mode: str,
        *,
        at_line_start: bool,
) -> bool:
    line_start = at_line_start
    for child in list(container.contents):
        if isinstance(child, Tag):
            if child.name in {"style", "script"}:
                continue
            if child.name == "br":
                line_start = True
                continue
            child_mode = _get_element_white_space(child, mode)
            is_block = child.name in HTML_BLOCK_TAGS
            line_start = _walk_preserved_whitespace(
                soup,
                child,
                child_mode,
                at_line_start=True if is_block else line_start,
            )
            if child.name == "pre":
                child.name = "div"
            if is_block:
                line_start = True
            continue
        if type(child) is not NavigableString:
            continue
        if (
            mode not in PRESERVE_SPACES_AND_NEWLINES
            and mode not in PRESERVE_NEWLINES_ONLY
        ):
            if str(child).strip():
                line_start = False
            continue
        line_start = _rewrite_preserved_text_node(
            soup,
            child,
            preserve_spaces=mode in PRESERVE_SPACES_AND_NEWLINES,
            at_line_start=line_start,
        )
    return line_start


def _preserve_whitespace_in_html(html: HtmlT) -> HtmlT:
    if not PRESERVED_WHITESPACE_TRIGGER_RE.search(html):
        return html
    soup = BeautifulSoup(html, "html.parser")
    _walk_preserved_whitespace(soup, soup, "normal", at_line_start=True)
    return str(soup)


def _extract_lines_from_html_body(html: HtmlT) -> list[str]:
    prepared_html = _preserve_whitespace_in_html(html)
    normalized_html = HTML_NBSP_RE.sub("&nbsp;", prepared_html)
    converter = html2text.HTML2Text()
    converter.ignore_links = True
    converter.ignore_images = True
    converter.ignore_emphasis = True
    converter.ignore_tables = True
    converter.strong_mark = ""
    converter.body_width = 0
    converter.single_line_break = True
    text = converter.handle(normalized_html)
    return [line.rstrip() for line in text.splitlines()]


def _extract_lines_from_body(
        body: HtmlT,
        *,
        content_type: str | None = None,
) -> list[str]:
    if is_html_body(body, content_type=content_type):
        return _extract_lines_from_html_body(body)
    return body.splitlines()


def get_news_text_from_fwd_mail(
        html: HtmlT,
        *,
        content_type: str | None = None,
) -> str:
    lines = _extract_lines_from_body(html, content_type=content_type)
    body_lines = find_body_lines_in_fwd_mail(lines)
    return "\n".join(body_lines)


def _has_fwd_subject_prefix(subject: str) -> bool:
    return bool(FWD_SUBJECT_PREFIX_RE.match(subject))


def _has_fwd_start_marker_in_lines(lines: list[str]) -> bool:
    return any(_is_fwd_start_marker(_parse_line(line).text) for line in lines)


def _is_forwarded_mail(metadata: dict[str, Any]) -> bool:
    subject = str(metadata.get("Subject") or "")
    if _has_fwd_subject_prefix(subject):
        return True

    body = str(metadata.get("Body") or "")
    raw_content_type = metadata.get("BodyContentType")
    content_type = raw_content_type if isinstance(raw_content_type, str) else None
    lines = _extract_lines_from_body(body, content_type=content_type)
    if _has_fwd_start_marker_in_lines(lines):
        return True

    fallback = metadata.get("BodyFallback")
    if isinstance(fallback, str) and fallback:
        fallback_lines = _extract_lines_from_body(
            fallback,
            content_type="text/plain",
        )
        return _has_fwd_start_marker_in_lines(fallback_lines)
    return False


def get_text_from_mail_body(metadata: dict[str, Any]) -> str:
    subject = str(metadata.get("Subject") or "")
    body = str(metadata.get("Body") or "")
    raw_content_type = metadata.get("BodyContentType")
    content_type = raw_content_type if isinstance(raw_content_type, str) else None
    raw_fallback = metadata.get("BodyFallback")
    fallback = (
        raw_fallback if isinstance(raw_fallback, str) and raw_fallback else None
    )

    body_lines_raw = _extract_lines_from_body(body, content_type=content_type)
    fallback_lines_raw = (
        _extract_lines_from_body(fallback, content_type="text/plain")
        if fallback is not None
        else None
    )

    has_primary_fwd = _has_fwd_subject_prefix(
        subject,
    ) or _has_fwd_start_marker_in_lines(body_lines_raw)
    has_fallback_fwd = (
        fallback_lines_raw is not None
        and _has_fwd_start_marker_in_lines(fallback_lines_raw)
    )
    if not has_primary_fwd and not has_fallback_fwd:
        raise ValueError("Can't find text in non-forwarded messages")

    if not has_primary_fwd and fallback_lines_raw is not None:
        return "\n".join(find_body_lines_in_fwd_mail(fallback_lines_raw))

    extracted = "\n".join(find_body_lines_in_fwd_mail(body_lines_raw))
    if not extracted and fallback_lines_raw is not None:
        return "\n".join(find_body_lines_in_fwd_mail(fallback_lines_raw))
    return extracted
