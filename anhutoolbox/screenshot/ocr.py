"""Windows offline OCR with line geometry and conservative table output."""

from __future__ import annotations

import asyncio
import math
import os
import re
import tempfile
from dataclasses import dataclass, field

from PySide6.QtCore import QRect, QThread, Signal
from PySide6.QtGui import QImage

_OCR_MAX_SCALE = 4.0
_OCR_MAX_PIXELS = 12_000_000
_OCR_MAX_IMAGE_DIMENSION = 10_000
_OCR_PADDING = 16
_OCR_SHARPNESS = 2.5


class OcrError(RuntimeError):
    pass


@dataclass(frozen=True)
class OcrWord:
    text: str
    rect: QRect


@dataclass(frozen=True)
class OcrLine:
    text: str
    rect: QRect
    words: tuple[OcrWord, ...] = ()


@dataclass(frozen=True)
class OcrResult:
    text: str
    lines: tuple[OcrLine, ...] = ()
    table_markdown: str = ""
    table_tsv: str = ""
    language: str = ""
    warnings: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class _OcrImageGeometry:
    width: int
    height: int
    scale_x: float
    scale_y: float
    padding: int

    def map_rect(self, rect: QRect) -> QRect:
        if rect.isNull():
            return QRect()
        left = max(
            0,
            min(self.width, math.floor(
                (rect.x() - self.padding) / self.scale_x)),
        )
        top = max(
            0,
            min(self.height, math.floor(
                (rect.y() - self.padding) / self.scale_y)),
        )
        right = max(
            0,
            min(self.width, math.ceil(
                (rect.x() + rect.width() - self.padding) / self.scale_x)),
        )
        bottom = max(
            0,
            min(self.height, math.ceil(
                (rect.y() + rect.height() - self.padding)
                / self.scale_y)),
        )
        if right <= left or bottom <= top:
            return QRect()
        return QRect(left, top, right - left, bottom - top)


def clean_ocr_text(text: str) -> str:
    cleaned_lines = []
    for raw_line in str(text or "").replace("\r", "\n").split("\n"):
        line = re.sub(r"[ \t]+", " ", raw_line).strip()
        line = re.sub(
            r"(?<=[\u3400-\u9fff]) +(?=[\u3400-\u9fff])",
            "",
            line,
        )
        line = re.sub(
            r"(?<=[\u3400-\u9fff]) +"
            r"(?=[，。；：、！？）》」』】])",
            "",
            line,
        )
        line = re.sub(
            r"(?<=[，。；：、！？）》」』】]) +"
            r"(?=[\u3400-\u9fffA-Za-z0-9（《「『【])",
            "",
            line,
        )
        line = re.sub(
            r"(?<=[（《「『【]) +(?=[\u3400-\u9fffA-Za-z0-9])",
            "",
            line,
        )
        if line:
            cleaned_lines.append(line)
    return "\n".join(cleaned_lines)


def _ocr_scale(width: int, height: int) -> float:
    if width <= 0 or height <= 0:
        return 1.0
    pixel_scale = math.sqrt(_OCR_MAX_PIXELS / (width * height))
    dimension_scale = (
        _OCR_MAX_IMAGE_DIMENSION - 2 * _OCR_PADDING
    ) / max(width, height)
    return max(
        0.05,
        min(_OCR_MAX_SCALE, pixel_scale, dimension_scale),
    )


def _prepare_ocr_image(source_path: str) -> tuple[str, _OcrImageGeometry]:
    from PIL import Image, ImageEnhance

    descriptor, prepared_path = tempfile.mkstemp(
        prefix="anhu_screenshot_ocr_ready_", suffix=".png")
    os.close(descriptor)
    try:
        with Image.open(source_path) as source:
            width, height = source.size
            if width <= 0 or height <= 0:
                raise ValueError("OCR 图片尺寸无效")
            if "A" in source.getbands() or "transparency" in source.info:
                rgba = source.convert("RGBA")
                background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                image = Image.alpha_composite(background, rgba).convert("L")
            else:
                image = source.convert("L")
            scale = _ocr_scale(width, height)
            target_width = max(1, round(width * scale))
            target_height = max(1, round(height * scale))
            if (target_width, target_height) != (width, height):
                image = image.resize(
                    (target_width, target_height),
                    Image.Resampling.LANCZOS,
                )
            image = ImageEnhance.Sharpness(image).enhance(_OCR_SHARPNESS)
            canvas = Image.new(
                "L",
                (
                    target_width + 2 * _OCR_PADDING,
                    target_height + 2 * _OCR_PADDING,
                ),
                255,
            )
            canvas.paste(image, (_OCR_PADDING, _OCR_PADDING))
            canvas.save(prepared_path, "PNG")
        geometry = _OcrImageGeometry(
            width=width,
            height=height,
            scale_x=target_width / width,
            scale_y=target_height / height,
            padding=_OCR_PADDING,
        )
        return prepared_path, geometry
    except Exception:
        try:
            os.remove(prepared_path)
        except OSError:
            pass
        raise


def _rect_from_winrt(
    value,
    geometry: _OcrImageGeometry | None = None,
) -> QRect:
    if value is None:
        return QRect()
    try:
        rect = QRect(
            int(value.x),
            int(value.y),
            int(value.width),
            int(value.height),
        )
    except (AttributeError, TypeError, ValueError):
        return QRect()
    return geometry.map_rect(rect) if geometry is not None else rect


def _line_from_winrt(
    value,
    geometry: _OcrImageGeometry | None = None,
) -> OcrLine:
    words = []
    for raw_word in getattr(value, "words", None) or ():
        text = str(getattr(raw_word, "text", "") or "").strip()
        if text:
            words.append(
                OcrWord(text, _rect_from_winrt(
                    getattr(raw_word, "bounding_rect", None),
                    geometry,
                ))
            )
    text = clean_ocr_text(getattr(value, "text", "") or "")
    if not text and words:
        text = " ".join(word.text for word in words)
    rect = QRect()
    for word in words:
        rect = word.rect if rect.isNull() else rect.united(word.rect)
    return OcrLine(text, rect, tuple(words))


def _escape_markdown_cell(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace("|", "\\|")


def ocr_table(lines: tuple[OcrLine, ...] | list[OcrLine]) -> tuple[str, str]:
    """Return Markdown and TSV only when several lines have clear columns."""

    rows: list[list[OcrWord]] = []
    for line in lines:
        words = sorted(
            (
                word for word in line.words
                if word.text.strip() and not word.rect.isNull()
            ),
            key=lambda item: item.rect.left(),
        )
        if len(words) >= 2:
            rows.append(words)
    if len(rows) < 2 or len(rows) < max(2, len(lines) // 2):
        return "", ""

    reference_columns = [
        word.rect.left() for word in rows[0]
    ]
    aligned_rows = 0
    for row in rows[1:]:
        matches = sum(
            any(abs(word.rect.left() - column) <= 24
                for column in reference_columns)
            for word in row
        )
        if matches >= max(2, len(reference_columns) - 1):
            aligned_rows += 1
    if aligned_rows < max(1, len(rows) - 2):
        return "", ""

    max_columns = max(len(row) for row in rows)
    if max_columns < 2:
        return "", ""
    matrix = [
        [word.text for word in row]
        + [""] * (max_columns - len(row))
        for row in rows
    ]
    tsv = "\n".join(
        "\t".join(cell.replace("\t", " ") for cell in row)
        for row in matrix
    )
    header = matrix[0]
    markdown = [
        "| " + " | ".join(
            _escape_markdown_cell(cell or " ") for cell in header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    for row in matrix[1:]:
        markdown.append(
            "| " + " | ".join(
                _escape_markdown_cell(cell) for cell in row
            ) + " |"
        )
    return "\n".join(markdown), tsv


async def _recognize_image_bytes(
    image_path: str,
    language: str,
    geometry: _OcrImageGeometry | None = None,
) -> tuple[OcrResult, str]:
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage import FileAccessMode, StorageFile

    requested = str(language or "").strip()
    engine = None
    if requested and requested.lower() != "auto":
        try:
            engine = OcrEngine.try_create_from_language(Language(requested))
        except Exception:
            engine = None
    if engine is None:
        try:
            engine = OcrEngine.try_create_from_user_profile_languages()
        except Exception as exc:
            raise OcrError("系统未安装可用的 OCR 语言包") from exc
    if engine is None:
        raise OcrError("系统未安装可用的 OCR 语言包")

    source = await StorageFile.get_file_from_path_async(image_path)
    stream = await source.open_async(FileAccessMode.READ)
    try:
        decoder = await BitmapDecoder.create_async(stream)
        bitmap = await decoder.get_software_bitmap_async()
        raw_result = await engine.recognize_async(bitmap)
    finally:
        close = getattr(stream, "close", None)
        if callable(close):
            close()
    lines = tuple(
        _line_from_winrt(line, geometry)
        for line in (getattr(raw_result, "lines", None) or ())
    )
    lines = tuple(line for line in lines if line.text)
    text = "\n".join(line.text for line in lines)
    if not text:
        text = clean_ocr_text(getattr(raw_result, "text", "") or "")
    markdown, tsv = ocr_table(lines)
    recognized_language = ""
    try:
        recognized_language = str(engine.recognizer_language.language_tag)
    except (AttributeError, TypeError, ValueError):
        pass
    return (
        OcrResult(
            text=text,
            lines=lines,
            table_markdown=markdown,
            table_tsv=tsv,
            language=recognized_language,
        ),
        recognized_language,
    )


def recognize_image(image: QImage, language: str = "auto") -> OcrResult:
    if image.isNull():
        raise OcrError("OCR 图片为空")
    descriptor, path = tempfile.mkstemp(
        prefix="anhu_screenshot_ocr_", suffix=".png")
    os.close(descriptor)
    prepared_path = ""
    try:
        if not image.save(path, "PNG"):
            raise OcrError("无法准备 OCR 临时图片")
        try:
            prepared_path, geometry = _prepare_ocr_image(path)
        except ImportError as exc:
            raise OcrError("OCR 图片预处理组件不可用") from exc
        except Exception as exc:
            raise OcrError("无法预处理 OCR 图片") from exc
        result, _recognized = asyncio.run(
            _recognize_image_bytes(prepared_path, language, geometry))
        return result
    except ImportError as exc:
        raise OcrError("Windows 离线 OCR 组件不可用") from exc
    finally:
        if prepared_path:
            try:
                os.remove(prepared_path)
            except OSError:
                pass
        try:
            os.remove(path)
        except OSError:
            pass


class OCRWorker(QThread):
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, image: QImage, language: str = "auto", parent=None):
        super().__init__(parent)
        self._image = QImage(image)
        self._language = language

    def run(self) -> None:
        try:
            result = recognize_image(self._image, self._language)
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.succeeded.emit(result)
