"""Frameless floating image/text pins."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QInputDialog,
    QMenu,
    QMessageBox,
    QWidget,
)

from .image_io import (
    ScreenshotSaveError,
    copy_image,
    copy_text,
    save_image,
)


ImageEditorCallback = Callable[[object, QImage], QImage | None]


class PinWindow(QWidget):
    closed = Signal(object)

    def __init__(
        self,
        *,
        topmost: bool = True,
        shadow: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
        )
        if topmost:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setMouseTracking(True)
        self._drag_origin: QPoint | None = None
        self._window_origin = QPoint()
        self._topmost = topmost
        self._shadow = bool(shadow)
        self._border_color = QColor(255, 255, 255, 200)

    def _start_drag(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._drag_origin = event.globalPosition().toPoint()
        self._window_origin = self.pos()
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.show_context_menu(event.globalPosition().toPoint())
            event.accept()
            return
        self._start_drag(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (
            self._drag_origin is not None
            and event.buttons() & Qt.MouseButton.LeftButton
        ):
            delta = event.globalPosition().toPoint() - self._drag_origin
            self.move(self._window_origin + delta)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = None
            event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        modifiers = event.modifiers()
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            if event.key() == Qt.Key.Key_C:
                self.copy_content()
                return
            if event.key() == Qt.Key.Key_S:
                self.save_content()
                return
        super().keyPressEvent(event)

    def copy_content(self) -> None:
        raise NotImplementedError

    def save_content(self) -> None:
        raise NotImplementedError

    def show_context_menu(self, global_position: QPoint) -> None:
        raise NotImplementedError

    def closeEvent(self, event) -> None:
        self.closed.emit(self)
        super().closeEvent(event)


class ImagePinWindow(PinWindow):
    def __init__(
        self,
        image: QImage,
        *,
        topmost: bool = True,
        shadow: bool = True,
        opacity: float = 1.0,
        ocr_callback=None,
        image_editor_callback: ImageEditorCallback | None = None,
        parent=None,
    ) -> None:
        super().__init__(topmost=topmost, shadow=shadow, parent=parent)
        self._image = QImage(image)
        self._pixel_ratio = max(
            1.0, float(self._image.devicePixelRatio()))
        self._opacity = max(0.15, min(1.0, float(opacity)))
        self._ocr_callback = ocr_callback
        self._image_editor_callback = image_editor_callback
        self._scale = 1.0
        self.fit_initial_scale()
        self.setWindowTitle("贴图")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def fit_initial_scale(self, screen=None) -> None:
        if screen is None:
            screen = (
                QApplication.screenAt(self.pos())
                or QApplication.primaryScreen()
            )
        if screen is None or self._image.isNull():
            return
        available = screen.availableGeometry().size()
        max_width = max(120, int(available.width() * 0.72))
        max_height = max(120, int(available.height() * 0.72))
        self._scale = min(
            1.0 / self._pixel_ratio,
            max_width / max(1, self._image.width()),
            max_height / max(1, self._image.height()),
        )
        self._scale = max(0.08, self._scale)
        self.resize(self._target_size())

    def _target_size(self) -> QSize:
        return QSize(
            max(24, round(self._image.width() * self._scale) + 6),
            max(24, round(self._image.height() * self._scale) + 6),
        )

    @property
    def zoom(self) -> float:
        return self._scale

    @property
    def image(self) -> QImage:
        return QImage(self._image)

    @property
    def pixel_ratio(self) -> float:
        return self._pixel_ratio

    def update_image(self, image: QImage) -> bool:
        """Replace the pin image without recreating or recentering the pin."""

        if image.isNull():
            return False
        updated = QImage(image)
        image_ratio = float(updated.devicePixelRatio())
        if image_ratio > 1.0:
            self._pixel_ratio = image_ratio
        old_position = QPoint(self.pos())
        self._image = updated
        self._scale = max(0.08, min(8.0, self._scale))
        self.resize(self._target_size())
        self.move(old_position)
        self._clamp_to_current_screen()
        self.update()
        return True

    def edit_image(
        self,
        callback: ImageEditorCallback | None = None,
    ) -> bool:
        """Edit the current image and replace it when the editor is accepted."""

        editor = callback or self._image_editor_callback
        if editor is None:
            from .image_editor import edit_image

            editor = edit_image
        try:
            edited = editor(self, QImage(self._image))
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            QMessageBox.warning(self, "编辑贴图失败", str(exc))
            return False
        if not isinstance(edited, QImage) or edited.isNull():
            return False
        return self.update_image(edited)

    def request_ocr(self) -> bool:
        if self._ocr_callback is None:
            return False
        self._ocr_callback(QImage(self._image))
        return True

    def _clamp_to_current_screen(self) -> None:
        screen = QApplication.screenAt(self.geometry().center())
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        self.move(
            min(
                max(self.x(), available.left()),
                available.right() - self.width() + 1,
            ),
            min(
                max(self.y(), available.top()),
                available.bottom() - self.height() + 1,
            ),
        )

    def set_zoom(self, scale: float, anchor: QPoint | None = None) -> None:
        old_rect = QRect(self.geometry())
        old_scale = self._scale
        self._scale = max(0.08, min(8.0, float(scale)))
        if abs(self._scale - old_scale) < 0.0001:
            return
        new_size = self._target_size()
        if anchor is not None and old_rect.width() > 0 and old_rect.height() > 0:
            relative_x = (anchor.x() - old_rect.x()) / old_rect.width()
            relative_y = (anchor.y() - old_rect.y()) / old_rect.height()
            new_x = round(anchor.x() - relative_x * new_size.width())
            new_y = round(anchor.y() - relative_y * new_size.height())
            self.setGeometry(new_x, new_y, new_size.width(), new_size.height())
        else:
            center = old_rect.center()
            self.setGeometry(
                center.x() - new_size.width() // 2,
                center.y() - new_size.height() // 2,
                new_size.width(),
                new_size.height(),
            )
        self.update()

    def wheelEvent(self, event) -> None:
        step = 1.12 if event.angleDelta().y() > 0 else 1 / 1.12
        self.set_zoom(self._scale * step, event.globalPosition().toPoint())
        event.accept()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setOpacity(self._opacity)
        body = self.rect().adjusted(3, 3, -3, -3)
        if self._shadow:
            painter.fillRect(
                QRect(7, 8, self.width() - 8, self.height() - 8),
                QColor(0, 0, 0, 42),
            )
        painter.drawImage(body, self._image)
        painter.setOpacity(1.0)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(self._border_color, 1))
        painter.drawRect(body)
        painter.end()

    def copy_content(self) -> None:
        copy_image(self._image)

    def save_content(self) -> None:
        path, _selected = QFileDialog.getSaveFileName(
            self,
            "保存贴图",
            str(Path.home() / "贴图.png"),
            "PNG 图片 (*.png);;JPEG 图片 (*.jpg);;所有文件 (*.*)",
        )
        if path:
            if not Path(path).suffix:
                path += (
                    ".jpg" if "JPEG" in _selected.upper() else ".png")
            try:
                save_image(self._image, "", target=path)
            except (ScreenshotSaveError, OSError) as exc:
                QMessageBox.warning(self, "保存贴图失败", str(exc))

    def _build_context_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.addAction("复制", self.copy_content)
        menu.addAction("编辑图片…", self.edit_image)
        if self._ocr_callback is not None:
            menu.addAction("识别文字", self.request_ocr)
        menu.addAction("另存为…", self.save_content)
        menu.addSeparator()
        zoom_menu = menu.addMenu("缩放")
        zoom_menu.addAction(
            "100%",
            lambda: self.set_zoom(1.0, QCursor_position()))
        zoom_menu.addAction(
            "适应窗口",
            self._fit_to_current_screen)
        opacity_menu = menu.addMenu("透明度")
        for label, value in (
            ("100%", 1.0),
            ("90%", 0.9),
            ("75%", 0.75),
            ("50%", 0.5),
        ):
            action = opacity_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(abs(self._opacity - value) < 0.01)
            action.triggered.connect(
                lambda _checked=False, opacity=value:
                self._set_opacity(opacity)
            )
        menu.addSeparator()
        menu.addAction("关闭", self.close)
        return menu

    def show_context_menu(self, global_position: QPoint) -> None:
        menu = self._build_context_menu()
        menu.exec(global_position)
        menu.deleteLater()

    def _set_opacity(self, opacity: float) -> None:
        self._opacity = opacity
        self.update()

    def _fit_to_current_screen(self) -> None:
        screen = QApplication.screenAt(self.geometry().center())
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry().size()
        scale = min(
            1.0 / self._pixel_ratio,
            max(120, int(available.width() * 0.72))
            / max(1, self._image.width()),
            max(120, int(available.height() * 0.72))
            / max(1, self._image.height()),
        )
        self.set_zoom(max(0.08, scale), QCursor_position())


def QCursor_position() -> QPoint:
    from PySide6.QtGui import QCursor

    return QCursor.pos()


class TextPinWindow(PinWindow):
    def __init__(
        self,
        text: str,
        *,
        topmost: bool = True,
        shadow: bool = True,
        parent=None,
    ) -> None:
        super().__init__(topmost=topmost, shadow=shadow, parent=parent)
        self._text = str(text)
        self._font = QFont("Microsoft YaHei UI", 12)
        self.setWindowTitle("文字贴图")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        metrics = QFontMetrics(self._font)
        width = min(460, max(220, metrics.horizontalAdvance(
            self._text[:60]) + 34))
        height = max(
            96,
            metrics.boundingRect(
                QRect(0, 0, max(1, width - 28), 10000),
                int(
                    Qt.AlignmentFlag.AlignLeft
                    | Qt.AlignmentFlag.AlignTop
                    | Qt.TextFlag.TextWordWrap
                ),
                self._text,
            ).height() + 28,
        )
        self.resize(width, min(height, 520))

    def fit_initial_size(self, screen=None) -> None:
        if screen is None:
            screen = QApplication.screenAt(self.pos())
            if screen is None:
                screen = QApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        max_width = max(180, int(available.width() * 0.72))
        max_height = max(120, int(available.height() * 0.72))
        width = min(max_width, self.width())
        text_rect = QFontMetrics(self._font).boundingRect(
            QRect(0, 0, max(1, width - 28), 100000),
            int(
                Qt.AlignmentFlag.AlignLeft
                | Qt.AlignmentFlag.AlignTop
                | Qt.TextFlag.TextWordWrap
            ),
            self._text,
        )
        self.resize(
            width,
            min(max_height, max(72, text_rect.height() + 28)),
        )

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        body = self.rect().adjusted(3, 3, -3, -3)
        painter.setPen(Qt.PenStyle.NoPen)
        if self._shadow:
            painter.setBrush(QColor(0, 0, 0, 36))
            painter.drawRoundedRect(body.adjusted(4, 5, 2, 2), 6, 6)
        painter.setBrush(QColor("#FFF7CC"))
        painter.setPen(QPen(QColor("#E3C86B"), 1))
        painter.drawRoundedRect(body, 6, 6)
        painter.setFont(self._font)
        painter.setPen(QColor("#253044"))
        painter.drawText(
            body.adjusted(14, 12, -14, -12),
            int(
                Qt.AlignmentFlag.AlignLeft
                | Qt.AlignmentFlag.AlignTop
                | Qt.TextFlag.TextWordWrap
            ),
            self._text,
        )
        painter.end()

    def copy_content(self) -> None:
        copy_text(self._text)

    @property
    def text(self) -> str:
        return self._text

    def update_text(self, text: str) -> bool:
        text = str(text)
        if text == self._text:
            return False
        self._text = text
        screen = QApplication.screenAt(self.geometry().center())
        if screen is None:
            screen = QApplication.primaryScreen()
        self.fit_initial_size(screen)
        self.update()
        return True

    def edit_content(self) -> None:
        text, accepted = QInputDialog.getMultiLineText(
            self,
            "编辑文字贴图",
            "文字内容：",
            self._text,
        )
        if accepted and text.strip():
            self.update_text(text)

    def save_content(self) -> None:
        path, _selected = QFileDialog.getSaveFileName(
            self,
            "保存文字贴图",
            str(Path.home() / "文字贴图.txt"),
            "文本文件 (*.txt);;所有文件 (*.*)",
        )
        if path:
            if not Path(path).suffix:
                path += ".txt"
            try:
                Path(path).write_text(self._text, encoding="utf-8")
            except OSError as exc:
                QMessageBox.warning(self, "保存文字贴图失败", str(exc))

    def show_context_menu(self, global_position: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction("复制文字", self.copy_content)
        menu.addAction("编辑文字…", self.edit_content)
        menu.addAction("保存文字…", self.save_content)
        menu.addSeparator()
        menu.addAction("关闭", self.close)
        menu.exec(global_position)


class PinManager:
    def __init__(
        self,
        *,
        image_ocr_callback=None,
        image_editor_callback: ImageEditorCallback | None = None,
    ) -> None:
        self._pins: list[PinWindow] = []
        self._image_ocr_callback = image_ocr_callback
        self._image_editor_callback = image_editor_callback
        self._hidden = False
        self._capture_hidden: list[PinWindow] = []

    @property
    def count(self) -> int:
        return len(self._pins)

    @property
    def hidden(self) -> bool:
        return self._hidden

    def show_image(
        self,
        image: QImage,
        *,
        topmost: bool = True,
        shadow: bool = True,
        position: QPoint | None = None,
        image_editor_callback: ImageEditorCallback | None = None,
    ) -> ImagePinWindow:
        pin = ImagePinWindow(
            image,
            topmost=topmost,
            shadow=shadow,
            ocr_callback=self._image_ocr_callback,
            image_editor_callback=(
                image_editor_callback
                if image_editor_callback is not None
                else self._image_editor_callback
            ),
        )
        self._attach(pin, position)
        return pin

    def show_text(
        self,
        text: str,
        *,
        topmost: bool = True,
        shadow: bool = True,
        position: QPoint | None = None,
    ) -> TextPinWindow:
        pin = TextPinWindow(text, topmost=topmost, shadow=shadow)
        self._attach(pin, position)
        return pin

    def _attach(self, pin: PinWindow, position: QPoint | None) -> None:
        if self._hidden:
            self._hidden = False
            for existing in self._pins:
                existing.show()
        pin.closed.connect(self._on_closed)
        self._pins.append(pin)
        screen = (
            QApplication.screenAt(position)
            if position is not None else QApplication.primaryScreen()
        )
        if screen is None:
            screen = QApplication.primaryScreen()
        if isinstance(pin, ImagePinWindow):
            pin.fit_initial_scale(screen)
        elif isinstance(pin, TextPinWindow):
            pin.fit_initial_size(screen)
        if position is None:
            available = (
                screen.availableGeometry()
                if screen is not None else QRect(0, 0, 1280, 720)
            )
            position = QPoint(
                available.center().x() - pin.width() // 2,
                available.center().y() - pin.height() // 2,
            )
        if screen is not None:
            available = screen.availableGeometry()
            position = QPoint(
                min(
                    max(position.x(), available.left()),
                    available.right() - pin.width() + 1,
                ),
                min(
                    max(position.y(), available.top()),
                    available.bottom() - pin.height() + 1,
                ),
            )
        pin.move(position)
        pin.show()
        pin.raise_()
        pin.activateWindow()
        pin.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    def _on_closed(self, pin: PinWindow) -> None:
        if pin in self._pins:
            self._pins.remove(pin)

    def edit_image(self, pin: ImagePinWindow) -> bool:
        if pin not in self._pins or not isinstance(pin, ImagePinWindow):
            return False
        return pin.edit_image()

    def toggle_visible(self) -> bool:
        self._hidden = not self._hidden
        for pin in self._pins:
            pin.setVisible(not self._hidden)
        return self._hidden

    def suspend_for_capture(self) -> None:
        self.restore_after_capture()
        self._capture_hidden = [
            pin for pin in self._pins if pin.isVisible()
        ]
        for pin in self._capture_hidden:
            pin.hide()

    def restore_after_capture(self) -> None:
        visible = not self._hidden
        for pin in self._capture_hidden:
            if visible and pin in self._pins:
                pin.show()
                pin.raise_()
        self._capture_hidden.clear()

    def close_all(self) -> None:
        self._capture_hidden.clear()
        for pin in list(self._pins):
            pin.close()
        self._pins.clear()
        self._hidden = False
