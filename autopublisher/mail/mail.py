import email
import email.message
import email.utils
import html
import imaplib
import logging
import mimetypes
import re
import shutil
from email.header import decode_header
from pathlib import Path
from typing import Any, NamedTuple

from autopublisher.config import config


HTML_EMPTY_BLOCKS_RE = re.compile(
    r"<(style|script)\b[^>]*>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)
HTML_TAG_STRIP_RE = re.compile(r"<[^>]+>")


class _BodyInfo(NamedTuple):
    body: str
    content_type: str
    plain_fallback: str | None = None


class _TreeExtraction(NamedTuple):
    embedded: _BodyInfo | None = None
    direct: _BodyInfo | None = None


# TODO: сделать MailClient
def get_connection() -> imaplib.IMAP4_SSL:
    imap = imaplib.IMAP4_SSL(config.mail_server)
    status, response = imap.login(config.mail_login, config.mail_passwd)
    if status != "OK":
        raise ConnectionError(f"Error logged in email box. Status: {status}")
    imap.select("INBOX")
    return imap


def get_new_mails_from(
        connection: imaplib.IMAP4_SSL,
        from_email: str,
) -> list[str]:
    status, unseen_mails = connection.search(
        None, f"(FROM {from_email} UNSEEN)",
    )
    new_mails_ids = [
        uid for uid in unseen_mails[0].decode().split(" ") if uid
    ]
    return new_mails_ids  # noqa:RET504


def _decode_bytes(data: bytes, encoding: str | None) -> str:
    charset = encoding or "utf-8"
    try:
        return data.decode(charset, errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")


def decode_mail_field(message: email.message.Message, field: str) -> str:
    raw_value = message[field]
    if raw_value is None:
        return ""

    decoded_parts: list[str] = []
    for data, encoding in decode_header(raw_value):
        if isinstance(data, bytes):
            decoded_parts.append(_decode_bytes(data, encoding))
        else:
            decoded_parts.append(data)
    return "".join(decoded_parts)


def _has_attachment_disposition(part: email.message.Message) -> bool:
    disposition = (part.get_content_disposition() or "").strip().lower()
    if disposition == "attachment":
        return True
    raw_disposition = str(part.get("Content-Disposition") or "").strip().lower()
    return raw_disposition.split(";", 1)[0].strip() == "attachment"


def _is_attachment_part(
        part: email.message.Message,
        *,
        allow_named_inline: bool = False,
) -> bool:
    if _has_attachment_disposition(part):
        return True
    if allow_named_inline:
        return False
    return bool(part.get_filename())


def _has_visible_text(text: str, *, is_html: bool) -> bool:
    if is_html:
        without_blocks = HTML_EMPTY_BLOCKS_RE.sub("", text)
        plain = html.unescape(HTML_TAG_STRIP_RE.sub("", without_blocks))
        return bool(plain.strip())
    return bool(text.strip())


def _decode_part_payload(part: email.message.Message) -> str:
    payload = part.get_payload(decode=True)
    if not isinstance(payload, bytes):
        return ""
    return _decode_bytes(payload, part.get_content_charset())


def _get_subparts(part: email.message.Message) -> list[email.message.Message]:
    payload = part.get_payload()
    if isinstance(payload, list):
        return [
            item for item in payload if isinstance(item, email.message.Message)
        ]
    if isinstance(payload, email.message.Message):
        return [payload]
    return []


def _normalize_content_id(raw_value: Any) -> str:
    if raw_value is None:
        return ""
    if isinstance(raw_value, tuple):
        value = email.utils.collapse_rfc2231_value(raw_value)
    else:
        value = str(raw_value)
    return value.strip().strip("<>").strip()


def _find_related_start_part(
        part: email.message.Message,
        subparts: list[email.message.Message],
) -> email.message.Message | None:
    start_cid = _normalize_content_id(part.get_param("start"))
    if not start_cid:
        return None

    ci_match: email.message.Message | None = None
    for subpart in subparts:
        sub_cid = _normalize_content_id(subpart.get("Content-ID"))
        if not sub_cid:
            continue
        if sub_cid == start_cid:
            return subpart
        if ci_match is None and sub_cid.lower() == start_cid.lower():
            ci_match = subpart
    return ci_match


def _extract_leaf_body(
        part: email.message.Message,
        *,
        allow_named_inline: bool = False,
) -> _BodyInfo | None:
    if _is_attachment_part(part, allow_named_inline=allow_named_inline):
        return None

    content_type = part.get_content_type()
    if content_type not in {"text/html", "text/plain"}:
        return None

    decoded = _decode_part_payload(part)
    if not _has_visible_text(decoded, is_html=content_type == "text/html"):
        return None
    return _BodyInfo(body=decoded, content_type=content_type)


def _resolve_tree(extracted: _TreeExtraction) -> _BodyInfo | None:
    return extracted.embedded or extracted.direct


def _extract_rfc822(part: email.message.Message) -> _TreeExtraction:
    for child in _get_subparts(part):
        resolved = _resolve_tree(_extract_mime_tree(child))
        if resolved is not None:
            return _TreeExtraction(embedded=resolved)
    return _TreeExtraction()


def _extract_alternative(part: email.message.Message) -> _TreeExtraction:
    embedded: _BodyInfo | None = None
    html_body: str | None = None
    plain_body: str | None = None

    for child in _get_subparts(part):
        child_result = _extract_mime_tree(child)
        if embedded is None and child_result.embedded is not None:
            embedded = child_result.embedded
        direct = child_result.direct
        if direct is None:
            continue
        if direct.content_type == "text/html":
            html_body = direct.body
            if plain_body is None and direct.plain_fallback is not None:
                plain_body = direct.plain_fallback
        elif direct.content_type == "text/plain":
            plain_body = direct.body

    direct_body: _BodyInfo | None = None
    if html_body is not None:
        direct_body = _BodyInfo(
            body=html_body,
            content_type="text/html",
            plain_fallback=plain_body,
        )
    elif plain_body is not None:
        direct_body = _BodyInfo(body=plain_body, content_type="text/plain")
    return _TreeExtraction(embedded=embedded, direct=direct_body)


def _extract_multipart_sequence(
        subparts: list[email.message.Message],
) -> _TreeExtraction:
    embedded: _BodyInfo | None = None
    direct: _BodyInfo | None = None
    for child in subparts:
        child_result = _extract_mime_tree(child)
        if embedded is None and child_result.embedded is not None:
            embedded = child_result.embedded
        if direct is None and child_result.direct is not None:
            direct = child_result.direct
    return _TreeExtraction(embedded=embedded, direct=direct)


def _extract_related(part: email.message.Message) -> _TreeExtraction:
    subparts = _get_subparts(part)
    if not subparts:
        return _TreeExtraction()
    start_part = _find_related_start_part(part, subparts)
    root_part = start_part if start_part is not None else subparts[0]
    return _extract_mime_tree(root_part, allow_named_inline=True)


def _extract_mime_tree(
        part: email.message.Message,
        *,
        allow_named_inline: bool = False,
) -> _TreeExtraction:
    content_type = part.get_content_type()
    if content_type == "message/rfc822":
        return _extract_rfc822(part)
    if part.get_content_maintype() != "multipart":
        return _TreeExtraction(
            direct=_extract_leaf_body(
                part,
                allow_named_inline=allow_named_inline,
            ),
        )
    if _has_attachment_disposition(part):
        return _TreeExtraction()

    subtype = part.get_content_subtype()
    if subtype == "alternative":
        return _extract_alternative(part)
    if subtype == "related":
        return _extract_related(part)
    return _extract_multipart_sequence(_get_subparts(part))


def _extract_mail_body_info(message: email.message.Message) -> _BodyInfo:
    if not message.is_multipart():
        content_type = message.get_content_type()
        if content_type not in {"text/html", "text/plain"}:
            return _BodyInfo(body="", content_type="")
        return _BodyInfo(
            body=_decode_part_payload(message),
            content_type=content_type,
        )

    resolved = _resolve_tree(_extract_mime_tree(message))
    if resolved is not None:
        return resolved
    return _BodyInfo(body="", content_type="")


def _extract_mail_body(message: email.message.Message) -> str:
    return _extract_mail_body_info(message).body


def get_attachments_list(message: email.message.Message) -> list[str]:
    attachments = []
    for part in message.walk():
        if part.get_content_maintype() == "multipart":
            continue

        filename = part.get_filename()
        if filename:
            bts, encoding = decode_header(filename)[0]
            if encoding:
                filename = bts.decode(encoding)

            attachments.append(filename)
    return attachments  # type: ignore[return-value]


def get_mail_metadata(message: email.message.Message) -> dict[str, Any]:
    body_info = _extract_mail_body_info(message)
    metadata: dict[str, Any] = {
        "Date": message["Date"],
        "From": decode_mail_field(message, "From"),
        "Subject": decode_mail_field(message, "Subject"),
        "Body": body_info.body,
        "BodyContentType": body_info.content_type,
        "Attachments": get_attachments_list(message),
    }
    if body_info.plain_fallback is not None:
        metadata["BodyFallback"] = body_info.plain_fallback
    return metadata


def get_message(
        connection: imaplib.IMAP4_SSL,
        mail_id: str,
) -> email.message.Message:
    # TODO: добавить retry
    response, mail_binary_data = connection.fetch(mail_id, "(RFC822)")
    if response != "OK":
        raise ValueError(f"Response status is not OK: `{response}`")
    return email.message_from_bytes(mail_binary_data[0][1])  # type: ignore[arg-type,index]


def save_email(message: email.message.Message, mail_folder: Path) -> None:
    if mail_folder.exists():
        shutil.rmtree(mail_folder)

    mail_folder.mkdir(parents=True)

    # The code below was copied from example
    counter = 1
    for part in message.walk():
        # multipart/* are just containers
        if part.get_content_maintype() == "multipart":
            continue
        # Applications should really sanitize the given filename so that an
        # email message can't be used to overwrite important files
        filename = part.get_filename()
        if not filename:
            ext = mimetypes.guess_extension(part.get_content_type())
            if not ext:
                # Use a generic bag-of-bits extension
                ext = ".bin"
            filename = "part-%03d%s" % (counter, ext)
        else:
            bts, encoding = decode_header(filename)[0]
            if encoding:
                filename = bts.decode(encoding)
        counter += 1
        file_path = mail_folder / filename  # type: ignore[operator]
        with file_path.open("wb") as fp:
            # Сломано письмом Кошелева от 3 марта 2020
            # во вложениях неопознанный .txt (читается)
            # и неопознанный .eml (!)
            # (ну это результат mimetypes.guess_extension см. выше)
            # на этом .eml get_payload возвращает None и все ломается.
            # В принципе, нам это не нужно, но само явление любопытное
            # FIX: оборачиваем в exception и создаем пустой файл
            try:
                fp.write(part.get_payload(decode=True))  # type: ignore[arg-type]
            except TypeError:
                logging.warning(
                    "Сохранение %s не удалось: получен не строковый объект.",
                    filename,
                )
                fp.write(b"\n")


def mark_as_unread(connection: imaplib.IMAP4_SSL, mail_id: str) -> None:
    connection.store(mail_id, "-FLAGS", "(\Seen)")  # noqa:W605


def close_connection(connection: imaplib.IMAP4_SSL) -> None:
    # TODO: добавить retry
    status, response = connection.logout()
    if status != "BYE":
        raise ConnectionError(f"Error logged out email box. Status: {status}")
