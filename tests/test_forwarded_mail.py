import email
from email.header import Header
from email.message import Message
from email.mime.base import MIMEBase
from email.mime.image import MIMEImage
from email.mime.message import MIMEMessage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import pytest

from autopublisher.documents.document import get_lines_from_html
from autopublisher.mail import maildriver
from autopublisher.mail.mail import decode_mail_field, get_mail_metadata
from autopublisher.publish.prepare import (
    find_body_lines_in_fwd_mail,
    get_news_text_from_fwd_mail,
    get_text_from_mail_body,
)


def _roundtrip(msg: Message) -> Message:
    return email.message_from_bytes(msg.as_bytes())


def test_decode_mail_field_ascii() -> None:
    msg = Message()
    msg["Subject"] = "Fwd: News update"
    assert decode_mail_field(msg, "Subject") == "Fwd: News update"


def test_decode_mail_field_utf8() -> None:
    msg = Message()
    msg["Subject"] = Header("Новость дня", "utf-8").encode()
    assert decode_mail_field(msg, "Subject") == "Новость дня"


def test_decode_mail_field_multipart_encoded_fwd_subject() -> None:
    msg = Message()
    encoded_tail = Header("Праздничная служба", "utf-8").encode()
    msg["Subject"] = f"Fwd: {encoded_tail}"
    assert decode_mail_field(msg, "Subject") == "Fwd: Праздничная служба"


def test_decode_mail_field_missing_returns_empty() -> None:
    msg = Message()
    assert decode_mail_field(msg, "Subject") == ""


def test_decode_mail_field_unknown_charset_fallback() -> None:
    msg = Message()
    msg["Subject"] = "=?x-unknown-charset?B?SGVsbG8=?="
    assert decode_mail_field(msg, "Subject") == "Hello"


def test_get_mail_metadata_single_part_plain() -> None:
    msg = MIMEText("Заголовок\nТекст новости", "plain", "utf-8")
    msg["Date"] = "Thu, 29 Feb 2024 12:00:00 +0300"
    msg["From"] = "ivan@example.ru"
    msg["Subject"] = "Fwd: Новость"

    metadata = get_mail_metadata(_roundtrip(msg))
    assert metadata["Subject"] == "Fwd: Новость"
    assert metadata["Body"] == "Заголовок\nТекст новости"
    assert metadata["Attachments"] == []


def test_get_mail_metadata_single_part_html() -> None:
    html = "<p>Заголовок</p><p>Текст новости</p>"
    msg = MIMEText(html, "html", "utf-8")
    msg["Subject"] = "Fwd: HTML news"

    metadata = get_mail_metadata(_roundtrip(msg))
    assert metadata["Body"] == html


def test_get_mail_metadata_windows_1251_encoding() -> None:
    text = "Привет, это новость в кодировке cp1251"
    msg = MIMEText(text, "plain", "windows-1251")
    msg["Subject"] = Header("Пересл: Новость", "windows-1251").encode()

    metadata = get_mail_metadata(_roundtrip(msg))
    assert metadata["Subject"] == "Пересл: Новость"
    assert metadata["Body"] == text


def test_get_mail_metadata_nested_multipart_with_image_and_txt_attachment() -> None:
    root = MIMEMultipart("mixed")
    root["Subject"] = "Fwd: " + Header("Новость с фото", "utf-8").encode()
    root["From"] = "sender@example.ru"

    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText("Заголовок\nТекст в plain", "plain", "utf-8"))
    html_body = "<div><p>Заголовок</p><p>Текст в HTML</p></div>"
    alt.attach(MIMEText(html_body, "html", "utf-8"))
    root.attach(alt)

    img = MIMEImage(b"\xff\xd8\xff\xe0fakejpeg", _subtype="jpeg")
    img.add_header("Content-Disposition", "attachment", filename="photo.jpg")
    root.attach(img)

    txt_attachment = MIMEBase("text", "plain")
    txt_attachment.set_payload(b"Attachment text should be ignored")
    txt_attachment.add_header("Content-Disposition", "attachment", filename="note.txt")
    root.attach(txt_attachment)

    metadata = get_mail_metadata(_roundtrip(root))
    assert metadata["Subject"] == "Fwd: Новость с фото"
    assert metadata["Body"] == html_body
    assert metadata["Attachments"] == ["photo.jpg", "note.txt"]


def test_get_mail_metadata_embedded_rfc822_with_empty_outer_plain() -> None:
    inner = MIMEMultipart("alternative")
    inner["From"] = "author@example.ru"
    inner["Subject"] = Header("Исходная новость", "utf-8").encode()
    inner.attach(MIMEText("Заголовок\nТекст новости", "plain", "utf-8"))
    inner_html = "<p>Заголовок</p><p>Текст из вложенного письма.</p>"
    inner.attach(MIMEText(inner_html, "html", "utf-8"))

    outer = MIMEMultipart("mixed")
    outer["Subject"] = "Fwd: " + Header("Исходная новость", "utf-8").encode()
    outer.attach(MIMEText("   \r\n", "plain", "utf-8"))
    rfc822_part = MIMEMessage(inner)
    rfc822_part.add_header(
        "Content-Disposition",
        "attachment",
        filename="forwarded.eml",
    )
    outer.attach(rfc822_part)

    metadata = get_mail_metadata(_roundtrip(outer))
    assert metadata["Body"] == inner_html


def test_get_mail_metadata_embedded_rfc822_with_empty_outer_html_shell() -> None:
    inner = MIMEText("Заголовок\nТекст из rfc822.", "plain", "utf-8")
    inner["Subject"] = "Original"

    outer = MIMEMultipart("mixed")
    outer["Subject"] = "Fwd: Original"
    outer.attach(
        MIMEText(
            "<html><head><style>p{margin:0}</style></head>"
            "<body><div><br /></div></body></html>",
            "html",
            "utf-8",
        ),
    )
    outer.attach(MIMEMessage(inner))

    metadata = get_mail_metadata(_roundtrip(outer))
    assert metadata["Body"] == "Заголовок\nТекст из rfc822."


def test_get_mail_metadata_unknown_charset_in_body_fallback() -> None:
    msg = Message()
    msg["Subject"] = "Fwd: Unknown charset"
    msg.add_header("Content-Type", "text/plain", charset="x-unknown-encoding")
    msg.set_payload("Привет мир".encode())

    metadata = get_mail_metadata(msg)
    assert metadata["Body"] == "Привет мир"


def test_find_body_lines_apple_mail_russian_headers() -> None:
    lines = [
        "Начало пересылаемого сообщения:",
        "> Отправитель: Иван Иванов <ivan@example.ru>",
        "> Тема: Праздник",
        "> Дата: 29 февраля 2024 г., 12:30",
        "> Кому: me@example.ru",
        "> Заголовок новости",
        "> Текст новости из Apple Mail.",
    ]
    assert find_body_lines_in_fwd_mail(lines) == [
        "Заголовок новости",
        "Текст новости из Apple Mail.",
    ]


def test_find_body_lines_empty_forwarded_mail_returns_empty() -> None:
    lines = [
        "-------- Пересылаемое сообщение --------",
        "От кого: Иван <ivan@example.ru>",
        "Тема: Пустое письмо",
        "-------- Конец пересылаемого сообщения --------",
    ]
    assert find_body_lines_in_fwd_mail(lines) == []


def test_find_body_lines_plain_body_with_trailing_angle_email() -> None:
    lines = [
        "Заголовок новости",
        "Основной текст новости.",
        "Контакты: <info@church.ru>",
    ]
    assert find_body_lines_in_fwd_mail(lines) == lines


def test_find_body_lines_classic_single_header_with_end_marker() -> None:
    lines = [
        "29.02.2024, 12:00, Иван <ivan@example.com>:",
        "Заголовок новости",
        "Основной текст новости.",
        "Конец пересылаемого сообщения",
        "Подпись отправителя",
    ]
    assert find_body_lines_in_fwd_mail(lines) == [
        "Заголовок новости",
        "Основной текст новости.",
    ]


def test_find_body_lines_classic_single_header_with_backslash_end() -> None:
    lines = [
        "29.02.2024, 12:00, Иван <ivan@example.com>:",
        "Заголовок новости",
        "Основной текст новости.",
        "\\---",
        "Подпись отправителя",
    ]
    assert find_body_lines_in_fwd_mail(lines) == [
        "Заголовок новости",
        "Основной текст новости.",
    ]


def test_find_body_lines_forwarded_to_self_multiline_russian_headers() -> None:
    lines = [
        "Пересылаю себе",
        "\\-------- Пересылаемое сообщение --------",
        "От кого: Иван Иванов <ivan@example.ru>",
        "Кому: Иван Иванов <ivan@example.ru>",
        "Дата: 29.02.2024, 12:30",
        "Тема: Праздник",
        "Заголовок новости",
        "Первый абзац текста новости.",
        "Второй абзац текста новости.",
        "\\-------- Конец пересылаемого сообщения --------",
    ]
    assert find_body_lines_in_fwd_mail(lines) == [
        "Заголовок новости",
        "Первый абзац текста новости.",
        "Второй абзац текста новости.",
    ]


def test_get_news_text_gmail_english_forwarded_html() -> None:
    html = (
        '<div dir="ltr"><div class="gmail_quote">'
        '<div dir="ltr" class="gmail_attr">'
        "---------- Forwarded message ---------<br>"
        "From: <b>Ivan</b> &lt;ivan@gmail.com&gt;<br>"
        "Date: Thu, Feb 29, 2024 at 12:30 PM<br>"
        "Subject: News<br>"
        "To: &lt;me@gmail.com&gt;<br>"
        "</div><br><br>"
        '<div dir="ltr"><p>Заголовок новости</p>'
        "<p>Текст новости из Gmail.</p></div>"
        "</div></div>"
    )
    assert get_news_text_from_fwd_mail(html) == (
        "Заголовок новости\nТекст новости из Gmail."
    )


def test_find_body_lines_multiline_english_headers() -> None:
    lines = [
        "---------- Forwarded message ---------",
        "From: Ivan <ivan@gmail.com>",
        "Date: Thu, Feb 29, 2024 at 12:30 PM",
        "Subject: News",
        "To: me@gmail.com",
        "Заголовок",
        "Текст новости.",
    ]
    assert find_body_lines_in_fwd_mail(lines) == ["Заголовок", "Текст новости."]


def test_find_body_lines_multiline_quoted_lines() -> None:
    lines = [
        "> -------- Пересылаемое сообщение --------",
        "> 29.02.2024, 12:00, Иван <ivan@example.ru>:",
        "> Заголовок новости",
        "> Первый абзац.",
        ">> Второй абзац.",
        "> -------- Конец пересылаемого сообщения --------",
    ]
    assert find_body_lines_in_fwd_mail(lines) == [
        "Заголовок новости",
        "Первый абзац.",
        "Второй абзац.",
    ]


def test_find_body_lines_headers_without_at_sign() -> None:
    lines = [
        "\\---------- Пересылаемое сообщение ----------",
        "От: Иван Иванов",
        "Тема: Новость дня",
        "Заголовок новости",
        "Текст новости без адреса в заголовке.",
        "\\---",
        "Подпись",
    ]
    assert find_body_lines_in_fwd_mail(lines) == [
        "Заголовок новости",
        "Текст новости без адреса в заголовке.",
    ]


def test_find_body_lines_plain_body_without_any_headers() -> None:
    lines = [
        "Заголовок новости",
        "Первый абзац новости.",
        "Контакты для связи: info@church.ru.",
    ]
    assert find_body_lines_in_fwd_mail(lines) == lines


def test_find_body_lines_keeps_body_lines_starting_with_date_or_email() -> None:
    lines = [
        "-------- Пересылаемое сообщение --------",
        "От кого: Иван <ivan@example.ru>",
        "Тема: Объявление",
        "Концерт в храме",
        "Дата: 15 марта в 12:00.",
        "Пишите на press@example.ru",
        "-------- Конец пересылаемого сообщения --------",
    ]
    assert find_body_lines_in_fwd_mail(lines) == [
        "Концерт в храме",
        "Дата: 15 марта в 12:00.",
        "Пишите на press@example.ru",
    ]


def test_find_body_lines_nested_double_forward() -> None:
    lines = [
        "\\-------- Пересылаемое сообщение --------",
        "От кого: Себе <me@example.ru>",
        "Кому: Себе <me@example.ru>",
        "Тема: Fwd: Новость",
        "\\-------- Пересылаемое сообщение --------",
        "От кого: Автор <author@example.ru>",
        "Кому: Себе <me@example.ru>",
        "Заголовок",
        "Текст вложенной новости.",
        "\\-------- Конец пересылаемого сообщения --------",
    ]
    assert find_body_lines_in_fwd_mail(lines) == [
        "Заголовок",
        "Текст вложенной новости.",
    ]


def test_get_news_text_plain_text_body_preserves_lines_and_headers() -> None:
    plain_body = (
        "-------- Пересылаемое сообщение --------\n"
        "От кого: Иван <ivan@example.ru>\n"
        "Кому: Себе <me@example.ru>\n"
        "Дата: 29.02.2024\n"
        "Тема: Новость\n\n"
        "Заголовок новости\n\n"
        "Текст новости из plain text.\n\n"
        "-------- Конец пересылаемого сообщения --------"
    )
    assert get_news_text_from_fwd_mail(plain_body) == (
        "Заголовок новости\nТекст новости из plain text."
    )


@pytest.mark.parametrize(
    ("subject", "body"),
    [
        ("Fwd: Новость", "<p>Заголовок</p><p>Текст новости.</p>"),
        ("Fw: Новость", "<p>Заголовок</p><p>Текст новости.</p>"),
        ("Пересл: Новость", "<p>Заголовок</p><p>Текст новости.</p>"),
        (
            "Новость без префикса",
            (
                "<div>-------- Пересылаемое сообщение --------</div>"
                "<div>От кого: Иван &lt;ivan@example.ru&gt;</div>"
                "<div>Кому: me@example.ru</div>"
                "<div>Заголовок</div>"
                "<div>Текст новости.</div>"
            ),
        ),
        (
            "News without prefix",
            (
                "<div>---------- Forwarded message ---------</div>"
                "<div>From: Ivan &lt;ivan@gmail.com&gt;</div>"
                "<div>Заголовок</div>"
                "<div>Текст новости.</div>"
            ),
        ),
    ],
)
def test_get_text_from_mail_body_forwarded_variants(
    subject: str,
    body: str,
) -> None:
    metadata = {"Subject": subject, "Body": body}
    assert get_text_from_mail_body(metadata) == "Заголовок\nТекст новости."


def test_get_text_from_mail_body_non_forwarded_raises_value_error() -> None:
    metadata = {
        "Subject": "Обычное письмо",
        "Body": "<p>Привет, это не пересланное письмо.</p>",
    }
    with pytest.raises(
        ValueError,
        match="Can't find text in non-forwarded messages",
    ):
        get_text_from_mail_body(metadata)


def test_end_to_end_forwarded_self_mail_with_attachment() -> None:
    root = MIMEMultipart("mixed")
    root["Date"] = "Thu, 29 Feb 2024 12:30:00 +0300"
    root["From"] = "me@example.ru"
    root["Subject"] = "Fwd: " + Header("Праздничная новость", "utf-8").encode()

    alt = MIMEMultipart("alternative")
    alt.attach(
        MIMEText(
            "-------- Пересылаемое сообщение --------\n"
            "От кого: me@example.ru\n"
            "Кому: me@example.ru\n\n"
            "Заголовок новости\n"
            "Текст новости.\n",
            "plain",
            "utf-8",
        ),
    )
    alt.attach(
        MIMEText(
            "<div>-------- Пересылаемое сообщение --------</div>"
            "<div>От кого: Себе &lt;me@example.ru&gt;</div>"
            "<div>Кому: Себе &lt;me@example.ru&gt;</div>"
            "<div>Дата: 29.02.2024</div>"
            "<div>Тема: Праздничная новость</div>"
            "<div><br /></div>"
            "<div>Заголовок новости</div>"
            "<div>Текст пересланной себе новости.</div>"
            "<div>-------- Конец пересылаемого сообщения --------</div>",
            "html",
            "utf-8",
        ),
    )
    root.attach(alt)

    img = MIMEImage(b"\xff\xd8\xff\xe0fakejpeg", _subtype="jpeg")
    img.add_header("Content-Disposition", "attachment", filename="event.jpg")
    root.attach(img)

    metadata = get_mail_metadata(_roundtrip(root))
    assert metadata["Subject"] == "Fwd: Праздничная новость"
    assert get_text_from_mail_body(metadata) == (
        "Заголовок новости\nТекст пересланной себе новости."
    )


def test_end_to_end_rfc822_forwarded_mail() -> None:
    inner = MIMEText(
        "<p>Заголовок вложенной новости</p>"
        "<p>Основной текст вложенного письма.</p>",
        "html",
        "utf-8",
    )
    inner["Subject"] = Header("Вложенная новость", "utf-8").encode()

    outer = MIMEMultipart("mixed")
    outer["Subject"] = "Fwd: " + Header("Вложенная новость", "utf-8").encode()
    outer.attach(MIMEText("", "plain", "utf-8"))
    outer.attach(MIMEMessage(inner))

    metadata = get_mail_metadata(_roundtrip(outer))
    assert metadata["Subject"] == "Fwd: Вложенная новость"
    assert get_text_from_mail_body(metadata) == (
        "Заголовок вложенной новости\nОсновной текст вложенного письма."
    )


@pytest.mark.parametrize(
    "angle_email",
    [
        "<a@example.ru>",
        "<i.ivanov@example.ru>",
        "<p-news@example.ru>",
    ],
)
def test_plain_text_angle_emails_not_treated_as_html(angle_email: str) -> None:
    plain_body = (
        "---------- Forwarded message ---------\n"
        f"From: Ivan {angle_email}\n"
        "Subject: Новость\n\n"
        "Заголовок новости\n"
        f"Обращайтесь на адрес {angle_email} для записи."
    )
    assert get_news_text_from_fwd_mail(plain_body) == (
        f"Заголовок новости\nОбращайтесь на адрес {angle_email} для записи."
    )


def test_plain_text_mime_type_prevents_html_parsing() -> None:
    msg = MIMEText(
        "Заголовок новости\n"
        "Контакты: <a@example.ru>, <i.ivanov@example.ru>, <p-news@example.ru>.\n"
        "Пример разметки: <b>важно</b>.",
        "plain",
        "utf-8",
    )
    msg["Subject"] = "Fwd: " + Header("Новость", "utf-8").encode()

    metadata = get_mail_metadata(_roundtrip(msg))
    assert metadata["BodyContentType"] == "text/plain"
    assert get_text_from_mail_body(metadata) == (
        "Заголовок новости\n"
        "Контакты: <a@example.ru>, <i.ivanov@example.ru>, <p-news@example.ru>.\n"
        "Пример разметки: <b>важно</b>."
    )


def test_plain_body_without_headers_keeps_date_subject_and_contacts() -> None:
    plain_body = (
        "Весенний концерт в храме\n"
        "Приглашаем всех прихожан.\n"
        "Дата: 15 марта в 12:00.\n"
        "Тема: Праздничный концерт.\n"
        "Контакты: <info@example.ru>\n"
        "Вход свободный."
    )
    metadata = {
        "Subject": "Fwd: Концерт",
        "Body": plain_body,
        "BodyContentType": "text/plain",
    }
    assert get_text_from_mail_body(metadata) == plain_body


def test_top_date_and_theme_without_sender_header_are_kept() -> None:
    lines = [
        "Дата: 15 марта 2024",
        "Тема: Концерт в храме",
        "Приглашаем всех желающих.",
    ]
    assert find_body_lines_in_fwd_mail(lines) == lines


def test_top_trusted_header_block_with_folded_subject_and_body_fields() -> None:
    plain_body = (
        "From: Ivan Ivanov <ivan@example.ru>\n"
        "Date: Thu, 29 Feb 2024 12:30:00 +0300\n"
        "Subject: Очень длинная тема письма,\n"
        " продолжение темы на второй строке\n"
        "\tи третья строка темы\n"
        "To: me@example.ru\n\n"
        "Заголовок новости\n"
        "Дата: 15 марта в 12:00.\n"
        "Тема: Весенняя встреча.\n"
        "Контакты: <info@example.ru>"
    )
    assert get_news_text_from_fwd_mail(plain_body, content_type="text/plain") == (
        "Заголовок новости\n"
        "Дата: 15 марта в 12:00.\n"
        "Тема: Весенняя встреча.\n"
        "Контакты: <info@example.ru>"
    )


def test_explicit_marker_with_folded_subject_and_quoted_continuation() -> None:
    plain_body = (
        "Начало переадресованного сообщения:\n"
        "> Отправитель: Иван <ivan@example.ru>\n"
        "> Тема: Длинная тема\n"
        ">  продолжение темы\n"
        "> Дата: 29 февраля 2024 г., 12:30\n"
        ">\n"
        "> Дата: 15 марта состоится встреча.\n"
        "> Подробности в храме."
    )
    assert get_news_text_from_fwd_mail(plain_body, content_type="text/plain") == (
        "Дата: 15 марта состоится встреча.\nПодробности в храме."
    )


def test_br_only_html_forwarded_mail_extracts_body_without_breaking_docx_helper() -> (
    None
):
    html_body = (
        "<div>---------- Forwarded message ---------<br>\n"
        "From: Me<br>To: Me<br>Subject: News<br><br>\n"
        "Заголовок<br>Текст.</div>"
    )
    assert get_news_text_from_fwd_mail(html_body) == "Заголовок\nТекст."
    assert get_lines_from_html("<p>Первая часть\nвторая часть.</p>") == [
        "Первая часть вторая часть.",
    ]


def test_multipart_alternative_falls_back_to_plain_when_html_body_empty() -> None:
    root = MIMEMultipart("alternative")
    root["Subject"] = "Fwd: " + Header("Новость", "utf-8").encode()
    root.attach(
        MIMEText(
            "---------- Forwarded message ---------\n"
            "From: Ivan <ivan@example.ru>\n"
            "Subject: Новость\n\n"
            "Заголовок из plain\n"
            "Текст из plain fallback.",
            "plain",
            "utf-8",
        ),
    )
    root.attach(
        MIMEText(
            "<div>---------- Forwarded message ---------<br>"
            "From: Ivan &lt;ivan@example.ru&gt;<br>"
            "Subject: Новость<br>"
            '<img src="cid:banner1" /></div>',
            "html",
            "utf-8",
        ),
    )

    metadata = get_mail_metadata(_roundtrip(root))
    assert metadata["BodyContentType"] == "text/html"
    assert "BodyFallback" in metadata
    assert get_text_from_mail_body(metadata) == (
        "Заголовок из plain\nТекст из plain fallback."
    )


@pytest.mark.parametrize(
    ("outer_subtype", "outer_content", "inner_subtype", "inner_content", "expected"),
    [
        (
            "plain",
            "Пересылаю тебе новость",
            "plain",
            "Заголовок plain-plain\nТекст вложенного plain.",
            "Заголовок plain-plain\nТекст вложенного plain.",
        ),
        (
            "plain",
            "Пересылаю тебе новость",
            "html",
            "<p>Заголовок plain-html</p><p>Текст вложенного HTML.</p>",
            "Заголовок plain-html\nТекст вложенного HTML.",
        ),
        (
            "html",
            "<p>Пересылаю тебе новость</p>",
            "plain",
            "Заголовок html-plain\nТекст вложенного plain.",
            "Заголовок html-plain\nТекст вложенного plain.",
        ),
        (
            "html",
            "<p>Пересылаю тебе новость</p>",
            "html",
            "<p>Заголовок html-html</p><p>Текст вложенного HTML.</p>",
            "Заголовок html-html\nТекст вложенного HTML.",
        ),
    ],
)
def test_embedded_rfc822_consistent_across_outer_inner_encoding_matrix(
    outer_subtype: str,
    outer_content: str,
    inner_subtype: str,
    inner_content: str,
    expected: str,
) -> None:
    inner = MIMEText(inner_content, inner_subtype, "utf-8")
    inner["Subject"] = Header("Исходная новость", "utf-8").encode()

    outer = MIMEMultipart("mixed")
    outer["Subject"] = "Fwd: " + Header("Исходная новость", "utf-8").encode()
    outer.attach(MIMEText(outer_content, outer_subtype, "utf-8"))
    rfc822_part = MIMEMessage(inner)
    rfc822_part.add_header(
        "Content-Disposition",
        "attachment",
        filename="forwarded.eml",
    )
    outer.attach(rfc822_part)

    metadata = get_mail_metadata(_roundtrip(outer))
    assert metadata["BodyContentType"] == f"text/{inner_subtype}"
    assert get_text_from_mail_body(metadata) == expected


def test_embedded_rfc822_empty_inner_falls_back_to_outer_body() -> None:
    inner = MIMEText("   \r\n", "plain", "utf-8")
    inner["Subject"] = "Empty"

    outer = MIMEMultipart("mixed")
    outer["Subject"] = "Fwd: Новость"
    outer.attach(
        MIMEText("Заголовок внешнего письма\nТекст внешнего письма.", "plain", "utf-8"),
    )
    outer.attach(MIMEMessage(inner))

    metadata = get_mail_metadata(_roundtrip(outer))
    assert get_text_from_mail_body(metadata) == (
        "Заголовок внешнего письма\nТекст внешнего письма."
    )


def test_multipart_related_respects_start_content_id_parameter() -> None:
    related = MIMEMultipart("related", type="text/html", start="<main@example.ru>")
    related["Subject"] = "Fwd: Related news"

    aux_html = MIMEText("<p>Вспомогательный фрагмент</p>", "html", "utf-8")
    aux_html.add_header("Content-ID", "<aux@example.ru>")
    related.attach(aux_html)

    main_html = MIMEText(
        "<p>Главный заголовок</p><p>Основной текст новости.</p>",
        "html",
        "utf-8",
    )
    main_html.add_header("Content-ID", "<main@example.ru>")
    related.attach(main_html)

    metadata = get_mail_metadata(_roundtrip(related))
    assert metadata["BodyContentType"] == "text/html"
    assert get_text_from_mail_body(metadata) == (
        "Главный заголовок\nОсновной текст новости."
    )


def test_txt_attachment_before_plain_body_is_skipped() -> None:
    root = MIMEMultipart("mixed")
    root["Subject"] = "Fwd: " + Header("Новость с вложением", "utf-8").encode()

    txt_attachment = MIMEBase("text", "plain")
    txt_attachment.set_payload(b"Attachment text before body")
    txt_attachment.add_header("Content-Disposition", "attachment")
    root.attach(txt_attachment)

    named_attachment = MIMEBase("text", "plain")
    named_attachment.set_payload(b"Named attachment text before body")
    named_attachment.add_header(
        "Content-Disposition",
        "attachment",
        filename="notes.txt",
    )
    root.attach(named_attachment)

    root.attach(
        MIMEText(
            "Заголовок новости\nОсновной текст после вложений.",
            "plain",
            "utf-8",
        ),
    )

    metadata = get_mail_metadata(_roundtrip(root))
    assert metadata["BodyContentType"] == "text/plain"
    assert get_text_from_mail_body(metadata) == (
        "Заголовок новости\nОсновной текст после вложений."
    )


@pytest.mark.parametrize(
    ("subject", "body"),
    [
        ("Просьба переслать новость", "<p>Обычный текст письма.</p>"),
        ("Please fwd this later", "Обычный текст письма."),
        (
            "Re: Вопрос по письму",
            "<p>I haven’t received your forwarded message.</p>",
        ),
        (
            "Уточнение",
            "Посмотрите пересылаемое сообщение позже и ответьте.",
        ),
    ],
)
def test_get_text_from_mail_body_rejects_false_positive_non_forwarded(
    subject: str,
    body: str,
) -> None:
    with pytest.raises(
        ValueError,
        match="Can't find text in non-forwarded messages",
    ):
        get_text_from_mail_body({"Subject": subject, "Body": body})


@pytest.mark.parametrize(
    "body",
    [
        (
            "<div>-----Original Message-----<br>"
            "From: Ivan &lt;ivan@example.ru&gt;<br>"
            "Subject: News<br><br>"
            "Заголовок<br>Текст новости.</div>"
        ),
        (
            "--- Исходное сообщение ---\n"
            "От: Иван <ivan@example.ru>\n"
            "Тема: Новость\n\n"
            "Заголовок\nТекст новости."
        ),
        (
            "Начало переадресованного сообщения:\n"
            "> Отправитель: Иван <ivan@example.ru>\n"
            "> Тема: Новость\n\n"
            "> Заголовок\n> Текст новости."
        ),
    ],
)
def test_get_text_from_mail_body_accepts_standalone_start_markers_without_prefix(
    body: str,
) -> None:
    metadata = {"Subject": "Новость без префикса", "Body": body}
    assert get_text_from_mail_body(metadata) == "Заголовок\nТекст новости."


def test_escaped_markdown_list_items_are_not_truncated() -> None:
    lines = [
        "-------- Пересылаемое сообщение --------",
        "От кого: Иван <ivan@example.ru>",
        "Тема: Список дел",
        "Заголовок списка",
        "\\- Пункт 1",
        "\\- Пункт 2",
        "\\---",
        "Подпись отправителя",
    ]
    assert find_body_lines_in_fwd_mail(lines) == [
        "Заголовок списка",
        "\\- Пункт 1",
        "\\- Пункт 2",
    ]

    html_body = (
        "<div>---------- Forwarded message ---------<br>"
        "From: Ivan<br>Subject: List<br><br>"
        "Заголовок списка<br>- Пункт 1<br>- Пункт 2</div>"
    )
    assert get_news_text_from_fwd_mail(html_body) == (
        "Заголовок списка\n\\- Пункт 1\n\\- Пункт 2"
    )


@pytest.mark.parametrize(
    ("subject", "expected_title"),
    [
        ("Fwd:", "Новость"),
        ("FW: ", "Новость"),
        ("Пересл:", "Новость"),
        ("Re: Fwd:   ", "Новость"),
        ("Fwd: Праздничная служба", "Праздничная служба"),
    ],
)
def test_end_to_end_get_text_for_news_title_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    subject: str,
    expected_title: str,
) -> None:
    monkeypatch.setattr(maildriver, "spell_line", lambda line: line)

    msg = MIMEText(
        "---------- Forwarded message ---------\n"
        "From: Ivan <ivan@example.ru>\n"
        "Subject: News\n\n"
        "Первое предложение новости. Второе предложение новости.",
        "plain",
        "utf-8",
    )
    msg["Date"] = "Thu, 29 Feb 2024 12:00:00 +0300"
    msg["From"] = "me@example.ru"
    msg["Subject"] = Header(subject, "utf-8").encode()

    current_mail = maildriver.CurrentMail(
        mail_id="1",
        mail_folder=tmp_path,
        mail_metadata=get_mail_metadata(_roundtrip(msg)),
    )
    title, sentences = maildriver.get_text_for_news(current_mail)
    assert title == expected_title
    assert sentences == [
        "Первое предложение новости.",
        "Второе предложение новости.",
    ]


def test_end_to_end_get_text_for_news_keeps_body_title_when_subject_prefix_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(maildriver, "spell_line", lambda line: line)

    msg = MIMEText(
        "Заголовок из тела письма\n"
        "Основной текст новости. Второе предложение.",
        "plain",
        "utf-8",
    )
    msg["Date"] = "Thu, 29 Feb 2024 12:00:00 +0300"
    msg["From"] = "me@example.ru"
    msg["Subject"] = "Fwd:"

    current_mail = maildriver.CurrentMail(
        mail_id="2",
        mail_folder=tmp_path,
        mail_metadata=get_mail_metadata(_roundtrip(msg)),
    )
    title, sentences = maildriver.get_text_for_news(current_mail)
    assert title == "Заголовок из тела письма"
    assert sentences == [
        "Основной текст новости.",
        "Второе предложение.",
    ]


def test_multipart_related_start_inline_filename_ignores_aux_rfc822() -> None:
    related = MIMEMultipart("related", type="text/html", start="<main@example.ru>")
    related["Subject"] = "Fwd: Related inline start"

    aux_inner = MIMEText(
        "Заголовок из вспомогательного письма\nНе должен перехватить тело.",
        "plain",
        "utf-8",
    )
    aux_inner["Subject"] = "Aux"
    aux_rfc822 = MIMEMessage(aux_inner)
    aux_rfc822.add_header("Content-ID", "<aux-eml@example.ru>")
    related.attach(aux_rfc822)

    aux_html = MIMEText("<p>Вспомогательный HTML</p>", "html", "utf-8")
    aux_html.add_header("Content-ID", "<aux-html@example.ru>")
    related.attach(aux_html)

    main_html = MIMEText(
        "<p>Главный заголовок</p><p>Основной текст новости.</p>",
        "html",
        "utf-8",
    )
    main_html.add_header("Content-ID", "<main@example.ru>")
    main_html.add_header("Content-Disposition", "inline", filename="index.html")
    related.attach(main_html)

    metadata = get_mail_metadata(_roundtrip(related))
    assert metadata["BodyContentType"] == "text/html"
    assert get_text_from_mail_body(metadata) == (
        "Главный заголовок\nОсновной текст новости."
    )


def test_multipart_related_empty_start_falls_back_to_alternative_plain() -> None:
    alt = MIMEMultipart("alternative")
    alt["Subject"] = "Fwd: Related empty start fallback"
    alt.attach(
        MIMEText(
            "Заголовок из plain fallback\nТекст из plain fallback.",
            "plain",
            "utf-8",
        ),
    )

    related = MIMEMultipart("related", type="text/html", start="<empty@example.ru>")
    empty_main = MIMEText(
        '<div><img src="cid:img1@example.ru" /></div>',
        "html",
        "utf-8",
    )
    empty_main.add_header("Content-ID", "<empty@example.ru>")
    related.attach(empty_main)

    aux_html = MIMEText("<p>Посторонний HTML ресурс</p>", "html", "utf-8")
    aux_html.add_header("Content-ID", "<aux@example.ru>")
    related.attach(aux_html)

    aux_inner = MIMEText("Заголовок из aux rfc822\nНе использовать.", "plain", "utf-8")
    aux_rfc822 = MIMEMessage(aux_inner)
    aux_rfc822.add_header("Content-ID", "<aux-eml@example.ru>")
    related.attach(aux_rfc822)

    alt.attach(related)

    metadata = get_mail_metadata(_roundtrip(alt))
    assert metadata["BodyContentType"] == "text/plain"
    assert get_text_from_mail_body(metadata) == (
        "Заголовок из plain fallback\nТекст из plain fallback."
    )


def test_multipart_related_attachment_start_falls_back_to_alternative() -> None:
    alt = MIMEMultipart("alternative")
    alt["Subject"] = "Fwd: Related attachment start"
    alt.attach(MIMEText("Заголовок plain\nТекст plain.", "plain", "utf-8"))

    related = MIMEMultipart("related", type="text/html", start="<main@example.ru>")
    attached_start = MIMEText("<p>Вложенный HTML</p>", "html", "utf-8")
    attached_start.add_header("Content-ID", "<main@example.ru>")
    attached_start.add_header(
        "Content-Disposition",
        "attachment",
        filename="index.html",
    )
    related.attach(attached_start)
    alt.attach(related)

    metadata = get_mail_metadata(_roundtrip(alt))
    assert metadata["BodyContentType"] == "text/plain"
    assert get_text_from_mail_body(metadata) == "Заголовок plain\nТекст plain."


def test_multipart_attachment_container_is_skipped_before_real_body() -> None:
    root = MIMEMultipart("mixed")
    root["Subject"] = "Fwd: Container attachment"

    attached_alt = MIMEMultipart("alternative")
    attached_alt.add_header(
        "Content-Disposition",
        "attachment",
        filename="attached-body.eml",
    )
    attached_alt.attach(
        MIMEText("Текст из вложенного контейнера", "plain", "utf-8"),
    )
    attached_alt.attach(
        MIMEText("<p>HTML из вложенного контейнера</p>", "html", "utf-8"),
    )
    nested_inner = MIMEText("Вложенный rfc822 внутри attachment", "plain", "utf-8")
    attached_alt.attach(MIMEMessage(nested_inner))
    root.attach(attached_alt)

    real_alt = MIMEMultipart("alternative")
    real_alt.attach(
        MIMEText("Настоящий заголовок\nНастоящий текст.", "plain", "utf-8"),
    )
    real_alt.attach(
        MIMEText(
            "<p>Настоящий заголовок</p><p>Настоящий текст новости.</p>",
            "html",
            "utf-8",
        ),
    )
    root.attach(real_alt)

    metadata = get_mail_metadata(_roundtrip(root))
    assert metadata["BodyContentType"] == "text/html"
    assert get_text_from_mail_body(metadata) == (
        "Настоящий заголовок\nНастоящий текст новости."
    )


@pytest.mark.parametrize(
    "nbsp_indent",
    [
        "&nbsp;&nbsp;",
        "&#160;&#160;",
        "\xa0\xa0",
    ],
)
def test_html_folded_header_continuation_with_nbsp_is_not_in_body(
    nbsp_indent: str,
) -> None:
    html_body = (
        "<div>---------- Forwarded message ---------<br>"
        "From: Ivan &lt;ivan@example.org&gt;<br>"
        f"Subject: Long subject line<br>{nbsp_indent}continued<br>"
        "To: editor@example.org<br><br>"
        "Заголовок новости<br>Основной текст новости.</div>"
    )
    assert get_news_text_from_fwd_mail(html_body, content_type="text/html") == (
        "Заголовок новости\nОсновной текст новости."
    )

    top_header_html = (
        "<div>From: Ivan &lt;ivan@example.org&gt;<br>"
        f"Subject: Long subject line<br>{nbsp_indent}continued<br>"
        "To: editor@example.org<br><br>"
        "Заголовок новости<br>Основной текст новости.</div>"
    )
    assert get_news_text_from_fwd_mail(top_header_html, content_type="text/html") == (
        "Заголовок новости\nОсновной текст новости."
    )


def test_plain_folded_header_continuation_with_nbsp_and_quote() -> None:
    plain_body = (
        "Начало пересылаемого сообщения:\n"
        "> Отправитель: Иван <ivan@example.org>\n"
        "> Тема: Очень длинная тема\n"
        ">\xa0\xa0продолжение темы\n"
        "> Кому: editor@example.org\n"
        ">\n"
        "> Заголовок новости\n"
        "> Текст новости."
    )
    assert get_news_text_from_fwd_mail(plain_body, content_type="text/plain") == (
        "Заголовок новости\nТекст новости."
    )


def test_body_starting_with_contact_email_colon_is_preserved() -> None:
    lines = [
        "Контакты <events@example.org>:",
        "Запись на мероприятие открыта до пятницы.",
    ]
    assert find_body_lines_in_fwd_mail(lines) == lines

    with_marker = [
        "-------- Пересылаемое сообщение --------",
        "",
        "Контакты <events@example.org>:",
        "Запись на мероприятие открыта до пятницы.",
        "-------- Конец пересылаемого сообщения --------",
    ]
    assert find_body_lines_in_fwd_mail(with_marker) == lines


@pytest.mark.parametrize(
    "quote_header",
    [
        "29.02.2024, 12:00, Иван <ivan@example.com>:",
        "On Thu, Feb 29, 2024 at 12:30 PM Ivan <ivan@gmail.com> wrote:",
        "Чт, 29 февр. 2024 г. в 12:30, Иван <ivan@gmail.com>:",
        "Иван <ivan@example.ru> пишет:",
        "Иван <ivan@example.ru> написал(а):",
    ],
)
def test_real_classic_quote_headers_are_still_stripped(quote_header: str) -> None:
    lines = [
        quote_header,
        "Заголовок новости",
        "Основной текст новости.",
    ]
    assert find_body_lines_in_fwd_mail(lines) == [
        "Заголовок новости",
        "Основной текст новости.",
    ]


def test_marker_followed_by_blank_line_without_headers_keeps_date_and_theme() -> None:
    lines = [
        "-------- Пересылаемое сообщение --------",
        "",
        "Дата: 15 марта в 12:00",
        "Тема: Праздничный концерт",
        "Приглашаем всех прихожан.",
        "-------- Конец пересылаемого сообщения --------",
    ]
    assert find_body_lines_in_fwd_mail(lines) == [
        "Дата: 15 марта в 12:00",
        "Тема: Праздничный концерт",
        "Приглашаем всех прихожан.",
    ]


def test_marker_followed_by_blank_line_and_trusted_headers_strips_headers() -> None:
    lines = [
        "-------- Пересылаемое сообщение --------",
        "",
        "Дата: 29.02.2024",
        "От: Иван <ivan@example.org>",
        "Тема: Концерт",
        "",
        "Дата: 15 марта в 12:00",
        "Тема: Праздничный концерт",
        "Приглашаем всех прихожан.",
    ]
    assert find_body_lines_in_fwd_mail(lines) == [
        "Дата: 15 марта в 12:00",
        "Тема: Праздничный концерт",
        "Приглашаем всех прихожан.",
    ]


def test_current_mail_plain_text_preview_preserves_angle_emails(
    tmp_path: Path,
) -> None:
    plain_body = (
        "Заголовок новости\n"
        "Пишите на <a@example.org> или <i.ivanov@example.org>."
    )
    msg = MIMEText(plain_body, "plain", "utf-8")
    msg["Date"] = "Thu, 29 Feb 2024 12:00:00 +0300"
    msg["From"] = "me@example.org"
    msg["Subject"] = "Fwd: Контакты"

    current_mail = maildriver.CurrentMail(
        mail_id="3",
        mail_folder=tmp_path,
        mail_metadata=get_mail_metadata(_roundtrip(msg)),
    )
    assert current_mail.text == plain_body
    assert "<a@example.org>" in current_mail.about
    assert "<i.ivanov@example.org>" in current_mail.about


def test_current_mail_preview_without_content_type_distinguishes_plain_and_html(
    tmp_path: Path,
) -> None:
    plain_metadata = {
        "Date": "Thu, 29 Feb 2024 12:00:00 +0300",
        "From": "me@example.org",
        "Subject": "Fwd: Контакты",
        "Body": "Контакты: <a@example.org>",
        "Attachments": [],
    }
    plain_mail = maildriver.CurrentMail(
        mail_id="4",
        mail_folder=tmp_path,
        mail_metadata=plain_metadata,
    )
    assert plain_mail.text == "Контакты: <a@example.org>"

    html_metadata = {
        "Date": "Thu, 29 Feb 2024 12:00:00 +0300",
        "From": "me@example.org",
        "Subject": "Fwd: HTML",
        "Body": "<p>Заголовок</p><p>Текст <b>новости</b>.</p>",
        "BodyContentType": "text/html",
        "Attachments": [],
    }
    html_mail = maildriver.CurrentMail(
        mail_id="5",
        mail_folder=tmp_path,
        mail_metadata=html_metadata,
    )
    assert html_mail.text == "Заголовок\nТекст новости."


def test_multipart_related_no_start_uses_first_part_ignores_aux_rfc822() -> None:
    related = MIMEMultipart("related", type="text/html")
    related["Subject"] = "Fwd: Related without start"

    first_html = MIMEText("<p>Headline</p><p>Article</p>", "html", "utf-8")
    related.attach(first_html)

    aux_inner = MIMEText("Resource only", "plain", "utf-8")
    aux_inner["Subject"] = "Aux"
    aux_rfc822 = MIMEMessage(aux_inner)
    aux_rfc822.add_header("Content-ID", "<aux-eml@example.ru>")
    related.attach(aux_rfc822)

    metadata = get_mail_metadata(_roundtrip(related))
    assert metadata["BodyContentType"] == "text/html"
    assert get_text_from_mail_body(metadata) == "Headline\nArticle"


def test_multipart_related_no_start_accepts_inline_filename_first_part() -> None:
    related = MIMEMultipart("related", type="text/html")
    related["Subject"] = "Fwd: Related inline without start"

    first_html = MIMEText("<p>Headline</p><p>Article</p>", "html", "utf-8")
    first_html.add_header("Content-Disposition", "inline", filename="index.html")
    related.attach(first_html)

    aux_html = MIMEText("<p>Wrong resource</p>", "html", "utf-8")
    aux_html.add_header("Content-ID", "<aux@example.ru>")
    related.attach(aux_html)

    metadata = get_mail_metadata(_roundtrip(related))
    assert metadata["BodyContentType"] == "text/html"
    assert get_text_from_mail_body(metadata) == "Headline\nArticle"


def test_multipart_related_without_start_empty_root_falls_back_to_alternative() -> None:
    alt = MIMEMultipart("alternative")
    alt["Subject"] = "Fwd: Related empty first root"
    alt.attach(MIMEText("Backup", "plain", "utf-8"))

    related = MIMEMultipart("related", type="text/html")
    empty_first = MIMEText(
        '<div><img src="cid:img@example.ru" /></div>',
        "html",
        "utf-8",
    )
    related.attach(empty_first)

    aux_html = MIMEText("<p>Wrong resource</p>", "html", "utf-8")
    aux_html.add_header("Content-ID", "<aux@example.ru>")
    related.attach(aux_html)

    alt.attach(related)

    metadata = get_mail_metadata(_roundtrip(alt))
    assert metadata["BodyContentType"] == "text/plain"
    assert get_text_from_mail_body(metadata) == "Backup"


@pytest.mark.parametrize(
    "html_body",
    [
        (
            '<div style="white-space:pre-wrap">'
            "---------- Forwarded message ---------<br>"
            "From: A &lt;a@example.org&gt;<br>"
            "Subject: Long subject<br>"
            "  continued<br>"
            "To: C &lt;c@example.org&gt;<br><br>"
            "Event<br>Details</div>"
        ),
        (
            '<div style="white-space: pre-wrap;">'
            "From: A &lt;a@example.org&gt;<br>"
            "Subject: Long subject<br>"
            "\tcontinued<br>"
            "To: C &lt;c@example.org&gt;<br><br>"
            "Event<br>Details</div>"
        ),
        (
            '<div style="white-space:pre-wrap">'
            "From: A &lt;a@example.org&gt;\n"
            "Subject: Long subject\n"
            "  continued\n"
            "To: C &lt;c@example.org&gt;\n\n"
            "Event\nDetails</div>"
        ),
        (
            '<div style="white-space:pre-wrap">'
            "---------- Forwarded message ---------\n"
            "&gt; From: A &lt;a@example.org&gt;\n"
            "&gt; Subject: Long subject\n"
            "&gt;\tcontinued\n"
            "&gt; To: C &lt;c@example.org&gt;\n"
            "&gt;\n"
            "&gt; Event\n&gt; Details</div>"
        ),
        (
            "<pre>"
            "From: A &lt;a@example.org&gt;\n"
            "Subject: Long subject\n"
            "  continued\n"
            "To: C &lt;c@example.org&gt;\n"
            "Event\nDetails</pre>"
        ),
    ],
)
def test_html_preserved_whitespace_folded_header_continuation(
    html_body: str,
) -> None:
    assert get_news_text_from_fwd_mail(html_body, content_type="text/html") == (
        "Event\nDetails"
    )
