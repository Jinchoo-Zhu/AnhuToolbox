"""Shared data models for the screenshot workspace."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from PySide6.QtCore import QRect
from PySide6.QtGui import QImage


class CaptureIntent(str, Enum):
    EDIT = "edit"
    COPY = "copy"
    SAVE = "save"
    PIN = "pin"
    OCR = "ocr"
    OCR_COPY = "ocr_copy"
    LONG = "long"
    RECORD = "record"
    RECORD_GIF = "record_gif"


class AnnotationTool(str, Enum):
    SELECT = "select"
    RECTANGLE = "rectangle"
    ELLIPSE = "ellipse"
    LINE = "line"
    ARROW = "arrow"
    PEN = "pen"
    MARKER = "marker"
    MOSAIC = "mosaic"
    TEXT = "text"
    NUMBER = "number"
    SPOTLIGHT = "spotlight"
    LENS = "lens"
    STAR = "star"


@dataclass(frozen=True)
class CaptureResult:
    image: QImage
    intent: CaptureIntent
    bounds: QRect
    source_image: QImage | None = None
    application_name: str = ""

    @property
    def export_image(self) -> QImage:
        return self.source_image if self.source_image is not None else self.image


@dataclass(frozen=True)
class CaptureExport:
    """Post-capture actions requested by a non-interactive CLI client."""

    copy: bool = False
    save_path: str = ""
    pin: bool = False


@dataclass(frozen=True)
class MonitorSpec:
    """One display in logical Qt and physical Win32 coordinates."""

    name: str
    logical_geometry: QRect
    physical_geometry: QRect
    device_pixel_ratio: float
