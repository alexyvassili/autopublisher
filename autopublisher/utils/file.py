import random
import string
from pathlib import Path

from autopublisher.consts import (
    IMAGE_RANDOM_NAME_LENGTH,
    MAX_IMAGE_NAME_LENGTH,
)
from autopublisher.utils.transliterate import (
    replace_non_alphabetic_symbols,
    transliterate,
)


def get_random_name(length: int = 8) -> str:
    chars = string.ascii_lowercase + string.digits
    return "".join(random.choice(chars) for _ in range(length))


def renew_img_name(jpeg_name: str) -> str:
    """Replace a long image filename with a random one, keeping its extension."""
    image = Path(jpeg_name)
    updated_name = get_random_name(length=IMAGE_RANDOM_NAME_LENGTH)
    return image.with_stem(updated_name).name


def format_img_name(jpeg_name: str) -> str:
    jpeg_name = transliterate(jpeg_name)
    jpeg_name = replace_non_alphabetic_symbols(jpeg_name)
    if len(jpeg_name) > MAX_IMAGE_NAME_LENGTH:
        jpeg_name = renew_img_name(jpeg_name)
    return jpeg_name.lower()


def get_file_size_mb(file_name: Path) -> float:
    size = file_name.stat().st_size
    if size:
        return size / 1024 / 1024

    raise RuntimeError("Файл %r имеет нулевой размер", size)


def get_files_for_extension(
        folder: Path, ext: str,
) -> list[Path]:
    if not ext.startswith("."):
        ext = f".{ext}"
    ext = ext.lower()
    items = []
    for item in folder.iterdir():
        item_path = folder / item
        if item_path.is_file() and item_path.suffix.lower() == ext.lower():
            items.append(item)

    return items
