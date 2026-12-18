"""Unified application settings center."""

from __future__ import annotations

import os

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from anhutoolbox.app import settings
from ..screenshot.page import ScreenshotPage
from ..toolbox.manager import is_toolbox_available
from ..ui.about_dialog import AboutDialog
from ..ui.styles import DIALOG_STYLE, _find_assets_dir
from ..toolbox.pages import _primary_button
from ..core.version import __version__


_PAGE_ROLE = int(Qt.ItemDataRole.UserRole)
_SECTION_ROLE = int(Qt.ItemDataRole.UserRole) + 1

_PET_SECTIONS = (
    ("appearance", "形象与外观"),
    ("interaction", "交互与移动"),
    ("sense", "感知与陪伴"),
    ("ai", "AI 对话"),
    ("link_fx", "联动视效"),
    ("plugins", "插件"),
)

_SECTION_ALIASES = {
    "general": "general_startup",
    "startup": "general_startup",
    "close": "general_startup",
    "update": "general_update",
    "about": "general_about",
    "screenshot": "screenshot_capture",
    "capture": "screenshot_capture",
    "picker": "screenshot_capture",
    "pin": "screenshot_pin_ocr",
    "ocr": "screenshot_pin_ocr",
    "record": "screenshot_record",
    "hotkeys": "screenshot_shortcuts",
    "editor": "screenshot_shortcuts",
    "shortcuts": "screenshot_shortcuts",
    "pet": "pet_appearance",
}
for _pet_key, _label in _PET_SECTIONS:
    _SECTION_ALIASES[_pet_key] = f"pet_{_pet_key}"
    _SECTION_ALIASES[f"pet_{_pet_key}"] = f"pet_{_pet_key}"


_CENTER_STYLE = DIALOG_STYLE + """
    QDialog#settingsCenterDialog {
        background: #F5F7FA;
    }
    QLabel#settingsCenterTitle {
        color: #18212B;
        font-size: 20px;
        font-weight: 600;
    }
    QLabel#settingsHint {
        color: #5F6B78;
        font-size: 12px;
    }
    QLabel#settingsError {
        color: #C42B1C;
        font-size: 12px;
    }
    QLabel#sectionTitle {
        color: #202B36;
        font-size: 14px;
        font-weight: 600;
    }
    QFrame#settingsNav {
        background: #FFFFFF;
        border: 1px solid #E0E5EA;
        border-radius: 8px;
    }
    QTreeWidget#settingsTree {
        border: none;
        background: transparent;
        outline: 0;
        font: 13px "Microsoft YaHei UI";
    }
    QTreeWidget#settingsTree::item {
        min-height: 30px;
        padding: 2px 5px;
        border-radius: 5px;
    }
    QFrame#settingsCard {
        background: #FFFFFF;
        border: 1px solid #E0E5EA;
        border-radius: 8px;
    }
    QScrollArea#settingsGeneralScroll,
    QScrollArea#settingsPetHost,
    QScrollArea#settingsScreenshotHost {
        border: none;
        background: transparent;
    }
    QWidget#settingsCenterFooter {
        background: transparent;
    }
"""


def _label(text: str, object_name: str = "settingsHint") -> QLabel:
    label = QLabel(text)
    label.setObjectName(object_name)
    label.setWordWrap(True)
    return label


def _card(title: str, subtitle: str = "") -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("settingsCard")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(10)
    heading = _label(title, "sectionTitle")
    layout.addWidget(heading)
    if subtitle:
        layout.addWidget(_label(subtitle))
    return card, layout


class SettingsCenterDialog(QDialog):
    """Tree-based settings window shared by the whole application."""

    def __init__(
        self,
        window: QWidget,
        screenshot_page: ScreenshotPage,
        pet_controller=None,
        parent=None,
    ) -> None:
        super().__init__(parent or window)
        self._window = window
        self._screenshot_page = screenshot_page
        self._pet_controller = pet_controller
        self._pet_panel = None
        self._pet_panel_ready = False
        self._about_panel: AboutDialog | None = None
        self._last_section = "general_startup"
        self._syncing_tree = False
        self._loading_general = False
        self._available_update = None
        self._update_check_scheduled = False
        self._section_items: dict[str, QTreeWidgetItem] = {}
        self._section_data: dict[str, tuple[str, str]] = {}

        self.setObjectName("settingsCenterDialog")
        self.setWindowTitle("设置中心")
        self.setModal(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.resize(1100, 760)
        self.setMinimumSize(860, 580)
        self.setStyleSheet(_CENTER_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        title = QLabel("设置中心")
        title.setObjectName("settingsCenterTitle")
        root.addWidget(title)

        body = QHBoxLayout()
        body.setSpacing(14)
        root.addLayout(body, 1)

        nav = QFrame()
        nav.setObjectName("settingsNav")
        nav.setMinimumWidth(210)
        nav.setMaximumWidth(260)
        nav_layout = QVBoxLayout(nav)
        nav_layout.setContentsMargins(8, 8, 8, 8)
        self._tree = QTreeWidget()
        self._tree.setObjectName("settingsTree")
        self._tree.setHeaderHidden(True)
        self._tree.setColumnCount(1)
        self._tree.setIndentation(16)
        self._tree.setRootIsDecorated(True)
        self._tree.setItemsExpandable(True)
        self._tree.setAnimated(True)
        self._tree.setUniformRowHeights(True)
        self._tree.setIconSize(QSize(16, 16))
        self._tree.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        branch_assets = _find_assets_dir().replace("\\", "/")
        self._tree.setStyleSheet(
            """
            QTreeWidget#settingsTree {
                show-decoration-selected: 1;
            }
            QTreeWidget#settingsTree::item,
            QTreeWidget#settingsTree::item:hover {
                background: transparent;
                color: #202B36;
                border: 0;
            }
            QTreeWidget#settingsTree::item:selected,
            QTreeWidget#settingsTree::item:selected:hover {
                background: #E8F3FF;
                color: #17324D;
                border: 0;
            }
            QTreeWidget#settingsTree::branch {
                background: transparent;
                border: 0;
            }
            QTreeWidget#settingsTree::branch:hover {
                background: transparent;
                border: 0;
            }
            QTreeWidget#settingsTree::branch:selected,
            QTreeWidget#settingsTree::branch:selected:hover,
            QTreeWidget#settingsTree::branch:focus {
                background: #E8F3FF;
                border: 0;
            }
            QTreeWidget#settingsTree::branch:has-children:closed {
                image: url("__ASSETS__/remote_tree_branch_closed.svg");
            }
            QTreeWidget#settingsTree::branch:has-children:open {
                image: url("__ASSETS__/remote_tree_branch_open.svg");
            }
            """.replace("__ASSETS__", branch_assets)
        )
        self._tree.currentItemChanged.connect(self._on_tree_current_changed)
        self._tree.itemClicked.connect(self._on_tree_item_clicked)
        nav_layout.addWidget(self._tree, 1)
        body.addWidget(nav)

        self._stack = QStackedWidget()
        self._stack.setObjectName("settingsCenterStack")
        body.addWidget(self._stack, 1)

        (
            self._general_startup_page,
            self._general_update_page,
            self._general_about_page,
        ) = self._build_general_pages()
        # Keep the old names as aliases for callers that only open the
        # general/startup section.
        self._general_page = self._general_startup_page
        self._general_scroll = self._general_startup_page
        self._pet_host = QWidget()
        self._pet_host_layout = QVBoxLayout(self._pet_host)
        self._pet_host_layout.setContentsMargins(0, 0, 0, 0)
        self._pet_host_layout.setSpacing(0)
        self._screenshot_host = QWidget()
        self._screenshot_host_layout = QVBoxLayout(self._screenshot_host)
        self._screenshot_host_layout.setContentsMargins(0, 0, 0, 0)
        self._screenshot_host_layout.setSpacing(8)
        self._stack.addWidget(self._general_startup_page)
        self._stack.addWidget(self._general_update_page)
        self._stack.addWidget(self._general_about_page)
        self._stack.addWidget(self._pet_host)
        self._stack.addWidget(self._screenshot_host)

        self._build_tree()
        self._embed_screenshot_settings()

        footer = QWidget()
        footer.setObjectName("settingsCenterFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.setSpacing(10)
        self._center_error = _label("", "settingsError")
        self._center_error.hide()
        footer_layout.addWidget(self._center_error)
        footer_layout.addStretch(1)
        self._done_button = _primary_button("完成")
        self._done_button.setIcon(QIcon())
        self._done_button.setAutoDefault(False)
        self._done_button.clicked.connect(self.accept)
        footer_layout.addWidget(self._done_button)
        root.addWidget(footer)

        self.finished.connect(self._on_finished)
        self._load_general_settings()
        self._select_section_key("general_startup", activate=False)

    def _build_tree(self) -> None:
        self._tree.clear()
        self._section_items.clear()
        self._section_data.clear()

        pet_root = self._add_group("桌宠")
        for key, label in _PET_SECTIONS:
            self._add_leaf(pet_root, label, f"pet_{key}", "pet", key)

        screenshot_root = self._add_group("截图与贴图")
        for key, label in (
            ("capture", "截图与保存"),
            ("pin_ocr", "贴图与 OCR"),
            ("record", "录制"),
            ("shortcuts", "快捷键设置"),
        ):
            self._add_leaf(
                screenshot_root, label, f"screenshot_{key}",
                "screenshot", key)

        general_root = self._add_group("通用与启动")
        self._add_leaf(general_root, "启动与关闭", "general_startup",
                       "general", "startup")
        self._add_leaf(general_root, "检查更新", "general_update",
                       "general", "update")
        self._add_leaf(general_root, "关于", "general_about",
                       "general", "about")

        self._tree.expandAll()

    def _add_group(self, title: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem(self._tree, [title])
        font = QFont(item.font(0))
        font.setBold(True)
        item.setFont(0, font)
        return item

    def _add_leaf(
        self,
        parent: QTreeWidgetItem,
        label: str,
        key: str,
        page: str,
        section: str,
    ) -> QTreeWidgetItem:
        item = QTreeWidgetItem(parent, [label])
        item.setData(0, _PAGE_ROLE, page)
        item.setData(0, _SECTION_ROLE, section)
        self._section_items[key] = item
        self._section_data[key] = (page, section)
        return item

    @staticmethod
    def _general_scroll_page(content: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("settingsGeneralScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        return scroll

    def _build_general_pages(
        self,
    ) -> tuple[QScrollArea, QScrollArea, QScrollArea]:
        startup_content = QWidget()
        layout = QVBoxLayout(startup_content)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)
        startup_card, startup_layout = _card(
            "启动与关闭",
            "控制桌宠是否随百宝箱启动，以及关闭主窗口时的行为。",
        )
        self._general_pet_check = QCheckBox("启用桌面宠物")
        self._general_pet_check.setToolTip(
            "启用后运行桌宠；关闭时只停止桌宠，不删除配置。")
        self._general_pet_check.toggled.connect(self._on_pet_enabled_toggled)
        startup_layout.addWidget(self._general_pet_check)

        close_label = QLabel("关闭主窗口时：")
        close_label.setObjectName("settingsHint")
        startup_layout.addWidget(close_label)
        self._general_close_combo = QComboBox()
        self._general_close_combo.addItem("关闭到系统托盘", "tray")
        self._general_close_combo.addItem("直接退出百宝箱", "exit")
        self._general_close_combo.currentIndexChanged.connect(
            self._on_close_behavior_changed)
        startup_layout.addWidget(self._general_close_combo)
        self._general_close_hint = _label("")
        startup_layout.addWidget(self._general_close_hint)
        self._general_startup_card = startup_card
        layout.addWidget(startup_card)
        layout.addStretch(1)

        update_content = QWidget()
        update_page_layout = QVBoxLayout(update_content)
        update_page_layout.setContentsMargins(16, 16, 16, 16)
        update_page_layout.setSpacing(14)
        update_card, update_layout = _card(
            "检查更新",
            f"当前版本 {__version__}。打开此页时会自动检查是否有新版本。",
        )
        self._general_update_status = _label(
            "进入此页面时会自动检查更新。",
            "settingsHint",
        )
        self._general_update_status.setObjectName("generalUpdateStatus")
        update_layout.addWidget(self._general_update_status)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self._general_update_action = _primary_button("更新")
        self._general_update_action.setAutoDefault(False)
        self._general_update_action.clicked.connect(
            self._activate_update_action)
        self._general_update_action.hide()
        buttons.addWidget(self._general_update_action)
        buttons.addStretch(1)
        update_layout.addLayout(buttons)
        self._general_update_card = update_card
        update_page_layout.addWidget(update_card)
        update_page_layout.addStretch(1)

        about_content = QWidget()
        about_page_layout = QVBoxLayout(about_content)
        about_page_layout.setContentsMargins(16, 16, 16, 16)
        about_page_layout.setSpacing(14)
        about_card = QFrame()
        about_card.setObjectName("settingsCard")
        about_layout = QVBoxLayout(about_card)
        about_layout.setContentsMargins(0, 0, 0, 0)
        about_layout.setSpacing(0)
        tools_dir = os.path.join(
            str(getattr(self._window, "_base_dir", "")),
            "tools",
        )
        self._about_panel = AboutDialog(
            self._window,
            toolbox_installed=is_toolbox_available(tools_dir),
            embedded=True,
        )
        self._about_panel.install_toolbox_requested.connect(
            self._request_toolbox_install)
        self._about_panel.check_update_requested.connect(
            self._check_for_updates)
        pending_update = getattr(self._window, "_pending_update", None)
        if pending_update is not None:
            self._about_panel.set_update_available(pending_update)
        about_layout.addWidget(self._about_panel)
        self._general_about_card = about_card
        about_page_layout.addWidget(about_card)
        about_page_layout.addStretch(1)

        return (
            self._general_scroll_page(startup_content),
            self._general_scroll_page(update_content),
            self._general_scroll_page(about_content),
        )

    def _embed_screenshot_settings(self) -> None:
        page = self._screenshot_page
        tabs = page._settings_tabs
        if tabs is None:
            placeholder = _label("截图设置不可用。", "settingsHint")
            self._screenshot_host_layout.addWidget(placeholder)
            return
        old_dialog = page._settings_dialog
        old_layout = old_dialog.layout() if old_dialog is not None else None
        widgets = [tabs]
        if page._settings_status_label is not None:
            widgets.append(page._settings_status_label)
        restore = getattr(page, "_restore_settings_tab_button", None)
        if restore is not None:
            widgets.append(restore)
        if old_layout is not None:
            for widget in widgets:
                old_layout.removeWidget(widget)

        tabs.setParent(self._screenshot_host)
        tabs.tabBar().hide()
        self._screenshot_host_layout.addWidget(tabs, 1)

        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        if page._settings_status_label is not None:
            page._settings_status_label.setParent(self._screenshot_host)
            status_row.addWidget(page._settings_status_label, 1)
        status_row.addStretch(1)
        if restore is not None:
            restore.setParent(self._screenshot_host)
            status_row.addWidget(restore)
        self._screenshot_host_layout.addLayout(status_row)
        page.attach_settings_center(self)

    def _select_section_key(
        self,
        key: str,
        *,
        activate: bool = True,
    ) -> bool:
        item = self._section_items.get(key)
        if item is None:
            return False
        self._syncing_tree = True
        try:
            self._tree.setCurrentItem(item)
            item.setSelected(True)
            self._tree.scrollToItem(item)
        finally:
            self._syncing_tree = False
        if activate:
            self._activate_section(key)
        return True

    def _on_tree_current_changed(
        self,
        current: QTreeWidgetItem | None,
        _previous: QTreeWidgetItem | None,
    ) -> None:
        if self._syncing_tree or current is None:
            return
        page = current.data(0, _PAGE_ROLE)
        section = current.data(0, _SECTION_ROLE)
        if not page or not section:
            child = current.child(0)
            if child is not None:
                self._syncing_tree = True
                try:
                    self._tree.setCurrentItem(child)
                    child.setSelected(True)
                finally:
                    self._syncing_tree = False
                self._on_tree_current_changed(child, current)
            return
        self._activate_tree_section(str(page), str(section))

    def _activate_tree_section(self, page: str, section: str) -> None:
        if page == "general":
            general_pages = {
                "startup": self._general_startup_page,
                "update": self._general_update_page,
                "about": self._general_about_page,
            }
            target_page = general_pages.get(
                section,
                self._general_startup_page,
            )
            self._stack.setCurrentWidget(target_page)
            target_page.verticalScrollBar().setValue(0)
            self._last_section = f"general_{section}"
            if section == "update":
                self._schedule_update_check()
        elif page == "pet":
            self._ensure_pet_panel()
            self._stack.setCurrentWidget(self._pet_host)
            if self._pet_panel is not None:
                selector = getattr(self._pet_panel, "select_section", None)
                if callable(selector):
                    selector(section)
            self._last_section = f"pet_{section}"
        elif page == "screenshot":
            scroll = self._screenshot_page._settings_scrolls.get(section)
            tabs = self._screenshot_page._settings_tabs
            if scroll is not None and tabs is not None:
                tabs.setCurrentWidget(scroll)
                self._screenshot_page._scroll_area = scroll
                if section == "shortcuts":
                    self._screenshot_page._show_shortcut_section(
                        "hotkeys"
                    )
            self._stack.setCurrentWidget(self._screenshot_host)
            self._last_section = f"screenshot_{section}"

    def _on_tree_item_clicked(
        self,
        item: QTreeWidgetItem | None,
        _column: int,
    ) -> None:
        if item is None:
            return
        page = item.data(0, _PAGE_ROLE)
        section = item.data(0, _SECTION_ROLE)
        if page == "general" and section == "update":
            self._schedule_update_check()
        elif page == "screenshot" and section == "shortcuts":
            self._screenshot_page._show_shortcut_section("hotkeys")

    def _activate_section(self, key: str) -> None:
        data = self._section_data.get(key)
        if data is None:
            return
        self._activate_tree_section(*data)

    def _resolve_section(self, section: str | None) -> str | None:
        if section is None:
            return self._last_section or "general_startup"
        value = str(section).strip().lower()
        direct = value if value in self._section_data else None
        if direct is not None:
            return direct
        alias = _SECTION_ALIASES.get(value)
        if alias in self._section_data:
            return alias
        return None

    def open_section(self, section: str | None = None) -> bool:
        requested = (
            str(section).strip().lower() if section is not None else ""
        )
        key = self._resolve_section(section)
        if key is None:
            return False
        was_visible = self.isVisible()
        if not was_visible:
            self._load_general_settings()
            self._screenshot_page.load_settings()
        self._select_section_key(key)
        self._sync_embedded_pet_panel()
        self.open()
        self.raise_()
        self.activateWindow()
        self._tree.setFocus(Qt.FocusReason.OtherFocusReason)
        if key == "screenshot_shortcuts":
            self._screenshot_page._show_shortcut_section(
                "editor" if requested == "editor" else "hotkeys"
            )
        return True

    def focus_settings_section(self, section: str | None = None) -> bool:
        if not self.open_section(section):
            return False
        requested = (str(section or "screenshot")).strip().lower()
        targets = {
            "screenshot": ("capture", "save_dir"),
            "capture": ("capture", "image_format"),
            "picker": ("capture", "picker_format"),
            "pin": ("pin_ocr", "pin_topmost"),
            "ocr": ("pin_ocr", "ocr_enabled"),
            "record": ("record", "record_format"),
        }
        target = targets.get(requested)
        if target is not None:
            self._focus_screenshot_field(*target)
        return True

    def _focus_screenshot_field(self, tab_key: str, field_key: str) -> None:
        field = self._screenshot_page._fields.get(field_key)
        scroll = self._screenshot_page._settings_scrolls.get(tab_key)
        if field is None or scroll is None:
            return
        scroll.ensureWidgetVisible(field, 32, 32)
        # Keep focus on the navigation tree so opening a page never
        # highlights or selects an editable control.
        self._tree.setFocus(Qt.FocusReason.OtherFocusReason)

    def _ensure_pet_panel(self) -> None:
        if self._pet_panel_ready:
            return
        self._pet_panel_ready = True
        factory = getattr(
            self._pet_controller, "create_embedded_settings", None)
        if callable(factory):
            try:
                self._pet_panel = factory(self._pet_host)
            except Exception as exc:
                self._pet_panel = None
                self._show_center_error(f"无法加载桌宠设置：{exc}")
        if self._pet_panel is None:
            self._pet_panel = _label(
                "当前无法加载桌宠设置。", "settingsHint")
            self._pet_panel.setContentsMargins(16, 16, 16, 16)
        self._pet_host_layout.addWidget(self._pet_panel, 1)
        self._pet_panel.show()
        if not isinstance(self._pet_panel, QLabel):
            self._clear_center_error()

    def _show_center_error(self, text: str) -> None:
        message = str(text or "").strip()
        self._center_error.setText(message)
        self._center_error.setVisible(bool(message))

    def _clear_center_error(self) -> None:
        self._show_center_error("")

    def _load_general_settings(self) -> None:
        self._loading_general = True
        try:
            with QSignalBlocker(self._general_pet_check):
                self._general_pet_check.setChecked(
                    bool(settings.get("desktop_pet.enabled", False)))
            behavior = str(
                settings.get("window.close_behavior", "tray") or "tray")
            with QSignalBlocker(self._general_close_combo):
                index = self._general_close_combo.findData(behavior)
                self._general_close_combo.setCurrentIndex(max(0, index))
            self._update_close_hint()
        finally:
            self._loading_general = False

    def _update_close_hint(self) -> None:
        if self._general_close_combo.currentData() == "exit":
            self._general_close_hint.setText(
                "点击主窗口关闭按钮时直接退出；正在运行的模块会先请求确认。")
        else:
            self._general_close_hint.setText(
                "点击主窗口关闭按钮时隐藏到系统托盘；"
                "请在托盘菜单中选择“退出百宝箱”来结束程序。")

    def _on_pet_enabled_toggled(self, checked: bool) -> None:
        if self._loading_general:
            return
        controller = self._pet_controller
        if controller is None:
            return
        saved = controller.set_pet_enabled(bool(checked))
        if saved is False:
            self._show_center_error(
                "写入配置文件失败，桌宠开关状态未保存到磁盘。")
        elif checked and getattr(controller, "_pet_app", None) is None:
            self._show_center_error(
                "设置已保存，但桌宠未能启动；请检查系统托盘。")
        else:
            self._clear_center_error()
        self._sync_embedded_pet_panel()

    def _on_close_behavior_changed(self, _index: int) -> None:
        self._update_close_hint()
        if self._loading_general:
            return
        value = str(self._general_close_combo.currentData() or "tray")
        previous = settings.get("window.close_behavior", "tray")
        settings.set("window.close_behavior", value)
        if settings.save():
            self._clear_center_error()
            return
        settings.set("window.close_behavior", previous)
        with QSignalBlocker(self._general_close_combo):
            index = self._general_close_combo.findData(previous)
            self._general_close_combo.setCurrentIndex(max(0, index))
        self._show_center_error("写入配置文件失败，设置未保存到磁盘。")

    def _sync_embedded_pet_panel(self) -> None:
        if self._pet_panel is None:
            return
        controller = self._pet_controller
        if controller is None:
            return
        sync = getattr(controller, "sync_embedded_settings", None)
        if callable(sync):
            sync(self._pet_panel)

    def _schedule_update_check(self) -> None:
        if self._update_check_scheduled:
            return
        self._update_check_scheduled = True
        QTimer.singleShot(0, self._run_scheduled_update_check)

    def _run_scheduled_update_check(self) -> None:
        self._update_check_scheduled = False
        if (
            self.isVisible()
            and self._last_section == "general_update"
        ):
            self._check_for_updates()

    @staticmethod
    def _update_version_text(release) -> str:
        return f" V{getattr(release, 'version', '')}".rstrip()

    def _set_update_status(
        self,
        message: str,
        *,
        error: bool = False,
    ) -> None:
        self._general_update_status.setText(str(message or ""))
        color = "#C42B1C" if error else "#5F6B78"
        self._general_update_status.setStyleSheet(
            f"color:{color};background:transparent;"
        )

    def set_checking(self) -> None:
        self._available_update = None
        self._set_update_status("正在检查更新...")
        self._general_update_action.hide()

    def set_refreshing(self) -> None:
        self._set_update_status("正在确认最新版本...")
        self._general_update_action.hide()

    def set_update_available(self, release) -> None:
        self._available_update = release
        version_text = self._update_version_text(release)
        downloaded = getattr(self._window, "_downloaded_update", None)
        ready_to_install = (
            downloaded is not None
            and getattr(downloaded[0], "version", "") == getattr(
                release, "version", None,
            )
        )
        action = "安装" if ready_to_install else "更新到"
        self._set_update_status(f"发现新版本{version_text}")
        self._general_update_action.setText(
            f"{action}{version_text}"
        )
        self._general_update_action.show()

    def set_result(
        self,
        message: str,
        error: bool = False,
        clear_update: bool = False,
    ) -> None:
        if clear_update:
            self._available_update = None
        self._set_update_status(message, error=error)
        if self._available_update is not None:
            version_text = self._update_version_text(
                self._available_update
            )
            self._general_update_action.setText(
                f"更新到{version_text}"
            )
            self._general_update_action.show()
        elif error:
            self._general_update_action.setText("重新检查")
            self._general_update_action.show()
        else:
            self._general_update_action.hide()

    def _check_for_updates(self) -> None:
        self.set_checking()
        start = getattr(self._window, "_start_update_check", None)
        if not callable(start):
            self.set_result(
                "当前环境不支持在线检查更新",
                error=True,
            )
            return
        self._clear_center_error()
        try:
            started = start(manual=True)
        except Exception as exc:
            self.set_result(
                f"检查更新失败：{exc}",
                error=True,
            )
            return
        if (
            started is False
            and self._general_update_status.text()
            == "正在检查更新..."
        ):
            self.set_result(
                "检查更新暂时无法开始，请稍后重试",
                error=True,
            )

    def _activate_update_action(self) -> None:
        release = self._available_update
        if release is None:
            self._check_for_updates()
            return
        window = self._window
        downloaded = getattr(window, "_downloaded_update", None)
        if (
            downloaded is not None
            and getattr(downloaded[0], "version", "") == getattr(
                release, "version", None,
            )
        ):
            self.accept()
            prompt = getattr(
                window,
                "_prompt_install_downloaded_update",
                None,
            )
            if callable(prompt):
                QTimer.singleShot(0, prompt)
            return
        starter = getattr(window, "_start_update_from_about", None)
        if callable(starter):
            self.accept()
            QTimer.singleShot(0, lambda: starter(release))
            return
        prompt = getattr(window, "_prompt_for_update", None)
        if callable(prompt):
            self.accept()
            QTimer.singleShot(0, prompt)

    def _request_toolbox_install(self) -> None:
        request = getattr(self._window, "_request_toolbox_install", None)
        if callable(request):
            request()

    def _on_finished(self, _result: int) -> None:
        self._flush_pending()

    def _flush_pending(self) -> None:
        page = self._screenshot_page
        if page is not None and page._settings_save_timer.isActive():
            page._on_settings_dialog_finished(0)
        if self._pet_panel is not None:
            flush = getattr(self._pet_panel, "flush_auto_save", None)
            if callable(flush):
                flush()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._flush_pending()
        super().closeEvent(event)

    def accept(self) -> None:
        self._flush_pending()
        super().accept()

    def reject(self) -> None:
        self._flush_pending()
        super().reject()

    def cleanup(self) -> None:
        self._flush_pending()
        page = self._screenshot_page
        if page is not None:
            page.attach_settings_center(None)
        if self.isVisible():
            self.close()

