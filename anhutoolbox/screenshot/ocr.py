"""Offline OCR with RapidOCR primary and Windows OCR fallback."""

from __future__ import annotations

import asyncio
import math
import os
import re
import tempfile
import threading
from dataclasses import dataclass, field, replace

from PySide6.QtCore import QRect, QThread, Signal
from PySide6.QtGui import QImage

_RAPIDOCR_UPSCALE_EDGE = 720
_RAPIDOCR_UPSCALE = 2.0
_OCR_MAX_SCALE = 4.0
_OCR_MIN_UPSCALE = 1.5
_OCR_TARGET_EDGE = 400
_OCR_MAX_PIXELS = 12_000_000
_OCR_MAX_IMAGE_DIMENSION = 10_000
_OCR_PADDING = 16
_RAPIDOCR_ENGINE = None
_RAPIDOCR_ENGINE_LOCK = threading.Lock()
_RAPIDOCR_CALL_LOCK = threading.Lock()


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
    engine: str = ""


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
    # Windows OCR handles UI text best at a moderate input size. Scaling a full
    # screenshot 4x makes ~15px glyphs large enough to split into radicals
    # (for example "好" becoming "氵子"). Target 400px for small images, keep a
    # 1.5x floor for normal UI captures, and still upscale tiny selections.
    preferred_scale = max(
        _OCR_MIN_UPSCALE,
        min(_OCR_MAX_SCALE, _OCR_TARGET_EDGE / max(width, height)),
    )
    return max(
        0.05,
        min(preferred_scale, pixel_scale, dimension_scale),
    )


def _prepare_ocr_image(source_path: str) -> tuple[str, _OcrImageGeometry]:
    from PIL import Image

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
                    Image.Resampling.BICUBIC,
                )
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


def _rapidocr_scale(width: int, height: int) -> float:
    if width <= 0 or height <= 0:
        return 1.0
    preferred_scale = (
        _RAPIDOCR_UPSCALE
        if max(width, height) <= _RAPIDOCR_UPSCALE_EDGE
        else 1.0
    )
    pixel_scale = math.sqrt(_OCR_MAX_PIXELS / (width * height))
    dimension_scale = _OCR_MAX_IMAGE_DIMENSION / max(width, height)
    return max(
        0.1,
        min(preferred_scale, pixel_scale, dimension_scale),
    )


def _prepare_rapidocr_image(
    source_path: str,
) -> tuple[object, _OcrImageGeometry]:
    """Preserve RGB detail and enlarge small screenshot selections."""

    from PIL import Image

    with Image.open(source_path) as source:
        width, height = source.size
        if width <= 0 or height <= 0:
            raise ValueError("OCR 图片尺寸无效")
        if "A" in source.getbands() or "transparency" in source.info:
            rgba = source.convert("RGBA")
            background = Image.new(
                "RGBA", rgba.size, (255, 255, 255, 255))
            image = Image.alpha_composite(
                background, rgba).convert("RGB")
        else:
            image = source.convert("RGB")
        scale = _rapidocr_scale(width, height)
        target_width = max(1, round(width * scale))
        target_height = max(1, round(height * scale))
        if (target_width, target_height) != (width, height):
            image = image.resize(
                (target_width, target_height),
                Image.Resampling.BICUBIC,
            )
    geometry = _OcrImageGeometry(
        width=width,
        height=height,
        scale_x=target_width / width,
        scale_y=target_height / height,
        padding=0,
    )
    return image, geometry


def _get_rapidocr_engine():
    global _RAPIDOCR_ENGINE
    if _RAPIDOCR_ENGINE is not None:
        return _RAPIDOCR_ENGINE
    with _RAPIDOCR_ENGINE_LOCK:
        if _RAPIDOCR_ENGINE is None:
            from rapidocr import RapidOCR

            _RAPIDOCR_ENGINE = RapidOCR(
                params={"Global.log_level": "warning"})
    return _RAPIDOCR_ENGINE


@dataclass(frozen=True)
class _RapidOcrBox:
    text: str
    rect: QRect
    score: float = 0.0
    tokens: tuple[_RapidOcrToken, ...] = ()


@dataclass(frozen=True)
class _RapidOcrToken:
    text: str
    rect: QRect


def _rect_from_rapidocr_box(
    points,
    geometry: _OcrImageGeometry,
) -> QRect:
    try:
        coordinates = [
            (float(point[0]), float(point[1]))
            for point in points
        ]
    except (IndexError, TypeError, ValueError):
        return QRect()
    if not coordinates:
        return QRect()
    xs = [point[0] for point in coordinates]
    ys = [point[1] for point in coordinates]
    left = math.floor(min(xs))
    top = math.floor(min(ys))
    right = math.ceil(max(xs))
    bottom = math.ceil(max(ys))
    if right <= left or bottom <= top:
        return QRect()
    return geometry.map_rect(
        QRect(left, top, right - left, bottom - top))


def _rapidocr_box_sequence(value):
    if value is None:
        return ()
    try:
        return tuple(value)
    except TypeError:
        return ()


def _rapidocr_tokens(raw_words, geometry: _OcrImageGeometry):
    tokens = []
    for entry in _rapidocr_box_sequence(raw_words):
        try:
            token_text = str(entry[0] or "").strip()
            raw_rect = entry[2]
        except (IndexError, TypeError):
            continue
        if not token_text:
            continue
        rect = _rect_from_rapidocr_box(raw_rect, geometry)
        if not rect.isNull():
            tokens.append(_RapidOcrToken(token_text, rect))
    return tuple(tokens)


def _rect_overlap_ratio(left: QRect, right: QRect) -> float:
    if left.isNull() or right.isNull():
        return 0.0
    overlap_width = max(
        0,
        min(left.right() + 1, right.right() + 1)
        - max(left.left(), right.left()),
    )
    overlap_height = max(
        0,
        min(left.bottom() + 1, right.bottom() + 1)
        - max(left.top(), right.top()),
    )
    overlap_area = overlap_width * overlap_height
    if overlap_area <= 0:
        return 0.0
    smaller_area = min(
        left.width() * left.height(),
        right.width() * right.height(),
    )
    return overlap_area / max(1, smaller_area)


def _token_spans(text: str, tokens) -> list[tuple[int, int] | None]:
    spans: list[tuple[int, int] | None] = []
    cursor = 0
    for token in tokens:
        start = text.find(token.text, cursor)
        if start < 0:
            spans.append(None)
            continue
        end = start + len(token.text)
        spans.append((start, end))
        cursor = end
    return spans


def _dedupe_overlapping_tokens(
    boxes: list[_RapidOcrBox],
) -> list[_RapidOcrBox]:
    """Drop boundary characters recognized twice by overlapping OCR boxes."""

    dropped_tokens: list[set[int]] = [set() for _ in boxes]
    for left_index, left_box in enumerate(boxes):
        for right_index in range(left_index + 1, len(boxes)):
            right_box = boxes[right_index]
            if not left_box.rect.intersects(right_box.rect):
                continue
            for left_token_index, left_token in enumerate(left_box.tokens):
                for right_token_index, right_token in enumerate(
                    right_box.tokens
                ):
                    if _rect_overlap_ratio(
                        left_token.rect, right_token.rect
                    ) < 0.6:
                        continue
                    left_text = left_token.text
                    right_text = right_token.text
                    if left_text == right_text:
                        dropped_tokens[right_index].add(right_token_index)
                    elif right_text.startswith(left_text):
                        dropped_tokens[left_index].add(left_token_index)
                    elif left_text.startswith(right_text):
                        dropped_tokens[right_index].add(right_token_index)

    deduped = []
    for box_index, box in enumerate(boxes):
        dropped = dropped_tokens[box_index]
        if not dropped or not box.tokens:
            deduped.append(box)
            continue
        spans = _token_spans(box.text, box.tokens)
        removed_characters: set[int] = set()
        for token_index in dropped:
            span = spans[token_index]
            if span is not None:
                removed_characters.update(range(*span))
        if not removed_characters:
            deduped.append(box)
            continue
        text = clean_ocr_text(
            "".join(
                character
                for character_index, character in enumerate(box.text)
                if character_index not in removed_characters
            )
        )
        if text:
            deduped.append(
                _RapidOcrBox(text, box.rect, box.score, box.tokens)
            )
    return deduped


def _same_visual_row(item: _RapidOcrBox, row: list[_RapidOcrBox]) -> bool:
    row_top = min(other.rect.top() for other in row)
    row_bottom = max(other.rect.bottom() + 1 for other in row)
    row_height = row_bottom - row_top
    item_top = item.rect.top()
    item_bottom = item.rect.bottom() + 1
    item_height = item_bottom - item_top
    overlap = max(
        0,
        min(row_bottom, item_bottom) - max(row_top, item_top),
    )
    minimum_height = max(1, min(row_height, item_height))
    if overlap >= minimum_height * 0.45:
        return True
    row_center = (row_top + row_bottom) / 2
    item_center = (item_top + item_bottom) / 2
    return abs(item_center - row_center) <= max(
        3.0, minimum_height * 0.35)


def _group_rapidocr_lines(
    boxes: list[_RapidOcrBox],
) -> tuple[OcrLine, ...]:
    rows: list[list[_RapidOcrBox]] = []
    for item in sorted(
        boxes,
        key=lambda value: (
            value.rect.center().y(),
            value.rect.left(),
            value.rect.top(),
        ),
    ):
        target = next(
            (row for row in rows if _same_visual_row(item, row)),
            None,
        )
        if target is None:
            rows.append([item])
        else:
            target.append(item)

    lines = []
    for row in rows:
        ordered = sorted(
            row,
            key=lambda value: (value.rect.left(), value.rect.top()),
        )
        words = tuple(
            OcrWord(item.text, item.rect)
            for item in ordered
        )
        text = clean_ocr_text(
            " ".join(item.text for item in ordered))
        if not text:
            continue
        rect = QRect()
        for word in words:
            rect = word.rect if rect.isNull() else rect.united(word.rect)
        lines.append(OcrLine(text, rect, words))
    lines.sort(key=lambda line: (line.rect.top(), line.rect.left()))
    return tuple(lines)


def _lines_from_rapidocr_output(
    output,
    geometry: _OcrImageGeometry,
) -> tuple[OcrLine, ...]:
    texts = _rapidocr_box_sequence(getattr(output, "txts", None))
    raw_boxes = _rapidocr_box_sequence(getattr(output, "boxes", None))
    scores = _rapidocr_box_sequence(getattr(output, "scores", None))
    word_results = _rapidocr_box_sequence(
        getattr(output, "word_results", None))
    boxes: list[_RapidOcrBox] = []
    for index, raw_text in enumerate(texts):
        text = clean_ocr_text(str(raw_text or ""))
        if not text or index >= len(raw_boxes):
            continue
        rect = _rect_from_rapidocr_box(raw_boxes[index], geometry)
        if rect.isNull():
            continue
        score = 0.0
        if index < len(scores):
            try:
                score = float(scores[index])
            except (TypeError, ValueError):
                score = 0.0
        tokens = ()
        if index < len(word_results):
            tokens = _rapidocr_tokens(word_results[index], geometry)
        boxes.append(_RapidOcrBox(text, rect, score, tokens))
    boxes = _dedupe_overlapping_tokens(boxes)
    return _group_rapidocr_lines(boxes)


def _recognize_with_rapidocr(
    image_path: str,
    language: str = "auto",
) -> OcrResult:
    del language
    image, geometry = _prepare_rapidocr_image(image_path)
    engine = _get_rapidocr_engine()
    with _RAPIDOCR_CALL_LOCK:
        output = engine(image, return_word_box=True)
    lines = _lines_from_rapidocr_output(output, geometry)
    text = "\n".join(line.text for line in lines)
    markdown, tsv = ocr_table(lines)
    return OcrResult(
        text=text,
        lines=lines,
        table_markdown=markdown,
        table_tsv=tsv,
        language="zh-Hans-CN",
        engine="rapidocr",
    )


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
            engine="windows",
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
    rapidocr_error: Exception | None = None
    try:
        if not image.save(path, "PNG"):
            raise OcrError("无法准备 OCR 临时图片")
        try:
            return _recognize_with_rapidocr(path, language)
        except Exception as exc:
            rapidocr_error = exc
        try:
            prepared_path, geometry = _prepare_ocr_image(path)
        except ImportError as exc:
            raise OcrError(
                "内置 OCR 与 Windows OCR 回退均不可用："
                f"{rapidocr_error}"
            ) from exc
        except Exception as exc:
            raise OcrError(
                f"无法预处理 Windows OCR 回退图片：{exc}"
            ) from exc
        try:
            result, _recognized = asyncio.run(
                _recognize_image_bytes(prepared_path, language, geometry))
        except ImportError as exc:
            raise OcrError(
                "内置 OCR 与 Windows 离线 OCR 组件均不可用："
                f"{rapidocr_error}"
            ) from exc
        except Exception as exc:
            raise OcrError(
                f"内置 OCR 不可用（{rapidocr_error}），"
                f"Windows OCR 回退也失败：{exc}"
            ) from exc
        reason = str(rapidocr_error).strip() or type(
            rapidocr_error).__name__
        return replace(
            result,
            warnings=result.warnings + (
                f"内置 OCR 不可用，已回退到 Windows OCR：{reason}",
            ),
            engine="windows",
        )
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
