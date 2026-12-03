# -*- coding: utf-8 -*-
"""百宝箱系统托盘与内置桌面宠物的宿主适配层。"""

import copy
import os
import sys

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout,
    QLabel, QMenu, QPushButton, QSystemTrayIcon, QVBoxLayout,
)

from . import settings as cfg
from . import tray_visibility
from .desktop_pet import config as pet_config
from .styles import DIALOG_STYLE, prepare_menu


class ToolboxSettingsDialog(QDialog):
    """百宝箱自身的桌宠和关闭行为设置。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.open_full_pet_settings = False
        self.open_about = False
        self.setWindowTitle("百宝箱设置")
        self.setModal(True)
        self.setFixedWidth(480)
        self.setStyleSheet(DIALOG_STYLE + """
            QLabel#settingsTitle {
                font-size: 18px;
                font-weight: 600;
            }
            QLabel#sectionTitle {
                font-size: 14px;
                font-weight: 600;
            }
            QLabel#hint {
                color: #666666;
                font-size: 12px;
            }
            QFrame#settingsCard {
                background: #FFFFFF;
                border: 1px solid #E1E5EA;
                border-radius: 6px;
            }
            QCheckBox {
                color: #1A1A1A;
                font: 13px "Microsoft YaHei UI";
                spacing: 8px;
            }
            QComboBox {
                min-height: 28px;
                padding: 1px 8px;
                border: 1px solid #C8CED5;
                border-radius: 4px;
                background: #FFFFFF;
                font: 13px "Microsoft YaHei UI";
            }
            QPushButton#secondaryButton {
                min-width: 124px;
                min-height: 28px;
                padding: 2px 12px;
                background: #FFFFFF;
                color: #0067B8;
                border: 1px solid #9CC7EA;
                border-radius: 4px;
            }
            QPushButton#secondaryButton:hover {
                background: #EAF4FF;
                border-color: #0078D4;
            }
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(12)

        title = QLabel("百宝箱设置")
        title.setObjectName("settingsTitle")
        root.addWidget(title)

        pet_card = QFrame()
        pet_card.setObjectName("settingsCard")
        pet_layout = QVBoxLayout(pet_card)
        pet_layout.setContentsMargins(16, 14, 16, 14)
        pet_layout.setSpacing(8)
        pet_title = QLabel("桌面宠物")
        pet_title.setObjectName("sectionTitle")
        pet_layout.addWidget(pet_title)
        self.enable_pet = QCheckBox("启用桌面宠物")
        self.enable_pet.setChecked(
            bool(cfg.get("desktop_pet.enabled", False)))
        pet_layout.addWidget(self.enable_pet)
        hint = QLabel(
            "启用后会显示透明桌宠窗口；互动、状态、日记、插件与完整设置"
            "都可在百宝箱托盘的“桌宠互动”菜单中使用。")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        pet_layout.addWidget(hint)
        self.full_pet_button = QPushButton("打开完整桌宠设置…")
        self.full_pet_button.setObjectName("secondaryButton")
        self.full_pet_button.clicked.connect(self._open_full_pet_settings)
        pet_layout.addWidget(
            self.full_pet_button, 0, Qt.AlignmentFlag.AlignLeft)
        root.addWidget(pet_card)

        close_card = QFrame()
        close_card.setObjectName("settingsCard")
        close_layout = QVBoxLayout(close_card)
        close_layout.setContentsMargins(16, 14, 16, 14)
        close_layout.setSpacing(8)
        close_title = QLabel("关闭主窗口时")
        close_title.setObjectName("sectionTitle")
        close_layout.addWidget(close_title)
        self.close_behavior = QComboBox()
        self.close_behavior.addItem("关闭到系统托盘", "tray")
        self.close_behavior.addItem("直接退出百宝箱", "exit")
        behavior = cfg.get("window.close_behavior", "tray")
        index = self.close_behavior.findData(behavior)
        self.close_behavior.setCurrentIndex(max(0, index))
        close_layout.addWidget(self.close_behavior)
        self.close_hint = QLabel()
        self.close_hint.setObjectName("hint")
        self.close_hint.setWordWrap(True)
        close_layout.addWidget(self.close_hint)
        root.addWidget(close_card)
        self.close_behavior.currentIndexChanged.connect(
            self._update_close_hint)
        self._update_close_hint()

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(10)
        footer.addStretch(1)
        self.about_button = QPushButton("关于")
        self.about_button.setAutoDefault(False)
        self.about_button.clicked.connect(self._request_about)
        footer.addWidget(self.about_button)
        self.save_button = QPushButton("保存")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.accept)
        footer.addWidget(self.save_button)
        self.cancel_button = QPushButton("取消")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.reject)
        footer.addWidget(self.cancel_button)
        root.addLayout(footer)

    def _update_close_hint(self):
        if self.close_behavior.currentData() == "tray":
            text = (
                "点击主窗口右上角关闭按钮时隐藏到系统托盘；"
                "托盘右键选择“退出百宝箱”才会结束程序。")
        else:
            text = (
                "点击主窗口右上角关闭按钮时直接退出；"
                "如有串口、TCP、MQTT 等模块运行，会先请求确认。")
        self.close_hint.setText(text)

    def _open_full_pet_settings(self):
        self.enable_pet.setChecked(True)
        self.open_full_pet_settings = True
        self.accept()

    def _request_about(self):
        self.open_about = True
        self.reject()

    def apply(self):
        cfg.set("desktop_pet.enabled", self.enable_pet.isChecked())
        cfg.set(
            "window.close_behavior",
            self.close_behavior.currentData() or "tray")
        cfg.save()


class DesktopPetController(QObject):
    """管理唯一的百宝箱托盘图标，并按需创建内置桌宠。"""

    _TRAY_VISIBILITY_DELAYS_MS = (0, 1000, 2000, 3000, 4000)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self._tray = None
        self._tray_menu = None
        self._pet_app = None
        self._initialized = False
        self._stopping = False
        self._action_enable = None
        self._action_pet_menu = None
        self._tray_visibility_delays = []
        self._tray_visibility_running = False
        self._tray_visibility_timer = QTimer(self)
        self._tray_visibility_timer.setSingleShot(True)
        self._tray_visibility_timer.timeout.connect(
            self._try_promote_tray_icon)

        qapp = QApplication.instance()
        if qapp is not None:
            qapp.aboutToQuit.connect(self.shutdown)

        pet_config.configure(
            data_dir=os.path.join(window._data_dir, "desktop_pet"),
            icon_path=self._icon_path(),
        )

    def _icon_path(self):
        resource_root = getattr(sys, "_MEIPASS", self.window._base_dir)
        path = os.path.join(resource_root, "anhutoolbox.ico")
        return path if os.path.exists(path) else ""

    def initialize(self):
        """在窗口首次显示后建立托盘，并恢复用户选择的桌宠状态。"""
        self._ensure_tray()
        if self._initialized:
            return
        self._initialized = True
        self._schedule_tray_visibility()
        if cfg.get("desktop_pet.enabled", False):
            self._start_pet()

    def _ensure_tray(self):
        if self._tray is not None:
            return True
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return False

        tray = QSystemTrayIcon(self.window.windowIcon(), self.window)
        tray.setToolTip("Anhu 百宝箱")
        menu = prepare_menu(QMenu(self.window))

        show_action = QAction("显示百宝箱", menu)
        show_action.triggered.connect(self.show_window)
        menu.addAction(show_action)

        toolbox_settings_action = QAction("百宝箱设置…", menu)
        toolbox_settings_action.triggered.connect(self.open_toolbox_settings)
        menu.addAction(toolbox_settings_action)

        menu.addSeparator()

        self._action_enable = QAction("启用桌宠", menu)
        self._action_enable.setCheckable(True)
        self._action_enable.triggered.connect(self.set_pet_enabled)
        menu.addAction(self._action_enable)

        self._action_pet_menu = QAction("桌宠互动", menu)
        menu.addAction(self._action_pet_menu)
        menu.addSeparator()

        quit_action = QAction("退出百宝箱", menu)
        quit_action.triggered.connect(self.quit_application)
        menu.addAction(quit_action)
        menu.aboutToShow.connect(self._sync_menu)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        self._tray = tray
        self._tray_menu = menu
        tray.show()
        self._sync_menu()
        return True

    def _schedule_tray_visibility(self):
        if self._tray_visibility_running:
            return
        if self._tray is None or not tray_visibility.can_auto_promote():
            return
        self._tray_visibility_delays = list(
            self._TRAY_VISIBILITY_DELAYS_MS)
        self._tray_visibility_running = True
        self._arm_tray_visibility_check()

    def _arm_tray_visibility_check(self):
        if not self._tray_visibility_running:
            return
        if not self._tray_visibility_delays:
            self._tray_visibility_running = False
            return
        delay = self._tray_visibility_delays.pop(0)
        self._tray_visibility_timer.start(delay)

    def _try_promote_tray_icon(self):
        if not self._tray_visibility_running or self._stopping:
            return
        status = tray_visibility.promote_default_tray_icon()
        if status in ("promoted", "already-visible", "user-hidden"):
            self._tray_visibility_timer.stop()
            self._tray_visibility_running = False
            self._tray_visibility_delays.clear()
            return
        self._arm_tray_visibility_check()

    def _on_tray_activated(self, reason):
        if reason in (
                QSystemTrayIcon.ActivationReason.DoubleClick,
                QSystemTrayIcon.ActivationReason.Trigger):
            self.show_window()

    def _sync_menu(self):
        enabled = self._pet_app is not None
        if self._action_enable is not None:
            self._action_enable.setChecked(enabled)
        if self._action_pet_menu is not None:
            if enabled:
                self._action_pet_menu.setMenu(self._pet_app.pet_menu)
                self._action_pet_menu.setVisible(True)
            else:
                self._action_pet_menu.setMenu(None)
                self._action_pet_menu.setVisible(False)

    def can_hide_to_tray(self):
        return self._ensure_tray()

    def hide_to_tray(self):
        if not self._ensure_tray():
            return False
        self.window.hide()
        return True

    def show_window(self):
        if self.window.isMinimized():
            self.window.showNormal()
        else:
            self.window.show()
        self.window.showMaximized()
        self.window.raise_()
        self.window.activateWindow()

    def quit_application(self):
        self.window.request_quit()

    def open_toolbox_settings(self):
        self.show_window()
        dialog = ToolboxSettingsDialog(self.window)
        result = dialog.exec()
        if dialog.open_about:
            self.window._show_about()
            return
        if result != QDialog.DialogCode.Accepted:
            return
        dialog.apply()
        self.set_pet_enabled(bool(cfg.get("desktop_pet.enabled", False)))
        if dialog.open_full_pet_settings:
            QTimer.singleShot(0, self.open_pet_settings)

    def open_pet_settings(self):
        if self._pet_app is None:
            self.set_pet_enabled(True)
        if self._pet_app is None:
            return
        self._pet_app.open_settings()

    def sync_ai_settings(self, settings):
        """安小护修改共享 API 配置后，同步到正在运行的桌宠。"""
        if self._pet_app is None or not isinstance(settings, dict):
            return
        for key in (
                "ai_enabled", "ai_provider", "ai_base", "ai_key",
                "ai_model", "ai_models", "ai_profiles",
                "ai_active_profile", "ai_context", "ai_personas",
                "ai_max_tokens", "ai_temperature",
                "ai_context_window_k", "ai_input_text",
                "ai_input_image", "ai_reasoning_enabled",
                "ai_reasoning_map", "ai_reasoning_effort"):
            if key in settings:
                self._pet_app.cfg[key] = copy.deepcopy(settings[key])

    def set_pet_enabled(self, enabled):
        enabled = bool(enabled)
        cfg.set("desktop_pet.enabled", enabled)
        cfg.save()
        if enabled:
            self._start_pet()
        else:
            self._stop_pet()
        self._sync_menu()

    def _start_pet(self):
        if self._pet_app is not None:
            return
        if not self._ensure_tray():
            print("[AnhuToolbox] 当前系统没有可用的系统托盘，无法启动桌面宠物。")
            return
        try:
            os.makedirs(pet_config.data_dir(), exist_ok=True)
            from .desktop_pet.app import PetApp
            self._pet_app = PetApp(
                QApplication.instance(),
                host_tray=self._tray,
                host_window=self.window,
                on_close=lambda: self.set_pet_enabled(False),
            )
        except Exception as exc:
            self._pet_app = None
            print("[AnhuToolbox] 启动桌面宠物失败:", exc)
        self._sync_menu()

    def _stop_pet(self):
        app = self._pet_app
        self._pet_app = None
        if self._action_pet_menu is not None:
            self._action_pet_menu.setMenu(None)
        if app is None:
            return
        self._stopping = True
        try:
            if hasattr(self.window, "_save_global"):
                self.window._save_global()
            app.shutdown()
            app.deleteLater()
        finally:
            self._stopping = False

    def shutdown(self):
        if self._stopping:
            return
        self._stopping = True
        try:
            self._tray_visibility_running = False
            self._tray_visibility_delays.clear()
            self._tray_visibility_timer.stop()
            self._stop_pet()
            if self._tray is not None:
                self._tray.hide()
                self._tray.setContextMenu(None)
                if self._tray_menu is not None:
                    self._tray_menu.deleteLater()
                self._tray.deleteLater()
                self._tray = None
                self._tray_menu = None
                self._action_enable = None
                self._action_pet_menu = None
        finally:
            self._stopping = False
