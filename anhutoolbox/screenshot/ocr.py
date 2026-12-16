"""Windows offline OCR with line geometry and conservative table output."""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
from dataclasses import dataclass, field

from PySide6.QtCore import QRect, QThread, Signal
from PySide6.QtGui import QImage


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
        if line:
            cleaned_lines.append(line)
    return "\n".join(cleaned_lines)


def _rect_from_winrt(value) -> QRect:
    if value is None:
        return QRect()
    try:
        return QRect(
            int(value.x),
            int(value.y),
            int(value.width),
            int(value.height),
        )
    except (AttributeError, TypeError, ValueError):
        return QRect()


def _line_from_winrt(value) -> OcrLine:
    words = []
    for raw_word in getattr(value, "words", None) or ():
        text = str(getattr(raw_word, "text", "") or "").strip()
        if text:
            words.append(
                OcrWord(text, _rect_from_winrt(
                    getattr(raw_word, "bounding_rect", None)))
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
        _line_from_winrt(line)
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
    try:
        if not image.save(path, "PNG"):
            raise OcrError("无法准备 OCR 临时图片")
        result, _recognized = asyncio.run(
            _recognize_image_bytes(path, language))
        return result
    except ImportError as exc:
        raise OcrError("Windows 离线 OCR 组件不可用") from exc
    finally:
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
