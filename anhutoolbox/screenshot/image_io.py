"""Image persistence and clipboard helpers for screenshot results."""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path

from PySide6.QtGui import QImage, QImageWriter
from PySide6.QtWidgets import QApplication


class ScreenshotSaveError(RuntimeError):
    pass


_FORMAT_SUFFIXES = {
    "PNG": ".png",
    "JPEG": ".jpg",
    "JPG": ".jpg",
    "BMP": ".bmp",
    "WEBP": ".webp",
}

_TARGET_FORMATS = {
    ".png": (b"png", False),
    ".jpg": (b"jpeg", True),
    ".jpeg": (b"jpeg", True),
    ".bmp": (b"bmp", False),
    ".webp": (b"webp", True),
}

_DEFAULT_FILENAME_TEMPLATE = "截图_{date}_{time}"
_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def filename_stem(template: str, now: datetime | None = None) -> str:
    """Expand the supported date/time placeholders into a safe file stem."""

    moment = now or datetime.now()
    values = {
        "date": moment.strftime("%Y%m%d"),
        "time": moment.strftime("%H%M%S"),
        "datetime": moment.strftime("%Y%m%d_%H%M%S"),
        "year": moment.strftime("%Y"),
        "month": moment.strftime("%m"),
        "day": moment.strftime("%d"),
        "hour": moment.strftime("%H"),
        "minute": moment.strftime("%M"),
        "second": moment.strftime("%S"),
    }
    cleaned = str(template or "").strip() or _DEFAULT_FILENAME_TEMPLATE
    try:
        rendered = cleaned.format_map(values)
    except (IndexError, KeyError, ValueError):
        rendered = _DEFAULT_FILENAME_TEMPLATE.format_map(values)
    sanitized = _INVALID_FILENAME_CHARS.sub("_", rendered)
    sanitized = sanitized.strip(" .")[:120]
    if not sanitized:
        sanitized = _DEFAULT_FILENAME_TEMPLATE.format_map(values)
    return sanitized


def screenshot_directory(data_dir: str, configured: str = "") -> Path:
    if configured.strip():
        return Path(os.path.expandvars(os.path.expanduser(configured))).resolve()
    return Path(data_dir).resolve() / "screenshots"


def _filename_prefix(value: str) -> str:
    sanitized = _INVALID_FILENAME_CHARS.sub("_", value).strip(" .")
    if not sanitized:
        return ""
    return f"{sanitized[:64]}_"


def application_name_prefix(executable: str) -> str:
    """Convert a foreground executable name into a safe filename prefix."""

    name = os.path.basename(str(executable or "").strip())
    if name.casefold().endswith(".exe"):
        name = name[:-4]
    return _filename_prefix(name)


def application_title_prefix(title: str) -> str:
    """Convert a capture-time window title into a safe filename prefix."""

    return _filename_prefix(str(title or "").strip())


def screenshot_filename(
    image_format: str,
    now: datetime | None = None,
    *,
    template: str = "",
    prefix: str = "",
) -> str:
    suffix = _FORMAT_SUFFIXES.get(image_format.upper(), ".png")
    return f"{prefix}{filename_stem(template, now)}{suffix}"


def unique_screenshot_path(
    directory: Path,
    image_format: str,
    now: datetime | None = None,
    *,
    template: str = "",
    prefix: str = "",
) -> Path:
    base = screenshot_filename(
        image_format,
        now,
        template=template,
        prefix=prefix,
    )
    path = directory / base
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    index = 2
    while True:
        candidate = directory / f"{stem}_{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def save_image(
    image: QImage,
    data_dir: str,
    *,
    configured_dir: str = "",
    image_format: str = "PNG",
    quality: int = 92,
    target: str | Path | None = None,
    filename_template: str = "",
    filename_prefix: str = "",
) -> Path:
    if image.isNull():
        raise ScreenshotSaveError("截图为空，无法保存")
    if target:
        path = Path(target).resolve()
        if not path.suffix:
            raise ScreenshotSaveError("保存路径必须包含文件扩展名")
        target_format = _TARGET_FORMATS.get(path.suffix.lower())
        if target_format is None:
            raise ScreenshotSaveError(f"不支持的图片格式：{path.suffix}")
        writer_format, accepts_quality = target_format
    else:
        directory = screenshot_directory(data_dir, configured_dir)
        path = unique_screenshot_path(
            directory,
            image_format,
            template=filename_template,
            prefix=filename_prefix,
        )
        fmt = image_format.upper()
        if fmt in {"JPEG", "JPG"}:
            writer_format, accepts_quality = b"jpeg", True
        elif fmt == "PNG":
            writer_format, accepts_quality = b"png", False
        elif fmt == "BMP":
            writer_format, accepts_quality = b"bmp", False
        elif fmt == "WEBP":
            writer_format, accepts_quality = b"webp", True
        else:
            raise ScreenshotSaveError(f"不支持的图片格式：{image_format}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ScreenshotSaveError(f"无法创建截图目录：{exc}") from exc
    writer = QImageWriter(str(path))
    writer.setFormat(writer_format)
    if accepts_quality:
        writer.setQuality(max(1, min(100, int(quality))))
    if not writer.write(image):
        raise ScreenshotSaveError(
            f"保存截图失败：{writer.errorString() or path}")
    return path


def copy_image(image: QImage) -> None:
    if image.isNull():
        raise ScreenshotSaveError("截图为空，无法复制")
    clipboard = QApplication.clipboard()
    if clipboard is None:
        raise ScreenshotSaveError("系统剪贴板不可用")
    clipboard.setImage(image)


def copy_text(text: str) -> None:
    clipboard = QApplication.clipboard()
    if clipboard is None:
        raise ScreenshotSaveError("系统剪贴板不可用")
    clipboard.setText(text)
