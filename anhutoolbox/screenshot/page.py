"""Integrated screenshot workspace for AnhuToolbox."""

from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtCore import QEvent, QTimer, QUrl, Qt
from PySide6.QtGui import QColor, QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from anhutoolbox.app import settings
from anhutoolbox.toolbox.pages import (
    ToolCard,
    _badge,
    _field_label,
    _hint_label,
    _primary_button,
    _secondary_button,
    _tool_page,
)

from .controller import ScreenshotController
from .hotkeys import HotkeyParseError, parse_hotkey
from .models import CaptureIntent
from .shortcut_config import (
    EDITOR_SHORTCUTS,
    GLOBAL_SHORTCUTS,
    shortcut_conflicts,
)
from .shortcut_edit import HotkeyCaptureEdit


_IMAGE_FORMATS = ("PNG", "JPEG", "BMP", "WEBP")
_RECORD_FORMATS = ("MP4", "WMV", "GIF")
_RECORD_QUALITIES = (
    ("high", "高质量"),
    ("balanced", "均衡"),
    ("small", "小文件"),
    ("custom", "自定义码率"),
)
_RECORD_AUDIO = (
    ("microphone", "麦克风"),
    ("system", "系统声音"),
    ("system+microphone", "系统声音 + 麦克风"),
    ("none", "不录音"),
)


def _form_card(title: str, subtitle: str = "") -> tuple[ToolCard, QFormLayout]:
    card = ToolCard(title, subtitle or None)
    form = QFormLayout()
    form.setContentsMargins(0, 0, 0, 0)
    form.setHorizontalSpacing(14)
    form.setVerticalSpacing(8)
    form.setLabelAlignment(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    card.body.addLayout(form)
    return card, form


def _form_label(text: str) -> QLabel:
    label = _field_label(text)
    label.setMinimumWidth(84)
    return label


class ScreenshotPage(QWidget):
    """Controls screenshot hotkeys, result actions and persisted defaults."""

    def __init__(
        self,
        data_dir: str,
        *,
        controller: ScreenshotController | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._data_dir = str(data_dir)
        self._owns_controller = controller is None
        self._controller = controller or ScreenshotController(
            self._data_dir, parent=self)
        self._fields: dict[str, QWidget] = {}
        self._shortcut_editor_fields: list[QLineEdit] = []
        self._field_tabs: dict[str, str] = {}
        self._settings_scrolls: dict[str, QScrollArea] = {}
        self._settings_dialog: QDialog | None = None
        self._settings_tabs: QTabWidget | None = None
        self._settings_status_label: QLabel | None = None
        self._shortcut_global_card: ToolCard | None = None
        self._shortcut_editor_card: ToolCard | None = None
        self._shortcut_scroll_target = "hotkeys"
        self._settings_wheel_active_control: QWidget | None = None
        self._settings_center_host = None
        self._settings_loading = False
        self._settings_save_timer = QTimer(self)
        self._settings_save_timer.setSingleShot(True)
        self._settings_save_timer.setInterval(300)
        self._settings_save_timer.timeout.connect(self._auto_save_settings)
        self._recent_image = QImage()
        self._recent_path = ""
        self._build_ui()
        self._connect_controller()
        self.load_settings()
        self._connect_settings_autosave()

    @property
    def controller(self) -> ScreenshotController:
        return self._controller

    def attach_settings_center(self, center) -> None:
        """Route settings entry points to an embedding settings center."""

        self._settings_center_host = center

    def _build_ui(self) -> None:
        body = _tool_page(
            self,
            "截图与录屏",
            "选区与窗口吸附、标注、贴图、OCR、滚动长截图和区域录屏",
        )

        hero = ToolCard(
            "快速操作",
            "按 F1 可随时开始；截图时是否隐藏百宝箱可在设置中调整。"
            " 截图参数与快捷键均在设置中心中调整，修改后自动生效。",
        )
        self._status_badge = _badge("就绪", "success")
        hero.add_header_widget(self._status_badge)
        self._settings_button = _secondary_button("设置…")
        self._settings_button.setToolTip("打开截图与录屏设置")
        self._settings_button.clicked.connect(self.open_settings_dialog)
        hero.add_header_widget(self._settings_button)
        actions = QGridLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setHorizontalSpacing(8)
        actions.setVerticalSpacing(8)
        definitions = [
            ("capture", "开始截图", "选择区域、窗口或控件并标注", True),
            ("copy", "选区复制", "框选后直接复制到剪贴板", False),
            ("save", "选区保存", "框选后按默认格式保存", False),
            ("pin", "选区贴图", "框选后置顶显示在桌面", False),
            ("ocr", "截图识字", "框选后使用内置高精度 OCR", False),
            ("ocr_copy", "识字并复制", "框选并识别文字，完成后直接复制结果", False),
            ("long", "滚动长截图", "框选滚动区域，自动拼接纵向内容", False),
            ("record", "区域录屏", "框选区域并调用系统录制后端", False),
            ("picker", "屏幕取色", "放大桌面像素并复制所选颜色", False),
            ("clipboard_pin", "贴剪贴板", "把剪贴板图片或文字贴到桌面", False),
            ("save_window", "保存光标窗口", "直接保存光标下的整个窗口", False),
        ]
        self._action_buttons: dict[str, QPushButton] = {}
        for index, (key, text, tooltip, primary) in enumerate(definitions):
            button = (
                _primary_button(text)
                if primary else _secondary_button(text)
            )
            button.setToolTip(tooltip)
            button.setMinimumWidth(126)
            actions.addWidget(button, index // 4, index % 4)
            self._action_buttons[key] = button
        hero.body.addLayout(actions)

        utility = QHBoxLayout()
        utility.setSpacing(8)
        self._toggle_pins_button = _secondary_button("隐藏全部贴图")
        self._stop_record_button = _secondary_button("停止录屏")
        self._open_dir_button = _secondary_button("打开截图目录")
        utility.addWidget(self._toggle_pins_button)
        utility.addWidget(self._stop_record_button)
        utility.addWidget(self._open_dir_button)
        utility.addStretch()
        self._status_label = QLabel(
            "截图快捷键已注册；可在设置中心的“快捷键设置”页中修改。")
        self._status_label.setObjectName("toolHint")
        self._status_label.setWordWrap(True)
        utility.addWidget(self._status_label, 2)
        hero.body.addLayout(utility)
        body.addWidget(hero)

        recent_card = ToolCard(
            "最近截图",
            "最近完成的截图会显示在这里，可继续复制、保存、贴图或识别文字。",
        )
        recent_body = QHBoxLayout()
        recent_body.setSpacing(12)
        self._recent_preview = QLabel("还没有截图结果")
        self._recent_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._recent_preview.setMinimumSize(300, 132)
        self._recent_preview.setMaximumHeight(190)
        self._recent_preview.setStyleSheet(
            "background:#EEF3F8;color:#6B7280;border:1px solid #D8E0E8;"
            "border-radius:8px;padding:8px;")
        recent_body.addWidget(self._recent_preview, 2)

        recent_info = QVBoxLayout()
        recent_info.setSpacing(8)
        self._recent_label = QLabel("完成截图后可在此继续处理")
        self._recent_label.setObjectName("toolHint")
        self._recent_label.setWordWrap(True)
        recent_info.addWidget(self._recent_label)
        recent_actions = QGridLayout()
        recent_actions.setHorizontalSpacing(6)
        recent_actions.setVerticalSpacing(6)
        self._recent_actions: dict[str, QPushButton] = {}
        for index, (key, text) in enumerate((
            ("copy", "复制图片"),
            ("save", "保存"),
            ("pin", "贴到桌面"),
            ("ocr", "识别文字"),
        )):
            button = _secondary_button(text)
            button.setEnabled(False)
            recent_actions.addWidget(button, index // 2, index % 2)
            self._recent_actions[key] = button
        recent_info.addLayout(recent_actions)
        recent_info.addStretch()
        recent_body.addLayout(recent_info, 1)
        recent_card.body.addLayout(recent_body)
        body.addWidget(recent_card)

        self._action_buttons["capture"].clicked.connect(
            lambda _checked=False: self._controller.capture_interactive())
        for key, intent in (
            ("copy", CaptureIntent.COPY),
            ("save", CaptureIntent.SAVE),
            ("pin", CaptureIntent.PIN),
            ("ocr", CaptureIntent.OCR),
            ("ocr_copy", CaptureIntent.OCR_COPY),
            ("long", CaptureIntent.LONG),
            ("record", CaptureIntent.RECORD),
        ):
            self._action_buttons[key].clicked.connect(
                lambda _checked=False, value=intent:
                self._controller.capture_interactive(value))
        self._action_buttons["clipboard_pin"].clicked.connect(
            self._controller.pin_clipboard)
        self._action_buttons["picker"].clicked.connect(
            self._controller.pick_color)
        self._action_buttons["save_window"].clicked.connect(
            self._controller.save_window_under_cursor)
        self._toggle_pins_button.clicked.connect(
            self._controller.toggle_pins)
        self._stop_record_button.clicked.connect(
            self._controller.stop_recording)
        self._open_dir_button.clicked.connect(self._open_screenshot_directory)
        self._recent_actions["copy"].clicked.connect(
            lambda: self._controller.copy_image(self._recent_image))
        self._recent_actions["save"].clicked.connect(
            lambda: self._controller.save_recent_image(self._recent_image))
        self._recent_actions["pin"].clicked.connect(
            lambda: self._controller.show_pin_image(self._recent_image))
        self._recent_actions["ocr"].clicked.connect(
            lambda: self._controller.start_ocr(self._recent_image))
        self._build_settings_dialog()

    def _new_settings_tab(self, key: str, title: str) -> QVBoxLayout:
        scroll = QScrollArea()
        scroll.setObjectName(f"screenshotSettingsTab_{key}")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("screenshotSettingsTabContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)
        scroll.setWidget(content)
        self._settings_scrolls[key] = scroll
        tabs = self._settings_tabs
        if tabs is not None:
            tabs.addTab(scroll, title)
        return layout

    def _build_settings_dialog(self) -> None:
        dialog = QDialog(self)
        dialog.setObjectName("screenshotSettingsDialog")
        dialog.setWindowTitle("截图与录屏设置")
        dialog.setModal(True)
        dialog.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        dialog.resize(900, 720)
        dialog.setMinimumSize(700, 520)
        outer = QVBoxLayout(dialog)
        outer.setContentsMargins(16, 16, 16, 14)
        outer.setSpacing(10)

        intro = QLabel("所有更改都会自动保存并立即生效，无需手动保存。")
        intro.setObjectName("toolHint")
        intro.setWordWrap(True)
        outer.addWidget(intro)

        tabs = QTabWidget(dialog)
        tabs.setObjectName("screenshotSettingsTabs")
        tabs.setDocumentMode(True)
        outer.addWidget(tabs, 1)
        self._settings_dialog = dialog
        self._settings_tabs = tabs
        self._settings_scrolls = {}

        capture_layout = self._new_settings_tab("capture", "截图与保存")
        capture_card, capture_form = _form_card(
            "截图与保存",
            "默认格式、目录、标注样式、选区吸附和取色参数会立即用于下一次截图。",
        )
        save_dir = QLineEdit()
        save_dir.setPlaceholderText("留空时保存到数据目录/screenshots")
        save_dir.setClearButtonEnabled(True)
        save_dir.setMinimumHeight(30)
        self._fields["save_dir"] = save_dir
        save_row = QWidget()
        save_lo = QHBoxLayout(save_row)
        save_lo.setContentsMargins(0, 0, 0, 0)
        save_lo.setSpacing(6)
        save_lo.addWidget(save_dir, 1)
        browse = QPushButton("浏览…")
        browse.clicked.connect(self._browse_save_dir)
        save_lo.addWidget(browse)
        capture_form.addRow(_form_label("目录"), save_row)
        self._add_line_edit(
            capture_form,
            "filename_template",
            "文件名模板",
            "例如：截图_{date}_{time}",
        )
        app_name_prefix = self._add_check(
            capture_form,
            "app_name_prefix",
            "文件名前加应用名",
        )
        app_title_mode = self._add_combo(
            capture_form,
            "app_title_mode",
            "前缀内容",
            (
                ("应用名称", "app"),
                ("窗口标题", "window"),
            ),
        )
        app_name_prefix.toggled.connect(
            lambda _checked: self._refresh_format_controls(),
        )
        app_title_mode.setToolTip(
            "选择使用进程名，或使用截图瞬间的前台窗口标题。",
        )

        image_format = self._add_combo(
            capture_form, "image_format", "图片格式", _IMAGE_FORMATS)
        image_format.currentIndexChanged.connect(
            self._refresh_format_controls)
        self._add_spin(
            capture_form, "image_quality", "图片质量", 1, 100, 92, " %")
        self._add_spin(
            capture_form, "default_width", "默认粗细", 1, 40, 4, " px")
        self._add_spin(
            capture_form, "magnifier_zoom", "放大倍数", 2, 24, 10, "×")
        self._add_combo(
            capture_form,
            "picker_format",
            "取色格式",
            (("HEX", "hex"), ("RGB", "rgb")),
        )
        self._add_check(
            capture_form,
            "picker_live",
            "取色时实时刷新画面",
        )
        self._add_combo(
            capture_form,
            "detect_mode",
            "自动识别",
            (
                ("控件与窗口", "controls"),
                ("仅顶层窗口", "windows"),
                ("智能界面元素", "elements"),
            ),
        )
        self._add_combo(
            capture_form,
            "exit_ask_mode",
            "退出确认",
            (
                ("从不确认", "never"),
                ("右键确认", "right"),
            ),
        )
        self._add_color_row(capture_form)
        self._add_check(capture_form, "text_bold", "文字加粗")
        self._add_check(capture_form, "text_italic", "文字斜体")
        self._add_check(capture_form, "text_shadow", "文字阴影")
        self._add_check(capture_form, "text_outline", "文字描边")
        self._add_check(
            capture_form,
            "uniform_arrow",
            "箭头使用等宽箭杆",
        )
        self._add_check(
            capture_form, "auto_copy", "完成后复制到剪贴板")
        self._add_check(
            capture_form, "auto_save", "完成后自动保存文件")
        self._add_check(
            capture_form, "save_on_copy", "复制时同时保存文件")
        self._add_check(
            capture_form,
            "auto_copy_on_double_click",
            "双击选区自动复制",
        )
        self._add_check(
            capture_form,
            "rotate_selection",
            "允许旋转选区",
        )
        self._add_check(
            capture_form,
            "hide_toolbox_on_capture",
            "截图时隐藏百宝箱窗口",
        )
        self._add_check(
            capture_form,
            "open_capture_on_launch",
            "启动程序后立即开始截图",
        )
        capture_layout.addWidget(capture_card)
        capture_layout.addStretch(1)

        pin_ocr_layout = self._new_settings_tab("pin_ocr", "贴图与 OCR")
        pin_ocr_card, pin_ocr_form = _form_card(
            "贴图与 OCR",
            "贴图可缩放、拖动和复制；OCR 默认使用内置离线识别引擎。",
        )
        self._add_check(
            pin_ocr_form, "pin_topmost", "贴图保持置顶")
        self._add_check(
            pin_ocr_form, "pin_shadow", "贴图显示柔和阴影")
        self._add_check(
            pin_ocr_form,
            "pin_text_enabled",
            "允许把剪贴板文字贴到桌面",
        )
        ocr_enabled = self._add_check(
            pin_ocr_form, "ocr_enabled", "启用 OCR 文字识别")
        ocr_enabled.toggled.connect(self._refresh_ocr_controls)
        self._add_check(
            pin_ocr_form, "ocr_preserve_table",
            "识别到表格时保留列结构")
        note = _hint_label(
            "默认使用内置中英文离线 OCR；模型不可用时自动回退到 "
            "Windows OCR 语言包。"
            "表格结果会以 Markdown 和 TSV 同时提供。")
        pin_ocr_form.addRow(note)
        pin_ocr_layout.addWidget(pin_ocr_card)
        pin_ocr_layout.addStretch(1)

        record_layout = self._new_settings_tab("record", "录制")
        record_card, record_form = _form_card(
            "录屏",
            "框选一个显示器内的区域；DRM 或受保护画面无法录制。",
        )
        record_format = self._add_combo(
            record_form, "record_format", "输出格式", _RECORD_FORMATS)
        record_format.currentIndexChanged.connect(
            self._refresh_format_controls)
        self._add_spin(
            record_form, "record_fps", "帧率", 5, 60, 30, " FPS")
        quality = QComboBox()
        for value, text in _RECORD_QUALITIES:
            quality.addItem(text, value)
        self._register_field(record_form, "record_quality", "质量", quality)
        quality.currentIndexChanged.connect(self._refresh_recording_controls)
        self._add_spin(
            record_form,
            "record_bitrate_kbps",
            "视频码率",
            100,
            200000,
            8000,
            " kbps",
        )
        audio = QComboBox()
        for value, text in _RECORD_AUDIO:
            audio.addItem(text, value)
        self._register_field(record_form, "record_audio", "声音", audio)
        self._add_spin(
            record_form, "record_countdown", "倒计时", 0, 10, 3, " 秒")
        self._add_check(
            record_form, "record_cursor", "录制鼠标指针")
        self._add_check(
            record_form, "record_click_ripple", "显示鼠标点击涟漪")
        self._add_check(
            record_form, "record_border", "显示录制区域边框")
        follow_save_dir = self._add_check(
            record_form,
            "record_follow_save_dir",
            "录屏保存到截图目录",
        )
        follow_save_dir.toggled.connect(self._refresh_recording_controls)
        record_dir = QLineEdit()
        record_dir.setPlaceholderText("留空时保存到数据目录/screenshots")
        record_dir.setClearButtonEnabled(True)
        record_dir.setMinimumHeight(30)
        self._fields["record_dir"] = record_dir
        record_row = QWidget()
        record_lo = QHBoxLayout(record_row)
        record_lo.setContentsMargins(0, 0, 0, 0)
        record_lo.setSpacing(6)
        record_lo.addWidget(record_dir, 1)
        self._browse_record_dir_button = QPushButton("浏览…")
        self._browse_record_dir_button.clicked.connect(
            self._browse_record_dir,
        )
        record_lo.addWidget(self._browse_record_dir_button)
        record_form.addRow(_form_label("录屏目录"), record_row)
        self._record_hint = _hint_label("")
        record_form.addRow(self._record_hint)
        record_layout.addWidget(record_card)
        record_layout.addStretch(1)

        shortcut_layout = self._new_settings_tab(
            "shortcuts",
            "快捷键设置",
        )
        self._build_shortcut_settings(shortcut_layout)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self._settings_status_label = _hint_label("")
        self._settings_status_label.setWordWrap(True)
        self._settings_status_label.hide()
        self._restore_settings_tab_button = _secondary_button(
            "恢复当前页默认")
        self._restore_settings_tab_button.clicked.connect(
            self._restore_current_settings_tab)
        close_button = _primary_button("完成")
        close_button.clicked.connect(dialog.accept)
        footer.addWidget(self._settings_status_label, 1)
        footer.addStretch(1)
        footer.addWidget(self._restore_settings_tab_button)
        footer.addWidget(close_button)
        outer.addLayout(footer)
        dialog.finished.connect(self._on_settings_dialog_finished)

        self._field_tabs = {}
        for key, field in self._fields.items():
            for tab_key, scroll in self._settings_scrolls.items():
                content = scroll.widget()
                if content is not None and (
                    content is field or content.isAncestorOf(field)
                ):
                    self._field_tabs[key] = tab_key
                    break
        self._scroll_area = self._settings_scrolls["capture"]
        self._install_settings_wheel_guard()

    def _build_shortcut_settings(self, layout: QVBoxLayout) -> None:
        hotkey_card, hotkey_form = _form_card(
            "全局快捷键",
            "可在任何界面使用，支持 F1-F24 与 Ctrl/Alt/Shift/Win 组合；"
            "点击输入框后直接按下快捷键，按 Backspace 或 Delete 清空；"
            "修改后自动保存并立即应用。",
        )
        for spec in GLOBAL_SHORTCUTS:
            line = HotkeyCaptureEdit()
            line.setPlaceholderText(spec.default or "未设置（按下按键）")
            self._register_field(
                hotkey_form, spec.setting, spec.label, line)
            line.capture_rejected.connect(
                lambda message: self._show_status(message, True))
            line.editingFinished.connect(
                lambda field=line: self._validate_hotkey_field(field))
        hotkey_form.addRow(_hint_label(
            "点击输入框后直接按下按键组合，例如 F2 或 Ctrl+Shift+R；"
            "按 Backspace 或 Delete 清空即停用。若与其他软件冲突，"
            "注册失败信息会显示在设置底部。"
        ))
        self._add_check(
            hotkey_form,
            "yield_hotkey_fullscreen",
            "前台应用全屏时暂停响应截图快捷键",
        )
        self._add_line_edit(
            hotkey_form,
            "block_apps",
            "排除的应用",
            "进程名，多个用逗号分隔，例如 game.exe, obs64.exe",
        )
        self._shortcut_global_card = hotkey_card
        layout.addWidget(hotkey_card)

        editor_card = ToolCard(
            "编辑器快捷键",
            "仅在截图选区内生效，点击输入框后直接按下快捷键；"
            "按 Backspace 或 Delete 清空即停用。修改后自动保存并立即应用。"
            "W、A、S、D 保留给选区移动。",
        )
        editor_grid = QGridLayout()
        editor_grid.setContentsMargins(0, 0, 0, 0)
        editor_grid.setHorizontalSpacing(10)
        editor_grid.setVerticalSpacing(7)
        for index, spec in enumerate(EDITOR_SHORTCUTS):
            row, column = divmod(index, 2)
            label = _form_label(spec.label)
            label.setMinimumWidth(96)
            line = HotkeyCaptureEdit(allow_unmodified=True)
            line.setPlaceholderText(spec.default or "未设置（按下按键）")
            line.setMinimumWidth(112)
            line.setProperty("shortcutEditor", True)
            self._fields[spec.setting] = line
            self._shortcut_editor_fields.append(line)
            line.capture_rejected.connect(
                lambda message: self._show_status(message, True))
            line.editingFinished.connect(
                lambda field=line: self._validate_hotkey_field(field))
            editor_grid.addWidget(label, row, column * 2)
            editor_grid.addWidget(line, row, column * 2 + 1)
            editor_grid.setColumnStretch(column * 2 + 1, 1)
        editor_card.body.addLayout(editor_grid)
        self._shortcut_editor_card = editor_card
        layout.addWidget(editor_card)
        layout.addStretch(1)

    def _install_settings_wheel_guard(self) -> None:
        dialog = self._settings_dialog
        if dialog is None:
            return
        dialog.installEventFilter(self)
        for widget in dialog.findChildren(QWidget):
            # Combo-box popups are separate top-level windows; clicks in
            # their item list still belong to the clicked combo box.
            if widget.window() is dialog:
                widget.installEventFilter(self)

    @staticmethod
    def _settings_wheel_control(watched) -> QWidget | None:
        if isinstance(watched, (QSpinBox, QComboBox)):
            return watched
        if not isinstance(watched, QWidget):
            return None
        parent = watched.parentWidget()
        while parent is not None:
            if isinstance(parent, (QSpinBox, QComboBox)):
                return parent
            parent = parent.parentWidget()
        return None

    def _settings_scroll_for_control(
        self,
        control: QWidget,
    ) -> QScrollArea | None:
        for scroll in self._settings_scrolls.values():
            content = scroll.widget()
            if content is not None and (
                content is control or content.isAncestorOf(control)
            ):
                return scroll
        return None

    @staticmethod
    def _scroll_settings_viewport(scroll: QScrollArea, event) -> None:
        bar = scroll.verticalScrollBar()
        delta = event.angleDelta().y()
        if delta:
            lines = QApplication.wheelScrollLines()
            amount = (
                bar.pageStep()
                if lines < 0
                else bar.singleStep() * max(1, lines)
            )
            bar.setValue(
                bar.value() - int(round(delta / 120.0 * amount)))
            return
        pixel_delta = event.pixelDelta().y()
        if pixel_delta:
            bar.setValue(bar.value() - pixel_delta)

    def eventFilter(self, watched, event) -> bool:
        control = self._settings_wheel_control(watched)
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self._settings_wheel_active_control = control
            return super().eventFilter(watched, event)
        if event.type() == QEvent.Type.Wheel and control is not None:
            active = (
                control is self._settings_wheel_active_control
                and control.hasFocus()
            )
            if not active:
                scroll = self._settings_scroll_for_control(control)
                if scroll is not None:
                    self._scroll_settings_viewport(scroll, event)
                event.accept()
                return True
            if watched is not control:
                self._wheel_step_control(control, event)
                event.accept()
                return True
        return super().eventFilter(watched, event)

    @staticmethod
    def _wheel_step_control(control, event) -> None:
        delta = event.angleDelta().y()
        if not delta:
            return
        up = delta > 0
        if isinstance(control, QSpinBox):
            control.stepBy(1 if up else -1)
        elif isinstance(control, QSlider):
            step = control.singleStep() or 1
            control.setValue(control.value() + (step if up else -step))
        elif isinstance(control, QComboBox):
            index = control.currentIndex()
            index += -1 if up else 1
            if 0 <= index < control.count():
                control.setCurrentIndex(index)

    def _register_field(
        self,
        form: QFormLayout,
        key: str,
        label: str,
        widget: QWidget,
    ) -> QWidget:
        widget.setMinimumHeight(30)
        self._fields[key] = widget
        form.addRow(_form_label(label), widget)
        return widget

    def _add_line_edit(
        self,
        form: QFormLayout,
        key: str,
        label: str,
        placeholder: str = "",
    ) -> QLineEdit:
        line = QLineEdit()
        line.setPlaceholderText(placeholder)
        line.setClearButtonEnabled(True)
        return self._register_field(form, key, label, line)

    def _add_combo(
        self,
        form: QFormLayout,
        key: str,
        label: str,
        values,
    ) -> QComboBox:
        combo = QComboBox()
        for value in values:
            if isinstance(value, tuple):
                text, user_data = value
            else:
                text = str(value)
                user_data = value
            combo.addItem(text, user_data)
        return self._register_field(form, key, label, combo)

    def _add_spin(
        self,
        form: QFormLayout,
        key: str,
        label: str,
        minimum: int,
        maximum: int,
        default: int,
        suffix: str = "",
    ) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setValue(default)
        spin.setSuffix(suffix)
        return self._register_field(form, key, label, spin)

    def _add_check(
        self,
        form: QFormLayout,
        key: str,
        label: str,
    ) -> QCheckBox:
        check = QCheckBox(label)
        self._fields[key] = check
        form.addRow(check)
        return check

    def _add_color_row(self, form: QFormLayout) -> None:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        color = QLineEdit()
        color.setMaxLength(9)
        color.setPlaceholderText("#E11D48")
        layout.addWidget(color, 1)
        choose = QPushButton("选择颜色")
        choose.clicked.connect(self._choose_color)
        layout.addWidget(choose)
        self._fields["default_color"] = color
        form.addRow(_form_label("标注颜色"), row)

    def _connect_controller(self) -> None:
        self._controller.status.connect(self._show_status)
        self._controller.hotkey_errors.connect(self._on_hotkey_errors)
        self._controller.recent_image.connect(self.set_recent_image)
        initial_errors = getattr(
            self._controller,
            "hotkey_errors_state",
            None,
        )
        if initial_errors is not None:
            self._on_hotkey_errors(dict(initial_errors))

    def open_settings_dialog(self) -> None:
        if self._settings_center_host is not None:
            self._settings_center_host.open_section("screenshot")
            return
        if self._settings_dialog is None:
            return
        self._settings_wheel_active_control = None
        self._settings_dialog.open()
        self._settings_dialog.raise_()
        self._settings_dialog.activateWindow()
        self._settings_dialog.setFocus(Qt.FocusReason.OtherFocusReason)

    def _connect_settings_autosave(self) -> None:
        for field in self._fields.values():
            if isinstance(field, QLineEdit):
                field.textChanged.connect(self._schedule_settings_save)
            elif isinstance(field, QComboBox):
                field.currentIndexChanged.connect(self._schedule_settings_save)
            elif isinstance(field, QSpinBox):
                field.valueChanged.connect(self._schedule_settings_save)
            elif isinstance(field, QCheckBox):
                field.toggled.connect(self._schedule_settings_save)

    def _schedule_settings_save(self, *_args) -> None:
        if self._settings_loading:
            return
        self._settings_save_timer.start()

    def _auto_save_settings(self) -> None:
        self.save_settings(automatic=True)

    def _on_settings_dialog_finished(self, _result: int) -> None:
        self._settings_wheel_active_control = None
        if self._settings_save_timer.isActive():
            self._settings_save_timer.stop()
            self.save_settings(automatic=True)

    def _current_settings_tab_key(self) -> str:
        tabs = self._settings_tabs
        if tabs is None:
            return "capture"
        current = tabs.currentWidget()
        for key, scroll in self._settings_scrolls.items():
            if scroll is current:
                return key
        return "capture"

    def _restore_current_settings_tab(self) -> None:
        defaults = copy.deepcopy(settings.DEFAULTS["screenshot"])
        tab_key = self._current_settings_tab_key()
        self._settings_loading = True
        try:
            for key, field in self._fields.items():
                if self._field_tabs.get(key) != tab_key or key not in defaults:
                    continue
                value = defaults[key]
                if isinstance(field, QLineEdit):
                    field.setText(str(value or ""))
                elif isinstance(field, QComboBox):
                    index = field.findData(value)
                    if index >= 0:
                        field.setCurrentIndex(index)
                elif isinstance(field, QSpinBox):
                    field.setValue(int(value))
                elif isinstance(field, QCheckBox):
                    field.setChecked(bool(value))
            self._refresh_ocr_controls()
            self._refresh_format_controls()
        finally:
            self._settings_loading = False
        self._settings_save_timer.stop()
        self.save_settings(automatic=True)

    def _show_shortcut_section(self, section: str) -> bool:
        scroll = self._settings_scrolls.get("shortcuts")
        if scroll is None:
            return False
        key = (section or "hotkeys").strip().lower()
        target = (
            "editor"
            if key in {"editor", "编辑器快捷键"}
            else "hotkeys"
        )
        self._shortcut_scroll_target = target
        if self._settings_tabs is not None:
            self._settings_tabs.setCurrentWidget(scroll)
        self._scroll_area = scroll
        if target == "editor":
            card = self._shortcut_editor_card
            if card is not None:
                self._scroll_shortcut_card(scroll, card)
                QTimer.singleShot(
                    0,
                    lambda: self._finish_shortcut_scroll(
                        scroll,
                        card,
                        target,
                    ),
                )
        else:
            scroll.verticalScrollBar().setValue(0)
        return True

    def _finish_shortcut_scroll(
        self,
        scroll: QScrollArea,
        card: QWidget,
        target: str,
    ) -> None:
        if self._shortcut_scroll_target != target:
            return
        if (
            self._settings_tabs is not None
            and self._settings_tabs.currentWidget() is not scroll
        ):
            return
        self._scroll_shortcut_card(scroll, card)

    @staticmethod
    def _scroll_shortcut_card(
        scroll: QScrollArea,
        card: QWidget,
    ) -> None:
        scroll.verticalScrollBar().setValue(
            max(0, card.y() - 8)
        )

    def focus_settings_section(self, section: str | None = None) -> bool:
        if self._settings_center_host is not None:
            return bool(
                self._settings_center_host.focus_settings_section(
                    section or "screenshot"
                )
            )
        key = (section or "screenshot").strip().lower()
        if key in {"hotkeys", "editor", "shortcuts"}:
            if (
                self._settings_dialog is not None
                and not self._settings_dialog.isVisible()
            ):
                self.open_settings_dialog()
            return self._show_shortcut_section(
                "editor" if key == "editor" else "hotkeys"
            )
        targets = {
            "screenshot": ("capture", "save_dir"),
            "capture": ("capture", "image_format"),
            "pin": ("pin_ocr", "pin_topmost"),
            "record": ("record", "record_format"),
            "picker": ("capture", "picker_format"),
            "ocr": ("pin_ocr", "ocr_enabled"),
        }
        target = targets.get(key)
        if target is None:
            return False
        tab_key, field_key = target
        field = self._fields.get(field_key)
        scroll = self._settings_scrolls.get(tab_key)
        if field is None or scroll is None:
            return False
        if self._settings_tabs is not None:
            self._settings_tabs.setCurrentWidget(scroll)
        self._scroll_area = scroll
        if (
            self._settings_dialog is not None
            and not self._settings_dialog.isVisible()
        ):
            self.open_settings_dialog()
        scroll.ensureWidgetVisible(field, 32, 32)
        field.setFocus(Qt.FocusReason.OtherFocusReason)
        return True

    def _cfg(self, key: str, default=None):
        return settings.get("screenshot." + key, default)

    def load_settings(self) -> None:
        self._settings_loading = True
        try:
            for key, field in self._fields.items():
                value = self._cfg(
                    key, settings.DEFAULTS["screenshot"].get(key))
                if isinstance(field, QLineEdit):
                    field.setText(str(value or ""))
                elif isinstance(field, QComboBox):
                    index = field.findData(value)
                    if index < 0:
                        index = field.findText(str(value))
                    field.setCurrentIndex(max(0, index))
                elif isinstance(field, QSpinBox):
                    try:
                        field.setValue(int(value))
                    except (TypeError, ValueError, OverflowError):
                        pass
                elif isinstance(field, QCheckBox):
                    field.setChecked(bool(value))
            self._refresh_ocr_controls()
            self._refresh_format_controls()
        finally:
            self._settings_loading = False

    def save_settings(self, *, automatic: bool = False) -> bool:
        if self._settings_save_timer.isActive():
            self._settings_save_timer.stop()
        shortcut_groups = (
            (GLOBAL_SHORTCUTS, False),
            (EDITOR_SHORTCUTS, True),
        )
        for specs, editor in shortcut_groups:
            bindings: list[tuple[str, str]] = []
            labels = {spec.action: spec.label for spec in specs}
            for spec in specs:
                field = self._fields.get(spec.setting)
                if not isinstance(field, QLineEdit):
                    continue
                sequence = field.text().strip()
                if sequence:
                    try:
                        parse_hotkey(
                            sequence,
                            allow_unmodified=editor,
                        )
                    except HotkeyParseError as exc:
                        self._show_status(
                            f"快捷键“{sequence}”无效：{exc}", True)
                        if not automatic:
                            field.setFocus()
                        return False
                bindings.append((spec.action, sequence))
            conflicts = shortcut_conflicts(bindings, editor=editor)
            if conflicts:
                action, message = next(iter(conflicts.items()))
                self._show_status(
                    f"快捷键“{labels.get(action, action)}”：{message}",
                    True,
                )
                focus_field = self._fields.get(
                    next(
                        spec.setting
                        for spec in specs
                        if spec.action == action
                    )
                )
                if not automatic and isinstance(focus_field, QLineEdit):
                    focus_field.setFocus()
                return False
        color = self._color_value()
        if color is None:
            self._show_status("标注颜色无效，请使用 #RRGGBB", True)
            return False

        previous: dict[str, object] = {}
        for key, field in self._fields.items():
            if isinstance(field, QLineEdit):
                value = field.text().strip()
            elif isinstance(field, QComboBox):
                value = field.currentData()
            elif isinstance(field, QSpinBox):
                value = field.value()
            elif isinstance(field, QCheckBox):
                value = field.isChecked()
            else:
                continue
            if key == "default_color":
                value = color
            previous[key] = self._cfg(key)
            settings.set("screenshot." + key, value)
        if not settings.save():
            for key, value in previous.items():
                settings.set("screenshot." + key, value)
            self._show_status(
                "写入配置文件失败，设置未保存到磁盘，请检查写入权限。",
                True,
            )
            return False
        registration_errors = self._controller.reload_hotkeys()
        self._refresh_ocr_controls()
        self._refresh_format_controls()
        if registration_errors:
            self._on_hotkey_errors(dict(registration_errors))
        else:
            self._clear_settings_status()
        return True

    def restore_defaults(self) -> None:
        defaults = copy.deepcopy(settings.DEFAULTS["screenshot"])
        self._settings_loading = True
        try:
            for key, field in self._fields.items():
                if key not in defaults:
                    continue
                value = defaults[key]
                if isinstance(field, QLineEdit):
                    field.setText(str(value or ""))
                elif isinstance(field, QComboBox):
                    index = field.findData(value)
                    if index >= 0:
                        field.setCurrentIndex(index)
                elif isinstance(field, QSpinBox):
                    field.setValue(int(value))
                elif isinstance(field, QCheckBox):
                    field.setChecked(bool(value))
            self._refresh_ocr_controls()
            self._refresh_format_controls()
        finally:
            self._settings_loading = False
        self._settings_save_timer.stop()
        self.save_settings(automatic=True)

    def _validate_hotkey_field(self, field: QLineEdit) -> None:
        sequence = field.text().strip()
        if not sequence:
            return
        try:
            parse_hotkey(
                sequence,
                allow_unmodified=field in self._shortcut_editor_fields,
            )
        except HotkeyParseError as exc:
            self._show_status(f"快捷键“{sequence}”无效：{exc}", True)

    def _refresh_format_controls(self) -> None:
        app_prefix = self._fields.get("app_name_prefix")
        app_title_mode = self._fields.get("app_title_mode")
        if isinstance(app_prefix, QCheckBox) and isinstance(
            app_title_mode,
            QComboBox,
        ):
            app_title_mode.setEnabled(app_prefix.isChecked())
        image_format = self._fields["image_format"]
        quality = self._fields["image_quality"]
        if isinstance(image_format, QComboBox) and isinstance(quality, QSpinBox):
            quality.setEnabled(
                str(image_format.currentData()).upper()
                in {"JPEG", "WEBP"})
        record_format = self._fields["record_format"]
        audio = self._fields["record_audio"]
        if isinstance(record_format, QComboBox) and isinstance(audio, QComboBox):
            selected = str(record_format.currentData() or "MP4")
            audio.setEnabled(selected != "GIF")
            if hasattr(self, "_record_hint"):
                try:
                    from .recording import recording_format_description

                    description = recording_format_description(selected)
                except Exception:
                    description = selected
                self._record_hint.setText(
                    f"当前输出：{description}。录制中可使用悬浮控制条"
                    "暂停、停止或取消；输出能力取决于系统媒体编码器。")
        self._refresh_recording_controls()

    def _refresh_recording_controls(self) -> None:
        record_format = self._fields.get("record_format")
        quality = self._fields.get("record_quality")
        bitrate = self._fields.get("record_bitrate_kbps")
        selected_format = (
            str(record_format.currentData() or "MP4")
            if isinstance(record_format, QComboBox)
            else "MP4"
        )
        selected_quality = (
            str(quality.currentData() or "")
            if isinstance(quality, QComboBox)
            else ""
        )
        if isinstance(bitrate, QSpinBox):
            bitrate.setEnabled(
                selected_format != "GIF" and selected_quality == "custom"
            )
        follow = self._fields.get("record_follow_save_dir")
        directory = self._fields.get("record_dir")
        use_custom_directory = (
            isinstance(follow, QCheckBox) and not follow.isChecked()
        )
        if isinstance(directory, QLineEdit):
            directory.setEnabled(use_custom_directory)
        if hasattr(self, "_browse_record_dir_button"):
            self._browse_record_dir_button.setEnabled(use_custom_directory)

    def _refresh_ocr_controls(self) -> None:
        field = self._fields.get("ocr_enabled")
        enabled = bool(field.isChecked()) if isinstance(field, QCheckBox) else True
        for key in ("ocr", "ocr_copy"):
            button = self._action_buttons.get(key)
            if button is not None:
                button.setEnabled(enabled)
        preserve = self._fields.get("ocr_preserve_table")
        if preserve is not None:
            preserve.setEnabled(enabled)
        recent = self._recent_actions.get("ocr")
        if recent is not None:
            has_image = (
                self._recent_image is not None
                and not self._recent_image.isNull()
            )
            recent.setEnabled(enabled and has_image)

    def _choose_color(self) -> None:
        field = self._fields["default_color"]
        if not isinstance(field, QLineEdit):
            return
        color = QColor(field.text())
        color = QColorDialog.getColor(
            color if color.isValid() else QColor("#E11D48"),
            self,
            "选择默认标注颜色",
        )
        if color.isValid():
            field.setText(color.name().upper())

    def _color_value(self) -> str | None:
        field = self._fields["default_color"]
        if not isinstance(field, QLineEdit):
            return None
        text = field.text().strip()
        color = QColor(text)
        if not color.isValid():
            return None
        return color.name().upper()

    def _browse_save_dir(self) -> None:
        field = self._fields["save_dir"]
        if not isinstance(field, QLineEdit):
            return
        directory = QFileDialog.getExistingDirectory(
            self,
            "选择截图保存目录",
            field.text() or self._data_dir,
        )
        if directory:
            field.setText(directory)

    def _browse_record_dir(self) -> None:
        field = self._fields["record_dir"]
        if not isinstance(field, QLineEdit):
            return
        directory = QFileDialog.getExistingDirectory(
            self,
            "选择录屏保存目录",
            field.text() or self._data_dir,
        )
        if directory:
            field.setText(directory)

    def _open_screenshot_directory(self) -> None:
        configured = str(self._cfg("save_dir", "") or "")
        directory = (
            Path(configured).expanduser()
            if configured else Path(self._data_dir) / "screenshots"
        )
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._show_status(f"无法创建截图目录：{exc}", True)
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
            self._show_status(
                f"无法打开截图目录：{directory}",
                True,
            )

    def _show_status(self, message: str, is_error: bool = False) -> None:
        text = str(message or "").strip()
        self._status_label.setText(text or "就绪")
        color = "#C42B1C" if is_error else "#0078D4"
        self._status_label.setStyleSheet(f"color:{color}")
        if self._settings_status_label is not None:
            self._settings_status_label.setText(text)
            self._settings_status_label.setStyleSheet(f"color:{color}")
            self._settings_status_label.setVisible(bool(text))
        self._status_badge.setText("错误" if is_error else "就绪")
        self._status_badge.setProperty(
            "tone", "danger" if is_error else "success")
        self._status_badge.style().unpolish(self._status_badge)
        self._status_badge.style().polish(self._status_badge)

    def _clear_settings_status(self) -> None:
        if self._settings_status_label is not None:
            self._settings_status_label.clear()
            self._settings_status_label.hide()

    def _on_hotkey_errors(self, errors: dict[str, str]) -> None:
        if errors:
            labels = {
                spec.action: spec.label for spec in GLOBAL_SHORTCUTS
            }
            readable = "；".join(
                f"{labels.get(key, key)}：{message}"
                for key, message in errors.items()
            )
            self._show_status(f"部分快捷键注册失败：{readable}", True)
        elif getattr(self._controller, "hotkeys_suspended", False):
            self._show_status(
                "当前全屏应用或排除的应用独占快捷键，截图全局快捷键已暂停。",
                False,
            )
        elif not self._status_label.text().startswith("部分快捷键"):
            self._show_status("截图快捷键已注册。", False)

    def set_hotkey_errors(self, errors: dict[str, str]) -> None:
        self._on_hotkey_errors(errors)

    def show_status(self, message: str, is_error: bool = False) -> None:
        self._show_status(message, is_error)

    def set_recent_image(self, image: QImage, path: str = "") -> None:
        if image is None or image.isNull():
            return
        self._recent_image = QImage(image)
        self._recent_path = str(path or "")
        pixmap = QPixmap.fromImage(self._recent_image)
        self._recent_preview.setPixmap(
            pixmap.scaled(
                self._recent_preview.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        detail = f"{image.width()} × {image.height()} 像素"
        if self._recent_path:
            detail += f"\n{self._recent_path}"
        self._recent_label.setText(detail)
        for button in self._recent_actions.values():
            button.setEnabled(True)
        self._refresh_ocr_controls()

    def shutdown(self) -> bool:
        if self._owns_controller:
            return self._controller.shutdown()
        return True

    def cleanup(self) -> bool:
        if self._settings_save_timer.isActive():
            self._settings_save_timer.stop()
            self.save_settings(automatic=True)
        self._settings_save_timer.stop()
        if self._settings_dialog is not None:
            self._settings_dialog.close()
        return self.shutdown()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        if self._settings_save_timer.isActive():
            self._settings_save_timer.stop()
            self.save_settings(automatic=True)
        if self._settings_dialog is not None:
            self._settings_dialog.close()
        super().closeEvent(event)
