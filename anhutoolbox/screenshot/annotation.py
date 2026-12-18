"""Pure image annotation model and painter used by the capture overlay."""

from __future__ import annotations

from dataclasses import dataclass, field
from math import atan2, cos, hypot, pi, sin

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QTransform,
)

from .models import AnnotationTool


DEFAULT_COLORS = (
    "#E11D48",
    "#F97316",
    "#EAB308",
    "#22C55E",
    "#06B6D4",
    "#3B82F6",
    "#8B5CF6",
    "#EC4899",
)

_TEXT_FONT_FAMILY = "Microsoft YaHei UI"
_TEXT_BACKGROUND_RADIUS = 6.0

_BOX_RESIZE_TOOLS = frozenset({
    AnnotationTool.RECTANGLE,
    AnnotationTool.ELLIPSE,
    AnnotationTool.STAR,
    AnnotationTool.MOSAIC,
    AnnotationTool.SPOTLIGHT,
    AnnotationTool.LENS,
    AnnotationTool.PEN,
    AnnotationTool.MARKER,
})


def _normalized_rect(first: QPointF, second: QPointF) -> QRectF:
    return QRectF(first, second).normalized()


def _distance_to_segment(point: QPointF, start: QPointF, end: QPointF) -> float:
    dx = end.x() - start.x()
    dy = end.y() - start.y()
    length_squared = dx * dx + dy * dy
    if length_squared <= 0.0001:
        return hypot(point.x() - start.x(), point.y() - start.y())
    ratio = (
        (point.x() - start.x()) * dx + (point.y() - start.y()) * dy
    ) / length_squared
    ratio = max(0.0, min(1.0, ratio))
    projection = QPointF(start.x() + ratio * dx, start.y() + ratio * dy)
    return hypot(point.x() - projection.x(), point.y() - projection.y())


def _normalize_degrees(angle: float) -> float:
    value = float(angle) % 360.0
    return value - 360.0 if value > 180.0 else value


def _rotate_point(
    point: QPointF,
    center: QPointF,
    degrees: float,
) -> QPointF:
    if abs(degrees) < 0.0001:
        return QPointF(point)
    radians = degrees * pi / 180.0
    cosine = cos(radians)
    sine = sin(radians)
    x = point.x() - center.x()
    y = point.y() - center.y()
    return QPointF(
        center.x() + x * cosine - y * sine,
        center.y() + x * sine + y * cosine,
    )


def _rotated_bounds(bounds: QRectF, degrees: float) -> QRectF:
    if abs(degrees) < 0.0001 or bounds.isNull():
        return QRectF(bounds)
    center = bounds.center()
    corners = (
        bounds.topLeft(),
        bounds.topRight(),
        bounds.bottomRight(),
        bounds.bottomLeft(),
    )
    rotated = [_rotate_point(point, center, degrees) for point in corners]
    xs = [point.x() for point in rotated]
    ys = [point.y() for point in rotated]
    return QRectF(
        min(xs),
        min(ys),
        max(xs) - min(xs),
        max(ys) - min(ys),
    )


def _annotation_transform(
    center: QPointF,
    degrees: float,
) -> QTransform:
    transform = QTransform()
    transform.translate(center.x(), center.y())
    transform.rotate(degrees)
    transform.translate(-center.x(), -center.y())
    return transform


def _star_polygon(rect: QRectF) -> QPolygonF:
    center = rect.center()
    outer_x = rect.width() / 2.0
    outer_y = rect.height() / 2.0
    inner_ratio = 0.44
    points = []
    for index in range(10):
        angle = -pi / 2.0 + index * pi / 5.0
        ratio = 1.0 if index % 2 == 0 else inner_ratio
        points.append(
            QPointF(
                center.x() + cos(angle) * outer_x * ratio,
                center.y() + sin(angle) * outer_y * ratio,
            )
        )
    return QPolygonF(points)


@dataclass
class Annotation:
    tool: AnnotationTool
    points: list[QPointF]
    color: str = DEFAULT_COLORS[0]
    background_color: str = ""
    width: int = 4
    filled: bool = False
    line_style: str = "solid"
    text: str = ""
    font_size: int = 24
    number: int = 1
    shadow: bool = True
    outline: bool = False
    rotation: float = 0.0
    uniform_arrow: bool = False
    bold: bool = True
    italic: bool = False
    _path: QPainterPath | None = field(default=None, init=False, repr=False)

    @property
    def start(self) -> QPointF:
        return self.points[0] if self.points else QPointF()

    @property
    def end(self) -> QPointF:
        return self.points[-1] if self.points else QPointF()

    @end.setter
    def end(self, value: QPointF) -> None:
        if len(self.points) < 2:
            self.points.append(value)
        else:
            self.points[-1] = value
        self._path = None

    def add_point(self, point: QPointF) -> None:
        self.points.append(point)
        self._path = None

    def translated(self, offset: QPointF) -> "Annotation":
        return Annotation(
            tool=self.tool,
            points=[point + offset for point in self.points],
            color=self.color,
            background_color=self.background_color,
            width=self.width,
            filled=self.filled,
            line_style=self.line_style,
            text=self.text,
            font_size=self.font_size,
            number=self.number,
            shadow=self.shadow,
            outline=self.outline,
            rotation=self.rotation,
            uniform_arrow=self.uniform_arrow,
            bold=self.bold,
            italic=self.italic,
        )

    def translate(self, offset: QPointF) -> None:
        """Move this annotation in place while preserving selection identity."""

        self.points = [point + offset for point in self.points]
        self._path = None

    def rotate_about(
        self,
        center: QPointF,
        degrees: float,
        *,
        new_center: QPointF | None = None,
    ) -> None:
        """Rotate this object as a rigid visual unit around an external point."""

        if not self.points:
            return
        local_center = self._local_bounds().center()
        mapped_center = _rotate_point(local_center, center, degrees)
        if self.tool in {AnnotationTool.TEXT, AnnotationTool.NUMBER}:
            # These tools store only an anchor; their visual orientation lives
            # in ``rotation`` and their visual center is invariant under it.
            target_center = (
                mapped_center if new_center is None else new_center
            )
            offset = target_center - local_center
            self.points = [point + offset for point in self.points]
            self.rotation = _normalize_degrees(self.rotation + degrees)
        elif self.tool in {
            AnnotationTool.RECTANGLE,
            AnnotationTool.ELLIPSE,
            AnnotationTool.STAR,
            AnnotationTool.MOSAIC,
            AnnotationTool.SPOTLIGHT,
            AnnotationTool.LENS,
        }:
            # Two-point box tools cannot encode orientation merely by rotating
            # their endpoints: normalizing those points would rebuild an
            # axis-aligned box. Move the local box to the rotated visual center
            # and rotate its orientation separately.
            target_center = (
                mapped_center if new_center is None else new_center
            )
            offset = target_center - local_center
            self.points = [point + offset for point in self.points]
            self.rotation = _normalize_degrees(self.rotation + degrees)
        else:
            # Shape and stroke points encode their own orientation. Rotating
            # them and also adding to ``rotation`` would rotate them twice.
            self.points = [
                _rotate_point(point, center, degrees)
                for point in self.points
            ]
            if new_center is not None:
                offset = new_center - mapped_center
                self.points = [point + offset for point in self.points]
        self._path = None

    def scaled_to_canvas(
        self,
        origin: QPointF,
        scale_x: float,
        scale_y: float,
    ) -> "Annotation":
        """Translate/scaling a copy into an exported pixel canvas."""

        scale_x = max(0.01, float(scale_x))
        scale_y = max(0.01, float(scale_y))
        average_scale = (scale_x + scale_y) / 2.0
        return Annotation(
            tool=self.tool,
            points=[
                QPointF(
                    (point.x() - origin.x()) * scale_x,
                    (point.y() - origin.y()) * scale_y,
                )
                for point in self.points
            ],
            color=self.color,
            background_color=self.background_color,
            width=max(1, round(self.width * average_scale)),
            filled=self.filled,
            line_style=self.line_style,
            text=self.text,
            font_size=max(6, round(self.font_size * scale_y)),
            number=self.number,
            shadow=self.shadow,
            outline=self.outline,
            rotation=self.rotation,
            uniform_arrow=self.uniform_arrow,
            bold=self.bold,
            italic=self.italic,
        )

    def rotated_to_canvas(
        self,
        selection_center: QPointF,
        degrees: float,
        scale_x: float,
        scale_y: float,
        output_center: QPointF,
    ) -> "Annotation":
        """Map a world-space annotation into a rotated selection canvas."""

        scale_x = max(0.01, float(scale_x))
        scale_y = max(0.01, float(scale_y))
        average_scale = (scale_x + scale_y) / 2.0
        inverse = QTransform()
        inverse.rotate(-degrees)

        def map_visual_point(point: QPointF) -> QPointF:
            relative = QPointF(
                (point.x() - selection_center.x()) * scale_x,
                (point.y() - selection_center.y()) * scale_y,
            )
            mapped = inverse.map(relative)
            return QPointF(
                mapped.x() + output_center.x(),
                mapped.y() + output_center.y(),
            )

        local_center = self._local_bounds().center()
        mapped_center = map_visual_point(local_center)
        new_rotation = _normalize_degrees(self.rotation - degrees)
        if self.tool in {
            AnnotationTool.LINE,
            AnnotationTool.ARROW,
            AnnotationTool.PEN,
            AnnotationTool.MARKER,
        }:
            # Bake both rotations into a freehand path. Line-like tools paint
            # their points directly, so a residual self-rotation would rotate
            # the path a second time about a newly computed bounding box.
            points = [
                map_visual_point(_rotate_point(
                    point,
                    local_center,
                    self.rotation,
                ))
                for point in self.points
            ]
            new_rotation = 0.0
        elif self.tool in {
            AnnotationTool.RECTANGLE,
            AnnotationTool.ELLIPSE,
            AnnotationTool.STAR,
            AnnotationTool.MOSAIC,
            AnnotationTool.SPOTLIGHT,
            AnnotationTool.LENS,
        }:
            bounds = self.geometry_bounds()
            half_width = bounds.width() * average_scale / 2.0
            half_height = bounds.height() * average_scale / 2.0
            points = [
                QPointF(
                    mapped_center.x() - half_width,
                    mapped_center.y() - half_height,
                ),
                QPointF(
                    mapped_center.x() + half_width,
                    mapped_center.y() + half_height,
                ),
            ]
        elif self.tool is AnnotationTool.TEXT:
            font_size = max(6, round(self.font_size * average_scale))
            width = max(1, round(self.width * average_scale))
            prototype = Annotation(
                tool=self.tool,
                points=[QPointF(0.0, 0.0), QPointF(0.0, 0.0)],
                width=width,
                text=self.text,
                font_size=font_size,
                background_color=self.background_color,
                shadow=self.shadow,
                outline=self.outline,
                bold=self.bold,
                italic=self.italic,
            )
            anchor = mapped_center - prototype._local_bounds().center()
            points = [anchor, QPointF(anchor)]
        else:
            points = [
                map_visual_point(_rotate_point(
                    point,
                    local_center,
                    self.rotation,
                ))
                for point in self.points
            ]
        return Annotation(
            tool=self.tool,
            points=points,
            color=self.color,
            background_color=self.background_color,
            width=max(1, round(self.width * average_scale)),
            filled=self.filled,
            line_style=self.line_style,
            text=self.text,
            font_size=max(6, round(self.font_size * scale_y)),
            number=self.number,
            shadow=self.shadow,
            outline=self.outline,
            rotation=new_rotation,
            uniform_arrow=self.uniform_arrow,
            bold=self.bold,
            italic=self.italic,
        )

    def _local_bounds(self) -> QRectF:
        if self.tool in {
            AnnotationTool.RECTANGLE,
            AnnotationTool.ELLIPSE,
            AnnotationTool.MOSAIC,
            AnnotationTool.SPOTLIGHT,
            AnnotationTool.LENS,
            AnnotationTool.STAR,
            AnnotationTool.ARROW,
            AnnotationTool.LINE,
        } and len(self.points) >= 2:
            return _normalized_rect(self.start, self.end)
        if self.tool is AnnotationTool.NUMBER and self.points:
            radius = self.width * 2.4 + 4
            return QRectF(
                self.start.x() - radius,
                self.start.y() - radius,
                radius * 2,
                radius * 2,
            )
        if self.tool is AnnotationTool.TEXT and self.points:
            return self.text_bubble_rect()
        if not self.points:
            return QRectF()
        xs = [point.x() for point in self.points]
        ys = [point.y() for point in self.points]
        margin = max(4.0, self.width / 2.0)
        return QRectF(
            min(xs) - margin,
            min(ys) - margin,
            max(xs) - min(xs) + margin * 2,
            max(ys) - min(ys) + margin * 2,
        )

    def _text_font(self) -> QFont:
        font = QFont(_TEXT_FONT_FAMILY, self.font_size)
        font.setBold(self.bold)
        font.setItalic(self.italic)
        return font

    def _text_layout(
        self,
    ) -> tuple[QFont, QFontMetricsF, list[str]]:
        font = self._text_font()
        metrics = QFontMetricsF(font)
        lines = (self.text or "文字").splitlines() or [""]
        return font, metrics, lines

    def text_bounds(self) -> QRectF:
        """Return the tight text glyph box before optional bubble padding."""

        if not self.points:
            return QRectF()
        _font, metrics, lines = self._text_layout()
        width = max(
            (metrics.horizontalAdvance(line) for line in lines),
            default=0.0,
        )
        height = (
            metrics.ascent()
            + metrics.descent()
            + metrics.lineSpacing() * max(0, len(lines) - 1)
        )
        return QRectF(
            self.start.x(),
            self.start.y() - metrics.ascent(),
            max(1.0, width),
            max(1.0, height),
        )

    def text_padding(self) -> float:
        return float(max(4, round(self.font_size * 0.25)))

    def text_corner_radius(self) -> float:
        return _TEXT_BACKGROUND_RADIUS

    def text_bubble_rect(self) -> QRectF:
        """Return the visible text box, including its rounded background."""

        rect = self.text_bounds()
        if rect.isNull():
            return rect
        if self.background_color:
            padding = self.text_padding()
            return rect.adjusted(
                -padding, -padding, padding, padding)
        return rect.adjusted(-4.0, -2.0, 4.0, 2.0)

    def anchor_text_top_left(self, point: QPointF) -> None:
        """Place the text bubble's top-left corner at ``point``."""

        if self.tool is not AnnotationTool.TEXT or not self.points:
            return
        delta = QPointF(point) - self.text_bubble_rect().topLeft()
        self.translate(delta)

    def translate_text_within(
        self,
        bounds: QRectF,
    ) -> None:
        """Shift a text bubble just enough to keep it inside ``bounds``."""

        if self.tool is not AnnotationTool.TEXT or bounds.isNull():
            return
        rect = self.text_bubble_rect()
        dx = 0.0
        dy = 0.0
        if rect.left() < bounds.left():
            dx = bounds.left() - rect.left()
        elif rect.right() > bounds.right():
            dx = bounds.right() - rect.right()
        if rect.top() < bounds.top():
            dy = bounds.top() - rect.top()
        elif rect.bottom() > bounds.bottom():
            dy = bounds.bottom() - rect.bottom()
        if abs(dx) >= 0.01 or abs(dy) >= 0.01:
            self.translate(QPointF(dx, dy))

    def bounds(self) -> QRectF:
        return _rotated_bounds(self._local_bounds(), self.rotation)

    @property
    def resizable_by_box(self) -> bool:
        return self.tool in _BOX_RESIZE_TOOLS and bool(self.points)

    def geometry_bounds(self) -> QRectF:
        """Return the point geometry without stroke padding for edit handles."""

        if self.tool in {
            AnnotationTool.RECTANGLE,
            AnnotationTool.ELLIPSE,
            AnnotationTool.MOSAIC,
            AnnotationTool.SPOTLIGHT,
            AnnotationTool.LENS,
            AnnotationTool.STAR,
        } and len(self.points) >= 2:
            return _normalized_rect(self.start, self.end)
        if not self.points:
            return QRectF()
        xs = [point.x() for point in self.points]
        ys = [point.y() for point in self.points]
        return QRectF(
            min(xs),
            min(ys),
            max(xs) - min(xs),
            max(ys) - min(ys),
        )

    def rotation_bounds(self) -> QRectF:
        """Return the unrotated bounds around which editing rotates."""

        return QRectF(self._local_bounds())

    def resize_from(
        self,
        original_bounds: QRectF,
        target_bounds: QRectF,
    ) -> None:
        """Scale points from an original box into a new edit-handle box."""

        if not self.resizable_by_box or not self.points:
            return
        original_bounds = original_bounds.normalized()
        target_bounds = target_bounds.normalized()

        def map_x(value: float) -> float:
            if original_bounds.width() <= 0.0001:
                return target_bounds.left()
            ratio = (value - original_bounds.left()) / original_bounds.width()
            return target_bounds.left() + ratio * target_bounds.width()

        def map_y(value: float) -> float:
            if original_bounds.height() <= 0.0001:
                return target_bounds.top()
            ratio = (value - original_bounds.top()) / original_bounds.height()
            return target_bounds.top() + ratio * target_bounds.height()

        self.points = [
            QPointF(map_x(point.x()), map_y(point.y()))
            for point in self.points
        ]
        self._path = None

    def contains(self, point: QPointF, tolerance: float = 6.0) -> bool:
        bounds = self.bounds().adjusted(
            -tolerance, -tolerance, tolerance, tolerance)
        if not bounds.contains(point):
            return False
        local_point = _rotate_point(
            point,
            self._local_bounds().center(),
            -self.rotation,
        )
        local_bounds = self._local_bounds().adjusted(
            -tolerance, -tolerance, tolerance, tolerance)
        if not local_bounds.contains(local_point):
            return False
        if self.tool in {AnnotationTool.LINE, AnnotationTool.ARROW}:
            if len(self.points) < 2:
                return False
            return (
                _distance_to_segment(local_point, self.start, self.end)
                <= max(8.0, self.width + tolerance)
            )
        if self.tool is AnnotationTool.PEN:
            return any(
                _distance_to_segment(local_point, first, second)
                <= max(8.0, self.width + tolerance)
                for first, second in zip(
                    self.points, self.points[1:], strict=False)
            )
        return True

    def hit_outline(self, point: QPointF, tolerance: float = 6.0) -> bool:
        """Hit only the visible border/path, leaving shape interiors drawable."""

        if self.tool in {AnnotationTool.TEXT, AnnotationTool.NUMBER}:
            return self.contains(point, tolerance)
        bounds = self.bounds().adjusted(
            -tolerance, -tolerance, tolerance, tolerance
        )
        if not bounds.contains(point):
            return False
        local_bounds = self._local_bounds().normalized()
        local_point = _rotate_point(
            point,
            local_bounds.center(),
            -self.rotation,
        )
        if not local_bounds.adjusted(
            -tolerance, -tolerance, tolerance, tolerance
        ).contains(local_point):
            return False

        if self.tool in {AnnotationTool.LINE, AnnotationTool.ARROW}:
            if len(self.points) < 2:
                return False
            return (
                _distance_to_segment(local_point, self.start, self.end)
                <= max(8.0, self.width / 2.0 + tolerance)
            )
        if self.tool in {AnnotationTool.PEN, AnnotationTool.MARKER}:
            stroke_width = (
                max(10.0, self.width * 3.0)
                if self.tool is AnnotationTool.MARKER
                else self.width
            )
            threshold = max(8.0, stroke_width / 2.0 + tolerance)
            if len(self.points) == 1:
                return (
                    hypot(
                        local_point.x() - self.start.x(),
                        local_point.y() - self.start.y(),
                    )
                    <= threshold
                )
            return any(
                _distance_to_segment(local_point, first, second) <= threshold
                for first, second in zip(
                    self.points,
                    self.points[1:],
                    strict=False,
                )
            )
        if len(self.points) < 2:
            return False

        rect = _normalized_rect(self.start, self.end)
        edges = (
            (rect.topLeft(), rect.topRight()),
            (rect.topRight(), rect.bottomRight()),
            (rect.bottomRight(), rect.bottomLeft()),
            (rect.bottomLeft(), rect.topLeft()),
        )
        if self.tool in {AnnotationTool.RECTANGLE, AnnotationTool.MOSAIC}:
            threshold = max(8.0, self.width / 2.0 + tolerance)
            return any(
                _distance_to_segment(local_point, first, second) <= threshold
                for first, second in edges
            )
        if self.tool in {
            AnnotationTool.ELLIPSE,
            AnnotationTool.SPOTLIGHT,
            AnnotationTool.LENS,
        }:
            radius_x = rect.width() / 2.0
            radius_y = rect.height() / 2.0
            if radius_x < 0.5 or radius_y < 0.5:
                return (
                    _distance_to_segment(
                        local_point, self.start, self.end)
                    <= max(8.0, self.width / 2.0 + tolerance)
                )
            center = rect.center()
            normalized_radius = hypot(
                (local_point.x() - center.x()) / radius_x,
                (local_point.y() - center.y()) / radius_y,
            )
            edge_distance = (
                abs(normalized_radius - 1.0) * min(radius_x, radius_y)
            )
            return edge_distance <= max(8.0, self.width / 2.0 + tolerance)
        if self.tool is AnnotationTool.STAR:
            polygon = _star_polygon(rect)
            points = list(polygon)
            if len(points) < 2:
                return False
            threshold = max(8.0, self.width / 2.0 + tolerance)
            return any(
                _distance_to_segment(
                    local_point,
                    points[index],
                    points[(index + 1) % len(points)],
                )
                <= threshold
                for index in range(len(points))
            )
        return self.contains(point, tolerance)

    def paint(
        self,
        painter: QPainter,
        source_image: QImage,
        selection: QRectF,
        clip_path: QPainterPath | None = None,
    ) -> None:
        color = QColor(self.color)
        width = max(1, int(self.width))
        painter.save()
        if clip_path is None:
            painter.setClipRect(selection)
        else:
            painter.setClipPath(
                clip_path,
                Qt.ClipOperation.IntersectClip,
            )
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 旋转选区预览时传入的 clip_path 是旋转后的选区多边形；边界必须
        # 取 clip 的包围盒（非旋转选区时等于原 selection），否则旋转选区
        # 超出原矩形的角落区域在预览里会漏画、与导出结果不一致。
        boundary = (
            clip_path.boundingRect() if clip_path is not None
            else selection
        )
        if self.tool is AnnotationTool.SPOTLIGHT:
            self._paint_spotlight(painter, boundary)
        elif self.tool is AnnotationTool.MOSAIC:
            center = self._local_bounds().center()
            if abs(self.rotation) >= 0.0001:
                painter.setTransform(
                    _annotation_transform(center, self.rotation),
                    True,
                )
            self._paint_mosaic(painter, source_image, boundary)
        elif self.tool is AnnotationTool.LENS:
            center = self._local_bounds().center()
            if abs(self.rotation) >= 0.0001:
                painter.setTransform(
                    _annotation_transform(center, self.rotation),
                    True,
                )
            self._paint_lens(painter, source_image)
        else:
            center = self._local_bounds().center()
            if abs(self.rotation) >= 0.0001:
                painter.setTransform(
                    _annotation_transform(center, self.rotation),
                    True,
                )
            pen = self._pen(color, width)
            painter.setPen(pen)
            painter.setBrush(
                QColor(color.red(), color.green(), color.blue(), 55)
                if self.filled else Qt.BrushStyle.NoBrush
            )
            rect = _normalized_rect(self.start, self.end)
            if self.tool is AnnotationTool.RECTANGLE:
                painter.drawRect(rect)
            elif self.tool is AnnotationTool.ELLIPSE:
                painter.drawEllipse(rect)
            elif self.tool is AnnotationTool.STAR:
                polygon = _star_polygon(rect)
                painter.drawPolygon(polygon)
            elif self.tool is AnnotationTool.LINE:
                painter.drawLine(self.start, self.end)
            elif self.tool is AnnotationTool.ARROW:
                self._paint_arrow(painter, color, width)
            elif self.tool is AnnotationTool.PEN:
                self._paint_freehand(painter, width)
            elif self.tool is AnnotationTool.MARKER:
                marker = QPen(
                    QColor(color.red(), color.green(), color.blue(), 115),
                    max(10, width * 3),
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
                painter.setPen(marker)
                self._paint_freehand(painter, max(10, width * 3))
            elif self.tool is AnnotationTool.TEXT:
                self._paint_text(painter, color)
            elif self.tool is AnnotationTool.NUMBER:
                self._paint_number(painter, color)
        painter.restore()

    def _pen(self, color: QColor, width: int) -> QPen:
        styles = {
            "dash": Qt.PenStyle.DashLine,
            "dot": Qt.PenStyle.DotLine,
            "dashdot": Qt.PenStyle.DashDotLine,
        }
        return QPen(
            color,
            width,
            styles.get(self.line_style, Qt.PenStyle.SolidLine),
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )

    def _paint_freehand(self, painter: QPainter, width: int) -> None:
        if len(self.points) < 2:
            painter.drawPoint(self.start)
            return
        path = QPainterPath(self.start)
        for point in self.points[1:]:
            path.lineTo(point)
        painter.setPen(
            QPen(
                painter.pen().color(),
                width,
                painter.pen().style(),
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.drawPath(path)

    def _paint_arrow(self, painter: QPainter, color: QColor, width: int) -> None:
        if not self.uniform_arrow and self.line_style == "solid":
            dx = self.end.x() - self.start.x()
            dy = self.end.y() - self.start.y()
            length = hypot(dx, dy)
            if length < 0.5:
                painter.drawPoint(self.start)
                return
            ux = dx / length
            uy = dy / length
            nx = -uy
            ny = ux
            head = min(length * 0.45, max(width * 4.5, 16.0))
            notch = head * 0.76
            tail = max(width * 0.28, 0.9)
            neck = max(width * 0.78, 2.4)
            head_half = head * 0.46

            def point(along: float, side: float) -> QPointF:
                return QPointF(
                    self.start.x() + ux * along + nx * side,
                    self.start.y() + uy * along + ny * side,
                )

            notch_at = length - notch
            base_at = length - head
            polygon = QPolygonF(
                [
                    point(0.0, tail),
                    point(notch_at, neck),
                    point(base_at, head_half),
                    self.end,
                    point(base_at, -head_half),
                    point(notch_at, -neck),
                    point(0.0, -tail),
                ]
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawPolygon(polygon)
            return
        painter.drawLine(self.start, self.end)
        angle = atan2(
            self.end.y() - self.start.y(),
            self.end.x() - self.start.x(),
        )
        head = max(12.0, width * 4.0)
        left = QPointF(
            self.end.x() - head * cos(angle - pi / 6),
            self.end.y() - head * sin(angle - pi / 6),
        )
        right = QPointF(
            self.end.x() - head * cos(angle + pi / 6),
            self.end.y() - head * sin(angle + pi / 6),
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPolygon(QPolygonF([self.end, left, right]))

    def _paint_text(self, painter: QPainter, color: QColor) -> None:
        font, metrics, lines = self._text_layout()
        painter.setFont(font)
        if self.background_color:
            background = QColor(self.background_color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(background)
            painter.drawRoundedRect(
                self.text_bubble_rect(),
                _TEXT_BACKGROUND_RADIUS,
                _TEXT_BACKGROUND_RADIUS,
            )
        baseline = self.start.y()
        path = QPainterPath()
        for line in lines:
            path.addText(
                QPointF(self.start.x(), baseline),
                font,
                line,
            )
            baseline += metrics.lineSpacing()
        if self.shadow and not self.background_color:
            shadow = QPainterPath(path)
            shadow.translate(2, 2)
            painter.fillPath(shadow, QColor(0, 0, 0, 170))
        if self.outline and not self.background_color:
            outline_pen = QPen(QColor(0, 0, 0, 220), 3)
            outline_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(outline_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPath(path)

    def _paint_number(self, painter: QPainter, color: QColor) -> None:
        radius = self.width * 2.4 + 4
        center = self.start
        painter.setPen(QPen(QColor("#FFFFFF"), 2))
        painter.setBrush(color)
        painter.drawEllipse(center, radius, radius)
        font = QFont("Segoe UI", max(10, int(radius * 1.05)))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(
            QRectF(
                center.x() - radius,
                center.y() - radius,
                radius * 2,
                radius * 2,
            ),
            Qt.AlignmentFlag.AlignCenter,
            str(self.number),
        )

    def _paint_mosaic(
        self,
        painter: QPainter,
        source_image: QImage,
        selection: QRectF,
    ) -> None:
        rect = _normalized_rect(self.start, self.end)
        clipped = rect.intersected(selection).toAlignedRect()
        if clipped.width() < 2 or clipped.height() < 2:
            return
        # The normal stroke-width control doubles as mosaic strength so every
        # pixel block size offered by the UI has a visible effect.
        block = max(4, min(32, int(self.width) * 2))
        small_width = max(1, clipped.width() // block)
        small_height = max(1, clipped.height() // block)
        small = source_image.copy(clipped).scaled(
            small_width,
            small_height,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        pixelated = small.scaled(
            clipped.size(),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        painter.drawImage(clipped, pixelated)

    def _paint_spotlight(self, painter: QPainter, selection: QRectF) -> None:
        hole = _normalized_rect(self.start, self.end)
        hole_path = QPainterPath()
        hole_path.addEllipse(hole)
        if abs(self.rotation) >= 0.0001:
            hole_path = _annotation_transform(
                hole.center(),
                self.rotation,
            ).map(hole_path)
        mask = QPainterPath()
        mask.setFillRule(Qt.FillRule.OddEvenFill)
        mask.addRect(selection)
        mask.addPath(hole_path)
        painter.fillPath(mask, QColor(0, 0, 0, 145))
        painter.setPen(QPen(
            QColor(255, 255, 255, 190),
            max(2, int(self.width)),
        ))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(hole_path)

    def _paint_lens(self, painter: QPainter, source_image: QImage) -> None:
        circle = _normalized_rect(self.start, self.end)
        circle.setWidth(max(24.0, circle.width()))
        circle.setHeight(max(24.0, circle.height()))
        clip = QPainterPath()
        clip.addEllipse(circle)
        painter.save()
        painter.setClipPath(clip, Qt.ClipOperation.IntersectClip)
        # Width 4 keeps the default 2x lens while larger settings magnify
        # progressively within a range that remains useful at normal DPI.
        zoom = max(1.25, min(8.0, float(self.width) / 2.0))
        center = circle.center()
        source_rect = QRectF(
            center.x() - circle.width() / (2.0 * zoom),
            center.y() - circle.height() / (2.0 * zoom),
            circle.width() / zoom,
            circle.height() / zoom,
        )
        painter.drawImage(circle, source_image, source_rect)
        painter.restore()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#FFFFFF"), 3))
        painter.drawEllipse(circle)
        painter.setPen(QPen(QColor(0, 0, 0, 210), 1))
        painter.drawEllipse(circle.adjusted(-1, -1, 1, 1))


def paint_annotations(
    painter: QPainter,
    annotations: list[Annotation],
    source_image: QImage,
    selection: QRect,
    clip_path: QPainterPath | None = None,
) -> None:
    selection_f = QRectF(selection)
    visible_clip = None
    if painter.hasClipping():
        # Keep a generous margin for shadows, arrowheads and wide strokes.
        visible_clip = painter.clipBoundingRect().adjusted(
            -120.0, -120.0, 120.0, 120.0)
    for annotation in annotations:
        if (
            visible_clip is not None
            and not annotation.bounds().intersects(visible_clip)
        ):
            continue
        annotation.paint(
            painter,
            source_image,
            selection_f,
            clip_path,
        )


def compose_selection(
    source_image: QImage,
    selection: QRect,
    annotations: list[Annotation],
) -> QImage:
    full = source_image.copy()
    painter = QPainter(full)
    paint_annotations(painter, annotations, source_image, selection)
    painter.end()
    return full.copy(selection)
