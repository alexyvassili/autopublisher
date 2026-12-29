from datetime import date
from pathlib import Path

from yarl import URL

from autopublisher.config import config
from autopublisher.documents.image import Image
from autopublisher.publish.publish import create_mainpage_jpeg_html


config.site_url = URL("http://www.lotoshino-blag.ru,")


def create_image(link: str | None = None) -> Image:
    return Image(
        name="mainpage_image.jpeg",
        folder=Path("autopublisher"),
        start_date=date(2026, 8, 19),
        end_date=date(2026, 9, 14),
        link=link,
    )


def test_create_mainpage_jpeg_html_without_link() -> None:
    html = create_mainpage_jpeg_html(create_image())
    assert html == (
        "<!-- MAINPAGE JPEG -->\n"
        "<!-- START DATE: 2026-08-19, END DATE: 2026-09-14 -->\n"
        '<h2><center><img src="/sites/default/files/mainpage_image.jpeg" '
        'alt="" width="600" /></center></h2>\n'
        "<!-- END OF MAINPAGE JPEG -->\n"
        "\n"
    )


def test_create_mainpage_jpeg_html_keeps_bare_link() -> None:
    html = create_mainpage_jpeg_html(
        create_image("informaciya-o-provedenii-obrazovatelnogo-seminara"),
    )
    assert html == (
        "<!-- MAINPAGE JPEG -->\n"
        "<!-- START DATE: 2026-08-19, END DATE: 2026-09-14 -->\n"
        '<a href="informaciya-o-provedenii-obrazovatelnogo-seminara" '
        'target="_blank">\n'
        '<h2><center><img src="/sites/default/files/mainpage_image.jpeg" '
        'alt="" width="600" /></center></h2>\n'
        "</a>\n"
        "<!-- END OF MAINPAGE JPEG -->\n"
        "\n"
    )


def test_create_mainpage_jpeg_html_converts_site_domain_to_slash() -> None:
    html = create_mainpage_jpeg_html(
        create_image(
            "lotoshino-blag.ru/"
            "informaciya-o-provedenii-obrazovatelnogo-seminara",
        ),
    )
    assert (
        '<a href="/informaciya-o-provedenii-obrazovatelnogo-seminara" '
        'target="_blank">'
    ) in html


def test_create_mainpage_jpeg_html_converts_www_site_domain_to_slash() -> None:
    html = create_mainpage_jpeg_html(
        create_image(
            "www.lotoshino-blag.ru/"
            "informaciya-o-provedenii-obrazovatelnogo-seminara",
        ),
    )
    assert (
        '<a href="/informaciya-o-provedenii-obrazovatelnogo-seminara" '
        'target="_blank">'
    ) in html


def test_create_mainpage_jpeg_html_with_external_link() -> None:
    html = create_mainpage_jpeg_html(
        create_image("https://example.com/page"),
    )
    assert '<a href="https://example.com/page" target="_blank">' in html
