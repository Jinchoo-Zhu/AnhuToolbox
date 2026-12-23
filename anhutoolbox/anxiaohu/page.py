# -*- coding: utf-8 -*-
"""“安小护”通用 AI 聊天页面。"""

import os
import shutil
import tempfile
import copy
import base64
import html
import json
import re
from dataclasses import replace
from datetime import datetime

from PySide6.QtCore import (
    Property, QEasingCurve, QEvent, QFileInfo, QPoint, QPointF, QProcess,
    QPropertyAnimation, QRectF, QSize, QThread, QTimer, Qt, QUrl, Signal,
)
from PySide6.QtGui import (
    QColor, QCursor, QDesktopServices, QFont, QFontMetrics, QIcon,
    QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QTextBlockFormat,
    QTextCharFormat, QTextCursor, QTextDocument, QTextFrameFormat,
    QTextLength, QTextTable,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog,
    QFileDialog, QFileIconProvider, QFormLayout, QFrame, QGridLayout,
    QHBoxLayout,
    QLabel, QLineEdit, QStyle,
    QLayout, QMenu, QPlainTextEdit, QPushButton, QScrollArea,
    QSizePolicy, QSlider, QSpinBox, QStyledItemDelegate,
    QTextBrowser, QToolButton,
    QVBoxLayout, QWidget,
)

from ..desktop_pet import config as pet_config
from ..desktop_pet.ai import PROVIDERS
from ..core.app_paths import ensure_default_agent_workspace
from ..app.ai_profiles import (
    activate_profile, active_profile, new_profile, normalize_profiles,
    sync_active_profile_from_settings,
)
from ..ui.dialogs import ask_yes_no, get_text, show_information, show_warning
from ..core.path_actions import reveal_path
from ..ui.styles import _find_assets_dir, prepare_menu
from ..ui.ui_tokens import (
    COLOR_TEXT_SECONDARY, CONTROL_HEIGHT,
)
from .actions import (
    ActionValidationError, parse_tool_calls, tool_definitions,
)
from .agent_models import (
    MAX_AGENT_STEPS, AgentActionResult, AgentApprovalStatus,
    AgentDirective, AgentPlanItemStatus, AgentRunStatus,
    AgentStepStatus, AgentVerificationStatus,
)
from .agent_policy import (
    AUTONOMY_AUTONOMOUS,
    AUTONOMY_DESCRIPTIONS,
    AUTONOMY_LABELS,
    AUTONOMY_LEVELS,
    AUTONOMY_STANDARD,
    INTERACTION_MODE_AGENT,
    INTERACTION_MODE_LABELS,
    INTERACTION_MODE_PLAN,
    INTERACTION_MODES,
    PERMISSION_SCOPE_FULL,
    PERMISSION_SCOPE_LABELS,
    PERMISSION_SCOPE_READONLY,
    PERMISSION_SCOPE_WORKSPACE,
    PERMISSION_SCOPES,
    TOOL_RISK_DESCRIPTIONS,
    TOOL_RISK_LABELS,
    TOOL_RISKS,
    AgentPolicyError,
    allowed_tool_names,
    approval_required,
    ensure_tool_allowed,
    interaction_mode as settings_interaction_mode,
    is_mcp_tool_name,
    normalize_autonomy,
    normalize_interaction_mode,
    normalize_permission_scope,
    permission_scope as settings_permission_scope,
    tool_risk,
)
from .agent_delegation import (
    MAX_DELEGATIONS_PER_RUN, MAX_SUBAGENT_RESPONSE_CHARS,
    MAX_SUBAGENT_TOOL_CALLS, MAX_SUBAGENT_TOOL_CALLS_PER_TURN,
    MAX_SUBAGENT_TOOL_ROUNDS, SUBAGENT_ACCESS_ANALYSIS,
    SUBAGENT_ACCESS_WORKSPACE_READ, SUBAGENT_READ_TOOL_NAMES,
    SubagentRequestError,
    build_subagent_history, limit_subagent_observation,
    normalize_subagent_request, subagent_access,
    subagent_system_prompt, subagent_tool_call_message,
    subagent_tool_result_message,
)
from .agent_context import build_workspace_context
from .agent_memory import (
    DEFAULT_PROMPT_MEMORY_CHARS, DEFAULT_PROMPT_MEMORY_LIMIT,
    MEMORY_SCOPE_GLOBAL, MEMORY_SCOPE_PROJECT, MemoryValidationError,
    find_memories_to_forget, format_memory_context, memory_scope_label,
    memory_suggestion_to_dict, memory_to_dict,
    parse_remember_command,
)
from .agent_mcp import McpManager, McpToolCallWorker
from .mcp_ui import McpServersDialog
from .agent_plugins import AnxiaohuPluginManager, PluginError
from .plugin_ui import PluginsDialog
from .agent_orchestrator import AgentOrchestrator
from .agent_parallel import ParallelReadWorker
from .agent_planning import (
    AgentPlanError, completion_report_has_failures,
    completion_report_validation_error, finish_plan_item,
    normalize_task_plan, plan_context, plan_to_dict,
    start_plan_item, verify_plan,
)
from .agent_review import (
    SEMANTIC_REVIEW_SYSTEM_PROMPT,
    apply_semantic_review,
    build_review_input,
    build_review_messages,
    criteria_for_run,
    make_unavailable_review,
    normalize_semantic_review,
)
from .agent_runtime import (
    AgentRuntimeError,
    execute_readonly_workspace,
    file_revision,
    normalize_workspace_root,
    resolve_workspace_path,
)
from .attachments import (
    MAX_ATTACHMENTS, MAX_TOTAL_BYTES, AttachmentError,
    attachment_display_items, build_user_content, format_size,
    load_attachment,
)
from .client import (
    AIChatConfig, AIChatWorker, ModelListWorker, build_system_prompt,
    estimate_tokens,
)
from .memory_ui import MemoryDialog
from .store import AIChatStore
from .tool_registry import TOOL_REGISTRY, ToolExecutor


ASSISTANT_NAME = "安小护"
_MAX_USER_MESSAGE_CHARS = 100_000
_MAX_AGENT_BROWSER_STEPS = MAX_AGENT_STEPS
_MAX_AGENT_PROTOCOL_RECOVERIES = 2
_EMPTY_MODEL_EXHAUSTED_MESSAGE = (
    "模型连续只返回空内容，未能给出最终答复；"
    "任务已暂停，可恢复后重试或更换模型。"
)
_MAX_AGENT_COMPLETION_RETRIES = 2
_MAX_SEMANTIC_REVIEW_RETRIES = 2
_MAX_SEMANTIC_REVIEW_REPAIRS = 2
_WRITE_GUARD_KEY = "_anhu_expected_file_sha256"
_USER_BUBBLE_COMFORTABLE_RATIO = 0.72
_MESSAGE_COLUMN_RATIO = 0.80
_MESSAGE_COLUMN_MIN = 640
_MESSAGE_COLUMN_MAX = 1280
_CHAT_BODY_PIXEL_SIZE = 14
_USER_BUBBLE_LINE_HEIGHT_PERCENT = 150
_USER_BUBBLE_TOP_PADDING = 10
_USER_BUBBLE_BOTTOM_PADDING = 2
_ASSISTANT_CODE_BLOCK_MIN_WIDTH = 320
_ASSISTANT_CODE_BLOCK_MAX_WIDTH = 760
_CHAT_HEADING_PIXEL_SIZES = {
    1: 21,
    2: 19,
    3: 18,
    4: 14,
    5: 14,
    6: 14,
}
_CHAT_LINE_HEIGHT_PERCENT = 171
_CHAT_FONT_FAMILIES = [
    "Segoe UI Variable Text",
    "Microsoft YaHei UI",
    "Segoe UI",
]
_CHAT_CANVAS = "#FAF9F6"
_CHAT_TEXT = "#242321"
_CHAT_TEXT_SECONDARY = "#5D5A54"
_CHAT_TEXT_MUTED = "#7D7A73"
_CHAT_BORDER = "#E5E1D8"
_CHAT_BORDER_STRONG = "#D5D0C5"
_CHAT_HOVER = "#F1EFE9"
_CHAT_USER_BUBBLE = "#F0EEE8"
_CHAT_ACCENT = "#B4572F"
_CHAT_CODE_BG = "#1E1D1A"
_CHAT_CODE_BORDER = "#33302A"
_MODEL_ARROW = os.path.join(
    _find_assets_dir(), "down_arrow.png").replace("\\", "/")
_SETTINGS_UP_ARROW = os.path.join(
    _find_assets_dir(), "up_arrow.png").replace("\\", "/")
_SETTINGS_CHECK_LIGHT = os.path.join(
    _find_assets_dir(), "checkbox_check_light.svg").replace("\\", "/")
_MODEL_HEADER_ROLE = int(Qt.ItemDataRole.UserRole) + 1
_MODEL_POPUP_VIEW_STYLE = f"""
QListView#aiModelListView {{
    background: #FFFFFF;
    border: 1px solid {_CHAT_BORDER_STRONG};
    border-radius: 10px;
    padding: 4px;
    outline: 0;
}}
"""
_AI_SETTINGS_STYLE = f"""
QDialog#aiSettingsDialog {{
    background: {_CHAT_CANVAS};
}}
QDialog#aiSettingsDialog QLabel {{
    background: transparent;
    color: {_CHAT_TEXT_SECONDARY};
    font-size: 13px;
}}
QLabel#aiSettingsTitle {{
    color: {_CHAT_TEXT};
    font-size: 22px;
    font-weight: 700;
}}
QLabel#aiSettingsSectionTitle {{
    color: {_CHAT_TEXT};
    font-size: 14px;
    font-weight: 600;
    padding: 0 0 2px 0;
}}
QLabel#aiSettingsFieldHint,
QLabel#maxTokensHint,
QLabel#contextWindowHint {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 11px;
}}
QLabel#aiProfileLabel {{
    color: {_CHAT_TEXT};
    font-size: 13px;
    font-weight: 600;
}}
QFrame#aiSettingsCard,
QFrame#aiSettingsProfileRow {{
    background: #FFFFFF;
    border: 1px solid {_CHAT_BORDER};
    border-radius: 12px;
}}
QDialog#aiSettingsDialog QLineEdit,
QDialog#aiSettingsDialog QComboBox,
QDialog#aiSettingsDialog QSpinBox {{
    background: #FFFFFF;
    color: {_CHAT_TEXT};
    border: 1px solid {_CHAT_BORDER_STRONG};
    border-radius: 8px;
    padding: 0 10px;
    font-size: 13px;
    selection-background-color: {_CHAT_HOVER};
    selection-color: {_CHAT_TEXT};
}}
QDialog#aiSettingsDialog QLineEdit:hover,
QDialog#aiSettingsDialog QComboBox:hover,
QDialog#aiSettingsDialog QSpinBox:hover {{
    border-color: #BDB7AA;
}}
QDialog#aiSettingsDialog QLineEdit:focus,
QDialog#aiSettingsDialog QComboBox:focus,
QDialog#aiSettingsDialog QSpinBox:focus {{
    border-color: {_CHAT_ACCENT};
}}
QDialog#aiSettingsDialog QLineEdit:disabled,
QDialog#aiSettingsDialog QComboBox:disabled,
QDialog#aiSettingsDialog QSpinBox:disabled {{
    background: #F7F5EF;
    color: #A7A299;
    border-color: #E8E4DA;
}}
QDialog#aiSettingsDialog QLineEdit:read-only {{
    background: #FAF9F6;
    color: {_CHAT_TEXT_SECONDARY};
}}
QDialog#aiSettingsDialog QComboBox {{
    combobox-popup: 0;
    padding: 0 32px 0 10px;
}}
QDialog#aiSettingsDialog QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: center right;
    width: 28px;
    border: none;
    background: transparent;
}}
QDialog#aiSettingsDialog QComboBox::down-arrow {{
    image: url({_MODEL_ARROW});
    width: 12px;
    height: 8px;
}}
QDialog#aiSettingsDialog QComboBox QAbstractItemView {{
    background: #FFFFFF;
    color: {_CHAT_TEXT};
    border: 1px solid {_CHAT_BORDER_STRONG};
    border-radius: 8px;
    padding: 4px;
    outline: 0;
    selection-background-color: {_CHAT_HOVER};
    selection-color: {_CHAT_TEXT};
}}
QDialog#aiSettingsDialog QComboBox QAbstractItemView::item {{
    min-height: 30px;
    padding: 2px 8px;
    border-radius: 6px;
}}
QDialog#aiSettingsDialog QSpinBox {{
    padding: 0 26px 0 10px;
}}
QDialog#aiSettingsDialog QSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 24px;
    height: 15px;
    border: none;
    border-left: 1px solid #EDE9E0;
    border-top-right-radius: 8px;
    background: #FAF9F6;
}}
QDialog#aiSettingsDialog QSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 24px;
    height: 15px;
    border: none;
    border-left: 1px solid #EDE9E0;
    border-bottom-right-radius: 8px;
    background: #FAF9F6;
}}
QDialog#aiSettingsDialog QSpinBox::up-button:hover,
QDialog#aiSettingsDialog QSpinBox::down-button:hover {{
    background: {_CHAT_HOVER};
}}
QDialog#aiSettingsDialog QSpinBox::up-arrow {{
    image: url({_SETTINGS_UP_ARROW});
    width: 9px;
    height: 6px;
}}
QDialog#aiSettingsDialog QSpinBox::down-arrow {{
    image: url({_MODEL_ARROW});
    width: 9px;
    height: 6px;
}}
QDialog#aiSettingsDialog QCheckBox {{
    color: {_CHAT_TEXT_SECONDARY};
    spacing: 8px;
    font-size: 13px;
}}
QDialog#aiSettingsDialog QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #C9C3B7;
    background: #FFFFFF;
}}
QDialog#aiSettingsDialog QCheckBox::indicator:hover {{
    border-color: {_CHAT_ACCENT};
}}
QDialog#aiSettingsDialog QCheckBox::indicator:checked {{
    background: {_CHAT_ACCENT};
    border-color: {_CHAT_ACCENT};
    image: url({_SETTINGS_CHECK_LIGHT});
}}
QDialog#aiSettingsDialog QCheckBox::indicator:disabled {{
    background: #F7F5EF;
    border-color: #E1DDD3;
}}
QDialog#aiSettingsDialog QPushButton {{
    background: #FFFFFF;
    color: {_CHAT_TEXT};
    border: 1px solid {_CHAT_BORDER_STRONG};
    border-radius: 8px;
    padding: 0 16px;
    min-height: 32px;
    font-size: 13px;
    font-weight: 500;
}}
QDialog#aiSettingsDialog QPushButton:hover {{
    background: #F7F5EF;
    border-color: #BDB7AA;
}}
QDialog#aiSettingsDialog QPushButton:pressed {{
    background: {_CHAT_HOVER};
}}
QDialog#aiSettingsDialog QPushButton:disabled {{
    background: #F7F5EF;
    color: #A7A299;
    border-color: #E8E4DA;
}}
QDialog#aiSettingsDialog QPushButton#aiSettingsPrimaryButton {{
    background: {_CHAT_TEXT};
    color: #FFFFFF;
    border: 1px solid {_CHAT_TEXT};
    min-width: 88px;
    font-weight: 600;
}}
QDialog#aiSettingsDialog QPushButton#aiSettingsPrimaryButton:hover {{
    background: #3A3732;
    border-color: #3A3732;
}}
QDialog#aiSettingsDialog QPushButton#aiSettingsPrimaryButton:pressed {{
    background: #12110F;
}}
QDialog#aiSettingsDialog QPushButton#aiSettingsPrimaryButton:disabled {{
    background: #C9C3B7;
    border-color: #C9C3B7;
    color: #FFFFFF;
}}
QDialog#aiSettingsDialog QPushButton#aiSettingsAdvancedButton {{
    background: transparent;
    border: none;
    color: {_CHAT_ACCENT};
    padding: 2px 6px;
    min-height: 26px;
    text-align: left;
    font-weight: 600;
}}
QDialog#aiSettingsDialog QPushButton#aiSettingsAdvancedButton:hover {{
    background: #F7F1EC;
}}
QDialog#aiSettingsDialog QPushButton#aiProfileButton {{
    background: transparent;
    border: none;
    min-width: 0;
    max-width: 36px;
    min-height: 36px;
    max-height: 36px;
    padding: 0;
}}
QDialog#aiSettingsDialog QScrollArea#aiSettingsScroll {{
    background: transparent;
    border: none;
}}
QDialog#aiSettingsDialog QScrollArea#aiSettingsScroll > QWidget > QWidget {{
    background: transparent;
}}
QDialog#aiSettingsDialog QScrollArea#aiSettingsScroll QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
    border: none;
}}
QDialog#aiSettingsDialog QScrollArea#aiSettingsScroll QScrollBar::handle:vertical {{
    background: {_CHAT_BORDER_STRONG};
    min-height: 32px;
    margin: 0 2px;
    border-radius: 3px;
}}
QDialog#aiSettingsDialog QScrollArea#aiSettingsScroll QScrollBar::handle:vertical:hover {{
    background: {_CHAT_TEXT_MUTED};
}}
QDialog#aiSettingsDialog QScrollArea#aiSettingsScroll QScrollBar::add-line:vertical,
QDialog#aiSettingsDialog QScrollArea#aiSettingsScroll QScrollBar::sub-line:vertical {{
    height: 0;
    background: transparent;
}}
"""
_PERMISSION_SCOPE_TITLES = {
    PERMISSION_SCOPE_READONLY: "仅可查看",
    PERMISSION_SCOPE_WORKSPACE: "工作区内修改",
    PERMISSION_SCOPE_FULL: "完全权限",
}
_PERMISSION_SCOPE_DESCRIPTIONS = {
    PERMISSION_SCOPE_READONLY: "只能读取和分析，不执行修改",
    PERMISSION_SCOPE_WORKSPACE: "文件和路径限制在当前项目文件夹",
    PERMISSION_SCOPE_FULL: "允许工作区外路径和 PowerShell",
}
_EFFORT_LABELS = {
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "max": "Max",
}
_EFFORT_OFF_LABEL = "默认"
_MODEL_DISPLAY_NAMES = {
    "deepseek-flash": "DeepSeek V4.1 Flash",
    "deepseek-v4.1-flash": "DeepSeek V4.1 Flash",
    "deepseek-chat": "DeepSeek Chat",
    "deepseek-reasoner": "DeepSeek Reasoner",
}


def model_display_name(model_id):
    model_id = str(model_id or "").strip()
    return _MODEL_DISPLAY_NAMES.get(
        model_id.lower(), model_id)


class _SessionRuntime:
    """AIChatPage 中属于单个会话的易失运行状态。"""

    def __init__(self, page, session_id):
        self.session_id = str(session_id or "")
        self.agent = AgentOrchestrator(page)
        self.worker = None
        self.pending_chunks = ""
        self.stream_text = ""
        self.pending_tool_calls = []
        self.assistant_bubble = None
        self.pending_action_trace = None
        self.pending_action_text = ""
        self.pending_action_status = "running"
        self.plan_question_card = None
        self.plan_question_action = None
        self.plan_question_session_id = ""
        self.question_timeout_action = None
        self.question_timeout_seconds = 0
        self.approval_card = None
        self.approval_entry = None
        self.approval_timeout_entry = None
        self.active_run_id = None
        self.active_run_session_id = None
        self.active_step_id = None
        self.active_plan_item_id = None
        self.pause_requested = False
        self.paused_run_id = None
        self.parallel_worker = None
        self.parallel_action = None
        self.parallel_trace = None
        self.subagent_worker = None
        self.subagent_action = None
        self.subagent_trace = None
        self.subagent_request = {}
        self.subagent_history = []
        self.subagent_tools = []
        self.subagent_tool_names = ()
        self.subagent_tool_rounds = 0
        self.subagent_tool_calls = 0
        self.subagent_pending_calls = []
        self.subagent_workspace = ""
        self.subagent_permission_scope = PERMISSION_SCOPE_WORKSPACE
        self.subagent_system_prompt = ""
        self.subagent_access = SUBAGENT_ACCESS_ANALYSIS
        self.subagent_tool_audit = []
        self.mcp_worker = None
        self.mcp_action = None
        self.mcp_trace = None
        self.post_send_attachment_worker = None
        self.post_send_attachment_context = None
        self.post_send_attachment_trace = None
        self.review_worker = None
        self.review_context = None
        self.final_answer_fallback_requested = False
        self.final_answer_fallback_active = False
        self.busy = False
        self.background_action = False
        self.callback_epoch = 0
        self.stream_timer = QTimer(page)
        self.stream_timer.setSingleShot(True)
        self.stream_timer.setInterval(40)
        self.stream_timer.timeout.connect(
            lambda sid=self.session_id:
            page._flush_session_chunks(sid))
        self.approval_timer = QTimer(page)
        self.approval_timer.setSingleShot(True)
        self.approval_timer.timeout.connect(
            lambda sid=self.session_id:
            page._on_session_approval_timeout(sid))
        self.question_timer = QTimer(page)
        self.question_timer.setSingleShot(True)
        self.question_timer.timeout.connect(
            lambda sid=self.session_id:
            page._on_session_question_timeout(sid))


def _session_runtime_property(field):
    return property(
        lambda self: getattr(self._session_runtime(), field),
        lambda self, value: setattr(
            self._session_runtime(), field, value),
    )


def _dsh_icon_pixmap(kind, size=16, color="#5F6368"):
    """绘制界面需要的小型线性图标，避免为几个图标新增资源依赖。"""
    size = max(12, int(size))
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QColor(color)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    inset = max(2.0, size * 0.15)
    half = size / 2.0

    if kind == "folder":
        icon = QApplication.style().standardIcon(
            QStyle.StandardPixmap.SP_DirIcon)
        painter.end()
        return icon.pixmap(QSize(size, size))
    if kind == "file":
        icon = QApplication.style().standardIcon(
            QStyle.StandardPixmap.SP_FileIcon)
        painter.end()
        return icon.pixmap(QSize(size, size))
    if kind == "shield":
        path = QPainterPath()
        path.moveTo(half, inset)
        path.lineTo(size - inset, size * 0.29)
        path.lineTo(size * 0.82, size * 0.67)
        path.quadTo(size * 0.68, size - inset, half, size - inset * 0.5)
        path.quadTo(inset * 1.4, size - inset, size * 0.18, size * 0.67)
        path.lineTo(inset, size * 0.29)
        path.closeSubpath()
        painter.drawPath(path)
    elif kind == "goal":
        painter.drawEllipse(QRectF(inset, inset, size - 2 * inset, size - 2 * inset))
        painter.drawEllipse(QRectF(size * 0.34, size * 0.34, size * 0.32, size * 0.32))
        painter.setBrush(pen)
        painter.drawEllipse(QRectF(size * 0.44, size * 0.44, size * 0.12, size * 0.12))
    elif kind == "plan":
        for fraction in (0.25, 0.5, 0.75):
            y = size * fraction
            painter.drawEllipse(QRectF(inset, y - 1, 2, 2))
            painter.drawLine(
                QPoint(int(size * 0.38), int(y)),
                QPoint(int(size - inset), int(y)),
            )
    elif kind == "feedback":
        path = QPainterPath()
        path.addRoundedRect(
            QRectF(inset, inset, size - 2 * inset, size * 0.55), 2, 2)
        path.moveTo(size * 0.31, size * 0.68)
        path.lineTo(size * 0.23, size - inset)
        path.lineTo(size * 0.49, size * 0.68)
        painter.drawPath(path)
    elif kind == "model":
        path = QPainterPath()
        path.moveTo(half, inset)
        path.lineTo(size * 0.58, size * 0.42)
        path.lineTo(size - inset, half)
        path.lineTo(size * 0.58, size * 0.58)
        path.lineTo(half, size - inset)
        path.lineTo(size * 0.42, size * 0.58)
        path.lineTo(inset, half)
        path.lineTo(size * 0.42, size * 0.42)
        path.closeSubpath()
        painter.drawPath(path)
    elif kind == "export":
        painter.drawLine(
            QPoint(int(half), int(inset)),
            QPoint(int(half), int(size * 0.62)),
        )
        painter.drawLine(
            QPoint(int(half), int(size * 0.62)),
            QPoint(int(size * 0.36), int(size * 0.49)),
        )
        painter.drawLine(
            QPoint(int(half), int(size * 0.62)),
            QPoint(int(size * 0.64), int(size * 0.49)),
        )
        painter.drawLine(
            QPoint(int(inset), int(size * 0.73)),
            QPoint(int(inset), int(size - inset)),
        )
        painter.drawLine(
            QPoint(int(inset), int(size - inset)),
            QPoint(int(size - inset), int(size - inset)),
        )
        painter.drawLine(
            QPoint(int(size - inset), int(size - inset)),
            QPoint(int(size - inset), int(size * 0.73)),
        )
    elif kind == "browser":
        painter.drawEllipse(QRectF(inset, inset, size - 2 * inset, size - 2 * inset))
        painter.drawEllipse(QRectF(size * 0.36, inset, size * 0.28, size - 2 * inset))
        painter.drawLine(
            QPoint(int(inset), int(half)),
            QPoint(int(size - inset), int(half)),
        )
    elif kind == "memory":
        painter.drawRoundedRect(
            QRectF(inset, inset * 1.2, size - 2 * inset,
                   size - 2.4 * inset),
            2,
            2,
        )
        for fraction in (0.34, 0.52, 0.70):
            painter.drawLine(
                QPoint(int(size * 0.30), int(size * fraction)),
                QPoint(int(size * 0.72), int(size * fraction)),
            )
    else:
        painter.drawEllipse(QRectF(inset, inset, size - 2 * inset, size - 2 * inset))
    painter.end()
    return pixmap


_DSH_SLASH_COMMANDS = (
    {
        "key": "file", "category": "添加", "title": "文件",
        "alias": "file", "description": "添加图片、文档或文本文件",
        "icon": "file",
    },
    {
        "key": "folder", "category": "添加", "title": "文件夹",
        "alias": "folder", "description": "把整个文件夹作为上下文",
        "icon": "folder",
    },
    {
        "key": "goal", "category": "指令", "title": "目标",
        "alias": "goal", "description": "先明确目标和验收标准",
        "icon": "goal",
    },
    {
        "key": "plan", "category": "指令", "title": "计划",
        "alias": "plan", "description": "切换到 Plan 模式",
        "icon": "plan",
    },
    {
        "key": "permission", "category": "指令", "title": "权限",
        "alias": "permission", "description": "切换当前对话权限范围",
        "icon": "shield",
    },
    {
        "key": "model", "category": "指令", "title": "模型",
        "alias": "model", "description": "选择当前对话使用的模型",
        "icon": "model",
    },
    {
        "key": "export", "category": "指令", "title": "导出",
        "alias": "export", "description": "把当前对话保存为 Markdown",
        "icon": "export",
    },
    {
        "key": "remember", "category": "指令", "title": "记住",
        "alias": "remember", "description": "把偏好或约定保存为长期记忆",
        "icon": "memory",
    },
    {
        "key": "forget", "category": "指令", "title": "忘记",
        "alias": "forget", "description": "查看并删除长期记忆",
        "icon": "memory",
    },
    {
        "key": "mcp", "category": "指令", "title": "MCP",
        "alias": "mcp", "description": "管理 MCP 外部工具服务器",
        "icon": "model",
    },
    {
        "key": "plugins", "category": "指令", "title": "插件",
        "alias": "plugins", "description": "管理本地声明式插件",
        "icon": "model",
    },
    {
        "key": "run", "category": "acp", "title": "任务记录",
        "alias": "run", "description": "查看步骤、审批和恢复点",
        "icon": "plan",
    },
    {
        "key": "browser", "category": "acp", "title": "浏览器",
        "alias": "browser", "description": "打开安小护内嵌浏览器",
        "icon": "browser",
    },
)


def _chat_markdown_html(text):
    """按桌面 Agent 的克制的阅读节奏渲染 Markdown，并保留链接和选择能力。"""
    document = QTextDocument()
    document.setDocumentMargin(0)
    base_font = QFont()
    base_font.setFamilies(_CHAT_FONT_FAMILIES)
    base_font.setPixelSize(_CHAT_BODY_PIXEL_SIZE)
    base_font.setWeight(QFont.Weight.Normal)
    document.setDefaultFont(base_font)
    document.setMarkdown(str(text or ""))

    block_records = []
    block = document.begin()
    while block.isValid():
        block_records.append((
            block.position(),
            block.length(),
            block.blockFormat().headingLevel(),
            block.textList() is not None,
        ))
        block = block.next()

    for position, length, level, is_list in block_records:
        cursor = QTextCursor(document)
        if level:
            cursor.setPosition(position)
            cursor.setPosition(
                position + max(0, length - 1),
                QTextCursor.MoveMode.KeepAnchor,
            )
            heading_format = QTextCharFormat()
            heading_format.setFontFamilies(_CHAT_FONT_FAMILIES)
            heading_format.setFontPointSize(
                _CHAT_HEADING_PIXEL_SIZES.get(
                    level, _CHAT_BODY_PIXEL_SIZE) * 0.75)
            heading_format.setFontWeight(QFont.Weight.Bold)
            cursor.mergeCharFormat(heading_format)

        cursor.setPosition(position)
        block_format = cursor.blockFormat()
        if is_list:
            top_margin = 2
            bottom_margin = 2
        elif level:
            top_margin = 24 if level <= 3 else 16
            bottom_margin = 12 if level <= 3 else 8
        else:
            top_margin = 8
            bottom_margin = 8
        block_format.setTopMargin(top_margin)
        block_format.setBottomMargin(bottom_margin)
        block_format.setLineHeight(
            _CHAT_LINE_HEIGHT_PERCENT,
            QTextBlockFormat.LineHeightTypes.ProportionalHeight.value,
        )
        cursor.setBlockFormat(block_format)

    for frame in document.rootFrame().childFrames():
        if not isinstance(frame, QTextTable):
            continue
        table_format = frame.format().toTableFormat()
        table_format.setWidth(QTextLength(
            QTextLength.Type.PercentageLength, 100))
        table_format.setBorder(0)
        table_format.setCellSpacing(0)
        table_format.setCellPadding(10)
        table_format.setTopMargin(6)
        table_format.setBottomMargin(8)
        columns = max(1, frame.columns())
        widths = {
            1: [100],
            2: [30, 70],
            3: [26, 56, 18],
            4: [22, 24, 28, 26],
        }.get(columns, [100.0 / columns] * columns)
        table_format.setColumnWidthConstraints([
            QTextLength(QTextLength.Type.PercentageLength, width)
            for width in widths
        ])
        frame.setFormat(table_format)

        for row in range(frame.rows()):
            for column in range(frame.columns()):
                cell = frame.cellAt(row, column)
                cell_format = cell.format().toTableCellFormat()
                cell_format.setPadding(10)
                cell_format.setBorder(0)
                cell_format.setBottomBorder(1)
                cell_format.setBottomBorderStyle(
                    QTextFrameFormat.BorderStyle.BorderStyle_Solid)
                cell_format.setBottomBorderBrush(QColor("#E4E0D7"))
                cell.setFormat(cell_format)
    rendered = document.toHtml()
    rendered = rendered.replace(
        "font-family:'monospace';",
        "font-family:'Cascadia Mono','Consolas','Microsoft YaHei UI'; "
        "color:#9A4A2A;",
    )
    rendered = rendered.replace("#0000ff", _CHAT_ACCENT)
    rendered = rendered.replace(
        "<ul", '<ul style="list-style-type:circle;"')
    return rendered.replace(
        "<hr />",
        '<hr style="height:1px; border:0; '
        'background-color:#E4E0D7;" />',
    )


def _plain_chat_html(text, *, line_height=_CHAT_LINE_HEIGHT_PERCENT):
    content = html.escape(str(text or "")).replace("\n", "<br />")
    return (
        '<div style="font-size:{font_size}px;'
        'line-height:{line_height}%;">'
        "{}"
        "</div>"
    ).format(
        content,
        font_size=_CHAT_BODY_PIXEL_SIZE,
        line_height=line_height,
    )


_CHAT_FENCE_RE = re.compile(
    r"^\s*(`{3,}|~{3,})\s*([A-Za-z0-9_+#.-]*)\s*$")
_RAW_STRUCTURED_BLOCK_RE = re.compile(r"(?m)^[ \t]*([\[{])")


def _split_markdown_content(text):
    """把 Markdown 中较长的独立 JSON 对象拆成可折叠代码块。"""

    source = str(text or "")
    if not source.strip():
        return []
    decoder = json.JSONDecoder()
    blocks = []
    cursor = 0
    search_from = 0
    while search_from < len(source):
        match = _RAW_STRUCTURED_BLOCK_RE.search(source, search_from)
        if match is None:
            break
        start = match.start(1)
        try:
            _value, consumed = decoder.raw_decode(source[start:])
        except (TypeError, ValueError):
            search_from = start + 1
            continue
        end = start + consumed
        structured = source[start:end]
        if len(structured) <= 240:
            search_from = end
            continue
        before = source[cursor:start]
        if before.strip():
            blocks.append({
                "kind": "markdown",
                "text": before.strip("\r\n"),
            })
        blocks.append({
            "kind": "code",
            "text": json.dumps(
                _value, ensure_ascii=False, indent=2),
            "language": "json",
        })
        cursor = end
        search_from = end
    tail = source[cursor:]
    if tail.strip():
        blocks.append({"kind": "markdown", "text": tail})
    if not blocks:
        blocks.append({"kind": "markdown", "text": source})
    return blocks


def _split_assistant_content(text):
    """把助手消息拆成可流式排版的 Markdown 与可折叠代码块。"""

    source = str(text or "")
    blocks = []
    markdown_lines = []

    def flush_markdown():
        markdown = "".join(markdown_lines).strip("\n")
        markdown_lines.clear()
        if not markdown.strip():
            return
        blocks.extend(_split_markdown_content(markdown))

    fence_marker = ""
    fence_language = ""
    code_lines = []
    for line in source.splitlines(keepends=True):
        match = _CHAT_FENCE_RE.match(line.rstrip("\r\n"))
        if not fence_marker:
            if match:
                flush_markdown()
                fence_marker = match.group(1)
                fence_language = match.group(2)
                code_lines = []
            else:
                markdown_lines.append(line)
            continue
        if (
            match
            and match.group(1)[0] == fence_marker[0]
            and len(match.group(1)) >= len(fence_marker)
            and not match.group(2)
        ):
            blocks.append({
                "kind": "code",
                "text": "".join(code_lines).rstrip("\r\n"),
                "language": fence_language,
            })
            fence_marker = ""
            fence_language = ""
            code_lines = []
        else:
            code_lines.append(line)
    if fence_marker:
        blocks.append({
            "kind": "code",
            "text": "".join(code_lines).rstrip("\r\n"),
            "language": fence_language,
        })
    flush_markdown()
    if not blocks:
        return [{"kind": "markdown", "text": ""}]
    return blocks


_AI_PAGE_STYLE = f"""
QWidget#aiChatPage {{
    background: {_CHAT_CANVAS};
}}
QPushButton#aiToolButton {{
    background: transparent;
    color: {_CHAT_TEXT_MUTED};
    border: 1px solid transparent;
    border-radius: 7px;
    min-height: 30px;
    padding: 0 10px;
    font-size: 12px;
}}
QPushButton#aiToolButton:hover {{
    color: {_CHAT_TEXT};
    border-color: transparent;
    background: {_CHAT_HOVER};
}}
QWidget#aiChatMain {{
    background: {_CHAT_CANVAS};
}}
QWidget#aiChatHeader {{
    background: {_CHAT_CANVAS};
    border-bottom: 1px solid #ECE8DF;
}}
QLabel#aiEmptyEyebrow {{
    color: {_CHAT_ACCENT};
    font-size: 13px;
    font-weight: 600;
    background: transparent;
}}
QLabel#aiEmptyPrompt {{
    color: {_CHAT_TEXT};
    font-size: 26px;
    font-weight: 600;
    background: transparent;
}}
QLabel#aiEmptyHint {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 13px;
    background: transparent;
}}
QLabel#aiChatTitle {{
    color: {_CHAT_TEXT};
    font-size: 14px;
    font-weight: 600;
}}
QLabel#aiChatStatus {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 11px;
}}
QScrollArea#aiMessageScroll {{
    background: {_CHAT_CANVAS};
    border: none;
}}
QScrollArea#aiMessageScroll QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
    border: none;
}}
QScrollArea#aiMessageScroll QScrollBar::handle:vertical {{
    background: {_CHAT_BORDER_STRONG};
    min-height: 32px;
    margin: 0 2px;
    border-radius: 3px;
}}
QScrollArea#aiMessageScroll QScrollBar::handle:vertical:hover {{
    background: {_CHAT_TEXT_MUTED};
}}
QScrollArea#aiMessageScroll QScrollBar::add-line:vertical,
QScrollArea#aiMessageScroll QScrollBar::sub-line:vertical {{
    height: 0;
    background: transparent;
}}
QWidget#aiMessageHost {{
    background: {_CHAT_CANVAS};
}}
QFrame#aiUserMessage {{
    background: {_CHAT_USER_BUBBLE};
    border: none;
    border-radius: 16px;
}}
QFrame#aiAssistantMessage {{
    background: transparent;
    border: none;
    border-radius: 0;
}}
QWidget#aiAssistantHeader {{
    background: transparent;
}}
QLabel#aiAssistantMark {{
    color: {_CHAT_ACCENT};
    font-size: 13px;
    font-weight: 700;
    background: transparent;
}}
QLabel#aiUserRole {{
    color: #0067B8;
    font-size: 11px;
    font-weight: 700;
}}
QLabel#aiAssistantRole {{
    color: {_CHAT_TEXT_SECONDARY};
    font-size: 12px;
    font-weight: 600;
}}
QLabel#aiMessageText {{
    color: {_CHAT_TEXT};
    font-family: "Segoe UI Variable Text", "Microsoft YaHei UI", "Segoe UI";
    font-size: {_CHAT_BODY_PIXEL_SIZE}px;
    font-weight: 400;
    background: transparent;
}}
QWidget#aiUserMessageItem {{
    background: transparent;
}}
QWidget#aiUserMessageActions {{
    background: transparent;
}}
QLabel#aiMessageTime {{
    color: #8B877E;
    font-size: 11px;
}}
QPushButton#aiMessageActionButton {{
    background: transparent;
    border: none;
    padding: 0;
}}
QFrame#aiCodeBlock {{
    background: {_CHAT_CODE_BG};
    border: 1px solid {_CHAT_CODE_BORDER};
    border-radius: 10px;
}}
QWidget#aiCodeBlockHeader {{
    background: transparent;
}}
QLabel#aiCodeBlockLanguage {{
    color: #A29D92;
    font-size: 11px;
    font-weight: 600;
    background: transparent;
}}
QToolButton#aiCodeBlockCopy,
QToolButton#aiCodeBlockToggle {{
    background: transparent;
    border: none;
    border-radius: 5px;
    color: #B3AEA3;
    min-height: 24px;
    padding: 0 7px;
    font-size: 11px;
}}
QToolButton#aiCodeBlockCopy:hover,
QToolButton#aiCodeBlockToggle:hover {{
    background: #302D27;
    color: #F4F1E9;
}}
QPlainTextEdit#aiCodeBlockBody {{
    background: {_CHAT_CODE_BG};
    border: none;
    border-top: 1px solid {_CHAT_CODE_BORDER};
    border-radius: 0;
    color: #E8E4D9;
    padding: 10px 12px;
    selection-background-color: #554A3D;
    font-size: 12px;
}}
QPlainTextEdit#aiCodeBlockBody QScrollBar:vertical {{
    background: {_CHAT_CODE_BG};
    width: 8px;
    margin: 0;
}}
QPlainTextEdit#aiCodeBlockBody QScrollBar::handle:vertical {{
    background: #4A463D;
    min-height: 24px;
    border-radius: 4px;
}}
QPlainTextEdit#aiCodeBlockBody QScrollBar::add-line:vertical,
QPlainTextEdit#aiCodeBlockBody QScrollBar::sub-line:vertical {{
    height: 0;
}}
QPlainTextEdit#aiCodeBlockBody QScrollBar:horizontal {{
    background: {_CHAT_CODE_BG};
    height: 8px;
    margin: 0;
}}
QPlainTextEdit#aiCodeBlockBody QScrollBar::handle:horizontal {{
    background: #4A463D;
    min-width: 24px;
    border-radius: 4px;
}}
QPlainTextEdit#aiCodeBlockBody QScrollBar::add-line:horizontal,
QPlainTextEdit#aiCodeBlockBody QScrollBar::sub-line:horizontal {{
    width: 0;
}}
QFrame#aiEditSummaryCard {{
    background: #F4F2EB;
    border: 1px solid {_CHAT_BORDER};
    border-radius: 12px;
}}
QLabel#aiEditSummaryMark {{
    color: {_CHAT_ACCENT};
    font-size: 14px;
    font-weight: 700;
    background: transparent;
}}
QLabel#aiEditSummaryTitle {{
    color: {_CHAT_TEXT};
    font-size: 13px;
    font-weight: 600;
    background: transparent;
}}
QLabel#aiEditSummaryStats {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 12px;
    background: transparent;
}}
QPushButton#aiEditSummaryChevron {{
    background: transparent;
    border: none;
    border-radius: 11px;
    color: {_CHAT_TEXT_MUTED};
    min-width: 24px;
    max-width: 24px;
    min-height: 24px;
    max-height: 24px;
    padding: 0;
    font-size: 14px;
}}
QPushButton#aiEditSummaryChevron:hover {{
    background: #E9E5DC;
    color: {_CHAT_TEXT};
}}
QPushButton#aiEditSummaryView {{
    background: transparent;
    border: none;
    border-radius: 7px;
    color: {_CHAT_ACCENT};
    min-height: 28px;
    padding: 0 8px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#aiEditSummaryView:hover {{
    background: #E9E5DC;
}}
QWidget#aiEditSummaryFiles {{
    background: transparent;
}}
QFrame#aiEditSummaryFileRow {{
    background: transparent;
    border: none;
    border-top: 1px solid #E5E1D8;
}}
QLabel#aiEditSummaryFileIcon {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 13px;
}}
QLabel#aiEditSummaryFilePath {{
    color: #3B3934;
    font-size: 12px;
    background: transparent;
}}
QLabel#aiEditSummaryFileStats {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 11px;
    background: transparent;
}}
QTextBrowser#aiDiffViewer {{
    background: #FCFBF8;
    border: 1px solid {_CHAT_BORDER};
    border-radius: 10px;
    color: {_CHAT_TEXT};
    padding: 8px;
}}
QFrame#aiToolTrace {{
    background: transparent;
    border: none;
}}
QLabel#aiToolTraceMark {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 11px;
    font-weight: 600;
}}
QLabel#aiToolTraceMark[status="running"] {{
    color: {_CHAT_ACCENT};
}}
QLabel#aiToolTraceMark[status="error"] {{
    color: #B42318;
}}
QLabel#aiToolTraceMark[status="done"] {{
    color: #657B63;
}}
QLabel#aiToolTraceText {{
    color: {_CHAT_TEXT_SECONDARY};
    font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI";
    font-size: 12px;
    background: transparent;
}}
QLabel#aiToolTraceText[status="error"] {{
    color: #B42318;
}}
QLabel#aiToolTraceText[status="done"] {{
    color: #4C4943;
}}
QFrame#planQuestionCard {{
    background: #FFFFFF;
    border: 1px solid {_CHAT_BORDER};
    border-radius: 12px;
}}
QLabel#planQuestionTitle {{
    color: {_CHAT_TEXT};
    font-size: 14px;
    font-weight: 600;
}}
QPushButton#planQuestionClose {{
    background: transparent;
    border: none;
    border-radius: 12px;
    color: {_CHAT_TEXT_MUTED};
    min-width: 24px;
    max-width: 24px;
    min-height: 24px;
    max-height: 24px;
    padding: 0;
    font-size: 15px;
}}
QPushButton#planQuestionClose:hover {{
    background: {_CHAT_HOVER};
    color: {_CHAT_TEXT};
}}
QPushButton#planQuestionOption {{
    background: transparent;
    border: none;
    border-radius: 9px;
    text-align: left;
}}
QPushButton#planQuestionOption:hover {{
    background: #F7F5EF;
}}
QPushButton#planQuestionOption[recommended="true"] {{
    background: #F1EEE6;
}}
QPushButton#planQuestionOption[answered="true"] {{
    background: #EBE7DD;
}}
QPushButton#planQuestionOption:disabled {{
    color: {_CHAT_TEXT};
}}
QLabel#planQuestionNumber {{
    background: #FFFFFF;
    border: 1px solid {_CHAT_BORDER};
    border-radius: 6px;
    color: {_CHAT_TEXT_MUTED};
    min-width: 22px;
    max-width: 22px;
    min-height: 22px;
    max-height: 22px;
    font-size: 12px;
    font-weight: 600;
}}
QLabel#planQuestionOptionTitle {{
    color: {_CHAT_TEXT};
    font-size: 14px;
    font-weight: 500;
}}
QLabel#planQuestionOptionDescription {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 12px;
}}
QLabel#planQuestionArrow {{
    color: {_CHAT_ACCENT};
    font-size: 18px;
}}
QFrame#planQuestionDivider {{
    background: #EAE6DD;
    border: none;
    min-height: 1px;
    max-height: 1px;
}}
QLineEdit#planQuestionCustom {{
    background: transparent;
    border: none;
    color: {_CHAT_TEXT};
    font-size: 13px;
    padding: 2px 4px;
}}
QLineEdit#planQuestionCustom:disabled {{
    color: {_CHAT_TEXT_MUTED};
}}
QPushButton#planQuestionSkip {{
    background: #FFFFFF;
    border: 1px solid {_CHAT_BORDER_STRONG};
    border-radius: 15px;
    color: {_CHAT_TEXT_SECONDARY};
    min-height: 30px;
    padding: 0 14px;
    font-size: 13px;
}}
QPushButton#planQuestionSkip:hover {{
    background: {_CHAT_HOVER};
    color: {_CHAT_TEXT};
}}
QLabel#planQuestionStatus {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 12px;
    padding: 2px 2px 0 2px;
}}
QFrame#planQuestionSummary {{
    background: transparent;
    border: none;
}}
QPushButton#planQuestionSummaryToggle {{
    background: transparent;
    border: none;
    text-align: left;
    padding: 0;
}}
QPushButton#planQuestionSummaryToggle:hover {{
    background: transparent;
}}
QLabel#planQuestionSummaryIcon {{
    background: transparent;
    border: 1px solid #C9C4B8;
    border-radius: 9px;
    color: {_CHAT_TEXT_MUTED};
    min-width: 18px;
    max-width: 18px;
    min-height: 18px;
    max-height: 18px;
    font-size: 11px;
    font-weight: 600;
}}
QLabel#planQuestionSummaryTitle {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 13px;
    background: transparent;
}}
QLabel#planQuestionSummaryArrow {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 14px;
    background: transparent;
}}
QLabel#planQuestionSummaryQuestion {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 13px;
    background: transparent;
}}
QLabel#planQuestionSummaryAnswer {{
    color: {_CHAT_TEXT};
    font-size: 14px;
    font-weight: 500;
    background: transparent;
}}
QFrame#aiDownloadCard {{
    background: transparent;
    border: none;
}}
QPushButton#aiDownloadFileName {{
    background: transparent;
    border: none;
    color: {_CHAT_ACCENT};
    font-size: 13px;
    font-weight: 600;
    padding: 0;
    text-align: left;
}}
QPushButton#aiDownloadFileName:hover {{
    color: #8F4222;
    text-decoration: underline;
}}
QLabel#aiDownloadFileDetail {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 11px;
    background: transparent;
}}
QPushButton#aiDownloadMore {{
    background: transparent;
    border: none;
    border-radius: 12px;
    color: {_CHAT_TEXT_MUTED};
    min-width: 24px;
    max-width: 24px;
    min-height: 24px;
    max-height: 24px;
}}
QPushButton#aiDownloadMore:hover {{
    background: {_CHAT_HOVER};
    color: {_CHAT_TEXT};
}}
QFrame#aiComposerFrame {{
    background: {_CHAT_CANVAS};
    border-top: none;
}}
QWidget#aiComposerShell {{
    background: transparent;
}}
QLabel#aiContextIcon {{
    background: transparent;
}}
QComboBox#aiWorkspaceSelector {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 12px;
    color: {_CHAT_TEXT_SECONDARY};
    min-height: 28px;
    padding: 0 22px 0 7px;
    font-size: 12px;
    font-weight: 500;
}}
QComboBox#aiWorkspaceSelector:hover {{
    border-color: transparent;
    background: {_CHAT_HOVER};
    color: {_CHAT_TEXT};
}}
QComboBox#aiWorkspaceSelector:disabled {{
    color: {_CHAT_TEXT_MUTED};
    background: #F3F1EB;
}}
QLabel#aiContextText {{
    color: {_CHAT_TEXT_SECONDARY};
    font-size: 12px;
    font-weight: 500;
    background: transparent;
}}
QFrame#aiComposerBox {{
    background: #FFFFFF;
    border: 1px solid {_CHAT_BORDER_STRONG};
    border-radius: 16px;
}}
QFrame#aiComposerBox QPlainTextEdit#aiComposer {{
    background: transparent;
    border: none;
    border-radius: 0;
    padding: 4px 8px 2px 8px;
}}
QFrame#aiComposerBox QPlainTextEdit#aiComposer:focus {{
    border: none;
}}
QPushButton#aiAttachButton {{
    background: {_CHAT_HOVER};
    color: {_CHAT_TEXT_SECONDARY};
    border: none;
    border-radius: 14px;
    min-width: 28px;
    max-width: 28px;
    min-height: 28px;
    max-height: 28px;
    font-size: 19px;
    padding: 0;
}}
QPushButton#aiAttachButton:hover {{
    background: #E8E4DA;
    color: {_CHAT_TEXT};
}}
QPushButton#aiAttachButton:disabled {{
    color: {_CHAT_TEXT_MUTED};
}}
QScrollArea#aiAttachmentScroll {{
    background: transparent;
    border: none;
}}
QWidget#aiAttachmentBar {{
    background: transparent;
}}
QFrame#aiAttachmentChip {{
    background: #F6F4EE;
    border: 1px solid {_CHAT_BORDER};
    border-radius: 6px;
}}
QLabel#aiAttachmentName {{
    color: {_CHAT_TEXT_SECONDARY};
    font-size: 12px;
    font-weight: 600;
}}
QLabel#aiAttachmentType {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 10px;
}}
QLabel#aiAttachmentThumb {{
    background: #FFFFFF;
    border: 1px solid {_CHAT_BORDER};
    border-radius: 5px;
}}
QPushButton#aiAttachmentRemove {{
    background: transparent;
    color: {_CHAT_TEXT_MUTED};
    border: none;
    font-size: 14px;
    padding: 0;
    min-width: 18px;
    max-width: 18px;
}}
QPushButton#aiAttachmentRemove:hover {{
    color: #C42B1C;
}}
QToolButton#aiAttachmentPreview {{
    background: #FFFFFF;
    border: 1px solid {_CHAT_BORDER};
    border-radius: 7px;
    padding: 0;
}}
QToolButton#aiAttachmentPreview:hover {{
    border-color: {_CHAT_ACCENT};
    background: #F7F1EC;
}}
QFrame#aiMessageAttachment {{
    background: #F6F4EE;
    border: 1px solid {_CHAT_BORDER};
    border-radius: 10px;
}}
QWidget#aiMessageAttachmentStrip {{
    background: transparent;
}}
QPushButton#aiAttachmentNameButton {{
    background: transparent;
    color: {_CHAT_TEXT};
    border: none;
    padding: 0;
    text-align: left;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#aiAttachmentNameButton:hover {{
    color: {_CHAT_ACCENT};
}}
QDialog#aiImagePreview {{
    background: #202124;
}}
QLabel#aiImagePreviewImage {{
    background: transparent;
}}
QLabel#aiImagePreviewName {{
    color: #F1F3F4;
    padding: 6px 10px;
    font-size: 12px;
}}
QPlainTextEdit#aiComposer {{
    background: transparent;
    color: {_CHAT_TEXT};
    border: none;
    border-radius: 0;
    padding: 6px 8px;
    selection-background-color: #E8D7CC;
    font-family: "Segoe UI Variable Text", "Microsoft YaHei UI", "Segoe UI";
    font-size: 14px;
}}
QPlainTextEdit#aiComposer:focus {{
    border: none;
}}
QPlainTextEdit#aiComposer QScrollBar:vertical {{
    background: transparent;
    width: 9px;
    margin: 2px 0;
    border: none;
}}
QPlainTextEdit#aiComposer QScrollBar::handle:vertical {{
    background: {_CHAT_BORDER_STRONG};
    min-height: 28px;
    margin: 0 2px;
    border-radius: 3px;
}}
QPlainTextEdit#aiComposer QScrollBar::handle:vertical:hover {{
    background: #BDB7AA;
}}
QPlainTextEdit#aiComposer QScrollBar::add-line:vertical,
QPlainTextEdit#aiComposer QScrollBar::sub-line:vertical {{
    height: 0;
    background: transparent;
}}
QPlainTextEdit#aiComposer QScrollBar::add-page:vertical,
QPlainTextEdit#aiComposer QScrollBar::sub-page:vertical {{
    background: transparent;
}}
QPushButton#aiSendButton {{
    background: {_CHAT_TEXT};
    color: #FFFFFF;
    border: none;
    border-radius: 17px;
    min-width: 34px;
    max-width: 34px;
    min-height: 34px;
    max-height: 34px;
    padding: 0;
    font-size: 18px;
    font-weight: 700;
}}
QPushButton#aiSendButton:hover {{
    background: #3B3833;
}}
QPushButton#aiSendButton:pressed {{
    background: #11110F;
}}
QPushButton#aiSendButton:disabled {{
    background: #DAD6CC;
    color: #FFFFFF;
}}
QPushButton#aiStopButton {{
    background: transparent;
    color: #8F3A2A;
    border: 1px solid #E3D0C8;
    border-radius: 14px;
    min-height: 28px;
    padding: 0 10px;
    font-size: 12px;
}}
QPushButton#aiStopButton:hover {{
    background: #F7EFEB;
}}
QLabel#aiComposerHint {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 11px;
}}
QComboBox#aiModelSelector {{
    background: transparent;
    border: none;
    border-radius: 12px;
    color: {_CHAT_TEXT_MUTED};
    min-height: 28px;
    padding: 0 10px 0 10px;
    font-size: 12px;
    font-weight: 500;
    combobox-popup: 0;
}}
QComboBox#aiModelSelector:hover,
QComboBox#aiModelSelector:on {{
    background: {_CHAT_HOVER};
    color: {_CHAT_TEXT};
}}
QComboBox#aiModelSelector::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: center right;
    width: 16px;
    border: none;
}}
QComboBox#aiModelSelector::down-arrow {{
    image: url({_MODEL_ARROW});
    width: 12px;
    height: 8px;
}}
QComboBox#aiModelSelector:disabled {{
    color: {_CHAT_TEXT_MUTED};
}}
QPushButton#aiEffortButton {{
    background: transparent;
    border: none;
    border-radius: 12px;
    color: {_CHAT_TEXT_MUTED};
    min-height: 28px;
    padding: 0 8px;
    font-size: 12px;
}}
QPushButton#aiEffortButton:hover {{
    background: {_CHAT_HOVER};
    color: {_CHAT_TEXT};
}}
QPushButton#aiEffortButton:disabled {{
    color: {_CHAT_TEXT_MUTED};
}}
QLabel#aiSessionSettingLabel {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 11px;
}}
QComboBox#aiSessionSettingCombo {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 12px;
    color: {_CHAT_TEXT_MUTED};
    min-height: 28px;
    padding: 0 20px 0 8px;
    font-size: 12px;
    font-weight: 500;
}}
QComboBox#aiSessionSettingCombo:hover {{
    border-color: transparent;
    background: {_CHAT_HOVER};
    color: {_CHAT_TEXT};
}}
QComboBox#aiSessionSettingCombo:disabled {{
    color: {_CHAT_TEXT_MUTED};
    background: #F3F1EB;
}}
QLineEdit#aiSessionFolderPath {{
    background: transparent;
    border: none;
    color: {_CHAT_TEXT_SECONDARY};
    font-size: 12px;
    font-weight: 500;
    padding: 0 2px;
}}
QPushButton#aiSessionFolderButton {{
    background: transparent;
    border: none;
    border-radius: 10px;
    color: {_CHAT_TEXT_MUTED};
    min-height: 24px;
    padding: 0 7px;
    font-size: 12px;
}}
QPushButton#aiSessionFolderButton:hover {{
    color: {_CHAT_TEXT};
    background: {_CHAT_HOVER};
}}
QFrame#dshChoicePopup {{
    background: #FFFFFF;
    border: 1px solid {_CHAT_BORDER_STRONG};
    border-radius: 10px;
}}
QLabel#dshChoiceTitle {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 11px;
    font-weight: 600;
    padding: 4px 8px 2px 8px;
}}
QPushButton#dshChoiceRow {{
    background: transparent;
    border: none;
    border-radius: 7px;
    text-align: left;
}}
QPushButton#dshChoiceRow:hover {{
    background: #F7F5EF;
}}
QPushButton#dshChoiceRow[selected="true"] {{
    background: #F1EEE6;
}}
QLabel#dshChoiceLabel {{
    color: {_CHAT_TEXT};
    font-size: 13px;
    font-weight: 500;
}}
QLabel#dshChoiceDescription {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 11px;
}}
QFrame#dshSlashPopup {{
    background: #FFFFFF;
    border: 1px solid {_CHAT_BORDER_STRONG};
    border-radius: 10px;
}}
QLabel#dshSlashCategory {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 11px;
    font-weight: 600;
    padding: 7px 9px 3px 9px;
}}
QPushButton#dshSlashRow {{
    background: transparent;
    border: none;
    border-radius: 7px;
    text-align: left;
}}
QPushButton#dshSlashRow:hover {{
    background: #F7F5EF;
}}
QLabel#dshSlashTitle {{
    color: {_CHAT_TEXT};
    font-size: 13px;
    font-weight: 500;
}}
QLabel#dshSlashAlias {{
    color: {_CHAT_TEXT_MUTED};
    font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI";
    font-size: 12px;
}}
QLabel#dshSlashDescription {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 12px;
}}
QLabel#dshSlashEmpty {{
    color: {_CHAT_TEXT_MUTED};
    font-size: 12px;
    padding: 16px;
}}
"""


class ChatInput(QPlainTextEdit):
    submitted = Signal()
    files_dropped = Signal(list)
    image_pasted = Signal(object)

    _MIN_HEIGHT = 44
    _MAX_HEIGHT = 260

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._adjusting_height = False
        self.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.textChanged.connect(self._sync_editor_height)
        self.setFixedHeight(self._MIN_HEIGHT)

    def _sync_editor_height(self):
        if self._adjusting_height:
            return
        document = self.document()
        layout = document.documentLayout()
        line_spacing = max(1, self.fontMetrics().lineSpacing())
        content_height = 0.0
        block = document.begin()
        while block.isValid():
            content_height += layout.blockBoundingRect(block).height()
            block = block.next()
        # QPlainTextDocumentLayout.documentSize() 在部分 PySide6 版本中
        # 返回的是行数而不是像素高度，这里按每个文本块的实际包围盒高度计算。
        if content_height <= 1:
            content_height = (
                max(1, document.blockCount()) * line_spacing)
        content_height = max(line_spacing, content_height)
        # 文档边距上下各 4px，加上 QSS 的上下内边距 6px + 6px。
        target = max(
            self._MIN_HEIGHT,
            min(
                self._MAX_HEIGHT,
                int(content_height + 0.999) + 20,
            ),
        )
        if self.height() == target:
            self.updateGeometry()
            return
        self._adjusting_height = True
        try:
            self.setFixedHeight(target)
            self.updateGeometry()
            self._invalidate_parent_layouts()
        finally:
            self._adjusting_height = False

    def _invalidate_parent_layouts(self):
        """输入框高度变化后立即让外层输入区重新计算布局。"""
        parents = []
        parent = self.parentWidget()
        while parent is not None:
            parents.append(parent)
            parent = parent.parentWidget()
        for widget in parents:
            layout = widget.layout()
            if layout is not None:
                layout.invalidate()
            widget.updateGeometry()
        for widget in parents:
            layout = widget.layout()
            if layout is not None:
                layout.activate()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._sync_editor_height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._adjusting_height:
            QTimer.singleShot(0, self._sync_editor_height)

    @staticmethod
    def _local_files(event):
        mime = event.mimeData()
        if not mime.hasUrls():
            return []
        return [
            url.toLocalFile()
            for url in mime.urls()
            if url.isLocalFile()
        ]

    def dragEnterEvent(self, event):
        if self._local_files(event):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        paths = self._local_files(event)
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def canInsertFromMimeData(self, source):
        if source.hasImage() or source.hasUrls():
            return True
        return super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        if source.hasImage():
            image = source.imageData()
            if image is not None and not image.isNull():
                self.image_pasted.emit(image)
                return
        if source.hasUrls():
            paths = [
                url.toLocalFile()
                for url in source.urls()
                if url.isLocalFile()
            ]
            if paths:
                self.files_dropped.emit(paths)
                return
        super().insertFromMimeData(source)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                self.submitted.emit()
                event.accept()
                return
        super().keyPressEvent(event)


class ToggleSwitch(QCheckBox):
    """暖纸色圆角开关，带悬停反馈和滑块过渡动画。"""

    _WIDTH = 44
    _HEIGHT = 26

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(self._WIDTH, self._HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setAccessibleName("开关")
        self._thumb_progress = 1.0 if self.isChecked() else 0.0
        self._thumb_animation = QPropertyAnimation(
            self, b"thumb_progress", self)
        self._thumb_animation.setDuration(150)
        self._thumb_animation.setEasingCurve(
            QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate_thumb)

    def _get_thumb_progress(self):
        return self._thumb_progress

    def _set_thumb_progress(self, value):
        self._thumb_progress = float(value)
        self.update()

    thumb_progress = Property(
        float, _get_thumb_progress, _set_thumb_progress)

    def _animate_thumb(self, checked):
        target = 1.0 if checked else 0.0
        if not self.isVisible():
            self._thumb_animation.stop()
            self._set_thumb_progress(target)
            return
        self._thumb_animation.stop()
        self._thumb_animation.setStartValue(self._thumb_progress)
        self._thumb_animation.setEndValue(target)
        self._thumb_animation.start()

    def hitButton(self, pos):
        # QCheckBox 默认只把指示器/文字区域当作点击区；这里让整个开关都能点。
        return self.rect().contains(pos)

    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (
                QEvent.Type.EnabledChange,
                QEvent.Type.PaletteChange):
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(
            QPainter.RenderHint.Antialiasing, True)
        enabled = self.isEnabled()
        checked = self.isChecked()
        hovered = enabled and self.underMouse()
        if not enabled:
            if checked:
                track_fill = QColor("#D9B5A4")
                track_border = QColor("#D1AB99")
            else:
                track_fill = QColor("#EFECE5")
                track_border = QColor("#E6E2D9")
        elif checked:
            track_fill = QColor(
                "#BE6038" if hovered else "#B4572F")
            track_border = QColor("#A94E28")
        else:
            track_fill = QColor(
                "#DED9CE" if hovered else "#E7E3DA")
            track_border = QColor(
                "#CFC8BA" if hovered else "#DDD8CE")

        track_rect = QRectF(1.0, 2.0, 42.0, 22.0)
        painter.setBrush(track_fill)
        painter.setPen(QPen(track_border, 1.0))
        painter.drawRoundedRect(track_rect, 11.0, 11.0)

        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(180, 87, 47, 90), 1.2))
            painter.drawRoundedRect(
                track_rect.adjusted(-0.5, -0.5, 0.5, 0.5),
                11.5, 11.5)

        knob_size = 18.0
        knob_y = 4.0
        knob_x = 3.0 + 20.0 * self._thumb_progress
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(20, 18, 15, 24))
        painter.drawEllipse(QRectF(
            knob_x, knob_y + 1.0, knob_size, knob_size))
        painter.setPen(QPen(QColor(24, 22, 18, 28), 1.0))
        painter.setBrush(QColor(
            "#FFFFFF" if enabled else "#FAF9F6"))
        painter.drawEllipse(
            QRectF(knob_x, knob_y, knob_size, knob_size))


class ProfileIconButton(QPushButton):
    """模型配置的圆形图标按钮：新建/删除。"""

    def __init__(self, kind="add", parent=None):
        super().__init__(parent)
        self._kind = "remove" if kind == "remove" else "add"
        self.setFixedSize(36, 36)
        self.setAutoDefault(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setAccessibleName(
            "删除模型配置" if self._kind == "remove"
            else "新建模型配置")

    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(
            QPainter.RenderHint.Antialiasing, True)
        enabled = self.isEnabled()
        hovered = enabled and self.underMouse()
        pressed = enabled and self.isDown()
        if not enabled:
            fill = "#FAF9F6"
            border = "#ECE8DF"
            icon = "#C9C3B7"
        elif self._kind == "remove":
            if pressed:
                fill = "#F5E7E2"
                border = "#DDB8AD"
                icon = "#9B1C13"
            elif hovered:
                fill = "#FBF3F0"
                border = "#E8C5C0"
                icon = "#B42318"
            else:
                fill = "#F7F5EF"
                border = "#E5E1D8"
                icon = "#5D5A54"
        elif pressed:
            fill = "#ECE8DF"
            border = "#C9C3B7"
            icon = "#242321"
        elif hovered:
            fill = "#FFFFFF"
            border = "#D5D0C5"
            icon = "#242321"
        else:
            fill = "#F7F5EF"
            border = "#E5E1D8"
            icon = "#5D5A54"

        circle_size = min(self.width(), self.height()) - 1.0
        circle = QRectF(
            (self.width() - circle_size) / 2.0,
            (self.height() - circle_size) / 2.0,
            circle_size,
            circle_size,
        )
        painter.setBrush(QColor(fill))
        painter.setPen(QPen(QColor(border), 1.0))
        painter.drawEllipse(circle)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(180, 87, 47, 90), 1.2))
            painter.drawEllipse(circle.adjusted(2.0, 2.0, -2.0, -2.0))

        pen = QPen(
            QColor(icon), 1.8, Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        center_x = self.width() / 2.0
        center_y = self.height() / 2.0
        half = 5.0
        painter.drawLine(
            QPointF(center_x - half, center_y),
            QPointF(center_x + half, center_y),
        )
        if self._kind == "add":
            painter.drawLine(
                QPointF(center_x, center_y - half),
                QPointF(center_x, center_y + half),
            )


class SendArrowButton(QPushButton):
    """带正常/悬停/按下/禁用四态箭头的发送按钮。"""

    _STATE_FILES = {
        "normal": "ai_send_normal.svg",
        "hover": "ai_send_hover.svg",
        "pressed": "ai_send_pressed.svg",
        "disabled": "ai_send_disabled.svg",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pressed_state = False
        self._hovered = False
        self._icon_state = ""
        self.setIconSize(QSize(18, 18))
        assets_dir = _find_assets_dir()
        self._state_icons = {}
        for state, filename in self._STATE_FILES.items():
            path = os.path.join(assets_dir, filename)
            icon = QIcon(path)
            for mode in (
                    QIcon.Mode.Normal,
                    QIcon.Mode.Active,
                    QIcon.Mode.Disabled,
                    QIcon.Mode.Selected):
                icon.addFile(path, QSize(), mode, QIcon.State.Off)
            self._state_icons[state] = icon
        self._sync_icon()

    def _state_key(self):
        if not self.isEnabled():
            return "disabled"
        if self._pressed_state or self.isDown():
            return "pressed"
        if self._hovered:
            return "hover"
        return "normal"

    def _sync_icon(self):
        state = self._state_key()
        if state != self._icon_state:
            self.setIcon(self._state_icons[state])
            self._icon_state = state

    def enterEvent(self, event):
        self._hovered = True
        super().enterEvent(event)
        self._sync_icon()

    def leaveEvent(self, event):
        self._hovered = False
        super().leaveEvent(event)
        self._sync_icon()

    def mousePressEvent(self, event):
        self._pressed_state = True
        super().mousePressEvent(event)
        self._sync_icon()

    def mouseReleaseEvent(self, event):
        self._pressed_state = False
        super().mouseReleaseEvent(event)
        self._sync_icon()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange:
            self._sync_icon()


def _paint_choice_check(painter, cx, cy):
    pen = QPen(QColor(_CHAT_ACCENT), 1.8)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    check = QPainterPath()
    check.moveTo(cx - 4.5, cy)
    check.lineTo(cx - 1.0, cy + 3.5)
    check.lineTo(cx + 5.0, cy - 4.0)
    painter.drawPath(check)


class SelectionCheck(QWidget):
    """自绘统一选中勾，供弹出选择菜单复用。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._checked = False
        self.setObjectName("dshChoiceCheck")
        self.setFixedWidth(16)
        self.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Expanding,
        )

    def setChecked(self, checked):
        checked = bool(checked)
        if self._checked == checked:
            return
        self._checked = checked
        self.update()

    def isChecked(self):
        return self._checked

    def paintEvent(self, event):
        if not self._checked:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        _paint_choice_check(
            painter,
            self.width() / 2,
            self.height() / 2 + 0.5,
        )
        painter.end()


class ModelSelectorItemDelegate(QStyledItemDelegate):
    """模型下拉项：暖纸色圆角高亮、分组标题与选中勾。"""

    def __init__(self, combo, parent=None):
        super().__init__(parent)
        self._combo = combo

    def sizeHint(self, option, index):
        if index.data(_MODEL_HEADER_ROLE):
            return QSize(0, 34)
        return QSize(0, 36)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = option.rect
        if index.data(_MODEL_HEADER_ROLE):
            font = QFont(option.font)
            font.setPixelSize(11)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(QColor("#8C877D"))
            painter.drawText(
                rect.adjusted(12, 8, -12, -3),
                Qt.AlignmentFlag.AlignVCenter
                | Qt.AlignmentFlag.AlignLeft,
                str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
            )
            painter.restore()
            return
        selected = bool(
            option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(
            option.state & QStyle.StateFlag.State_MouseOver)
        is_current = (
            self._combo.currentIndex() >= 0
            and index.row() == self._combo.currentIndex()
        )
        row = rect.adjusted(4, 2, -4, -2)
        if selected or hovered:
            path = QPainterPath()
            path.addRoundedRect(QRectF(row), 8, 8)
            painter.fillPath(
                path,
                QColor("#F1EEE6" if selected else "#F7F5EF"),
            )
        elif is_current:
            path = QPainterPath()
            path.addRoundedRect(QRectF(row), 8, 8)
            painter.fillPath(path, QColor("#F7F5EF"))
        font = QFont(option.font)
        font.setPixelSize(13)
        font.setWeight(
            QFont.Weight.Medium
            if is_current else QFont.Weight.Normal
        )
        painter.setFont(font)
        foreground = index.data(Qt.ItemDataRole.ForegroundRole)
        if is_current or foreground is None:
            color = QColor(_CHAT_TEXT)
        elif isinstance(foreground, QColor):
            color = QColor(foreground)
        elif hasattr(foreground, "color"):
            color = QColor(foreground.color())
        else:
            color = QColor(_CHAT_TEXT)
        painter.setPen(color)
        text_rect = row.adjusted(12, 0, -34, 0)
        text = painter.fontMetrics().elidedText(
            str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
            Qt.TextElideMode.ElideRight,
            max(0, text_rect.width()),
        )
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            text,
        )
        if is_current:
            _paint_choice_check(
                painter,
                row.right() - 17,
                row.center().y() + 0.5,
            )
        painter.restore()


class AdaptiveComboBox(QComboBox):
    """模型选择框：收起态贴合文本，弹出列表按最长条目自适应宽度。"""

    _POPUP_EXTRA_WIDTH = 72
    _COLLAPSED_EXTRA_WIDTH = 38

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents)
        view = self.view()
        view.setObjectName("aiModelListView")
        view.setVerticalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel)
        view.setMouseTracking(True)
        view.viewport().setAttribute(
            Qt.WidgetAttribute.WA_Hover, True)
        view.setStyleSheet(_MODEL_POPUP_VIEW_STYLE)
        view.setItemDelegate(
            ModelSelectorItemDelegate(self, view))
        self._configure_popup_container(view.window())
        self.currentTextChanged.connect(self.updateGeometry)

    def _configure_popup_container(self, popup):
        if popup is None or popup is self:
            return
        # 必须在首次显示前设置无边框/无阴影/透明，否则 Windows 上会残留
        # 原生方形阴影和黑色圆角杂边。
        popup.setObjectName("aiModelPopupContainer")
        popup.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint)
        popup.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True)
        popup.setAttribute(
            Qt.WidgetAttribute.WA_NoSystemBackground, True)
        popup.setStyleSheet(
            "QFrame#aiModelPopupContainer {"
            " background: transparent; border: none; }"
        )

    def _display_text(self):
        if self.currentIndex() >= 0:
            return self.currentText()
        return self.placeholderText()

    def _collapsed_width(self):
        text = self._display_text()
        width = self.fontMetrics().horizontalAdvance(text)
        width += self._COLLAPSED_EXTRA_WIDTH
        width = max(width, 64)
        max_width = self.maximumWidth()
        if 0 < max_width < 16777215:
            width = min(width, max_width)
        return int(width)

    def _scroll_current_to_top(self):
        row = self.currentIndex()
        if row < 0:
            return
        index = self.model().index(row, 0)
        if not index.isValid():
            return
        self.view().scrollTo(
            index, QAbstractItemView.ScrollHint.PositionAtTop)

    def sizeHint(self):
        base = super().sizeHint()
        return QSize(self._collapsed_width(), base.height())

    def minimumSizeHint(self):
        base = super().minimumSizeHint()
        return QSize(
            min(64, self._collapsed_width()),
            base.height(),
        )

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.FontChange,
            QEvent.Type.StyleChange,
            QEvent.Type.Polish,
        ):
            self.updateGeometry()

    def _popup_width(self):
        model = self.model()
        default_font = QFont(self.view().font())
        width = 0
        for row in range(self.count()):
            item = model.item(row) if model is not None else None
            is_header = bool(
                item.data(_MODEL_HEADER_ROLE)
                if item is not None else False)
            if is_header:
                metrics_font = QFont(default_font)
                metrics_font.setPixelSize(11)
                metrics_font.setWeight(QFont.Weight.DemiBold)
            else:
                metrics_font = QFont(
                    item.font() if item is not None else default_font)
                metrics_font.setPixelSize(13)
            metrics = QFontMetrics(metrics_font)
            width = max(
                width,
                metrics.horizontalAdvance(self.itemText(row)),
            )
        width += self._POPUP_EXTRA_WIDTH
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            width = min(
                width,
                screen.availableGeometry().width() - 40,
            )
        return max(width, self.width())

    def showPopup(self):
        width = self._popup_width()
        view = self.view()
        popup = view.window()
        if (
            popup is not None
            and not popup.testAttribute(
                Qt.WidgetAttribute.WA_TranslucentBackground)
        ):
            self._configure_popup_container(popup)
        view.doItemsLayout()
        # 视图首次显示前重新应用样式，避免 Qt 按旧行高裁掉最后一行。
        view.setStyleSheet(_MODEL_POPUP_VIEW_STYLE)
        view.setMinimumWidth(width)
        super().showPopup()
        popup = view.window()
        if popup is not None:
            popup.setMinimumWidth(width)
            if popup.width() < width:
                popup.resize(width, popup.height())
        self._scroll_current_to_top()


class AgentChoiceComboBox(QComboBox):
    """视觉上作为 DSH 胶囊按钮，弹出选择交给页面自绘菜单。"""

    popup_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def showPopup(self):
        self.popup_requested.emit()

    def wheelEvent(self, event):
        # 避免滚动对话时误改模式或权限。
        event.ignore()


class DshChoicePopup(QFrame):
    choice_selected = Signal(str)
    WIDTH = 280

    def __init__(self, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(self.WIDTH)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._card = QFrame()
        self._card.setObjectName("dshChoicePopup")
        outer.addWidget(self._card)
        self._layout = QVBoxLayout(self._card)
        self._layout.setContentsMargins(4, 4, 4, 4)
        self._layout.setSpacing(2)

    def _clear_rows(self):
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def set_choices(self, choices, current_key, title=""):
        self._clear_rows()
        if title:
            title_label = QLabel(title)
            title_label.setObjectName("dshChoiceTitle")
            self._layout.addWidget(title_label)
        for choice in choices or []:
            key = str(choice.get("key") or "")
            button = QPushButton()
            button.setObjectName("dshChoiceRow")
            button.setProperty("selected", key == str(current_key or ""))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setMinimumHeight(
                54 if choice.get("description") else 36)
            row = QHBoxLayout(button)
            row.setContentsMargins(8, 4, 8, 4)
            row.setSpacing(7)
            icon_label = QLabel()
            icon_label.setObjectName("dshChoiceIcon")
            icon_label.setFixedSize(18, 18)
            icon_label.setPixmap(_dsh_icon_pixmap(
                choice.get("icon") or "shield", 16))
            row.addWidget(icon_label)
            text_col = QVBoxLayout()
            text_col.setContentsMargins(0, 0, 0, 0)
            text_col.setSpacing(0)
            label = QLabel(str(choice.get("label") or key))
            label.setObjectName("dshChoiceLabel")
            text_col.addWidget(label)
            description = str(choice.get("description") or "")
            desc_label = None
            if description:
                desc_label = QLabel(description)
                desc_label.setObjectName("dshChoiceDescription")
                desc_label.setWordWrap(True)
                text_col.addWidget(desc_label)
            row.addLayout(text_col, 1)
            check = SelectionCheck()
            check.setChecked(key == str(current_key or ""))
            row.addWidget(check)
            for child in button.findChildren(
                    QLabel, options=Qt.FindChildOption.FindDirectChildrenOnly):
                child.setAttribute(
                    Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            label.ensurePolished()
            text_width = max(
                120,
                self.WIDTH - 10 - 16 - 18 - 16 - 14,
            )
            title_height = max(
                label.sizeHint().height(),
                label.fontMetrics().height(),
            )
            if desc_label is not None:
                desc_label.ensurePolished()
                desc_label.setFixedWidth(text_width)
                desc_height = desc_label.heightForWidth(text_width)
                if desc_height <= 0:
                    desc_height = desc_label.fontMetrics().height()
                desc_height = max(
                    desc_height + 2,
                    desc_label.fontMetrics().height(),
                )
                desc_label.setFixedHeight(desc_height)
                button.setFixedHeight(max(
                    54,
                    8 + title_height + desc_height,
                ))
            else:
                button.setMinimumHeight(36)
            button.clicked.connect(
                lambda checked=False, value=key: self._choose(value))
            self._layout.addWidget(button)
        card_height = max(
            self._layout.sizeHint().height(),
            self._layout.totalHeightForWidth(self.WIDTH),
        )
        self._card.setFixedHeight(card_height)
        self.setFixedHeight(card_height)

    def _choose(self, key):
        self.hide()
        self.choice_selected.emit(str(key or ""))

    def show_near(self, anchor, align_right=False):
        anchor_left = (
            anchor.width() - self.width()
            if align_right else 0
        )
        point = anchor.mapToGlobal(QPoint(
            anchor_left,
            -self.height() - 8,
        ))
        screen = anchor.screen() or QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            point.setX(max(
                available.left(),
                min(point.x(), available.right() - self.width()),
            ))
            point.setY(max(
                available.top(),
                min(point.y(), available.bottom() - self.height()),
            ))
        self.move(point)
        self.show()
        self.raise_()


class DshSlashPopup(QFrame):
    command_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumWidth(312)
        self.setMaximumWidth(712)
        self.setMaximumHeight(480)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._card = QFrame()
        self._card.setObjectName("dshSlashPopup")
        self._card.setMaximumHeight(480)
        outer.addWidget(self._card)
        self._layout = QVBoxLayout(self._card)
        self._layout.setContentsMargins(5, 5, 5, 5)
        self._layout.setSpacing(2)
        self._query = ""
        self._has_matches = False
        self._extra_commands = []
        self.hide()
        self.refresh("")

    def set_extra_commands(self, commands):
        self._extra_commands = [
            dict(command) for command in (commands or [])
            if isinstance(command, dict)
        ]
        self.refresh(self._query)

    def _clear_rows(self):
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    @staticmethod
    def _matches(command, query):
        if not query:
            return True
        haystack = " ".join((
            str(command.get("key") or ""),
            str(command.get("title") or ""),
            str(command.get("alias") or ""),
            str(command.get("description") or ""),
        )).lower()
        return str(query).lower() in haystack

    def refresh(self, query):
        query = str(query or "").strip()
        self._query = query
        self._clear_rows()
        last_category = ""
        self._has_matches = False
        for command in tuple(_DSH_SLASH_COMMANDS) + tuple(
                self._extra_commands):
            if not self._matches(command, query):
                continue
            category = str(command.get("category") or "")
            if category != last_category:
                category_label = QLabel(category)
                category_label.setObjectName("dshSlashCategory")
                self._layout.addWidget(category_label)
                last_category = category
            self._has_matches = True
            button = QPushButton()
            button.setObjectName("dshSlashRow")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setMinimumHeight(38)
            row = QHBoxLayout(button)
            row.setContentsMargins(8, 3, 10, 3)
            row.setSpacing(8)
            icon_label = QLabel()
            icon_label.setObjectName("dshSlashIcon")
            icon_label.setFixedSize(18, 18)
            icon_label.setPixmap(_dsh_icon_pixmap(
                command.get("icon") or "plan", 16))
            row.addWidget(icon_label)
            title = QLabel(str(command.get("title") or ""))
            title.setObjectName("dshSlashTitle")
            title.setMinimumWidth(54)
            row.addWidget(title)
            alias = QLabel(str(command.get("alias") or ""))
            alias.setObjectName("dshSlashAlias")
            alias.setMinimumWidth(66)
            row.addWidget(alias)
            row.addStretch(1)
            description = QLabel(str(command.get("description") or ""))
            description.setObjectName("dshSlashDescription")
            description.setAlignment(
                Qt.AlignmentFlag.AlignRight
                | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(description)
            for child in button.findChildren(
                    QLabel, options=Qt.FindChildOption.FindDirectChildrenOnly):
                child.setAttribute(
                    Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            key = str(command.get("key") or "")
            button.clicked.connect(
                lambda checked=False, value=key: self._choose(value))
            self._layout.addWidget(button)
        if not self._has_matches:
            empty = QLabel("没有匹配的指令")
            empty.setObjectName("dshSlashEmpty")
            self._layout.addWidget(empty)
        self.resize(
            self.width(),
            min(480, self._layout.sizeHint().height()),
        )

    def has_matches(self):
        return self._has_matches

    def _choose(self, key):
        self.hide()
        self.command_requested.emit(str(key or ""))

    def show_near(self, anchor):
        if not self._has_matches:
            self.hide()
            return
        parent = self.parentWidget()
        if parent is None:
            return
        anchor_pos = anchor.mapTo(parent, QPoint(0, 0))
        available_width = max(280, parent.width() - 24)
        target_width = min(712, available_width)
        self.setFixedWidth(target_width)
        card_height = min(
            480,
            self._layout.sizeHint().height(),
        )
        self._card.setFixedHeight(card_height)
        self.setFixedHeight(card_height)
        x = anchor_pos.x() + max(0, (anchor.width() - self.width()) // 2)
        x = max(12, min(x, parent.width() - self.width() - 12))
        y = anchor_pos.y() - self.height() - 8
        if y < 12:
            y = anchor_pos.y() + anchor.height() + 8
        self.move(x, max(8, y))
        self.show()
        self.raise_()


def _schedule_plan_card_height_sync(widget):
    parent = widget.parentWidget()
    while parent is not None:
        sync_height = getattr(parent, "_sync_card_height", None)
        if callable(sync_height):
            QTimer.singleShot(0, sync_height)
            return
        parent = parent.parentWidget()


class PlanOptionButton(QPushButton):
    """按实际文本排版高度撑开选项，避免富文本末行被裁切。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._updating_height = False

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_text_height(self.width())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_text_height(event.size().width())

    def _sync_text_height(self, width):
        if self._updating_height:
            return
        layout = self.layout()
        if layout is None or width <= 0:
            return
        self._updating_height = True
        try:
            margins = layout.contentsMargins()
            number = self.findChild(QLabel, "planQuestionNumber")
            arrow = self.findChild(QLabel, "planQuestionArrow")
            fixed_width = sum(
                widget.sizeHint().width()
                for widget in (number, arrow)
                if widget is not None
            )
            text_width = max(
                1,
                width
                - margins.left()
                - margins.right()
                - fixed_width
                - layout.spacing() * 2,
            )
            text_labels = self.findChildren(
                    QLabel,
                    options=Qt.FindChildOption.FindDirectChildrenOnly)
            for label in text_labels:
                if not label.wordWrap():
                    continue
                document = QTextDocument()
                document.setDocumentMargin(4)
                document.setDefaultFont(label.font())
                document.setPlainText(label.text())
                document.setTextWidth(text_width)
                metrics = label.fontMetrics()
                required_text = max(
                    int(document.size().height() + 0.999),
                    label.sizeHint().height(),
                    metrics.height(),
                )
                if label.minimumHeight() != required_text:
                    label.setMinimumHeight(required_text)
                if label.maximumHeight() != required_text:
                    label.setMaximumHeight(required_text)

            layout.invalidate()
            layout.activate()
            text_height = sum(
                label.height()
                for label in text_labels
                if label.wordWrap()
            )
            wrapped_count = sum(
                1 for label in text_labels if label.wordWrap())
            if wrapped_count > 1:
                text_column = getattr(self, "_text_layout", None)
                if text_column is not None:
                    text_height += (
                        text_column.spacing()
                        * (wrapped_count - 1)
                    )
            required = max(
                42,
                margins.top() + margins.bottom() + max(
                    text_height,
                    number.sizeHint().height()
                    if number is not None else 0,
                    arrow.sizeHint().height()
                    if arrow is not None else 0,
                ),
            )
            if self.minimumHeight() == required and (
                    self.maximumHeight() == required):
                return
            self.setFixedHeight(required)
            self.updateGeometry()
            _schedule_plan_card_height_sync(self)
        finally:
            self._updating_height = False


class PlanQuestionTitleLabel(QLabel):
    """按实际换行高度撑开问题标题，避免长审批命令被裁切。"""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self._updating_height = False

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_text_height(self.width())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_text_height(event.size().width())

    def _sync_text_height(self, width):
        if self._updating_height or width <= 0:
            return
        self._updating_height = True
        try:
            document = QTextDocument()
            # QLabel uses a four-pixel internal document margin. Creating the
            # measuring document with the same margin keeps resize passes
            # deterministic instead of feeding fixed heights back into sizeHint.
            document.setDocumentMargin(4)
            document.setDefaultFont(self.font())
            document.setPlainText(self.text())
            document.setTextWidth(width)
            metrics = self.fontMetrics()
            required = max(
                int(document.size().height() + 0.999),
                metrics.height(),
            )
            required += max(4, metrics.leading() + 2)
            if self.minimumHeight() != required:
                self.setMinimumHeight(required)
            if self.maximumHeight() != required:
                self.setMaximumHeight(required)
            self.updateGeometry()
            _schedule_plan_card_height_sync(self)
        finally:
            self._updating_height = False


class PlanQuestionCard(QFrame):
    """Plan 模式的单问题澄清卡。"""

    answer_submitted = Signal(object)

    def __init__(
            self, question, options, *,
            allow_custom=True, allow_skip=True, parent=None):
        super().__init__(parent)
        self.setObjectName("planQuestionCard")
        self.setMaximumWidth(760)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        self._answered = False
        self._syncing_card_height = False
        self._option_buttons = []
        self._question = str(question or "").strip()
        self._options = [
            dict(option) for option in list(options or [])
            if isinstance(option, dict)
        ]

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(2, 0, 0, 2)
        header.setSpacing(8)
        title = PlanQuestionTitleLabel(self._question)
        title.setObjectName("planQuestionTitle")
        title.setWordWrap(True)
        header.addWidget(title, 1)
        self._close_button = QPushButton("×")
        self._close_button.setObjectName("planQuestionClose")
        self._close_button.setToolTip("跳过这个问题")
        self._close_button.setAccessibleName("关闭问题")
        self._close_button.setCursor(
            Qt.CursorShape.PointingHandCursor)
        self._close_button.clicked.connect(self._choose_skip)
        header.addWidget(
            self._close_button, 0,
            Qt.AlignmentFlag.AlignTop
            | Qt.AlignmentFlag.AlignRight)
        root.addLayout(header)

        for index, option in enumerate(self._options, 1):
            button = PlanOptionButton()
            button.setObjectName("planQuestionOption")
            button.setProperty(
                "recommended", bool(option.get("recommended")))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Minimum,
            )
            button.setMinimumHeight(42)
            row = QHBoxLayout(button)
            row.setContentsMargins(9, 7, 10, 7)
            row.setSpacing(9)
            row.setSizeConstraint(
                QLayout.SizeConstraint.SetNoConstraint)

            number = QLabel(str(index))
            number.setObjectName("planQuestionNumber")
            number.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row.addWidget(
                number, 0,
                Qt.AlignmentFlag.AlignTop)

            text_col = QVBoxLayout()
            text_col.setContentsMargins(0, 0, 0, 0)
            text_col.setSpacing(2)
            button._text_layout = text_col
            option_title = QLabel(str(option.get("label") or ""))
            option_title.setObjectName("planQuestionOptionTitle")
            option_title.setWordWrap(True)
            text_col.addWidget(option_title)
            description = str(option.get("description") or "").strip()
            if description:
                description_label = QLabel(description)
                description_label.setObjectName(
                    "planQuestionOptionDescription")
                description_label.setWordWrap(True)
                text_col.addWidget(description_label)
            row.addLayout(text_col, 1)

            arrow = QLabel(
                "→" if option.get("recommended") else "")
            arrow.setObjectName("planQuestionArrow")
            arrow.setAlignment(
                Qt.AlignmentFlag.AlignRight
                | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(arrow)
            for child in button.findChildren(
                    QLabel,
                    options=Qt.FindChildOption.FindDirectChildrenOnly):
                child.setAttribute(
                    Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                    True)
            button.clicked.connect(
                lambda checked=False, value=index:
                self._choose_option(value))
            root.addWidget(button)
            self._option_buttons.append(button)

        self._custom_input = None
        if allow_custom:
            divider = QFrame()
            divider.setObjectName("planQuestionDivider")
            root.addSpacing(2)
            root.addWidget(divider)
            self._custom_input = QLineEdit()
            self._custom_input.setObjectName("planQuestionCustom")
            self._custom_input.setPlaceholderText(
                "否，并告诉安小护应该如何做得不同…")
            self._custom_input.setToolTip("输入回答后按 Enter 提交")
            self._custom_input.returnPressed.connect(
                self._submit_custom)
            root.addWidget(self._custom_input)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 1, 0, 0)
        footer.setSpacing(8)
        self._status = QLabel()
        self._status.setObjectName("planQuestionStatus")
        self._status.hide()
        footer.addWidget(self._status, 1)
        footer.addStretch(1)
        self._skip_button = QPushButton("跳过")
        self._skip_button.setObjectName("planQuestionSkip")
        self._skip_button.setCursor(
            Qt.CursorShape.PointingHandCursor)
        self._skip_button.clicked.connect(self._choose_skip)
        self._skip_button.setVisible(bool(allow_skip))
        footer.addWidget(self._skip_button)
        root.addLayout(footer)
        self._close_button.setVisible(bool(allow_skip))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_card_height(event.size().width())

    def _sync_card_height(self, width=None):
        if self._syncing_card_height:
            return
        available_width = int(width or self.width())
        layout = self.layout()
        if layout is None or available_width <= 0:
            return
        self._syncing_card_height = True
        try:
            layout.invalidate()
            layout.activate()
            required = max(
                layout.sizeHint().height(),
                layout.heightForWidth(available_width),
            )
            if required > 0 and self.height() != required:
                self.setFixedHeight(required)
        finally:
            self._syncing_card_height = False

    def _choose_option(self, index):
        if self._answered or not 1 <= index <= len(self._options):
            return
        option = self._options[index - 1]
        self._finish_answer({
            "kind": "option",
            "index": index,
            "label": str(option.get("label") or ""),
            "recommended": bool(option.get("recommended")),
        }, str(option.get("label") or ""), index - 1)

    def _submit_custom(self):
        if self._answered or self._custom_input is None:
            return
        text = self._custom_input.text().strip()
        if not text:
            return
        if len(text) > 4000:
            text = text[:4000]
            self._custom_input.setText(text)
        self._finish_answer({
            "kind": "custom",
            "text": text,
        }, text)

    def _choose_skip(self):
        if self._answered:
            return
        self._finish_answer({"kind": "skip"}, "跳过")

    def _finish_answer(self, answer, display_text, selected_index=None):
        if self._answered:
            return
        self._answered = True
        for index, button in enumerate(self._option_buttons):
            button.setEnabled(False)
            button.setProperty("recommended", False)
            button.setProperty(
                "answered", index == selected_index)
            arrow = button.findChild(QLabel, "planQuestionArrow")
            if arrow is not None:
                arrow.clear()
            button.style().unpolish(button)
            button.style().polish(button)
            button.setCursor(Qt.CursorShape.ArrowCursor)
        if self._custom_input is not None:
            self._custom_input.setEnabled(False)
        self._close_button.hide()
        self._skip_button.hide()
        text = str(display_text or "").strip()
        if text and len(text) > 72:
            text = text[:72] + "…"
        self._status.setText(
            "已选择：{}，正在继续…".format(text)
            if text and answer.get("kind") != "skip"
            else "已跳过，正在继续…"
        )
        self._status.show()
        self.answer_submitted.emit(dict(answer))

    def mark_cancelled(self):
        if self._answered:
            return
        self._answered = True
        for button in self._option_buttons:
            button.setEnabled(False)
            button.setCursor(Qt.CursorShape.ArrowCursor)
        if self._custom_input is not None:
            self._custom_input.setEnabled(False)
        self._close_button.hide()
        self._skip_button.hide()
        self._status.setText("任务已停止")
        self._status.show()


class PlanQuestionChevron(QWidget):
    """用几何折线绘制抽屉箭头，避免字体基线造成光学偏移。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("planQuestionSummaryArrow")
        self.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFixedSize(14, 18)
        self._expanded = True

    def set_expanded(self, expanded):
        expanded = bool(expanded)
        if self._expanded == expanded:
            return
        self._expanded = expanded
        self.update()

    def paintEvent(self, event):
        del event
        painter = QPainter(self)
        painter.setRenderHint(
            QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor("#8B877E"))
        pen.setWidthF(1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath()
        if self._expanded:
            path.moveTo(4.0, 7.5)
            path.lineTo(7.0, 10.5)
            path.lineTo(10.0, 7.5)
        else:
            path.moveTo(5.5, 6.0)
            path.lineTo(8.5, 9.0)
            path.lineTo(5.5, 12.0)
        painter.drawPath(path)


class PlanQuestionSummary(QFrame):
    """已回答问题的紧凑抽屉，仅展开问题与最终回答。"""

    toggled = Signal(bool)

    def __init__(
            self, question, answer_text, *,
            answer_kind="option", summary_title="已询问 1 个问题",
            summary_icon="?", parent=None):
        super().__init__(parent)
        self.setObjectName("planQuestionSummary")
        self.setMaximumWidth(760)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        self._expanded = True
        self._question = str(question or "").strip()
        self._answer_text = str(answer_text or "").strip() or "跳过"
        self._answer_kind = str(answer_kind or "option")

        root = QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(2)

        self._toggle = QPushButton()
        self._toggle.setObjectName("planQuestionSummaryToggle")
        self._toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle.setAccessibleName("展开或收起已回答的问题")
        toggle_layout = QHBoxLayout(self._toggle)
        toggle_layout.setContentsMargins(0, 0, 0, 0)
        toggle_layout.setSpacing(6)

        icon = QLabel(str(summary_icon or "?"))
        icon.setObjectName("planQuestionSummaryIcon")
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        toggle_layout.addWidget(icon)

        title = QLabel(str(
            summary_title or "已询问 1 个问题"))
        title.setObjectName("planQuestionSummaryTitle")
        toggle_layout.addWidget(title)

        self._arrow = PlanQuestionChevron()
        toggle_layout.addWidget(self._arrow)
        toggle_layout.addStretch(1)
        for label in (icon, title, self._arrow):
            label.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._toggle.clicked.connect(self.toggle_expanded)
        root.addWidget(self._toggle)

        self._body = QWidget()
        self._body.setObjectName("planQuestionSummaryBody")
        body_layout = QVBoxLayout(self._body)
        body_layout.setContentsMargins(24, 2, 4, 4)
        body_layout.setSpacing(4)

        self._question_label = QLabel(self._question)
        self._question_label.setObjectName(
            "planQuestionSummaryQuestion")
        self._question_label.setWordWrap(True)
        self._question_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        body_layout.addWidget(self._question_label)

        self._answer_label = QLabel(self._answer_text)
        self._answer_label.setObjectName("planQuestionSummaryAnswer")
        self._answer_label.setWordWrap(True)
        self._answer_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        body_layout.addWidget(self._answer_label)
        root.addWidget(self._body)
        self.set_expanded(True, emit_signal=False)

    def set_expanded(self, expanded, *, emit_signal=True):
        expanded = bool(expanded)
        if expanded == self._expanded and emit_signal:
            return
        self._expanded = expanded
        self._body.setVisible(expanded)
        self._arrow.set_expanded(expanded)
        self._toggle.setToolTip(
            "收起问题" if expanded else "展开问题")
        if emit_signal:
            self.toggled.emit(expanded)

    def toggle_expanded(self):
        self.set_expanded(not self._expanded)


class EffortPopup(QFrame):
    effort_changed = Signal(str)

    VALUES = ("low", "medium", "high", "max")

    def __init__(self, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setObjectName("effortPopup")
        self.setFixedWidth(300)
        self.setStyleSheet(f"""
            QFrame#effortPopup {{
                background: #FFFFFF;
                border: 1px solid {_CHAT_BORDER_STRONG};
                border-radius: 10px;
            }}
            QLabel#effortValue {{
                color: {_CHAT_ACCENT};
                font-size: 18px;
                font-weight: 700;
            }}
            QLabel#effortModel {{
                color: {_CHAT_TEXT_SECONDARY};
                font-size: 12px;
            }}
            QLabel#effortHint {{
                color: {_CHAT_TEXT_MUTED};
                font-size: 10px;
            }}
            QSlider::groove:horizontal {{
                height: 8px;
                border-radius: 4px;
                background: #EDE9E0;
            }}
            QSlider::sub-page:horizontal {{
                height: 8px;
                border-radius: 4px;
                background: {_CHAT_ACCENT};
            }}
            QSlider::handle:horizontal {{
                width: 20px;
                height: 20px;
                margin: -6px 0;
                border-radius: 10px;
                background: #FFFFFF;
                border: 2px solid {_CHAT_ACCENT};
            }}
            QSlider {{
                min-height: 28px;
            }}
        """)
        lo = QVBoxLayout(self)
        lo.setContentsMargins(16, 12, 16, 12)
        lo.setSpacing(5)
        self.value_label = QLabel()
        self.value_label.setObjectName("effortValue")
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lo.addWidget(self.value_label)
        self.model_label = QLabel()
        self.model_label.setObjectName("effortModel")
        self.model_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lo.addWidget(self.model_label)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, len(self.VALUES) - 1)
        self.slider.setPageStep(1)
        self.slider.setSingleStep(1)
        self.slider.setFixedHeight(28)
        self.slider.valueChanged.connect(self._on_value_changed)
        lo.addWidget(self.slider)
        hint = QLabel("拖动选择推理强度")
        hint.setObjectName("effortHint")
        hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lo.addWidget(hint)

    def set_state(self, effort, model):
        index = self.VALUES.index(
            effort if effort in self.VALUES else "medium")
        self.slider.blockSignals(True)
        self.slider.setValue(index)
        self.slider.blockSignals(False)
        self.value_label.setText(_EFFORT_LABELS[self.VALUES[index]])
        self.model_label.setText(str(model or "未选择模型"))

    def _on_value_changed(self, index):
        index = max(0, min(len(self.VALUES) - 1, int(index)))
        effort = self.VALUES[index]
        self.value_label.setText(_EFFORT_LABELS[effort])
        self.effort_changed.emit(effort)

    def show_near(self, anchor):
        self.adjustSize()
        point = anchor.mapToGlobal(QPoint(
            anchor.width() // 2 - self.width() // 2,
            -self.height() - 8,
        ))
        screen = anchor.screen() or QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            point.setX(max(
                available.left(),
                min(point.x(), available.right() - self.width()),
            ))
            point.setY(max(
                available.top(),
                min(point.y(), available.bottom() - self.height()),
            ))
        self.move(point)
        self.show()
        self.raise_()


class CollapsibleCodeBlock(QFrame):
    """消息中的代码/结构化文本块，支持复制和折叠。"""

    height_changed = Signal()

    def __init__(self, code, language="", parent=None):
        super().__init__(parent)
        self.setObjectName("aiCodeBlock")
        self.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Minimum,
        )
        self.setMaximumWidth(_ASSISTANT_CODE_BLOCK_MAX_WIDTH)
        self.code = str(code or "")
        language_text = str(language or "").strip()
        if language_text.lower() == "json":
            language_text = "JSON"
        elif language_text:
            language_text = language_text.upper()
        else:
            language_text = "文本"
        self.language = language_text

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.header = QWidget(self)
        self.header.setObjectName("aiCodeBlockHeader")
        header_layout = QHBoxLayout(self.header)
        header_layout.setContentsMargins(10, 4, 5, 4)
        header_layout.setSpacing(4)
        self.language_label = QLabel(language_text, self.header)
        self.language_label.setObjectName("aiCodeBlockLanguage")
        header_layout.addWidget(self.language_label)
        header_layout.addStretch(1)
        self.copy_button = QToolButton(self.header)
        self.copy_button.setObjectName("aiCodeBlockCopy")
        self.copy_button.setText("复制")
        self.copy_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_button.clicked.connect(self.copy_code)
        header_layout.addWidget(self.copy_button)
        self.toggle_button = QToolButton(self.header)
        self.toggle_button.setObjectName("aiCodeBlockToggle")
        self.toggle_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_button.clicked.connect(self.toggle)
        header_layout.addWidget(self.toggle_button)
        layout.addWidget(self.header)

        self.body = QPlainTextEdit(self)
        self.body.setObjectName("aiCodeBlockBody")
        self.body.setReadOnly(True)
        self.body.setPlainText(self.code)
        self.body.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.body.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.body.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        code_font = QFont()
        code_font.setFamilies([
            "Cascadia Mono", "Consolas", "Microsoft YaHei UI"])
        code_font.setStyleHint(QFont.StyleHint.Monospace)
        code_font.setPixelSize(12)
        self.body.setFont(code_font)
        self.body.setTabStopDistance(
            QFontMetrics(code_font).horizontalAdvance(" ") * 4)
        body_lines = max(1, len(self.code.splitlines()))
        body_height = min(
            280,
            max(
                58,
                min(body_lines, 13) * QFontMetrics(code_font).lineSpacing()
                + 30,
            ),
        )
        self.body.setFixedHeight(body_height)
        layout.addWidget(self.body)

        initial_expanded = (
            body_lines <= 8 and len(self.code) <= 900)
        self.expanded = bool(initial_expanded)
        self.body.setVisible(self.expanded)
        self.toggle_button.setText("收起" if self.expanded else "展开")
        self._preferred_code_width = self._measure_preferred_width()

    def _measure_preferred_width(self):
        """按最长代码行取自然宽度，避免短代码被父布局拉满。"""

        metrics = self.body.fontMetrics()
        longest_line = max(
            (
                metrics.horizontalAdvance(line.expandtabs(4))
                for line in (self.code.splitlines() or [""])
            ),
            default=0,
        )
        content_width = longest_line + 38
        return max(
            _ASSISTANT_CODE_BLOCK_MIN_WIDTH,
            min(_ASSISTANT_CODE_BLOCK_MAX_WIDTH, content_width),
        )

    def sizeHint(self):
        hint = super().sizeHint()
        hint.setWidth(self._preferred_code_width)
        return hint

    def set_expanded(self, expanded):
        self.expanded = bool(expanded)
        self.body.setVisible(self.expanded)
        self.toggle_button.setText("收起" if self.expanded else "展开")
        self.updateGeometry()
        self.height_changed.emit()

    def toggle(self):
        self.set_expanded(not self.expanded)

    def copy_code(self):
        QApplication.clipboard().setText(self.code)
        self.copy_button.setText("已复制")
        QTimer.singleShot(1200, self._restore_copy_label)

    def _restore_copy_label(self):
        try:
            self.copy_button.setText("复制")
        except RuntimeError:
            pass


class EditSummaryDialog(QDialog):
    """只读展示一次任务内持久化的文件统一差异。"""

    def __init__(self, summary, artifacts, parent=None):
        super().__init__(parent)
        self.setWindowTitle("查看变更")
        self.resize(920, 640)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        files = list((summary or {}).get("files") or [])
        added = sum(max(0, int(item.get("added") or 0)) for item in files)
        removed = sum(
            max(0, int(item.get("removed") or 0)) for item in files)
        title = QLabel(
            "已编辑 {} 个文件　"
            '<span style="color:#218739;">+{}</span>　'
            '<span style="color:#C53A3A;">-{}</span>'.format(
                len(files), added, removed),
            self,
        )
        title.setTextFormat(Qt.TextFormat.RichText)
        title.setStyleSheet(
            "color:#202124; font-size:14px; font-weight:600;")
        layout.addWidget(title)

        viewer = QTextBrowser(self)
        viewer.setObjectName("aiDiffViewer")
        viewer.setOpenExternalLinks(False)
        viewer.setHtml(self._build_diff_html(artifacts))
        layout.addWidget(viewer, 1)
        close_button = QPushButton("关闭", self)
        close_button.clicked.connect(self.accept)
        layout.addWidget(
            close_button, 0, Qt.AlignmentFlag.AlignRight)

    @staticmethod
    def _build_diff_html(artifacts):
        sections = []
        for artifact in list(artifacts or []):
            metadata = dict(getattr(artifact, "metadata", None) or {})
            if str(getattr(artifact, "kind", "")) != "edited_file":
                continue
            display_path = str(
                metadata.get("display_path")
                or getattr(artifact, "name", "")
                or getattr(artifact, "path", "")
            )
            diff_text = str(metadata.get("diff") or "")
            line_html = []
            for line in diff_text.splitlines():
                escaped = html.escape(line) or " "
                if line.startswith("+") and not line.startswith("+++"):
                    style = (
                        "background:#EAF7EE;color:#176B37;"
                    )
                elif line.startswith("-") and not line.startswith("---"):
                    style = (
                        "background:#FDECEC;color:#A52A2A;"
                    )
                elif line.startswith("@@"):
                    style = "background:#EEF3FB;color:#315A9A;"
                else:
                    style = "color:#40454B;"
                line_html.append(
                    '<span style="{}">{}</span>'.format(
                        style, escaped))
            if not line_html:
                line_html.append(
                    '<span style="color:#777C82;">'
                    "此文件没有可显示的文本差异。</span>")
            sections.append(
                '<div style="margin:0 0 18px 0;">'
                '<div style="font-size:13px;font-weight:600;'
                'color:#202124;margin-bottom:7px;">{}</div>'
                '<pre style="font-family:Consolas,\'Microsoft YaHei UI\';'
                'font-size:12px;line-height:1.55;white-space:pre-wrap;'
                'background:#FFFFFF;border:1px solid #E5E7EA;'
                'border-radius:8px;padding:10px;margin:0;">{}</pre>'
                "</div>".format(
                    html.escape(display_path),
                    "\n".join(line_html),
                )
            )
        if not sections:
            return (
                '<div style="color:#666B71;font-size:13px;">'
                "没有可显示的变更记录。</div>")
        return "".join(sections)


class EditSummaryCard(QFrame):
    """任务完成后的文件编辑摘要，可展开文件列表或查看差异。"""

    view_changes_requested = Signal(object)

    def __init__(self, summary, parent=None):
        super().__init__(parent)
        self.summary = copy.deepcopy(dict(summary or {}))
        self.files = [
            dict(item) for item in self.summary.get("files", [])
            if isinstance(item, dict)
        ]
        self.setObjectName("aiEditSummaryCard")
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Minimum,
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(13, 10, 11, 10)
        layout.setSpacing(0)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(7)
        mark = QLabel("◈", self)
        mark.setObjectName("aiEditSummaryMark")
        header.addWidget(mark)
        self.title_label = QLabel(
            "已编辑 {} 个文件".format(len(self.files)), self)
        self.title_label.setObjectName("aiEditSummaryTitle")
        header.addWidget(self.title_label)
        added = sum(
            max(0, int(item.get("added") or 0)) for item in self.files)
        removed = sum(
            max(0, int(item.get("removed") or 0)) for item in self.files)
        self.stats_label = QLabel(
            '<span style="color:#218739;">+{}</span>'
            '<span style="color:#9AA0A6;"> </span>'
            '<span style="color:#C53A3A;">-{}</span>'.format(
                added, removed),
            self,
        )
        self.stats_label.setObjectName("aiEditSummaryStats")
        self.stats_label.setTextFormat(Qt.TextFormat.RichText)
        header.addWidget(self.stats_label)
        header.addStretch(1)
        self.view_button = QPushButton("查看变更", self)
        self.view_button.setObjectName("aiEditSummaryView")
        self.view_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.view_button.clicked.connect(
            lambda: self.view_changes_requested.emit(
                copy.deepcopy(self.summary)))
        header.addWidget(self.view_button)
        self.chevron_button = QPushButton("⌄", self)
        self.chevron_button.setObjectName("aiEditSummaryChevron")
        self.chevron_button.setCursor(
            Qt.CursorShape.PointingHandCursor)
        self.chevron_button.clicked.connect(self.toggle_files)
        header.addWidget(self.chevron_button)
        layout.addLayout(header)

        self.files_container = QWidget(self)
        self.files_container.setObjectName("aiEditSummaryFiles")
        files_layout = QVBoxLayout(self.files_container)
        files_layout.setContentsMargins(0, 5, 0, 0)
        files_layout.setSpacing(0)
        self.file_rows = []
        for item in self.files:
            row = QFrame(self.files_container)
            row.setObjectName("aiEditSummaryFileRow")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(4, 6, 4, 6)
            row_layout.setSpacing(7)
            icon = QLabel("▤", row)
            icon.setObjectName("aiEditSummaryFileIcon")
            row_layout.addWidget(icon)
            path = str(
                item.get("display_path") or item.get("path") or "文件")
            path_label = QLabel(path, row)
            path_label.setObjectName("aiEditSummaryFilePath")
            path_label.setToolTip(path)
            path_label.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Preferred,
            )
            row_layout.addWidget(path_label, 1)
            stats = QLabel(
                '<span style="color:#218739;">+{}</span> '
                '<span style="color:#C53A3A;">-{}</span>'.format(
                    max(0, int(item.get("added") or 0)),
                    max(0, int(item.get("removed") or 0)),
                ),
                row,
            )
            stats.setObjectName("aiEditSummaryFileStats")
            stats.setTextFormat(Qt.TextFormat.RichText)
            row_layout.addWidget(stats)
            files_layout.addWidget(row)
            self.file_rows.append(row)
        layout.addWidget(self.files_container)
        self.files_container.setVisible(False)
        self.expanded = False

    def toggle_files(self):
        self.expanded = not self.expanded
        self.files_container.setVisible(self.expanded)
        self.chevron_button.setText("⌃" if self.expanded else "⌄")
        self.updateGeometry()


class MessageTextLabel(QLabel):
    """消息正文标签；右键可复制所选内容或整条消息。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._plain_content = ""

    def set_plain_content(self, content):
        self._plain_content = str(content or "")

    def contextMenuEvent(self, event):
        menu = self.build_context_menu(event.globalPos())
        menu.exec(event.globalPos())

    def build_context_menu(self, global_pos=None):
        menu = prepare_menu(QMenu(self))
        copy_action = menu.addAction("复制")
        copy_action.setShortcut(
            QKeySequence(QKeySequence.StandardKey.Copy))
        copy_action.setEnabled(bool(self._plain_content))
        copy_action.triggered.connect(self.copy_text)

        if self.selectedText():
            copy_all_action = menu.addAction("复制全文")
            copy_all_action.triggered.connect(
                lambda: QApplication.clipboard().setText(
                    self._plain_content))

        link = (
            self.linkAt(self.mapFromGlobal(global_pos))
            if global_pos is not None else None
        )
        if link:
            copy_link_action = menu.addAction("复制链接地址")
            copy_link_action.triggered.connect(
                lambda: QApplication.clipboard().setText(str(link)))

        menu.addSeparator()
        select_all_action = menu.addAction("全选")
        select_all_action.setShortcut(
            QKeySequence(QKeySequence.StandardKey.SelectAll))
        select_all_action.setEnabled(bool(self._plain_content))
        select_all_action.triggered.connect(self.select_all_text)
        return menu

    def copy_text(self):
        text = self.selectedText() or self._plain_content
        if text:
            QApplication.clipboard().setText(text)

    def select_all_text(self):
        if not self._plain_content:
            return
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.setSelection(0, len(self.text()))


def _relative_time_text(timestamp):
    try:
        created = float(timestamp or 0.0)
    except (TypeError, ValueError):
        return ""
    if created <= 0:
        return ""
    delta = max(0.0, datetime.now().timestamp() - created)
    if delta < 60:
        return "刚刚"
    if delta < 3600:
        return "{} 分钟前".format(int(delta // 60))
    if delta < 86400:
        return "{} 小时前".format(int(delta // 3600))
    if delta < 7 * 86400:
        return "{} 天前".format(int(delta // 86400))
    return datetime.fromtimestamp(created).strftime("%Y-%m-%d")


class MessageActionButton(QPushButton):
    """消息底部操作按钮：统一线性图标，悬停时显示浅暖底。"""

    def __init__(self, kind, tooltip="", text="", parent=None):
        super().__init__(parent)
        self.kind = str(kind or "copy")
        self._hovered = False
        self._copied = False
        self.setObjectName("aiMessageActionButton")
        self.setFixedSize(24, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(str(tooltip or ""))
        self.setAccessibleName(str(tooltip or ""))
        if text:
            self.setText(text)

    def set_copied(self, copied):
        copied = bool(copied)
        if self._copied == copied:
            return
        self._copied = copied
        self.update()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        hovered = self._hovered or self.isDown()
        if hovered:
            background = QPainterPath()
            background.addRoundedRect(
                QRectF(1, 1, self.width() - 2, self.height() - 2),
                6,
                6,
            )
            painter.fillPath(background, QColor(_CHAT_HOVER))
        if self._copied:
            _paint_choice_check(
                painter,
                self.width() / 2,
                self.height() / 2 + 0.5,
            )
            painter.end()
            return
        color = QColor(_CHAT_TEXT if hovered else "#8B877E")
        painter.save()
        painter.translate(4, 4)
        scale = 16.0 / 24.0
        painter.scale(scale, scale)
        pen = QPen(color, 2.2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        if self.kind == "edit":
            pencil = QPainterPath()
            pencil.moveTo(5, 16)
            pencil.lineTo(4.2, 19.8)
            pencil.lineTo(8, 19)
            pencil.lineTo(17.5, 9.5)
            pencil.lineTo(14.5, 6.5)
            pencil.closeSubpath()
            painter.drawPath(pencil)
            painter.drawLine(QPoint(13.5, 7.5), QPoint(16.5, 10.5))
        elif self.kind == "retry":
            painter.drawArc(QRectF(5, 5, 14, 14), 70 * 16, 285 * 16)
            arrow = QPainterPath()
            arrow.moveTo(19, 8)
            arrow.lineTo(19, 4)
            arrow.lineTo(15, 4)
            arrow.moveTo(19, 4)
            arrow.lineTo(15.9, 7.1)
            painter.drawPath(arrow)
        else:
            front = QPainterPath()
            front.addRoundedRect(QRectF(8, 8, 11, 11), 2.2, 2.2)
            back = QPainterPath()
            back.moveTo(16, 8)
            back.lineTo(16, 6)
            back.quadTo(16, 4, 14, 4)
            back.lineTo(6, 4)
            back.quadTo(4, 4, 4, 6)
            back.lineTo(4, 14)
            back.quadTo(4, 16, 6, 16)
            back.lineTo(8, 16)
            painter.drawPath(back)
            painter.drawPath(front)
        painter.restore()
        painter.end()


class UserMessageItem(QWidget):
    """用户消息容器：悬停时在气泡下方显示时间与操作按钮。"""

    def __init__(self, bubble, parent=None):
        super().__init__(parent)
        self.bubble = bubble
        self.setObjectName("aiUserMessageItem")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        bubble.setParent(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(
            bubble, 0, Qt.AlignmentFlag.AlignRight)
        self.actions = QWidget(self)
        self.actions.setObjectName("aiUserMessageActions")
        # 操作区始终保留固定高度，只在悬停时显示内部控件，避免消息列表
        # 因下方控件显隐而上下跳动。
        self.actions.setFixedHeight(24)
        action_layout = QHBoxLayout(self.actions)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(2)
        action_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        time_text = _relative_time_text(
            getattr(bubble, "created_at", 0.0))
        self.time_label = QLabel(time_text, self.actions)
        self.time_label.setObjectName("aiMessageTime")
        if time_text:
            action_layout.addWidget(self.time_label)
            action_layout.addSpacing(4)
        self.retry_button = MessageActionButton(
            "retry", "重新发送", parent=self.actions)
        self.edit_button = MessageActionButton(
            "edit", "编辑消息", parent=self.actions)
        self.copy_button = MessageActionButton(
            "copy", "复制", text="复制", parent=self.actions)
        action_layout.addWidget(self.retry_button)
        action_layout.addWidget(self.edit_button)
        action_layout.addWidget(self.copy_button)
        layout.addWidget(
            self.actions, 0, Qt.AlignmentFlag.AlignRight)
        self._action_widgets = (
            self.time_label,
            self.retry_button,
            self.edit_button,
            self.copy_button,
        )
        self._actions_revealed = False
        for widget in self._action_widgets:
            widget.hide()
        for target in (
            self,
            bubble,
            bubble.text_label,
            self.actions,
        ):
            target.installEventFilter(self)
        self.retry_button.clicked.connect(
            lambda checked=False: self.bubble.retry_requested.emit(
                self.bubble.content))
        self.edit_button.clicked.connect(
            lambda checked=False: self.bubble.edit_requested.emit(
                self.bubble.content))
        self.copy_button.clicked.connect(self._copy)
        self._copy_timer = QTimer(self)
        self._copy_timer.setSingleShot(True)
        self._copy_timer.setInterval(1200)
        self._copy_timer.timeout.connect(self._restore_copy)

    def _copy(self):
        self.bubble.copy_content()
        self.copy_button.set_copied(True)
        self.copy_button.setToolTip("已复制")
        self.copy_button.setText("已复制")
        self._copy_timer.start()

    def _restore_copy(self):
        try:
            self.copy_button.set_copied(False)
            self.copy_button.setToolTip("复制")
            self.copy_button.setText("复制")
        except RuntimeError:
            pass

    def eventFilter(self, watched, event):
        if event.type() in (
            QEvent.Type.Enter,
            QEvent.Type.HoverEnter,
            QEvent.Type.MouseMove,
        ):
            self._sync_hover_state()
        elif event.type() in (
            QEvent.Type.Leave,
            QEvent.Type.HoverLeave,
        ):
            QTimer.singleShot(0, self._sync_hover_state)
        return super().eventFilter(watched, event)

    def _sync_hover_state(self):
        try:
            position = self.mapFromGlobal(QCursor.pos())
        except RuntimeError:
            return
        self.set_hovered(self.rect().contains(position))

    def set_hovered(self, hovered):
        hovered = bool(hovered)
        if self._actions_revealed == hovered:
            return
        self._actions_revealed = hovered
        for widget in self._action_widgets:
            widget.setVisible(hovered)


class MessageBubble(QFrame):
    edit_requested = Signal(str)
    retry_requested = Signal(str)

    def __init__(
            self, role, content, parent=None, created_at=0.0):
        super().__init__(parent)
        self.role = role
        self.created_at = float(created_at or 0.0)
        self._content = str(content or "")
        self._syncing_height = False
        self._streaming = False
        self._width_limit = 0
        self._comfortable_width = 0
        assistant = role == "assistant"
        self.setObjectName(
            "aiAssistantMessage" if assistant else "aiUserMessage")
        self.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)

        layout = QVBoxLayout(self)
        if assistant:
            layout.setContentsMargins(2, 1, 2, 2)
            layout.setSpacing(4)
        else:
            # Rich-text line boxes keep their trailing leading below the
            # glyphs. Compensate outside the label so one-line and final-line
            # text sit optically, not only geometrically, in the middle.
            layout.setContentsMargins(
                14,
                _USER_BUBBLE_TOP_PADDING,
                14,
                _USER_BUBBLE_BOTTOM_PADDING,
            )
            layout.setSpacing(0)
        self._assistant_header = None
        self.role_label = QLabel(
            ASSISTANT_NAME if assistant else "你")
        self.role_label.setObjectName(
            "aiAssistantRole" if assistant else "aiUserRole")
        self.role_label.hide()
        if assistant:
            self._assistant_header = QWidget(self)
            self._assistant_header.setObjectName("aiAssistantHeader")
            header_layout = QHBoxLayout(self._assistant_header)
            header_layout.setContentsMargins(0, 0, 0, 0)
            header_layout.setSpacing(6)
            self.mark_label = QLabel("✳", self._assistant_header)
            self.mark_label.setObjectName("aiAssistantMark")
            header_layout.addWidget(self.mark_label)
            self.role_label.setParent(self._assistant_header)
            self.role_label.show()
            header_layout.addWidget(self.role_label)
            header_layout.addStretch(1)
            layout.addWidget(self._assistant_header)

        self._content_host = QWidget(self)
        self._content_host.setObjectName("aiMessageContent")
        self._content_layout = QVBoxLayout(self._content_host)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(8)
        self._extra_content_widgets = []
        self.code_blocks = []
        self.text_labels = []
        self.text_label = self._create_text_label()
        layout.addWidget(self._content_host)
        if assistant:
            self._assistant_actions = QWidget(self)
            self._assistant_actions.setObjectName("aiMessageActions")
            actions_layout = QHBoxLayout(self._assistant_actions)
            actions_layout.setContentsMargins(0, 0, 0, 0)
            actions_layout.setSpacing(4)
            self.copy_button = MessageActionButton(
                "copy",
                "复制这条回复",
                text="复制",
                parent=self._assistant_actions,
            )
            self.copy_button.setObjectName("aiCopyButton")
            self.copy_button.setToolTip("复制这条回复")
            self.copy_button.clicked.connect(
                self._copy_content_with_feedback)
            self.copy_button.hide()
            actions_layout.addWidget(self.copy_button)
            actions_layout.addStretch(1)
            layout.addWidget(self._assistant_actions)
            self._copy_reset_timer = QTimer(self)
            self._copy_reset_timer.setSingleShot(True)
            self._copy_reset_timer.setInterval(1200)
            self._copy_reset_timer.timeout.connect(
                self._restore_copy_label)
        self.set_content(content)

    def _create_text_label(self):
        label = MessageTextLabel(self._content_host)
        label.setObjectName("aiMessageText")
        label.setWordWrap(True)
        label.setSizePolicy(
            (QSizePolicy.Policy.Ignored
             if self.role == "assistant"
             else QSizePolicy.Policy.Preferred),
            QSizePolicy.Policy.Minimum,
        )
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.LinksAccessibleByMouse)
        label.setOpenExternalLinks(False)
        label.linkActivated.connect(self._open_link)
        label.setAlignment(
            Qt.AlignmentFlag.AlignLeft
            | Qt.AlignmentFlag.AlignVCenter)
        return label

    def _clear_rich_content(self):
        while self._content_layout.count():
            item = self._content_layout.takeAt(0)
            widget = item.widget()
            if widget is not None and widget is not self.text_label:
                widget.hide()
                widget.deleteLater()
        self.text_label.hide()
        self._extra_content_widgets = []
        self.code_blocks = []
        self.text_labels = []

    def _set_markdown_label(self, label, text):
        label.set_plain_content(str(text or ""))
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setText(_chat_markdown_html(text))
        label.show()
        self._content_layout.addWidget(label)
        self.text_labels.append(label)

    def _content_width(self):
        width = max(self.width(), self.minimumWidth())
        limit = self.maximumWidth()
        if 0 < limit < width:
            width = limit
        return max(1, width)

    def _apply_width_limit(self):
        if self._width_limit <= 0:
            return
        if self.role == "assistant":
            self.setMinimumWidth(self._width_limit)
            self.setMaximumWidth(self._width_limit)
            self.sync_height()
            return
        self.text_label.ensurePolished()
        metrics = self.text_label.fontMetrics()
        natural_width = max(
            (metrics.horizontalAdvance(line)
             for line in self._content.splitlines()),
            default=0,
        )
        margins = self.layout().contentsMargins()
        # 仅保留 2px 取整余量，避免短气泡右侧多出一段空白。
        text_headroom = 2
        target_width = (
            natural_width + margins.left() + margins.right()
            + self.frameWidth() * 2
            + text_headroom
        )
        comfortable = (
            self._comfortable_width
            if self._comfortable_width > 0
            else self._width_limit
        )
        target_width = max(
            1, min(comfortable, target_width))
        self.setMaximumWidth(self._width_limit)
        self.setMinimumWidth(target_width)
        self.text_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft
            | Qt.AlignmentFlag.AlignVCenter)
        self.sync_height()

    def fit_width(self, limit, comfortable_width=0):
        """让长文本使用可用宽度，短消息仍按内容收紧。"""
        self._width_limit = max(1, int(limit))
        self._comfortable_width = max(0, int(comfortable_width))
        self._apply_width_limit()

    def sync_height(self):
        """让气泡最小高度跟随实际内容宽度，避免长消息被布局截断。"""
        if self._syncing_height:
            return
        self._syncing_height = True
        try:
            required = self.layout().heightForWidth(
                self._content_width())
            if required <= 0:
                required = self.sizeHint().height()
            if required > 0 and self.minimumHeight() != required:
                self.setMinimumHeight(required)
                self.layout().invalidate()
                self.layout().activate()
        finally:
            self._syncing_height = False

    def _apply_content_text(self):
        self._clear_rich_content()
        self.text_label.set_plain_content(self._content)
        if self.role != "assistant":
            self.text_label.setTextFormat(Qt.TextFormat.RichText)
            self.text_label.setText(
                _plain_chat_html(
                    self._content,
                    line_height=_USER_BUBBLE_LINE_HEIGHT_PERCENT,
                ))
            self.text_label.show()
            self._content_layout.addWidget(self.text_label)
            self.text_labels = [self.text_label]
            return
        first_label = self.text_label
        for block in _split_assistant_content(self._content):
            if block["kind"] == "markdown":
                if first_label is not None:
                    label = first_label
                    first_label = None
                else:
                    label = self._create_text_label()
                    self._extra_content_widgets.append(label)
                self._set_markdown_label(label, block["text"])
                continue
            code_block = CollapsibleCodeBlock(
                block["text"], block.get("language", ""),
                self._content_host,
            )
            code_block.height_changed.connect(self.sync_height)
            self._content_layout.addWidget(
                code_block, 0, Qt.AlignmentFlag.AlignLeft)
            self._extra_content_widgets.append(code_block)
            self.code_blocks.append(code_block)
        if first_label is not None:
            first_label.set_plain_content(self._content)
            first_label.hide()

    def _apply_streaming_text(self):
        """流式阶段只更新 Markdown，结束后再构建可折叠块。"""

        self._clear_rich_content()
        self.text_label.set_plain_content(self._content)
        if self.role == "assistant":
            self._set_markdown_label(
                self.text_label, self._content)
            return
        self.text_label.setTextFormat(Qt.TextFormat.RichText)
        self.text_label.setText(
            _plain_chat_html(self._content))
        self.text_label.show()
        self._content_layout.addWidget(self.text_label)
        self.text_labels = [self.text_label]

    def set_content(self, content):
        self._content = str(content or "")
        if self.role == "assistant":
            self.copy_button.setText("复制")
        if self._streaming:
            self._apply_streaming_text()
        else:
            self._apply_content_text()
        self._sync_copy_button()
        self._apply_width_limit()

    @property
    def content(self):
        return self._content

    def append_content(self, text):
        self._content += str(text or "")
        if self._streaming:
            self._apply_streaming_text()
        else:
            self._apply_content_text()
        self._sync_copy_button()
        self._apply_width_limit()

    def set_streaming(self, streaming):
        streaming = bool(streaming)
        if self._streaming == streaming:
            return
        self._streaming = streaming
        self.setProperty("streaming", streaming)
        if streaming:
            self._apply_streaming_text()
        else:
            self._apply_content_text()
            self._apply_width_limit()
        self._sync_copy_button()

    def _sync_copy_button(self):
        if self.role != "assistant":
            return
        visible = (
            not self._streaming and bool(self._content.strip()))
        self.copy_button.setVisible(visible)
        actions = getattr(self, "_assistant_actions", None)
        if actions is not None:
            actions.setVisible(visible)

    def _copy_content_with_feedback(self):
        self.copy_content()
        if hasattr(self.copy_button, "set_copied"):
            self.copy_button.set_copied(True)
        self.copy_button.setToolTip("已复制")
        self.copy_button.setText("已复制")
        self._copy_reset_timer.start()

    def _restore_copy_label(self):
        try:
            if hasattr(self.copy_button, "set_copied"):
                self.copy_button.set_copied(False)
            self.copy_button.setToolTip("复制这条回复")
            self.copy_button.setText("复制")
        except RuntimeError:
            pass

    def copy_content(self):
        QApplication.clipboard().setText(self._content)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.sync_height()

    @staticmethod
    def _open_link(url):
        target = QUrl(str(url or ""))
        if target.scheme().lower() in ("http", "https"):
            QDesktopServices.openUrl(target)


def _attachment_pixmap(attachment):
    item = dict(attachment or {})
    raw = item.get("data")
    pixmap = QPixmap()
    if isinstance(raw, (bytes, bytearray, memoryview)):
        pixmap.loadFromData(bytes(raw))
        if not pixmap.isNull():
            return pixmap
    data_url = str(item.get("data_url") or "")
    if data_url.startswith("data:image/") and "," in data_url:
        header, encoded = data_url.split(",", 1)
        if ";base64" in header.lower():
            try:
                pixmap.loadFromData(base64.b64decode(encoded))
            except (ValueError, TypeError):
                pixmap = QPixmap()
            if not pixmap.isNull():
                return pixmap
    path = str(item.get("path") or "")
    if path and os.path.isfile(path):
        pixmap.load(path)
    return pixmap


def _attachment_detail(attachment):
    kind = str(attachment.get("kind") or "file")
    if kind == "folder":
        entries = max(0, int(attachment.get("entry_count") or 0))
        source_size = max(0, int(attachment.get("source_size") or 0))
        detail = "文件夹 · {} 项".format(entries)
        if source_size:
            detail += " · " + format_size(source_size)
        return detail
    if kind == "image":
        label = "图片"
    elif kind == "document":
        label = str(attachment.get("document_type") or "文档")
    else:
        label = "文本文件"
    return "{} · {}".format(
        label, format_size(attachment.get("size", 0)))


class ImagePreviewDialog(QDialog):
    """显示附件大图，并在首次打开时缩放到屏幕可用区域。"""

    def __init__(self, name, pixmap, parent=None):
        super().__init__(parent)
        self.setObjectName("aiImagePreview")
        self.setWindowTitle(str(name or "图片预览"))
        self._source_pixmap = QPixmap(pixmap)
        screen = self.screen() or QApplication.primaryScreen()
        available = (
            screen.availableGeometry()
            if screen is not None else None)
        max_width = 1200 if available is None else max(
            360, available.width() - 80)
        max_height = 820 if available is None else max(
            240, available.height() - 120)
        shown = self._source_pixmap.scaled(
            max_width,
            max_height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.image_label = QLabel()
        self.image_label.setObjectName("aiImagePreviewImage")
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setPixmap(shown)
        layout.addWidget(self.image_label)
        self.name_label = QLabel(str(name or ""))
        self.name_label.setObjectName("aiImagePreviewName")
        self.name_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.name_label)
        self.resize(
            max(420, shown.width()),
            max(280, shown.height() + self.name_label.sizeHint().height()),
        )


class AttachmentCard(QFrame):
    """发送前后复用的附件卡，点击图片预览，文件或文件夹交给系统打开。"""

    remove_requested = Signal()

    def __init__(
            self, attachment, compact=False, removable=False, parent=None):
        super().__init__(parent)
        self.attachment = dict(attachment or {})
        self.compact = bool(compact)
        self._preview_dialog = None
        self.setObjectName(
            "aiAttachmentChip"
            if self.compact else "aiMessageAttachment")
        self.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(
            self._show_context_menu)
        self._pixmap = _attachment_pixmap(self.attachment)
        if self.compact:
            self._build_compact(removable)
        else:
            self._build_message_card()

    def _build_preview_button(self, size):
        button = QToolButton(self)
        button.setObjectName("aiAttachmentPreview")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setToolTip("查看图片" if self.attachment.get("kind") == "image"
                          else "打开附件")
        button.setFixedSize(size, size)
        if not self._pixmap.isNull():
            inner = max(24, size - 6)
            shown = self._pixmap.scaled(
                inner,
                inner,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            button.setIcon(QIcon(shown))
            button.setIconSize(shown.size())
        else:
            icon = QFileIconProvider().icon(
                QFileInfo(self.attachment.get("path") or ""))
            if not icon.isNull():
                button.setIcon(icon)
                button.setIconSize(
                    self._preview_icon_size(size))
        button.clicked.connect(self.open_attachment)
        return button

    @staticmethod
    def _preview_icon_size(size):
        inner = max(20, min(32, size - 12))
        return QSize(inner, inner)

    def _build_compact(self, removable):
        self.setFixedHeight(52)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 3, 4, 3)
        layout.setSpacing(7)
        self.preview_button = self._build_preview_button(38)
        layout.addWidget(self.preview_button)
        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(1)
        self.name_button = QPushButton(
            QFontMetrics(self.font()).elidedText(
                self.attachment.get("name") or "未命名附件",
                Qt.TextElideMode.ElideMiddle,
                150,
            ))
        self.name_button.setObjectName("aiAttachmentNameButton")
        self.name_button.setFixedWidth(150)
        self.name_button.setToolTip(
            self.attachment.get("path")
            or self.attachment.get("name")
            or "")
        self.name_button.setCursor(
            Qt.CursorShape.PointingHandCursor)
        self.name_button.clicked.connect(self.open_attachment)
        text_layout.addWidget(self.name_button)
        detail_label = QLabel(_attachment_detail(self.attachment))
        detail_label.setObjectName("aiAttachmentType")
        text_layout.addWidget(detail_label)
        layout.addLayout(text_layout)
        if removable:
            remove = QPushButton("×")
            remove.setObjectName("aiAttachmentRemove")
            remove.setCursor(
                Qt.CursorShape.PointingHandCursor)
            remove.clicked.connect(
                lambda _checked=False: self.remove_requested.emit())
            layout.addWidget(remove)

    def _build_message_card(self):
        self.setMinimumWidth(260)
        self.setMaximumWidth(380)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(7)
        if self.attachment.get("kind") == "image" and not self._pixmap.isNull():
            self.preview_button = self._build_preview_button(320)
            self.preview_button.setFixedHeight(180)
            self.preview_button.setMinimumWidth(240)
            self.preview_button.setMaximumWidth(360)
            outer.addWidget(self.preview_button)
            detail_row = QHBoxLayout()
            detail_row.setContentsMargins(2, 0, 2, 0)
            detail_row.setSpacing(8)
        else:
            detail_row = QHBoxLayout()
            detail_row.setContentsMargins(2, 1, 2, 1)
            detail_row.setSpacing(9)
            self.preview_button = self._build_preview_button(42)
            detail_row.addWidget(self.preview_button)
        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(1)
        self.name_button = QPushButton(
            self.attachment.get("name") or "未命名附件")
        self.name_button.setObjectName("aiAttachmentNameButton")
        self.name_button.setToolTip(
            self.attachment.get("path")
            or self.attachment.get("name")
            or "")
        self.name_button.setCursor(
            Qt.CursorShape.PointingHandCursor)
        self.name_button.clicked.connect(self.open_attachment)
        text_layout.addWidget(
            self.name_button, 0, Qt.AlignmentFlag.AlignLeft)
        detail_label = QLabel(_attachment_detail(self.attachment))
        detail_label.setObjectName("aiAttachmentType")
        text_layout.addWidget(detail_label)
        detail_row.addLayout(text_layout, 1)
        outer.addLayout(detail_row)

    def _path_exists(self):
        path = str(self.attachment.get("path") or "")
        return bool(path and (
            os.path.isfile(path) or os.path.isdir(path)))

    def _show_image(self):
        if self._pixmap.isNull():
            return False
        dialog = ImagePreviewDialog(
            self.attachment.get("name") or "图片预览",
            self._pixmap,
            self,
        )
        self._preview_dialog = dialog
        dialog.exec()
        return True

    def open_attachment(self):
        kind = str(self.attachment.get("kind") or "file")
        if kind == "image" and self._show_image():
            return True
        path = str(self.attachment.get("path") or "")
        if path and (
            os.path.isfile(path) or os.path.isdir(path)
        ):
            return QDesktopServices.openUrl(
                QUrl.fromLocalFile(path))
        show_warning(
            self,
            "附件不可用",
            "附件路径已不存在，无法打开。",
        )
        return False

    def _copy_path(self):
        path = str(self.attachment.get("path") or "")
        if path:
            QApplication.clipboard().setText(path)

    def _reveal(self):
        path = str(self.attachment.get("path") or "")
        if path:
            reveal_path(path)

    def _show_context_menu(self, position=None):
        path = str(self.attachment.get("path") or "")
        menu = QMenu(self)
        if (
            self.attachment.get("kind") == "image"
            and not self._pixmap.isNull()
        ):
            preview_action = menu.addAction("查看图片")
            preview_action.triggered.connect(self.open_attachment)
            menu.addSeparator()
        open_action = menu.addAction(
            "打开文件夹"
            if self.attachment.get("kind") == "folder"
            else "打开")
        open_action.setEnabled(self._path_exists())
        reveal_action = menu.addAction("在资源管理器中显示")
        reveal_action.setEnabled(bool(path))
        copy_path_action = menu.addAction("复制路径")
        copy_path_action.setEnabled(bool(path))
        open_action.triggered.connect(self.open_attachment)
        reveal_action.triggered.connect(self._reveal)
        copy_path_action.triggered.connect(self._copy_path)
        prepare_menu(menu)
        point = (
            position if position is not None
            else self.rect().center())
        menu.exec(self.mapToGlobal(point))


class ToolTrace(QFrame):
    """轻量的工具执行行，类似 Codex/Claude 的工具活动记录。"""

    def __init__(self, text, parent=None):
        super().__init__(parent)
        self.setObjectName("aiToolTrace")
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(8)
        self.mark_label = QLabel("●")
        self.mark_label.setObjectName("aiToolTraceMark")
        self.mark_label.setFixedWidth(12)
        self.mark_label.setProperty("status", "running")
        layout.addWidget(
            self.mark_label, 0, Qt.AlignmentFlag.AlignTop)
        self.text_label = QLabel(str(text or ""))
        self.text_label.setObjectName("aiToolTraceText")
        self.text_label.setTextFormat(Qt.TextFormat.PlainText)
        self.text_label.setProperty("status", "running")
        self.text_label.setWordWrap(True)
        self.text_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.text_label, 1)

    def set_text(self, text, status="running"):
        status = str(status or "running")
        self.text_label.setText(str(text or ""))
        self.text_label.setProperty("status", status)
        self.mark_label.setText(
            {"done": "✓", "error": "✕"}.get(status, "●"))
        self.mark_label.setProperty("status", status)
        for widget in (self.mark_label, self.text_label):
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    @property
    def text(self):
        return self.text_label.text()


class DownloadResultCard(QFrame):
    """对话中的下载结果卡片，提供与桌面文件相近的操作。"""

    def __init__(self, info, parent=None):
        super().__init__(parent)
        self._info = dict(info or {})
        self._save_path = str(self._info.get("save_path") or "")
        self._source_url = str(self._info.get("source_url") or "")
        self.setObjectName("aiDownloadCard")
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(320)
        self.setMaximumWidth(760)
        self.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(
            self._show_context_menu)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 12, 8)
        layout.setSpacing(10)
        icon_label = QLabel()
        icon_label.setObjectName("aiDownloadFileIcon")
        icon = QFileIconProvider().icon(QFileInfo(self._save_path))
        icon_label.setPixmap(icon.pixmap(32, 32))
        icon_label.setFixedSize(36, 36)
        layout.addWidget(icon_label)

        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(2)
        self.name_button = QPushButton(
            str(self._info.get("file_name") or "下载文件"))
        self.name_button.setObjectName("aiDownloadFileName")
        self.name_button.setCursor(
            Qt.CursorShape.PointingHandCursor)
        self.name_button.setToolTip("打开下载文件")
        self.name_button.clicked.connect(self.open_file)
        text_layout.addWidget(
            self.name_button, 0, Qt.AlignmentFlag.AlignLeft)
        size = int(self._info.get("received_bytes") or 0)
        detail = format_size(size) if size > 0 else "下载完成"
        detail_label = QLabel(
            "{} · {}".format(detail, self._save_path))
        detail_label.setObjectName("aiDownloadFileDetail")
        detail_label.setWordWrap(True)
        detail_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        text_layout.addWidget(detail_label)
        layout.addLayout(text_layout, 1)
        more_button = QPushButton("⋯")
        more_button.setObjectName("aiDownloadMore")
        more_button.setToolTip("文件操作")
        more_button.clicked.connect(
            lambda _checked=False:
            self._show_context_menu(
                more_button.mapTo(
                    self, more_button.rect().center())))
        layout.addWidget(more_button)

    def _path_exists(self):
        return bool(self._save_path and os.path.isfile(self._save_path))

    def open_file(self):
        if self._path_exists():
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(self._save_path))

    def _open_with(self):
        if os.name != "nt" or not self._path_exists():
            return
        QProcess.startDetached(
            "rundll32.exe",
            ["shell32.dll,OpenAs_RunDLL", self._save_path],
        )

    def _save_as(self):
        if not self._path_exists():
            return
        target, _selected = QFileDialog.getSaveFileName(
            self,
            "另存为",
            os.path.join(
                os.path.expanduser("~"),
                os.path.basename(self._save_path)),
        )
        if not target:
            return
        try:
            shutil.copy2(self._save_path, target)
        except OSError as exc:
            show_warning(self, "另存失败", str(exc))

    def _copy_path(self):
        if self._save_path:
            QApplication.clipboard().setText(self._save_path)

    def _copy_file_text(self):
        if not self._path_exists():
            return
        try:
            if os.path.getsize(self._save_path) > 1024 * 1024:
                raise ValueError("文件超过 1 MB，不能作为文本复制。")
            with open(
                    self._save_path, "r",
                    encoding="utf-8") as handle:
                QApplication.clipboard().setText(handle.read())
        except (OSError, UnicodeError, ValueError) as exc:
            show_warning(self, "无法复制文件内容", str(exc))

    def _reveal(self):
        if self._save_path:
            reveal_path(self._save_path)

    def _show_context_menu(self, position=None):
        menu = QMenu(self)
        open_action = menu.addAction("打开文件")
        open_action.setEnabled(self._path_exists())
        open_with_action = menu.addAction("在默认应用中打开")
        open_with_action.setEnabled(self._path_exists())
        open_as_action = menu.addAction("打开方式…")
        open_as_action.setEnabled(
            os.name == "nt" and self._path_exists())
        menu.addSeparator()
        save_as_action = menu.addAction("另存为…")
        save_as_action.setEnabled(self._path_exists())
        copy_path_action = menu.addAction("复制路径")
        copy_path_action.setEnabled(bool(self._save_path))
        copy_text_action = menu.addAction("复制文件内容")
        copy_text_action.setEnabled(self._path_exists())
        menu.addSeparator()
        reveal_action = menu.addAction("在资源管理器中打开")
        reveal_action.setEnabled(bool(self._save_path))
        open_action.triggered.connect(self.open_file)
        open_with_action.triggered.connect(self.open_file)
        open_as_action.triggered.connect(self._open_with)
        save_as_action.triggered.connect(self._save_as)
        copy_path_action.triggered.connect(self._copy_path)
        copy_text_action.triggered.connect(self._copy_file_text)
        reveal_action.triggered.connect(self._reveal)
        prepare_menu(menu)
        point = (
            position if position is not None
            else self.rect().center())
        menu.exec(self.mapToGlobal(point))


class AIChatSettingsDialog(QDialog):
    profiles_changed = Signal(object)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("安小护 · 模型设置")
        self.setModal(True)
        self.setMinimumWidth(680)
        self._settings = dict(settings or {})
        self._loading = True
        self._model_worker = None
        self._fetch_profile_id = None
        normalize_profiles(self._settings)
        self._profiles = copy.deepcopy(
            self._settings.get("ai_profiles") or [])
        self._active_profile_id = str(
            self._settings.get("ai_active_profile") or "")

        self.setObjectName("aiSettingsDialog")
        self.setStyleSheet(_AI_SETTINGS_STYLE)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(14)
        title = QLabel("模型设置")
        title.setObjectName("aiSettingsTitle")
        root.addWidget(title)

        profile_card = QFrame()
        profile_card.setObjectName("aiSettingsProfileRow")
        profile_card_lo = QVBoxLayout(profile_card)
        profile_card_lo.setContentsMargins(14, 10, 14, 10)
        profile_card_lo.setSpacing(8)
        profile_label = QLabel("模型配置")
        profile_label.setObjectName("aiProfileLabel")
        profile_card_lo.addWidget(profile_label)
        profile_row = QHBoxLayout()
        profile_row.setContentsMargins(0, 0, 0, 0)
        profile_row.setSpacing(8)
        self.profile_combo = QComboBox()
        self.profile_combo.setMinimumHeight(36)
        self.profile_combo.currentIndexChanged.connect(
            self._on_profile_changed)
        profile_row.addWidget(self.profile_combo, 1)
        self.add_profile_button = ProfileIconButton("add")
        self.add_profile_button.setObjectName("aiProfileButton")
        self.add_profile_button.setToolTip("新建模型配置")
        self.add_profile_button.clicked.connect(self._add_profile)
        profile_row.addWidget(
            self.add_profile_button, 0,
            Qt.AlignmentFlag.AlignVCenter)
        self.delete_profile_button = ProfileIconButton("remove")
        self.delete_profile_button.setObjectName("aiProfileButton")
        self.delete_profile_button.setToolTip("删除当前模型配置")
        self.delete_profile_button.clicked.connect(self._delete_profile)
        profile_row.addWidget(
            self.delete_profile_button, 0,
            Qt.AlignmentFlag.AlignVCenter)
        profile_card_lo.addLayout(profile_row)
        root.addWidget(profile_card)

        scroll = QScrollArea()
        scroll.setObjectName("aiSettingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(
            "QScrollArea#aiSettingsScroll {"
            " background: transparent; border: none; }"
            "QScrollArea#aiSettingsScroll > QWidget > QWidget {"
            " background: transparent; }")
        body = QWidget()
        body.setAutoFillBackground(False)
        body_lo = QVBoxLayout(body)
        body_lo.setContentsMargins(0, 0, 4, 0)
        body_lo.setSpacing(12)
        scroll.viewport().setAutoFillBackground(False)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        def make_card(title_text, spacing=10):
            card = QFrame()
            card.setObjectName("aiSettingsCard")
            card_lo = QVBoxLayout(card)
            card_lo.setContentsMargins(18, 16, 18, 16)
            card_lo.setSpacing(spacing)
            if title_text:
                section_title = QLabel(title_text)
                section_title.setObjectName("aiSettingsSectionTitle")
                card_lo.addWidget(section_title)
            return card, card_lo

        def make_form():
            form = QFormLayout()
            form.setContentsMargins(0, 4, 0, 0)
            form.setHorizontalSpacing(16)
            form.setVerticalSpacing(10)
            form.setLabelAlignment(
                Qt.AlignmentFlag.AlignLeft
                | Qt.AlignmentFlag.AlignVCenter)
            form.setFieldGrowthPolicy(
                QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            return form

        def make_hint(text, object_name=""):
            hint = QLabel(text)
            hint.setObjectName(
                object_name or "aiSettingsFieldHint")
            hint.setWordWrap(True)
            return hint

        connection_card, connection_lo = make_card("模型连接")
        form = make_form()
        self.profile_name = QLineEdit()
        self.profile_name.setPlaceholderText("例如：DeepSeek 官方")
        form.addRow("配置名称", self.profile_name)
        self.provider = QComboBox()
        for key, (_base, _model, label) in PROVIDERS.items():
            self.provider.addItem(label, key)
        form.addRow("供应商", self.provider)

        self.base_url = QLineEdit()
        self.base_url.setPlaceholderText(
            "https://api.deepseek.com/v1")
        form.addRow("API 地址", self.base_url)

        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key.setPlaceholderText("粘贴 API Key")
        form.addRow("API Key", self.api_key)

        self.show_key = QCheckBox("显示 API Key")
        self.show_key.toggled.connect(
            lambda checked: self.api_key.setEchoMode(
                QLineEdit.EchoMode.Normal
                if checked else QLineEdit.EchoMode.Password))
        form.addRow("", self.show_key)

        model_row = QWidget()
        model_lo = QHBoxLayout(model_row)
        model_lo.setContentsMargins(0, 0, 0, 0)
        model_lo.setSpacing(8)
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.model.lineEdit().setPlaceholderText("deepseek-chat")
        self.fetch_models_button = QPushButton("获取模型列表")
        self.fetch_models_button.setMinimumHeight(CONTROL_HEIGHT)
        self.fetch_models_button.setAutoDefault(False)
        self.fetch_models_button.clicked.connect(self.fetch_models)
        model_lo.addWidget(self.model, 1)
        model_lo.addWidget(self.fetch_models_button)
        form.addRow("模型名称", model_row)
        connection_lo.addLayout(form)
        body_lo.addWidget(connection_card)

        capability_card, capability_lo = make_card("模型能力")
        capability_form = make_form()

        type_row_widget = QWidget()
        type_row = QHBoxLayout(type_row_widget)
        type_row.setContentsMargins(0, 0, 0, 0)
        type_row.setSpacing(18)
        self.input_text = QCheckBox("文本")
        self.input_image = QCheckBox("图片")
        type_row.addWidget(self.input_text)
        type_row.addWidget(self.input_image)
        type_row.addStretch(1)
        capability_form.addRow("输入类型", type_row_widget)

        reasoning_title = QLabel("推理等级")
        reasoning_title.setToolTip(
            "关闭后不向 API 发送 reasoning_effort，"
            "底部强度选择也会停用。")
        reasoning_control = QWidget()
        reasoning_row = QHBoxLayout(reasoning_control)
        reasoning_row.setContentsMargins(0, 0, 0, 0)
        reasoning_row.addStretch(1)
        self.reasoning_enabled = ToggleSwitch()
        self.reasoning_enabled.setToolTip("开启或关闭推理等级参数")
        reasoning_row.addWidget(self.reasoning_enabled)
        capability_form.addRow(reasoning_title, reasoning_control)

        self.reasoning_map_box = QWidget()
        map_lo = QGridLayout(self.reasoning_map_box)
        map_lo.setContentsMargins(0, 2, 0, 0)
        map_lo.setHorizontalSpacing(10)
        map_lo.setVerticalSpacing(6)
        map_lo.setColumnStretch(0, 1)
        map_lo.setColumnStretch(1, 1)
        level_head = QLabel("档位")
        value_head = QLabel("API 参数值")
        for label in (level_head, value_head):
            label.setObjectName("aiSettingsFieldHint")
        map_lo.addWidget(level_head, 0, 0)
        map_lo.addWidget(value_head, 0, 1)
        self.reasoning_value_edits = {}
        for row, (level, default_value) in enumerate((
                ("off", _EFFORT_OFF_LABEL),
                ("low", "low"),
                ("medium", "medium"),
                ("high", "high"),
                ("max", "max"),
        ), start=1):
            level_edit = QLineEdit(level)
            level_edit.setReadOnly(True)
            level_edit.setFixedHeight(CONTROL_HEIGHT)
            value_edit = QLineEdit(default_value)
            value_edit.setFixedHeight(CONTROL_HEIGHT)
            if level == "off":
                value_edit.setReadOnly(True)
                value_edit.setEnabled(False)
            else:
                value_edit.setPlaceholderText(default_value)
                self.reasoning_value_edits[level] = value_edit
            map_lo.addWidget(level_edit, row, 0)
            map_lo.addWidget(value_edit, row, 1)
        capability_form.addRow("", self.reasoning_map_box)
        capability_lo.addLayout(capability_form)
        self.reasoning_enabled.toggled.connect(
            self._update_reasoning_controls)
        body_lo.addWidget(capability_card)

        agent_card, agent_lo = make_card("安小护代理")
        self.browser_persist_session = QCheckBox(
            "记住安小护浏览器的登录状态")
        self.browser_persist_session.setToolTip(
            "开启后 Cookie 和网页缓存保存在本机；"
            "公共电脑建议关闭。")
        agent_lo.addWidget(self.browser_persist_session)
        agent_form = make_form()
        self.approval_timeout = QSpinBox()
        self.approval_timeout.setRange(0, 86400)
        self.approval_timeout.setSingleStep(30)
        self.approval_timeout.setSuffix(" 秒")
        self.approval_timeout.setSpecialValueText("不超时")
        self.approval_timeout.setMinimumHeight(CONTROL_HEIGHT)
        self.approval_timeout.setToolTip(
            "无人值守时等待人工确认的最长时间（包括工具审批和提问）；"
            "超时后不执行该操作，自动暂停任务并保留检查点。")
        agent_form.addRow("人工确认等待超时", self.approval_timeout)
        self.approval_timeout_hint = make_hint(
            "等待用户确认或回答超过该时间后不执行该操作，并自动暂停任务"
            "保留检查点，可在任务记录中恢复；0 表示一直等待。",
            "approvalTimeoutHint",
        )
        agent_form.addRow("", self.approval_timeout_hint)
        agent_lo.addLayout(agent_form)
        self._load_agent_fields()
        body_lo.addWidget(agent_card)

        advanced_card, advanced_lo = make_card("", spacing=4)
        self.advanced_toggle = QPushButton(
            "▸ 高级参数（通常无需修改）")
        self.advanced_toggle.setObjectName("aiSettingsAdvancedButton")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setAutoDefault(False)
        self.advanced_toggle.setToolTip(
            "调整最大输出 token 数与上下文窗口，通常保持默认即可。")
        self.advanced_toggle.clicked.connect(
            self._set_advanced_expanded)
        advanced_lo.addWidget(self.advanced_toggle)
        self._advanced_panel = QWidget()
        advanced_panel_lo = QVBoxLayout(self._advanced_panel)
        advanced_panel_lo.setContentsMargins(0, 4, 0, 0)
        advanced_panel_lo.setSpacing(8)
        advanced_form = make_form()
        advanced_form.setContentsMargins(0, 0, 0, 0)
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(256, 32768)
        self.max_tokens.setSingleStep(256)
        self.max_tokens.setToolTip(
            "单次回复的最大输出 token 数；不是输入上限。")
        advanced_form.addRow("最大输出 token 数", self.max_tokens)
        self.max_tokens_hint = make_hint(
            "只限制模型单次回复的长度，不是输入上限；"
            "日常 4096–8192 即可。",
            "maxTokensHint",
        )
        advanced_form.addRow("", self.max_tokens_hint)

        self.context_window = QSpinBox()
        self.context_window.setRange(1, 1024)
        self.context_window.setSuffix(" K")
        self.context_window.setToolTip(
            "上下文窗口按 token 估算，例如 128 K。")
        advanced_form.addRow("上下文窗口", self.context_window)
        self.context_window_hint = make_hint(
            "模型一次能记住的上下文长度，例如 128 K；"
            "越大越消耗 token、响应越慢。",
            "contextWindowHint",
        )
        advanced_form.addRow("", self.context_window_hint)
        advanced_panel_lo.addLayout(advanced_form)
        self._advanced_panel.setVisible(False)
        advanced_lo.addWidget(self._advanced_panel)
        body_lo.addWidget(advanced_card)

        self.model_status = QLabel("")
        self.model_status.setWordWrap(True)
        body_lo.addWidget(self.model_status)
        body_lo.addStretch(1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        footer.setSpacing(8)
        footer.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setAutoDefault(False)
        cancel.setFixedHeight(34)
        cancel.clicked.connect(self.reject)
        save = QPushButton("保存")
        save.setObjectName("aiSettingsPrimaryButton")
        save.setFixedHeight(34)
        save.setDefault(True)
        save.clicked.connect(self.accept)
        footer.addWidget(cancel)
        footer.addWidget(save)
        root.addLayout(footer)

        screen = self.screen() or QApplication.primaryScreen()
        max_height = 900
        if screen is not None:
            max_height = max(
                560, screen.availableGeometry().height() - 60)
        self.setMaximumHeight(max_height)
        self.resize(720, min(860, max_height))

        for widget in (
            self.provider,
            self.base_url,
            self.api_key,
            self.model,
            self.profile_name,
            self.max_tokens,
            self.context_window,
        ):
            widget.setFixedHeight(CONTROL_HEIGHT)
        self.profile_combo.setFixedHeight(36)

        self._editing_profile_id = self._active_profile_id
        self._refresh_profile_combo(self._active_profile_id)
        self._load_profile_fields(active_profile(self._settings))
        self._loading = False
        self.provider.currentIndexChanged.connect(
            self._apply_provider_defaults)
        self.profile_name.textChanged.connect(
            self._sync_profile_combo_name)
        self.finished.connect(self._stop_model_worker)

    def _load_agent_fields(self):
        self.browser_persist_session.setChecked(
            bool(self._settings.get("browser_persist_session", False)))
        self.approval_timeout.setValue(max(0, min(
            86400,
            self._safe_int(
                self._settings.get("ai_approval_timeout_seconds"), 0),
        )))

    def _set_advanced_expanded(self, expanded):
        expanded = bool(expanded)
        if self.advanced_toggle.isChecked() != expanded:
            self.advanced_toggle.blockSignals(True)
            self.advanced_toggle.setChecked(expanded)
            self.advanced_toggle.blockSignals(False)
        self._advanced_panel.setVisible(expanded)
        self.advanced_toggle.setText(
            "▾ 高级参数（通常无需修改）" if expanded
            else "▸ 高级参数（通常无需修改）")

    @staticmethod
    def _safe_int(value, default):
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return default

    @staticmethod
    def _safe_float(value, default):
        try:
            return float(value)
        except (TypeError, ValueError, OverflowError):
            return default

    def _update_reasoning_controls(self, *_args):
        enabled = self.reasoning_enabled.isChecked()
        for edit in self.reasoning_value_edits.values():
            edit.setEnabled(enabled)

    def _sync_profile_combo_name(self, text):
        if self._loading:
            return
        index = self.profile_combo.currentIndex()
        if index >= 0:
            self.profile_combo.setItemText(
                index, str(text).strip() or "未命名配置")

    def _set_profile_controls_enabled(self, enabled):
        for widget in (
                self.profile_combo,
                self.add_profile_button,
                self.delete_profile_button):
            widget.setEnabled(enabled)
        if enabled:
            self.delete_profile_button.setEnabled(
                len(self._profiles) > 1)

    def _profile_by_id(self, profile_id):
        return next(
            (item for item in self._profiles
             if item.get("id") == profile_id),
            None,
        )

    def _refresh_profile_combo(self, select_id=""):
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        selected = -1
        for index, profile in enumerate(self._profiles):
            self.profile_combo.addItem(
                str(profile.get("name") or "未命名配置"),
                profile.get("id"),
            )
            if profile.get("id") == select_id:
                selected = index
        if selected >= 0:
            self.profile_combo.setCurrentIndex(selected)
        self.profile_combo.blockSignals(False)
        self.delete_profile_button.setEnabled(
            len(self._profiles) > 1)

    def _load_profile_fields(self, profile):
        if not isinstance(profile, dict):
            return
        self._loading = True
        try:
            self.profile_name.setText(
                str(profile.get("name") or "未命名配置"))
            provider = str(profile.get("provider") or "custom")
            index = self.provider.findData(provider)
            self.provider.setCurrentIndex(max(0, index))
            self.base_url.setText(str(profile.get("base") or ""))
            self.api_key.setText(str(profile.get("api_key") or ""))
            self.model.clear()
            models = profile.get("models")
            if isinstance(models, list):
                for raw_model in models:
                    model_name = str(raw_model or "").strip()
                    if model_name:
                        self.model.addItem(
                            model_display_name(model_name), model_name)
            current_model = str(profile.get("model") or "").strip()
            if current_model:
                index = self.model.findData(current_model)
                if index < 0:
                    self.model.addItem(
                        model_display_name(current_model),
                        current_model)
                    index = self.model.count() - 1
                self.model.setCurrentIndex(index)
            self.max_tokens.setValue(
                self._safe_int(profile.get("max_tokens"), 4096))
            self.context_window.setValue(
                self._safe_int(
                    profile.get("context_window_k"), 128))
            self.input_text.setChecked(
                bool(profile.get("input_text", True)))
            self.input_image.setChecked(
                bool(profile.get("input_image", True)))
            self.reasoning_enabled.setChecked(
                bool(profile.get("reasoning_enabled", True)))
            reasoning_map = profile.get("reasoning_map")
            if not isinstance(reasoning_map, dict):
                reasoning_map = {}
            for level, edit in self.reasoning_value_edits.items():
                edit.setText(str(
                    reasoning_map.get(level, level) or level))
            self._update_reasoning_controls()
            self.model_status.clear()
        finally:
            self._loading = False

    def _save_current_profile_fields(self):
        profile = self._profile_by_id(self._editing_profile_id)
        if profile is None:
            return
        profile["name"] = (
            self.profile_name.text().strip()
            or profile.get("name") or "未命名配置")
        profile["provider"] = self.provider.currentData() or "custom"
        profile["base"] = self.base_url.text().strip()
        profile["api_key"] = self.api_key.text().strip()
        index = self.model.currentIndex()
        text = self.model.currentText().strip()
        selected_model = self.model.currentData()
        if (
            index < 0
            or text != self.model.itemText(index)
            or not selected_model
        ):
            selected_model = text
        profile["model"] = selected_model or ""
        profile["models"] = [
            self.model.itemData(i)
            for i in range(self.model.count())
            if self.model.itemData(i)
        ]
        if (
            profile["model"]
            and profile["model"] not in profile["models"]
        ):
            profile["models"].append(profile["model"])
        profile["max_tokens"] = self.max_tokens.value()
        profile["context_window_k"] = self.context_window.value()
        profile["input_text"] = self.input_text.isChecked()
        profile["input_image"] = self.input_image.isChecked()
        profile["reasoning_enabled"] = (
            self.reasoning_enabled.isChecked())
        profile["reasoning_map"] = {
            level: edit.text().strip() or level
            for level, edit in self.reasoning_value_edits.items()
        }

    def _on_profile_changed(self, index):
        if self._loading or index < 0:
            return
        self._save_current_profile_fields()
        profile_id = self.profile_combo.itemData(index)
        profile = self._profile_by_id(profile_id)
        if profile is None:
            return
        self._editing_profile_id = profile_id
        self._active_profile_id = profile_id
        self._load_profile_fields(profile)

    def _add_profile(self):
        if self._loading:
            return
        self._save_current_profile_fields()
        base, _model, _label = PROVIDERS.get(
            "deepseek", ("", "", "DeepSeek"))
        profile = new_profile(
            name="配置 {}".format(len(self._profiles) + 1),
            provider="deepseek",
            base=base,
        )
        self._profiles.append(profile)
        self._editing_profile_id = profile["id"]
        self._active_profile_id = profile["id"]
        self._refresh_profile_combo(profile["id"])
        self._load_profile_fields(profile)
        self._emit_profiles_changed()
        self.profile_name.setFocus()
        self.profile_name.selectAll()

    def _delete_profile(self):
        if self._loading or len(self._profiles) <= 1:
            return
        self._save_current_profile_fields()
        profile = self._profile_by_id(self._editing_profile_id)
        if profile is None:
            return
        if not ask_yes_no(
            self, "删除模型配置",
            "确定删除配置「{}」吗？".format(
                profile.get("name") or "未命名配置"),
            confirm_text="删除", danger=True,
        ):
            return
        self._profiles = [
            item for item in self._profiles
            if item.get("id") != profile["id"]
        ]
        profile = self._profiles[0]
        self._editing_profile_id = profile["id"]
        self._active_profile_id = profile["id"]
        self._refresh_profile_combo(profile["id"])
        self._load_profile_fields(profile)
        self._emit_profiles_changed()

    def _emit_profiles_changed(self):
        self.profiles_changed.emit({
            "ai_profiles": copy.deepcopy(self._profiles),
            "ai_active_profile": self._editing_profile_id,
        })

    def _apply_provider_defaults(self, _index=None):
        if self._loading:
            return
        provider = self.provider.currentData()
        values = PROVIDERS.get(provider)
        if not values:
            return
        base, _model, _label = values
        self.base_url.setText(base)
        self.api_key.clear()
        self.model.clear()
        self.model.setCurrentText("")
        self.model_status.clear()

    @staticmethod
    def _set_status(label, text, error=False):
        label.setText(text)
        label.setStyleSheet(
            "color:{};font-size:12px;".format(
                "#B42318" if error else _CHAT_TEXT_MUTED))

    def fetch_models(self):
        self._stop_model_worker()
        base_url = self.base_url.text().strip()
        api_key = self.api_key.text().strip()
        if not base_url or not api_key:
            self._set_status(
                self.model_status,
                "请先填写 API 地址和 API Key。",
                error=True,
            )
            return
        self._fetch_profile_id = self._editing_profile_id
        self._set_profile_controls_enabled(False)
        self.fetch_models_button.setEnabled(False)
        self.fetch_models_button.setText("获取中…")
        self._set_status(self.model_status, "正在连接模型接口…")
        worker = ModelListWorker(base_url, api_key, self)
        self._model_worker = worker
        worker.models_loaded.connect(self._on_models_loaded)
        worker.failed.connect(self._on_models_failed)
        worker.finished.connect(self._on_model_worker_finished)
        worker.start()

    def _on_models_loaded(self, models):
        if (
            self._fetch_profile_id is not None
            and self._fetch_profile_id != self._editing_profile_id
        ):
            return
        self.model.blockSignals(True)
        self.model.clear()
        for model in models:
            self.model.addItem(
                model_display_name(model), model)
        if models:
            self.model.setCurrentIndex(0)
        self.model.blockSignals(False)
        self._set_status(
            self.model_status,
            "连接成功，接口返回 {} 个模型。".format(len(models)),
        )

    def _on_models_failed(self, message):
        if (
            self._fetch_profile_id is not None
            and self._fetch_profile_id != self._editing_profile_id
        ):
            return
        self._set_status(
            self.model_status,
            "获取失败：{}；仍可手动填写模型名称。".format(message),
            error=True,
        )

    def _on_model_worker_finished(self):
        worker = self._model_worker
        self._model_worker = None
        if worker is not None:
            worker.deleteLater()
        self._fetch_profile_id = None
        self._set_profile_controls_enabled(True)
        self.fetch_models_button.setEnabled(True)
        self.fetch_models_button.setText("获取模型列表")

    def _stop_model_worker(self, *_args):
        worker = self._model_worker
        self._model_worker = None
        if worker is not None:
            worker.stop()
            worker.deleteLater()

    def values(self):
        self._save_current_profile_fields()
        index = self.model.currentIndex()
        text = self.model.currentText().strip()
        selected_model = self.model.currentData()
        if (
            index < 0
            or text != self.model.itemText(index)
            or not selected_model
        ):
            selected_model = text
        values = {
            "ai_provider": self.provider.currentData() or "custom",
            "ai_base": self.base_url.text().strip(),
            "ai_key": self.api_key.text().strip(),
            "ai_model": selected_model,
            "ai_models": [
                self.model.itemData(index)
                for index in range(self.model.count())
                if self.model.itemData(index)
            ],
            "ai_max_tokens": self.max_tokens.value(),
            "ai_temperature": self._safe_float(
                (
                    self._profile_by_id(self._editing_profile_id)
                    or {}
                ).get("temperature"),
                0.5,
            ),
            "ai_context_window_k": self.context_window.value(),
            "ai_input_text": self.input_text.isChecked(),
            "ai_input_image": self.input_image.isChecked(),
            "ai_reasoning_enabled": self.reasoning_enabled.isChecked(),
            "ai_reasoning_map": {
                level: edit.text().strip() or level
                for level, edit in self.reasoning_value_edits.items()
            },
            "ai_profiles": copy.deepcopy(self._profiles),
            "ai_active_profile": self._editing_profile_id,
            "browser_persist_session": (
                self.browser_persist_session.isChecked()),
            "ai_approval_timeout_seconds": int(
                self.approval_timeout.value()),
        }
        return values


class AttachmentLoadWorker(QThread):
    loaded = Signal(object, object)

    def __init__(self, paths, parent=None, defer_pdf=False):
        super().__init__(parent)
        self._paths = list(paths or [])
        self._defer_pdf = bool(defer_pdf)

    def run(self):
        items = []
        errors = []
        for path in self._paths:
            if self.isInterruptionRequested():
                break
            try:
                items.append(load_attachment(
                    path,
                    cancel_check=self.isInterruptionRequested,
                    defer_pdf=self._defer_pdf,
                ))
            except AttachmentError as exc:
                if not self.isInterruptionRequested():
                    errors.append(str(exc))
            except Exception as exc:
                if not self.isInterruptionRequested():
                    errors.append(
                        "读取 {} 失败：{}".format(
                            os.path.basename(path), exc))
        self.loaded.emit(items, errors)


class AIChatPage(QWidget):
    settings_changed = Signal(object)
    session_removed = Signal(str)
    sessions_updated = Signal(object, str)
    projects_updated = Signal(object, str)
    navigation_updated = Signal(object, object, str, str)
    busy_changed = Signal(bool)
    action_requested = Signal(str, object)
    action_cancel_requested = Signal(str)
    browser_requested = Signal()

    def _session_runtime(self, session_id=None):
        if session_id is None:
            session_id = (
                self._runtime_session_id
                if self._runtime_session_id is not None
                else (self._current_session_id or "")
            )
        key = str(session_id or "")
        runtime = self._session_runtimes.get(key)
        if runtime is None:
            runtime = _SessionRuntime(self, key)
            self._session_runtimes[key] = runtime
        return runtime

    def _run_in_session_runtime(
            self, session_id, callback, *args, **kwargs):
        """在指定会话的隔离运行状态中执行异步回调。"""

        previous = self._runtime_session_id
        self._runtime_session_id = str(session_id or "")
        try:
            return callback(*args, **kwargs)
        finally:
            self._runtime_session_id = previous

    def _visible_session_runtime(self):
        return self._session_runtime(self._current_session_id)

    _agent = property(
        lambda self: self._session_runtime().agent,
        lambda self, value: setattr(
            self._session_runtime(), "agent", value),
    )
    _worker = _session_runtime_property("worker")
    _pending_chunks = _session_runtime_property("pending_chunks")
    _stream_text = _session_runtime_property("stream_text")
    _pending_tool_calls = _session_runtime_property(
        "pending_tool_calls")
    _assistant_bubble = _session_runtime_property(
        "assistant_bubble")
    _pending_action_trace = _session_runtime_property(
        "pending_action_trace")
    _pending_action_text = _session_runtime_property(
        "pending_action_text")
    _pending_action_status = _session_runtime_property(
        "pending_action_status")
    _plan_question_card = _session_runtime_property(
        "plan_question_card")
    _plan_question_action = _session_runtime_property(
        "plan_question_action")
    _plan_question_session_id = _session_runtime_property(
        "plan_question_session_id")
    _approval_card = _session_runtime_property("approval_card")
    _approval_entry = _session_runtime_property("approval_entry")
    _approval_timeout_entry = _session_runtime_property(
        "approval_timeout_entry")
    _active_agent_run_id = _session_runtime_property(
        "active_run_id")
    _active_agent_run_session_id = _session_runtime_property(
        "active_run_session_id")
    _active_agent_step_id = _session_runtime_property(
        "active_step_id")
    _active_agent_plan_item_id = _session_runtime_property(
        "active_plan_item_id")
    _pause_requested = _session_runtime_property("pause_requested")
    _paused_agent_run_id = _session_runtime_property("paused_run_id")
    _parallel_worker = _session_runtime_property("parallel_worker")
    _parallel_action = _session_runtime_property("parallel_action")
    _parallel_trace = _session_runtime_property("parallel_trace")
    _subagent_worker = _session_runtime_property("subagent_worker")
    _subagent_action = _session_runtime_property("subagent_action")
    _subagent_trace = _session_runtime_property("subagent_trace")
    _subagent_request = _session_runtime_property(
        "subagent_request")
    _subagent_history = _session_runtime_property("subagent_history")
    _subagent_tools = _session_runtime_property("subagent_tools")
    _subagent_tool_names = _session_runtime_property(
        "subagent_tool_names")
    _subagent_tool_rounds = _session_runtime_property(
        "subagent_tool_rounds")
    _subagent_tool_calls = _session_runtime_property(
        "subagent_tool_calls")
    _subagent_pending_calls = _session_runtime_property(
        "subagent_pending_calls")
    _subagent_workspace = _session_runtime_property("subagent_workspace")
    _subagent_permission_scope = _session_runtime_property(
        "subagent_permission_scope")
    _subagent_system_prompt = _session_runtime_property(
        "subagent_system_prompt")
    _subagent_access = _session_runtime_property("subagent_access")
    _subagent_tool_audit = _session_runtime_property(
        "subagent_tool_audit")
    _mcp_worker = _session_runtime_property("mcp_worker")
    _mcp_action = _session_runtime_property("mcp_action")
    _mcp_trace = _session_runtime_property("mcp_trace")
    _post_send_attachment_worker = _session_runtime_property(
        "post_send_attachment_worker")
    _post_send_attachment_context = _session_runtime_property(
        "post_send_attachment_context")
    _post_send_attachment_trace = _session_runtime_property(
        "post_send_attachment_trace")
    _review_worker = _session_runtime_property("review_worker")
    _review_context = _session_runtime_property("review_context")
    _final_answer_fallback_requested = _session_runtime_property(
        "final_answer_fallback_requested")
    _final_answer_fallback_active = _session_runtime_property(
        "final_answer_fallback_active")
    _busy = _session_runtime_property("busy")
    _background_action = _session_runtime_property(
        "background_action")
    _agent_callback_epoch = _session_runtime_property(
        "callback_epoch")
    _stream_timer = _session_runtime_property("stream_timer")

    @property
    def _pending_tool_queue(self):
        return self._agent.pending_actions

    @_pending_tool_queue.setter
    def _pending_tool_queue(self, actions):
        self._agent.pending_actions = actions

    @property
    def _pending_action(self):
        return self._agent.current_action

    @_pending_action.setter
    def _pending_action(self, action):
        self._agent.current_action = action

    @property
    def _pending_action_session_id(self):
        return self._agent.current_session_id

    @_pending_action_session_id.setter
    def _pending_action_session_id(self, session_id):
        self._agent.current_session_id = session_id

    @property
    def _cancel_pending_action(self):
        return self._agent.cancel_requested

    @_cancel_pending_action.setter
    def _cancel_pending_action(self, value):
        self._agent.cancel_requested = value

    @property
    def _agent_steps(self):
        return self._agent.steps

    @_agent_steps.setter
    def _agent_steps(self, value):
        self._agent.steps = value

    @property
    def _agent_history(self):
        return self._agent.history

    @_agent_history.setter
    def _agent_history(self, history):
        self._agent.history = history

    @property
    def _last_browser_observation(self):
        return self._agent.last_browser_observation

    @_last_browser_observation.setter
    def _last_browser_observation(self, observation):
        self._agent.last_browser_observation = observation

    def __init__(self, data_dir, parent=None):
        super().__init__(parent)
        self._runtime_session_id = None
        self._session_runtimes = {}
        self._current_session_id = None
        self._agent_callback_epoch = 0
        # 不同会话可以同时请求模型，但浏览器、工作区进程和部分通讯页面
        # 仍共用宿主资源。用单执行通道串行化宿主动作，并把异步结果送回
        # 真正发起动作的会话。
        self._host_action_session_id = None
        self._host_action_call_id = ""
        self._host_action_queue = []
        self._data_dir = os.path.abspath(data_dir)
        self._default_workspace = ensure_default_agent_workspace(
            self._data_dir)
        pet_config.configure(
            data_dir=os.path.join(self._data_dir, "desktop_pet"))
        self._settings = pet_config.load_config()
        self._store = AIChatStore(
            os.path.join(self._data_dir, "ai_chat.db"))
        self._mcp = McpManager(
            os.path.join(self._data_dir, "mcp_servers.json"))
        self._plugins = AnxiaohuPluginManager(self._data_dir)
        self._project_name = self._store.bootstrap_project("默认项目")
        self._store.interrupt_running_agent_runs()
        self._worker = None
        self._closing = False
        self._assistant_bubble = None
        self._message_widgets = []
        self._edit_summary_cards = []
        self._plan_question_summary_cards = []
        self._busy = False
        self._background_action = False
        self._updating_runtime_controls = False
        self._updating_session_controls = False
        try:
            default_folder = normalize_workspace_root(
                self._settings.get("ai_agent_workspace")
                or self._settings.get("agent_workspace"))
        except ValueError:
            default_folder = ""
        self._draft_session_settings = {
            "project_folder": default_folder,
            "permission_scope": PERMISSION_SCOPE_WORKSPACE,
            "interaction_mode": INTERACTION_MODE_AGENT,
            "autonomy": AUTONOMY_STANDARD,
        }
        self._pending_chunks = ""
        self._stream_text = ""
        self._pending_tool_calls = []
        self._pending_action_trace = None
        self._pending_action_text = ""
        self._pending_action_status = "running"
        self._plan_question_card = None
        self._plan_question_action = None
        self._plan_question_session_id = ""
        self._active_agent_run_id = None
        self._active_agent_run_session_id = None
        self._active_agent_step_id = None
        self._active_agent_plan_item_id = None
        self._pause_requested = False
        self._paused_agent_run_id = None
        self._final_answer_fallback_requested = False
        self._final_answer_fallback_active = False
        self._timeline_dialog = None
        self._parallel_worker = None
        self._parallel_action = None
        self._parallel_trace = None
        self._subagent_worker = None
        self._subagent_action = None
        self._subagent_trace = None
        self._subagent_request = {}
        self._reset_subagent_tool_state()
        self._mcp_worker = None
        self._mcp_action = None
        self._mcp_trace = None
        self._attachments = []
        self._attachment_loader = None
        self._attachment_loading = False
        self._post_send_attachment_worker = None
        self._post_send_attachment_context = None
        self._post_send_attachment_trace = None
        self._session_drafts = {}
        self._action_catalog = {"categories": [], "tools": []}
        self._background_model_worker = None
        self._startup_model_profile_id = ""
        self.setObjectName("aiChatPage")
        self.setStyleSheet(_AI_PAGE_STYLE)
        self._build_ui()
        self._reload_sessions()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        main = QWidget()
        main.setObjectName("aiChatMain")
        main_lo = QVBoxLayout(main)
        main_lo.setContentsMargins(0, 0, 0, 0)
        main_lo.setSpacing(0)

        header = QWidget()
        header.setObjectName("aiChatHeader")
        header.setFixedHeight(52)
        header_lo = QHBoxLayout(header)
        header_lo.setContentsMargins(20, 7, 5, 7)
        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        self._title = QLabel("新对话")
        self._title.setObjectName("aiChatTitle")
        title_col.addWidget(self._title)
        self._status = QLabel()
        self._status.setObjectName("aiChatStatus")
        title_col.addWidget(self._status)
        header_lo.addLayout(title_col)
        header_lo.addStretch(1)
        self._header_mcp = QPushButton("MCP")
        self._header_mcp.setObjectName("aiToolButton")
        self._header_mcp.setToolTip(
            "管理 MCP 外部工具服务器")
        self._header_mcp.clicked.connect(self.open_mcp_dialog)
        header_lo.addWidget(self._header_mcp)
        self._header_memory = QPushButton("记忆")
        self._header_memory.setObjectName("aiToolButton")
        self._header_memory.setToolTip(
            "管理安小护长期记忆")
        self._header_memory.clicked.connect(
            self.open_memory_dialog)
        header_lo.addWidget(self._header_memory)
        self._header_plugins = QPushButton("插件")
        self._header_plugins.setObjectName("aiToolButton")
        self._header_plugins.setToolTip(
            "管理本地声明式插件")
        self._header_plugins.clicked.connect(self.open_plugins_dialog)
        header_lo.addWidget(self._header_plugins)
        self._header_timeline = QPushButton("任务记录")
        self._header_timeline.setObjectName("aiToolButton")
        self._header_timeline.setToolTip(
            "查看安小护任务、工具步骤和恢复记录")
        self._header_timeline.clicked.connect(
            self.open_agent_timeline)
        header_lo.addWidget(self._header_timeline)
        self._header_settings = QPushButton("模型设置")
        self._header_settings.setObjectName("aiToolButton")
        self._header_settings.clicked.connect(self.open_settings)
        header_lo.addWidget(self._header_settings)
        self._header_browser = QPushButton("浏览器")
        self._header_browser.setObjectName("aiToolButton")
        self._header_browser.setToolTip(
            "打开安小护内嵌浏览器")
        self._header_browser.clicked.connect(
            self.browser_requested.emit)
        header_lo.addWidget(self._header_browser)
        main_lo.addWidget(header)

        self._message_scroll = QScrollArea()
        self._message_scroll.setObjectName("aiMessageScroll")
        self._message_scroll.setWidgetResizable(True)
        self._message_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._message_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._message_host = QWidget()
        self._message_host.setObjectName("aiMessageHost")
        self._message_host.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        self._message_layout = QVBoxLayout(self._message_host)
        self._message_layout.setSizeConstraint(
            QLayout.SizeConstraint.SetMinAndMaxSize)
        self._message_layout.setContentsMargins(32, 26, 32, 26)
        self._message_layout.setSpacing(16)
        self._message_layout.addStretch(1)
        self._message_scroll.setWidget(self._message_host)
        self._message_scroll.viewport().installEventFilter(self)
        main_lo.addWidget(self._message_scroll, 1)

        composer_frame = QFrame()
        composer_frame.setObjectName("aiComposerFrame")
        composer_lo = QVBoxLayout(composer_frame)
        composer_lo.setContentsMargins(20, 6, 20, 14)
        composer_lo.setSpacing(0)

        self._composer_shell = QWidget()
        self._composer_shell.setObjectName("aiComposerShell")
        self._composer_shell.setMaximumWidth(900)
        self._composer_shell.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        shell_lo = QVBoxLayout(self._composer_shell)
        shell_lo.setContentsMargins(0, 0, 0, 0)
        shell_lo.setSpacing(6)

        context_row = QHBoxLayout()
        context_row.setContentsMargins(4, 0, 4, 0)
        context_row.setSpacing(4)
        # 保留隐藏字段以兼容当前会话状态读取与恢复；可见入口统一为工作区选择器。
        self._session_folder = QLineEdit(self)
        self._session_folder.setObjectName("aiSessionFolderPath")
        self._session_folder.setReadOnly(True)
        self._session_folder.setPlaceholderText(self._default_workspace)
        self._session_folder.hide()
        self._session_folder_button = QPushButton("选择", self)
        self._session_folder_button.setObjectName("aiSessionFolderButton")
        self._session_folder_button.setCursor(
            Qt.CursorShape.PointingHandCursor)
        self._session_folder_button.setToolTip(
            "选择当前对话使用的项目文件夹")
        self._session_folder_button.clicked.connect(
            self._choose_session_folder)
        self._session_folder_button.hide()
        self._session_project = AgentChoiceComboBox()
        self._session_project.setObjectName("aiWorkspaceSelector")
        self._session_project.setMinimumWidth(110)
        self._session_project.setMaximumWidth(320)
        self._session_project.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents)
        self._session_project.currentIndexChanged.connect(
            self._on_session_project_changed)
        self._session_project.popup_requested.connect(
            self._show_project_popup)
        context_row.addWidget(self._session_project)
        context_row.addStretch(1)
        shell_lo.addLayout(context_row)

        self._composer_box = QFrame()
        self._composer_box.setObjectName("aiComposerBox")
        self._composer_box.setMinimumHeight(88)
        composer_box_lo = QVBoxLayout(self._composer_box)
        composer_box_lo.setContentsMargins(10, 8, 10, 8)
        composer_box_lo.setSpacing(2)

        self._attachment_scroll = QScrollArea()
        self._attachment_scroll.setObjectName("aiAttachmentScroll")
        self._attachment_scroll.setWidgetResizable(True)
        self._attachment_scroll.setFixedHeight(58)
        self._attachment_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._attachment_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._attachment_bar = QWidget()
        self._attachment_bar.setObjectName("aiAttachmentBar")
        self._attachment_layout = QHBoxLayout(self._attachment_bar)
        self._attachment_layout.setContentsMargins(0, 0, 0, 0)
        self._attachment_layout.setSpacing(6)
        self._attachment_scroll.setWidget(self._attachment_bar)
        self._attachment_scroll.hide()
        composer_box_lo.addWidget(self._attachment_scroll)

        self._input = ChatInput()
        self._input.setObjectName("aiComposer")
        self._input.setPlaceholderText(
            "描述你想要构建的内容，/ 调用指令，@ 文件或对话")
        self._input.submitted.connect(self.send_message)
        self._input.textChanged.connect(
            self._on_composer_text_changed)
        self._input.files_dropped.connect(
            self._add_dropped_files)
        self._input.image_pasted.connect(self._add_pasted_image)
        composer_box_lo.addWidget(self._input, 1)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 1, 0, 0)
        bottom.setSpacing(2)
        self._attach_button = QPushButton("＋", self._composer_box)
        self._attach_button.setObjectName("aiAttachButton")
        self._attach_button.setToolTip("添加图片或文本文件")
        self._attach_button.setCursor(
            Qt.CursorShape.PointingHandCursor)
        self._attach_button.clicked.connect(
            self._show_attachment_menu)
        self._attach_button.hide()

        self._session_mode = AgentChoiceComboBox()
        self._session_mode.setObjectName("aiSessionSettingCombo")
        self._session_mode.setMinimumWidth(72)
        self._session_mode.setMaximumWidth(116)
        for key in INTERACTION_MODES:
            self._session_mode.addItem(
                INTERACTION_MODE_LABELS.get(key, key), key)
        self._session_mode.setToolTip(
            "Ask：只读问答；Plan：只读调查并制定计划；"
            "Agent：在权限范围内执行工具")
        self._session_mode.currentIndexChanged.connect(
            self._on_session_mode_changed)
        self._session_mode.setToolTip(
            "交互模式：Ask 只读问答，Plan 制定计划，Agent 执行任务")
        self._session_mode.popup_requested.connect(
            self._show_mode_popup)
        bottom.addWidget(self._session_mode)

        self._session_permission = AgentChoiceComboBox()
        self._session_permission.setObjectName("aiSessionSettingCombo")
        self._session_permission.setMinimumWidth(154)
        self._session_permission.setMaximumWidth(240)
        for key in PERMISSION_SCOPES:
            self._session_permission.addItem(
                QIcon(_dsh_icon_pixmap(
                    "feedback"
                    if key == PERMISSION_SCOPE_READONLY
                    else "shield",
                    14,
                )),
                _PERMISSION_SCOPE_TITLES.get(
                    key, PERMISSION_SCOPE_LABELS.get(key, key)),
                key,
            )
        self._session_permission.setToolTip(
            "仅可查看：只能读取和分析；"
            "工作区内修改：文件和路径限制在项目文件夹；"
            "完全权限：允许工作区外路径和 PowerShell")
        self._session_permission.currentIndexChanged.connect(
            self._on_session_permission_changed)
        self._session_permission.popup_requested.connect(
            self._show_permission_popup)
        bottom.addWidget(self._session_permission)

        self._session_autonomy = AgentChoiceComboBox()
        self._session_autonomy.setObjectName("aiSessionSettingCombo")
        self._session_autonomy.setMinimumWidth(74)
        self._session_autonomy.setMaximumWidth(110)
        for key in AUTONOMY_LEVELS:
            self._session_autonomy.addItem(
                AUTONOMY_LABELS.get(key, key), key)
        self._session_autonomy.setToolTip(
            "自主等级：谨慎每项操作都确认；标准沿用工具确认规则；"
            "放开仅保留工作区高风险确认")
        self._session_autonomy.currentIndexChanged.connect(
            self._on_session_autonomy_changed)
        self._session_autonomy.popup_requested.connect(
            self._show_autonomy_popup)
        bottom.addWidget(self._session_autonomy)
        self._composer_hint = QLabel(
            "Enter 发送 · Shift+Enter 换行")
        self._composer_hint.setObjectName("aiComposerHint")
        self._composer_hint.hide()
        bottom.addStretch(1)
        self._model_selector = AdaptiveComboBox()
        self._model_selector.setObjectName("aiModelSelector")
        self._model_selector.setMinimumWidth(64)
        self._model_selector.setMaximumWidth(360)
        self._model_selector.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._model_selector.setToolTip(
            "选择当前模型；未配置模型的档案可直接点“配置模型…”")
        self._model_selector.currentIndexChanged.connect(
            self._on_model_selector_changed)
        bottom.addWidget(self._model_selector)
        self._effort_button = QPushButton("中")
        self._effort_button.setObjectName("aiEffortButton")
        self._effort_button.ensurePolished()
        effort_metrics = QFontMetrics(self._effort_button.font())
        effort_width = max(
            effort_metrics.horizontalAdvance(label)
            for label in ("Low", "Medium", "High", "Max", "默认")
        ) + 16
        self._effort_button.setFixedWidth(max(56, effort_width))
        self._effort_button.setToolTip("选择推理强度")
        self._effort_button.setCursor(
            Qt.CursorShape.PointingHandCursor)
        self._effort_button.clicked.connect(self._show_effort_popup)
        bottom.addWidget(self._effort_button)
        self._effort_popup = EffortPopup(self)
        self._effort_popup.effort_changed.connect(self._set_effort)
        self._stop_button = QPushButton("停止生成")
        self._stop_button.setObjectName("aiStopButton")
        self._stop_button.hide()
        self._stop_button.clicked.connect(self.stop_generation)
        bottom.addWidget(self._stop_button)
        self._send_button = SendArrowButton()
        self._send_button.setObjectName("aiSendButton")
        self._send_button.setToolTip("发送")
        self._send_button.setAccessibleName("发送")
        self._send_button.setCursor(
            Qt.CursorShape.PointingHandCursor)
        self._send_button.clicked.connect(self.send_message)
        bottom.addWidget(self._send_button)
        composer_box_lo.addLayout(bottom)
        shell_lo.addWidget(self._composer_box)
        shell_row = QHBoxLayout()
        shell_row.setContentsMargins(0, 0, 0, 0)
        shell_row.setSpacing(0)
        shell_row.addStretch(1)
        shell_row.addWidget(self._composer_shell, 100)
        shell_row.addStretch(1)
        composer_lo.addLayout(shell_row)
        main_lo.addWidget(composer_frame)

        self._mode_popup = DshChoicePopup(self)
        self._mode_popup.choice_selected.connect(
            self._choose_session_mode)
        self._project_popup = DshChoicePopup(self)
        self._project_popup.choice_selected.connect(
            self._choose_session_project)
        self._permission_popup = DshChoicePopup(self)
        self._permission_popup.choice_selected.connect(
            self._choose_session_permission)
        self._autonomy_popup = DshChoicePopup(self)
        self._autonomy_popup.choice_selected.connect(
            self._choose_session_autonomy)
        self._slash_popup = DshSlashPopup(self)
        self._slash_popup.command_requested.connect(
            self._execute_slash_command)
        self._refresh_plugin_slash_commands()

        root.addWidget(main, 1)
        self._refresh_runtime_selectors()
        self._update_model_status()
        self._sync_send_enabled()
        QTimer.singleShot(0, self._fetch_models_on_startup)

    def _update_model_status(self, state="当前模型"):
        config = AIChatConfig.from_settings(self._settings)
        provider = PROVIDERS.get(
            config.provider, (None, None, config.provider or "自定义"))[2]
        if config.api_key:
            scope = (
                "项目 {} · ".format(self._project_name)
                if self._project_name else ""
            )
            self._status.setText(
                "{}{} · {} · {} · {}".format(
                    scope,
                    state,
                    provider,
                    model_display_name(
                        config.model) if config.model else "未设置模型",
                    (_EFFORT_LABELS.get(
                        config.reasoning_level, "Medium")
                     if config.reasoning_enabled
                     else _EFFORT_OFF_LABEL),
                ))
            self._status.setToolTip(
                "{}\n{}".format(
                    config.base_url,
                    config.model,
                ))
        else:
            self._status.setText("尚未配置模型")
            self._status.setToolTip("")

    def _refresh_runtime_selectors(self):
        self._updating_runtime_controls = True
        try:
            sync_active_profile_from_settings(self._settings)
            profiles = self._settings.get("ai_profiles") or []
            active_id = str(
                self._settings.get("ai_active_profile") or "")
            self._model_selector.clear()
            selected_index = -1
            for profile in profiles:
                models = list(profile.get("models") or [])
                current_model = str(
                    profile.get("model") or "").strip()
                if current_model and current_model not in models:
                    models.append(current_model)
                header_index = self._model_selector.count()
                self._model_selector.addItem(
                    "配置：{}（{}）".format(
                        profile.get("name") or "未命名配置",
                        "{} 个模型".format(len(models))
                        if models else "未配置模型",
                    ))
                model_item = self._model_selector.model().item(
                    header_index)
                if model_item is not None:
                    model_item.setEnabled(False)
                    model_item.setData(True, _MODEL_HEADER_ROLE)
                    font = model_item.font()
                    font.setBold(True)
                    model_item.setFont(font)
                    model_item.setForeground(
                        QColor(COLOR_TEXT_SECONDARY))
                for raw_model in models:
                    model_name = str(raw_model or "").strip()
                    if not model_name:
                        continue
                    index = self._model_selector.count()
                    self._model_selector.addItem(
                        model_display_name(model_name),
                        (str(profile.get("id") or ""), model_name),
                    )
                    if (
                        str(profile.get("id") or "") == active_id
                        and model_name == current_model
                    ):
                        selected_index = index
                if not models:
                    action_index = self._model_selector.count()
                    self._model_selector.addItem(
                        "配置模型…",
                        (
                            "__configure_profile__",
                            str(profile.get("id") or ""),
                        ),
                    )
                    action_item = self._model_selector.model().item(
                        action_index)
                    if action_item is not None:
                        action_item.setForeground(
                            QColor(_CHAT_ACCENT))
            if selected_index >= 0:
                self._model_selector.setCurrentIndex(selected_index)
            else:
                self._model_selector.setCurrentIndex(-1)
                self._model_selector.setPlaceholderText("先获取模型")
            self._model_selector.view().doItemsLayout()
            self._model_selector.updateGeometry()
            self._refresh_effort_control()
        finally:
            self._updating_runtime_controls = False

    def _refresh_effort_control(self):
        config = AIChatConfig.from_settings(self._settings)
        self._effort_button.setText(
            (_EFFORT_LABELS.get(
                config.reasoning_level, "Medium")
             if config.reasoning_enabled
             else _EFFORT_OFF_LABEL))
        self._effort_button.setEnabled(
            config.reasoning_enabled and not self._busy)
        self._effort_popup.set_state(
            config.reasoning_level, config.model)

    def _fetch_models_on_startup(self):
        if self._closing:
            return
        sync_active_profile_from_settings(self._settings)
        config = AIChatConfig.from_settings(self._settings)
        profile = active_profile(self._settings)
        saved_models = profile.get("models")
        if (
            isinstance(saved_models, list)
            and any(str(item or "").strip() for item in saved_models)
        ):
            return
        if not config.base_url or not config.api_key:
            return
        worker = ModelListWorker(
            config.base_url, config.api_key, self)
        self._startup_model_profile_id = str(
            profile.get("id") or "")
        self._background_model_worker = worker
        worker.models_loaded.connect(
            self._on_startup_models_loaded)
        worker.failed.connect(
            self._on_startup_models_failed)
        worker.finished.connect(
            self._on_background_models_finished)
        worker.start()

    def _on_startup_models_loaded(self, models):
        sync_active_profile_from_settings(self._settings)
        profile_id = self._startup_model_profile_id
        profile = next(
            (
                item
                for item in (self._settings.get(
                    "ai_profiles") or [])
                if str(item.get("id") or "") == profile_id
            ),
            None,
        )
        if profile is None:
            return
        models = [
            str(model).strip()
            for model in (models or [])
            if str(model).strip()
        ]
        if not models:
            return
        profile["models"] = models
        if not str(profile.get("model") or "").strip():
            profile["model"] = models[0]
        if str(self._settings.get("ai_active_profile") or "") == (
                profile_id):
            activate_profile(self._settings, profile_id)
        pet_config.save_config(self._settings)
        self._refresh_runtime_selectors()
        self._update_model_status()
        self.settings_changed.emit(dict(self._settings))

    def _on_startup_models_failed(self, _message):
        # 启动时静默失败，用户仍可在模型设置里手动重试。
        self._startup_model_profile_id = ""

    def _on_background_models_finished(self):
        worker = self._background_model_worker
        self._background_model_worker = None
        if worker is not None:
            if worker.isRunning():
                worker.wait()
            worker.deleteLater()
        self._startup_model_profile_id = ""

    def _persist_runtime_ai_choice(self):
        pet_config.save_config(self._settings)
        self.settings_changed.emit(dict(self._settings))
        self._update_model_status()

    def _on_model_selector_changed(self, _index):
        if self._updating_runtime_controls:
            return
        selected = self._model_selector.currentData()
        if (
            isinstance(selected, (tuple, list))
            and len(selected) == 2
            and selected[0] == "__configure_profile__"
        ):
            profile_id = str(selected[1] or "")
            self._updating_runtime_controls = True
            try:
                self._model_selector.setCurrentIndex(-1)
            finally:
                self._updating_runtime_controls = False
            if profile_id and activate_profile(
                    self._settings, profile_id):
                self._persist_runtime_ai_choice()
            self._refresh_runtime_selectors()
            QTimer.singleShot(0, self.open_settings)
            return
        if isinstance(selected, (tuple, list)) and len(selected) == 2:
            profile_id, model = selected
        else:
            profile_id = str(
                self._settings.get("ai_active_profile") or "")
            model = self._model_selector.currentText().strip()
        if not model:
            return
        if profile_id and activate_profile(self._settings, profile_id):
            profile = active_profile(self._settings)
            profile["model"] = str(model)
        self._settings["ai_model"] = model
        self._refresh_effort_control()
        self._persist_runtime_ai_choice()

    def _show_effort_popup(self):
        config = AIChatConfig.from_settings(self._settings)
        if not config.reasoning_enabled:
            return
        self._effort_popup.set_state(
            config.reasoning_level,
            model_display_name(config.model))
        self._effort_popup.show_near(self._effort_button)

    def _set_effort(self, effort):
        config = AIChatConfig.from_settings(self._settings)
        if not config.reasoning_enabled:
            return
        effort = (
            effort if effort in _EFFORT_LABELS else "medium")
        self._settings["ai_reasoning_effort"] = effort
        self._effort_button.setText(_EFFORT_LABELS[effort])
        self._effort_popup.set_state(
            effort,
            self._model_selector.currentText())
        self._persist_runtime_ai_choice()

    def _sync_send_enabled(self):
        self._send_button.setEnabled(
            not self._busy
            and not self._attachment_loading
            and not self._pending_action_is_elsewhere()
            and bool(
                self._input.toPlainText().strip()
                or self._attachments
            ))

    def _pending_action_is_elsewhere(self):
        if not (
            self._pending_action is not None
            and self._pending_action_session_id
            and self._pending_action_session_id
            != self._current_session_id
        ):
            return False
        runtime = self._session_runtimes.get(
            str(self._pending_action_session_id or ""))
        if (
            runtime is not None
            and runtime.paused_run_id
            and not runtime.active_run_id
        ):
            return False
        return True

    def _on_composer_text_changed(self):
        self._sync_send_enabled()
        self._update_slash_popup()

    def _update_slash_popup(self):
        popup = getattr(self, "_slash_popup", None)
        if popup is None:
            return
        text = self._input.toPlainText()
        if (
            self._session_controls_locked()
            or not text.startswith("/")
            or "\n" in text
        ):
            popup.hide()
            return
        query = text[1:].strip()
        if query != getattr(popup, "_query", ""):
            popup.refresh(query)
        if popup.has_matches():
            popup.show_near(self._composer_box)
        else:
            popup.hide()

    @staticmethod
    def _set_combo_data(combo, value):
        index = combo.findData(value)
        if index >= 0 and index != combo.currentIndex():
            combo.setCurrentIndex(index)

    def _show_autonomy_popup(self):
        if (
            self._session_controls_locked()
            or not hasattr(self, "_autonomy_popup")
        ):
            return
        current = normalize_autonomy(
            self._session_autonomy.currentData())
        self._autonomy_popup.set_choices(
            tuple(
                {
                    "key": key,
                    "label": AUTONOMY_LABELS[key],
                    "description": AUTONOMY_DESCRIPTIONS[key],
                    "icon": "shield" if key != AUTONOMY_AUTONOMOUS
                    else "model",
                }
                for key in AUTONOMY_LEVELS
            ),
            current,
        )
        self._autonomy_popup.show_near(self._session_autonomy)

    def _choose_session_autonomy(self, key):
        if self._session_controls_locked():
            return
        level = normalize_autonomy(key)
        self._set_combo_data(self._session_autonomy, level)
        self._refresh_autonomy_chip_text()

    def _refresh_autonomy_chip_text(self):
        if not hasattr(self, "_session_autonomy"):
            return
        level = normalize_autonomy(self._session_autonomy.currentData())
        mode = normalize_interaction_mode(
            self._session_mode.currentData())
        suffix = "（Ask/Plan 下仅只读工具生效）" if mode != "agent" else ""
        self._session_autonomy.setToolTip(
            "自主等级：{}。{}{}".format(
                AUTONOMY_LABELS[level],
                AUTONOMY_DESCRIPTIONS[level],
                suffix,
            ))

    def _refresh_permission_chip_text(self):
        if not hasattr(self, "_session_permission"):
            return
        mode = normalize_interaction_mode(
            self._session_mode.currentData())
        scope = normalize_permission_scope(
            self._session_permission.currentData())
        for key, title in _PERMISSION_SCOPE_TITLES.items():
            index = self._session_permission.findData(key)
            if index >= 0:
                self._session_permission.setItemText(index, title)
        self._session_permission.ensurePolished()
        chip_width = min(
            240,
            max(154, self._session_permission.sizeHint().width() + 8),
        )
        self._session_permission.setFixedWidth(chip_width)
        tooltip = "{}：{}".format(
            _PERMISSION_SCOPE_TITLES.get(
                scope, PERMISSION_SCOPE_LABELS.get(scope, scope)),
            _PERMISSION_SCOPE_DESCRIPTIONS.get(scope, ""),
        )
        if (
            mode != INTERACTION_MODE_AGENT
            and scope != PERMISSION_SCOPE_READONLY
        ):
            tooltip += "（Ask/Plan 模式下仍只使用只读工具）"
        self._session_permission.setToolTip(tooltip)
        self._refresh_autonomy_chip_text()

    def _show_mode_popup(self):
        if (
            self._session_controls_locked()
            or not hasattr(self, "_mode_popup")
        ):
            return
        self._mode_popup.set_choices(
            (
                {
                    "key": "ask",
                    "label": "Ask",
                    "description": "只读问答，不执行修改工具",
                    "icon": "feedback",
                },
                {
                    "key": "plan",
                    "label": "Plan",
                    "description": "调查项目并制定可执行计划",
                    "icon": "plan",
                },
                {
                    "key": "agent",
                    "label": "Agent",
                    "description": "按权限范围执行工具和任务",
                    "icon": "model",
                },
            ),
            self._session_mode.currentData(),
        )
        self._mode_popup.show_near(self._session_mode)

    def _choose_session_mode(self, mode):
        if self._session_controls_locked():
            return
        mode = normalize_interaction_mode(mode)
        self._set_combo_data(self._session_mode, mode)
        self._refresh_permission_chip_text()

    def _show_permission_popup(self):
        if (
            self._session_controls_locked()
            or not hasattr(self, "_permission_popup")
        ):
            return
        scope = normalize_permission_scope(
            self._session_permission.currentData())
        self._permission_popup.set_choices(
            tuple(
                {
                    "key": key,
                    "label": _PERMISSION_SCOPE_TITLES.get(key, key),
                    "description": _PERMISSION_SCOPE_DESCRIPTIONS.get(
                        key, ""),
                    "icon": "feedback"
                    if key == PERMISSION_SCOPE_READONLY
                    else "shield",
                }
                for key in PERMISSION_SCOPES
            ),
            scope,
        )
        self._permission_popup.show_near(
            self._session_permission)

    def _show_project_popup(self):
        if (
            self._session_controls_locked()
            or not hasattr(self, "_project_popup")
        ):
            return
        choices = [{
            "key": "",
            "label": "默认工作区",
            "icon": "folder",
        }]
        choices.extend(
            {
                "key": name,
                "label": name,
                "icon": "folder",
            }
            for name in self._store.projects()
        )
        choices.append({
            "key": "__choose_folder__",
            "label": "选择项目文件夹…",
            "icon": "folder",
        })
        self._project_popup.set_choices(
            choices,
            self._session_project.currentData(),
        )
        self._project_popup.show_near(self._session_project)

    def _choose_session_project(self, project_name):
        if self._session_controls_locked():
            return
        if project_name == "__choose_folder__":
            self._choose_session_folder()
            return
        self._set_combo_data(self._session_project, project_name)

    def _choose_session_permission(self, key):
        if self._session_controls_locked():
            return
        scope = normalize_permission_scope(key)
        if key not in PERMISSION_SCOPES:
            return
        self._set_combo_data(self._session_permission, scope)
        self._refresh_permission_chip_text()
        self._sync_send_enabled()

    def _execute_slash_command(self, command):
        popup = getattr(self, "_slash_popup", None)
        if popup is not None:
            popup.hide()
        text = self._input.toPlainText()
        if text.startswith("/"):
            self._input.clear()
        binding = self._plugins.command(command)
        if binding is not None:
            self._input.setPlainText("/{} ".format(binding.slash_key))
            cursor = self._input.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            self._input.setTextCursor(cursor)
            self._input.setFocus()
            return
        if command == "file":
            self._show_attachment_menu()
        elif command == "folder":
            self._choose_folder()
        elif command == "goal":
            self._input.setPlainText("目标：\n验收标准：\n")
            cursor = self._input.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            self._input.setTextCursor(cursor)
        elif command == "plan":
            self._choose_session_mode("plan")
        elif command == "permission":
            QTimer.singleShot(0, self._show_permission_popup)
        elif command == "model":
            QTimer.singleShot(0, self._model_selector.showPopup)
        elif command == "export":
            self._export_current_session()
        elif command == "remember":
            self._input.setPlainText("/remember ")
            cursor = self._input.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            self._input.setTextCursor(cursor)
        elif command == "forget":
            self.open_memory_dialog()
        elif command == "mcp":
            self.open_mcp_dialog()
        elif command == "plugins":
            self.open_plugins_dialog()
        elif command == "run":
            self.open_agent_timeline()
        elif command == "browser":
            self.browser_requested.emit()
        if not self._input.toPlainText():
            self._input.setFocus()

    def _export_current_session(self):
        session = (
            self._store.session(self._current_session_id)
            if self._current_session_id else None)
        if session is None:
            show_warning(self, "无法导出", "当前还没有可以导出的对话。")
            return
        messages = self._store.messages(session.id, limit=1000)
        if not messages:
            show_warning(self, "无法导出", "当前对话还没有消息。")
            return
        safe_title = "".join(
            "_" if char in '\\/:*?"<>|' else char
            for char in session.title.strip() or "安小护对话")
        target, _selected = QFileDialog.getSaveFileName(
            self,
            "导出当前对话",
            os.path.join(
                os.path.expanduser("~"), "{}.md".format(safe_title)),
            "Markdown (*.md);;文本文件 (*.txt)",
        )
        if not target:
            return
        if not os.path.splitext(target)[1]:
            target += ".md"
        sections = [
            "# {}".format(session.title or "安小护对话"),
            "",
            "> 项目：{}  ".format(session.project_name or "默认项目"),
            "> 导出时间：{}".format(
                datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            "",
        ]
        for message in messages:
            role = "用户" if message.role == "user" else "安小护"
            sections.extend([
                "## {}".format(role),
                "",
                message.content.strip(),
                "",
            ])
        temporary = ""
        try:
            directory = os.path.dirname(os.path.abspath(target))
            with tempfile.NamedTemporaryFile(
                    "w",
                    encoding="utf-8-sig",
                    newline="\n",
                    delete=False,
                    dir=directory,
                    suffix=".tmp") as handle:
                temporary = handle.name
                handle.write("\n".join(sections).rstrip() + "\n")
            os.replace(temporary, target)
            temporary = ""
        except OSError as exc:
            show_warning(self, "导出失败", str(exc))
            return
        finally:
            if temporary:
                try:
                    os.remove(temporary)
                except OSError:
                    pass
        show_information(
            self, "导出完成", "当前对话已保存到：\n{}".format(target))

    def _show_attachment_menu(self):
        menu = prepare_menu(QMenu(self))
        add_files = menu.addAction("添加文件…")
        add_folder = menu.addAction("添加文件夹…")
        anchor = (
            self._attach_button
            if self._attach_button.isVisible()
            else self._input
        )
        chosen = menu.exec(anchor.mapToGlobal(
            QPoint(0, -menu.sizeHint().height() - 4)))
        if chosen == add_files:
            self._choose_files()
        elif chosen == add_folder:
            self._choose_folder()

    def _choose_files(self):
        paths, _selected_filter = QFileDialog.getOpenFileNames(
            self,
            "添加图片、文档或文本文件",
            "",
            (
                "支持的文件 (*.png *.jpg *.jpeg *.gif *.webp *.bmp "
                "*.pdf *.docx *.pptx *.odt "
                "*.txt *.md *.json *.xml *.csv *.log *.yaml *.yml "
                "*.py *.js *.ts *.java *.c *.h *.cpp *.cs *.go *.rs "
                "*.html *.css *.sql);;所有文件 (*.*)"
            ),
        )
        if paths:
            self._add_files(paths, background=True)

    def _choose_folder(self):
        path = QFileDialog.getExistingDirectory(
            self, "添加文件夹")
        if path:
            self._add_files([path], background=True)

    def _append_attachment_item(self, item):
        if len(self._attachments) >= MAX_ATTACHMENTS:
            show_warning(
                self, "无法添加附件",
                "最多添加 {} 个附件。".format(MAX_ATTACHMENTS))
            return False
        total = sum(current["size"] for current in self._attachments)
        if total + item["size"] > MAX_TOTAL_BYTES:
            show_warning(
                self, "无法添加附件",
                "附件总大小不能超过 {}。".format(
                    format_size(MAX_TOTAL_BYTES)))
            return False
        self._attachments.append(item)
        self._refresh_attachments()
        self._sync_send_enabled()
        return True

    def _add_pasted_image(self, image):
        if (
            self._attachment_loading
            or (
                self._session_controls_locked()
                and not self._background_action
            )
        ):
            return
        config = AIChatConfig.from_settings(self._settings)
        if not config.input_image:
            show_warning(
                self, "当前模型未启用图片输入",
                "请先在模型设置的“输入类型”中勾选“图片”。")
            return
        fd, path = tempfile.mkstemp(
            prefix="anxiaohu_paste_", suffix=".png")
        os.close(fd)
        try:
            if not image.save(path, "PNG"):
                raise AttachmentError("无法读取剪贴板图片。")
            item = load_attachment(path)
            item["name"] = "粘贴图片-{}.png".format(
                datetime.now().strftime("%Y%m%d-%H%M%S"))
            self._append_attachment_item(item)
        except AttachmentError as exc:
            show_warning(self, "无法添加截图", str(exc))
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def _add_files(self, paths, background=False):
        if (
            self._attachment_loading
            or (
                self._session_controls_locked()
                and not self._background_action
            )
        ):
            return
        paths = list(paths or [])
        if not paths:
            return
        if background:
            self._start_attachment_loading(paths)
            return
        items, errors = self._load_attachment_batch(paths)
        self._apply_loaded_attachment_items(items, errors)

    def _add_dropped_files(self, paths):
        self._add_files(paths, background=True)

    @staticmethod
    def _load_attachment_batch(paths):
        items = []
        errors = []
        for path in paths:
            try:
                items.append(load_attachment(path, defer_pdf=True))
            except AttachmentError as exc:
                errors.append(str(exc))
            except Exception as exc:
                errors.append(
                    "读取 {} 失败：{}".format(
                        os.path.basename(path), exc))
        return items, errors

    def _start_attachment_loading(self, paths):
        worker = AttachmentLoadWorker(paths, self, defer_pdf=True)
        self._attachment_loader = worker
        self._attachment_loading = True
        self.busy_changed.emit(True)
        self._attach_button.setEnabled(False)
        self._send_button.setEnabled(False)
        self._update_model_status(
            "正在添加附件")
        worker.loaded.connect(self._on_attachment_loading_loaded)
        worker.finished.connect(self._on_attachment_loading_finished)
        worker.start()

    def _on_attachment_loading_loaded(self, items, errors):
        self._apply_loaded_attachment_items(items, errors)

    def _on_attachment_loading_finished(self):
        worker = self._attachment_loader
        self._attachment_loader = None
        self._attachment_loading = False
        # Loading temporarily locks navigation so the result cannot land in
        # another conversation. Once complete, keep a generation running in
        # a different conversation from re-locking the sidebar.
        self._set_busy(
            self._busy,
            background_action=self._background_action,
        )
        self._update_model_status()
        if worker is not None:
            worker.deleteLater()

    def _apply_loaded_attachment_items(self, items, errors):
        errors = list(errors or [])
        existing = {
            os.path.normcase(item["path"])
            for item in self._attachments
        }
        total = sum(item["size"] for item in self._attachments)
        for item in items or []:
            if len(self._attachments) >= MAX_ATTACHMENTS:
                errors.append(
                    "最多添加 {} 个附件。".format(MAX_ATTACHMENTS))
                break
            normalized = os.path.normcase(
                os.path.abspath(item["path"]))
            if normalized in existing:
                continue
            config = AIChatConfig.from_settings(self._settings)
            if item.get("kind") == "image" and not config.input_image:
                errors.append(
                    "{}：当前模型未启用图片输入。".format(
                        item.get("name")))
                continue
            if (
                item.get("kind") in ("text", "document", "folder")
                and not config.input_text
            ):
                errors.append(
                    "{}：当前模型未启用文本输入。".format(
                        item.get("name")))
                continue
            if total + item["size"] > MAX_TOTAL_BYTES:
                errors.append(
                    "附件总大小不能超过 {}。".format(
                        format_size(MAX_TOTAL_BYTES)))
                break
            self._attachments.append(item)
            existing.add(normalized)
            total += item["size"]
        self._refresh_attachments()
        self._sync_send_enabled()
        if errors:
            show_warning(
                self, "部分附件未添加",
                "\n".join(dict.fromkeys(errors)))

    def _refresh_attachments(self):
        while self._attachment_layout.count():
            item = self._attachment_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._attachment_cards = []
        for index, attachment in enumerate(self._attachments):
            chip = AttachmentCard(
                attachment, compact=True, removable=True)
            chip.remove_requested.connect(
                lambda checked=False, i=index: self._remove_attachment(i))
            self._attachment_layout.addWidget(chip)
            self._attachment_cards.append(chip)
        self._attachment_layout.addStretch(1)
        self._attachment_scroll.setVisible(bool(self._attachments))

    def _remove_attachment(self, index):
        if 0 <= index < len(self._attachments):
            self._attachments.pop(index)
            self._refresh_attachments()
            self._sync_send_enabled()

    def _reload_sessions(self, select_id=None, reload_current=False):
        current = select_id or self._current_session_id
        all_sessions = self._store.sessions()
        sessions = [
            session for session in all_sessions
            if session.project_name == self._project_name
        ]
        ids = {session.id for session in sessions}
        if current not in ids:
            current = sessions[0].id if sessions else None
        if current is None:
            self._current_session_id = current
            self._load_current_session()
        elif current != self._current_session_id or reload_current:
            self._current_session_id = current
            self._load_current_session()
        self.sessions_updated.emit(
            [(session.id, session.title) for session in sessions],
            current or "",
        )
        self.projects_updated.emit(
            self._store.projects(), self._project_name)
        self.navigation_updated.emit(
            self._store.projects(),
            [
                (
                    session.id,
                    session.title,
                    session.project_name,
                )
                for session in all_sessions
            ],
            self._project_name,
            current or "",
        )
        self._refresh_session_controls()
        self._sync_send_enabled()
        self._refresh_agent_controls()

    def _refresh_session_controls(self):
        if not hasattr(self, "_session_project"):
            return
        session = (
            self._store.session(self._current_session_id)
            if self._current_session_id else None)
        projects = self._store.projects()
        project_name = (
            session.project_name if session is not None
            else self._project_name)
        if session is not None:
            scope = session.permission_scope
            mode = session.interaction_mode
            folder = session.project_folder
            autonomy = session.autonomy
        else:
            scope = self._draft_session_settings["permission_scope"]
            mode = self._draft_session_settings["interaction_mode"]
            folder = self._draft_session_settings["project_folder"]
            autonomy = self._draft_session_settings["autonomy"]
        effective_folder = str(folder or "").strip()
        if not effective_folder:
            effective_folder = self._default_workspace
        self._updating_session_controls = True
        try:
            folder_icon = QIcon(_dsh_icon_pixmap("folder", 14))
            self._session_project.clear()
            self._session_project.addItem(
                folder_icon, "默认工作区", "")
            for name in projects:
                self._session_project.addItem(
                    folder_icon, name, name)
            project_index = self._session_project.findData(project_name)
            self._session_project.setCurrentIndex(
                project_index if project_index >= 0 else 0)
            self._session_project.setToolTip(
                "{}\n项目文件夹：{}".format(
                    self._session_project.currentText(),
                    effective_folder,
                )
            )
            mode_index = self._session_mode.findData(mode)
            self._session_mode.setCurrentIndex(max(0, mode_index))
            scope_index = self._session_permission.findData(scope)
            self._session_permission.setCurrentIndex(max(0, scope_index))
            autonomy_index = self._session_autonomy.findData(autonomy)
            self._session_autonomy.setCurrentIndex(
                max(0, autonomy_index))
            self._session_folder.setText(folder)
            self._session_folder.setCursorPosition(0)
            self._session_folder.setToolTip(effective_folder)
        finally:
            self._updating_session_controls = False
        self._refresh_permission_chip_text()

    def _remember_session_setting(self, **changes):
        session_id = self._current_session_id
        if session_id:
            self._store.update_session_settings(
                session_id, **changes)
        else:
            self._draft_session_settings.update(changes)

    def _on_session_mode_changed(self):
        if (
            self._updating_session_controls
            or self._session_controls_locked()
        ):
            return
        mode = normalize_interaction_mode(
            self._session_mode.currentData())
        self._remember_session_setting(interaction_mode=mode)
        self._refresh_permission_chip_text()

    def _on_session_permission_changed(self):
        if (
            self._updating_session_controls
            or self._session_controls_locked()
        ):
            return
        scope = normalize_permission_scope(
            self._session_permission.currentData())
        self._remember_session_setting(permission_scope=scope)
        self._refresh_permission_chip_text()

    def _on_session_autonomy_changed(self):
        if (
            self._updating_session_controls
            or self._session_controls_locked()
        ):
            return
        level = normalize_autonomy(
            self._session_autonomy.currentData())
        self._remember_session_setting(autonomy=level)
        self._refresh_autonomy_chip_text()

    def _on_session_project_changed(self):
        if (
            self._updating_session_controls
            or self._session_controls_locked()
        ):
            return
        project_name = str(
            self._session_project.currentData() or "").strip()
        session_id = self._current_session_id
        if session_id:
            changes = {"project_name": project_name}
            if not project_name:
                changes["project_folder"] = ""
            self._store.update_session_settings(
                session_id, **changes)
            self._project_name = project_name
            self._reload_sessions(session_id)
        else:
            if not project_name:
                self._draft_session_settings["project_folder"] = ""
            self._project_name = project_name
            self._reload_sessions()
        self._refresh_current_session_activity()

    def _choose_session_folder(self):
        if self._session_controls_locked():
            return
        current = self._session_folder.text().strip()
        directory = QFileDialog.getExistingDirectory(
            self,
            "选择当前对话的项目文件夹",
            current or os.path.expanduser("~"),
        )
        if not directory:
            return
        folder = normalize_workspace_root(directory)
        if not folder:
            show_warning(
                self, "项目文件夹无效",
                "请选择存在且可访问的文件夹。")
            return
        self._remember_session_setting(project_folder=folder)
        self._refresh_session_controls()

    def sync_session_state(self):
        self._reload_sessions(
            self._current_session_id, reload_current=True)

    def set_action_catalog(self, categories=None, tools=None):
        """由宿主注入工具箱分类和外部工具清单，供系统提示使用。"""
        self._action_catalog = {
            "categories": [
                str(item).strip() for item in (categories or [])
                if str(item).strip()
            ],
            "tools": [
                str(item).strip() for item in (tools or [])
                if str(item).strip()
            ],
        }

    def select_project(self, project_name):
        project_name = str(project_name or "")
        if project_name == self._project_name:
            return
        if project_name and project_name not in self._store.projects():
            return
        self._save_composer_draft()
        self._project_name = project_name
        self._current_session_id = None
        self._reload_sessions()
        self._restore_composer_draft()
        self._refresh_current_session_activity()

    def new_project(self):
        name, ok = get_text(
            self,
            "新建安小护项目",
            "请输入项目名称",
            text="新项目",
        )
        if not ok or not str(name or "").strip():
            return
        actual = self._store.create_project(str(name).strip())
        if not actual:
            return
        self._save_composer_draft()
        self._project_name = actual
        self._current_session_id = None
        self._reload_sessions()
        self._restore_composer_draft()
        self._refresh_current_session_activity()

    def rename_project(self, project_name):
        project_name = str(project_name or "")
        if not project_name:
            return
        title, ok = get_text(
            self,
            "编辑安小护项目",
            "请输入新的项目名称",
            text=project_name,
        )
        if not ok or not str(title or "").strip():
            return
        new_name = str(title).strip()
        actual = self._store.rename_project(
            project_name, new_name)
        if actual == project_name:
            return
        if self._project_name == project_name:
            self._project_name = actual
        self._reload_sessions(self._current_session_id)

    def delete_project(self, project_name):
        project_name = str(project_name or "")
        if not project_name:
            return
        sessions = self._store.sessions(project_name)
        if any(
            self._session_has_active_task(session.id)
            for session in sessions
        ):
            show_warning(
                self,
                "项目正在执行任务",
                "该项目中有会话正在生成或执行任务。"
                "请等待任务结束，或切回该会话停止任务后再移除项目。",
            )
            return
        if not ask_yes_no(
            self,
            "移除安小护项目",
            "确定移除项目「{}」及其 {} 个会话吗？".format(
                project_name, len(sessions)),
            confirm_text="移除",
            danger=True,
        ):
            return
        self._save_composer_draft()
        removed_session_ids = {
            session.id for session in sessions
        }
        self._store.delete_project(project_name)
        for session_id in removed_session_ids:
            self.session_removed.emit(session_id)
            self._session_drafts.pop(session_id, None)
        if self._project_name == project_name:
            projects = self._store.projects()
            self._project_name = projects[0] if projects else ""
        self._current_session_id = None
        self._reload_sessions()
        self._restore_composer_draft()
        self._refresh_current_session_activity()

    def select_session(self, session_id):
        if not session_id:
            return
        if session_id == self._current_session_id:
            return
        if self._store.session(session_id) is None:
            return
        self._save_composer_draft()
        self._current_session_id = session_id
        self._load_current_session()
        self._restore_composer_draft()
        self._refresh_session_controls()
        self._refresh_current_session_activity()
        self.sessions_updated.emit(
            [
                (session.id, session.title)
                for session in self._store.sessions(self._project_name)
            ],
            session_id,
        )
        self._sync_send_enabled()
        self._start_next_host_action()

    def open_session(self, project_name, session_id):
        project_name = str(project_name or "")
        session = self._store.session(session_id)
        if session is None or session.project_name != project_name:
            return
        if project_name != self._project_name:
            self.select_project(project_name)
        self.select_session(session_id)

    def _clear_messages(self):
        self._assistant_bubble = None
        self._pending_action_trace = None
        self._plan_question_card = None
        self._approval_card = None
        self._edit_summary_cards = []
        self._plan_question_summary_cards = []
        while self._message_layout.count():
            item = self._message_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self._message_widgets = []

    def _load_current_session(self):
        self._last_browser_observation = None
        self._clear_messages()
        session = (
            self._store.session(self._current_session_id)
            if self._current_session_id else None)
        self._title.setText(session.title if session else "新对话")
        messages = (
            self._store.messages(session.id, limit=200)
            if session else [])
        if not messages:
            empty_state = QWidget()
            empty_state.setObjectName("aiEmptyState")
            empty_layout = QVBoxLayout(empty_state)
            empty_layout.setContentsMargins(0, 0, 0, 0)
            empty_layout.setSpacing(8)
            eyebrow = QLabel("✳ 安小护")
            eyebrow.setObjectName("aiEmptyEyebrow")
            eyebrow.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            empty_layout.addWidget(eyebrow)
            prompt = QLabel(
                "我们应该在「{}」中做些什么？".format(
                    self._project_name)
                if self._project_name
                else "我们应该在安护百宝箱中做些什么？"
            )
            prompt.setObjectName("aiEmptyPrompt")
            prompt.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            prompt.setWordWrap(False)
            empty_layout.addWidget(prompt)
            hint = QLabel("描述任务，或用 / 调用指令、@ 引用文件和对话")
            hint.setObjectName("aiEmptyHint")
            hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            empty_layout.addWidget(hint)
            self._message_layout.addStretch(1)
            self._message_layout.addWidget(
                empty_state, 0, Qt.AlignmentFlag.AlignHCenter)
            self._message_layout.addStretch(1)
            self._restore_pending_action_trace()
            self._restore_active_stream_view()
            return
        for message in messages:
            edit_summaries = [
                dict(item)
                for item in list(message.attachments or [])
                if (
                    isinstance(item, dict)
                    and item.get("kind") == "agent_edit_summary"
                )
            ]
            plan_question_summaries = [
                dict(item)
                for item in list(message.attachments or [])
                if (
                    isinstance(item, dict)
                    and item.get("kind") == "agent_plan_question"
                )
            ]
            approval_summaries = [
                dict(item)
                for item in list(message.attachments or [])
                if (
                    isinstance(item, dict)
                    and item.get("kind") == "agent_approval_summary"
                )
            ]
            plan_question_answer = any(
                (
                    isinstance(item, dict)
                    and item.get("kind")
                    in {
                        "agent_plan_question_answer",
                        "agent_approval_summary",
                    }
                )
                for item in list(message.attachments or [])
            )
            display_attachments = [
                item
                for item in list(message.attachments or [])
                if (
                    isinstance(item, dict)
                    and item.get("kind") not in {
                        "agent_edit_summary",
                        "agent_plan_question",
                        "agent_plan_question_answer",
                        "agent_approval_summary",
                    }
                )
            ]
            if message.role == "user" or display_attachments:
                alignment = (
                    Qt.AlignmentFlag.AlignRight
                    if message.role == "user"
                    else Qt.AlignmentFlag.AlignLeft
                )
                self._append_attachment_strip(
                    attachment_display_items(
                        display_attachments,
                        message.request_content,
                    ),
                    alignment,
                )
            for summary in edit_summaries:
                self._append_edit_summary_card(summary)
            for summary in plan_question_summaries:
                self._append_plan_question_summary(summary)
            for summary in approval_summaries:
                self._append_plan_question_summary(summary)
            if plan_question_answer:
                continue
            if (
                    not edit_summaries
                    and not plan_question_summaries
                    and not approval_summaries):
                self._append_bubble(
                    message.role,
                    message.content,
                    created_at=message.created_at)
        self._message_layout.addStretch(1)
        self._restore_pending_action_trace()
        self._restore_active_stream_view()
        self._scroll_to_bottom(force=True)

    def _append_bubble(self, role, content, created_at=0.0):
        bubble = MessageBubble(
            role, content, created_at=created_at)
        item = bubble
        if role == "user":
            item = UserMessageItem(bubble)
            bubble.edit_requested.connect(self._edit_user_message)
            bubble.retry_requested.connect(self._retry_user_message)
        self._update_message_column_geometry()
        alignment = (
            Qt.AlignmentFlag.AlignRight
            if role == "user"
            else Qt.AlignmentFlag.AlignLeft
        )
        if self._message_layout.count() > 0:
            last = self._message_layout.itemAt(
                self._message_layout.count() - 1)
            if last is not None and last.spacerItem() is not None:
                self._message_layout.insertWidget(
                    self._message_layout.count() - 1,
                    item,
                    0,
                    alignment,
                )
            else:
                self._message_layout.addWidget(
                    item, 0, alignment)
        else:
            self._message_layout.addWidget(
                item, 0, alignment)
        # Rich-text width depends on the page stylesheet. Install the bubble
        # before measuring its natural width so it does not get sized with the
        # application's default font and wrap the final glyph.
        bubble.ensurePolished()
        bubble.text_label.ensurePolished()
        bubble.fit_width(
            self._bubble_width_limit(),
            self._comfortable_bubble_width(role),
        )
        self._message_widgets.append(bubble)
        return bubble

    def _edit_user_message(self, content):
        if self._busy or self._session_controls_locked():
            return
        self._input.setPlainText(str(content or ""))
        cursor = self._input.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self._input.setTextCursor(cursor)
        self._input.setFocus()
        self._sync_send_enabled()

    def _retry_user_message(self, content):
        if self._busy or self._session_controls_locked():
            return
        text = str(content or "")
        if not text.strip():
            return
        self._input.setPlainText(text)
        self.send_message()

    def _append_edit_summary_card(self, summary):
        card = EditSummaryCard(summary)
        card.setFixedWidth(min(760, self._bubble_width_limit()))
        card.view_changes_requested.connect(
            self._show_edit_summary_changes)
        self._insert_chat_widget(
            card, Qt.AlignmentFlag.AlignLeft)
        self._edit_summary_cards.append(card)
        self._ensure_trailing_stretch()
        return card

    def _append_plan_question_summary(
            self, summary, *, pin_to_bottom=False):
        summary = summary or {}
        question = str(summary.get("question") or "")
        answer_text = str(
            summary.get("answer_text") or "")
        answer_kind = str(
            summary.get("answer_kind") or "option")
        card = PlanQuestionSummary(
            question,
            answer_text,
            answer_kind=answer_kind,
            summary_title=str(
                summary.get("summary_title")
                or "已询问 1 个问题"),
            summary_icon=str(
                summary.get("summary_icon") or "?"),
        )
        card.setFixedWidth(min(760, self._bubble_width_limit()))
        if pin_to_bottom:
            self._pin_chat_widget_to_bottom(card)
        else:
            self._insert_chat_widget(
                card, Qt.AlignmentFlag.AlignLeft)
        self._plan_question_summary_cards.append(card)
        if not pin_to_bottom:
            self._ensure_trailing_stretch()
        return card

    def _show_edit_summary_changes(self, summary):
        run_id = str((summary or {}).get("run_id") or "")
        if not run_id:
            return
        artifacts = [
            artifact
            for artifact in self._store.agent_artifacts(run_id)
            if artifact.kind == "edited_file"
        ]
        dialog = EditSummaryDialog(
            summary, artifacts, self.window())
        dialog.exec()

    def _insert_chat_widget(self, widget, alignment=None):
        if self._message_layout.count() > 0:
            last = self._message_layout.itemAt(
                self._message_layout.count() - 1)
            if last is not None and last.spacerItem() is not None:
                index = self._message_layout.count() - 1
                if alignment is None:
                    self._message_layout.insertWidget(index, widget)
                else:
                    self._message_layout.insertWidget(
                        index, widget, 0, alignment)
                return
        if alignment is None:
            self._message_layout.addWidget(widget)
        else:
            self._message_layout.addWidget(
                widget, 0, alignment)

    def _pin_chat_widget_to_bottom(self, widget):
        """把等待回答的卡片固定在对话区底部，类似 Codex 的当前提问。"""
        self._ensure_trailing_stretch()
        index = self._message_layout.count() - 1
        item = self._message_layout.itemAt(index)
        if item is not None and item.spacerItem() is not None:
            self._message_layout.takeAt(index)
        self._message_layout.addStretch(1)
        self._message_layout.addWidget(
            widget, 0, Qt.AlignmentFlag.AlignLeft)

    def _release_chat_widget_pin(self, widget):
        if widget is None:
            return
        index = self._message_layout.indexOf(widget)
        if index > 0:
            item = self._message_layout.itemAt(index - 1)
            if item is not None and item.spacerItem() is not None:
                self._message_layout.takeAt(index - 1)
        self._ensure_trailing_stretch()

    def _append_tool_trace(
            self, text, status="running", *, defer=False):
        trace = ToolTrace(text)
        trace.set_text(text, status)
        if defer:
            trace.hide()
            return trace
        self._insert_chat_widget(trace)
        self._ensure_trailing_stretch()
        self._scroll_to_bottom(force=True)
        return trace

    def _restore_pending_action_trace(self):
        approval_card = self._restore_host_action_approval()
        if approval_card is not None:
            return approval_card
        action = self._pending_action
        if (
            action is None
            or not self._current_session_id
            or self._pending_action_session_id
            != self._current_session_id
        ):
            return None
        runtime = self._session_runtime()
        if runtime.paused_run_id and not runtime.active_run_id:
            return None
        if action.name == "ask_user_question":
            return self._present_plan_question(action)
        text = (
            self._pending_action_text
            or self._tool_running_text(action)
        )
        status = self._pending_action_status or "running"
        self._pending_action_trace = self._append_tool_trace(
            text, status)
        return self._pending_action_trace

    @staticmethod
    def _action_risk_level(action, risk_level=None):
        if risk_level in TOOL_RISKS:
            return risk_level
        return tool_risk(action.name, action.arguments)

    @staticmethod
    def _host_action_approval_question(
            action, browser_context="", risk_level=""):
        description = str(action.description or "").strip()
        context = str(browser_context or "").strip()
        if len(context) > 1200:
            context = context[:1200].rstrip() + "…"
        risk = AIChatPage._action_risk_level(action, risk_level)
        lines = [
            "允许安小护执行“{}”吗？".format(action.title),
            "风险等级：{}（{}）".format(
                TOOL_RISK_LABELS[risk],
                TOOL_RISK_DESCRIPTIONS[risk]),
        ]
        if description:
            lines.append(description)
        if context:
            lines.append("操作上下文：{}".format(context))
        return "\n\n".join(lines)

    @staticmethod
    def _host_action_approval_options():
        return [
            {
                "label": "允许执行",
                "description": "本次仅批准这一个工具动作。",
            },
            {
                "label": "拒绝",
                "description": "不执行该动作，并告知模型继续处理。",
            },
        ]

    @staticmethod
    def _host_action_approval_message(action, answer_text):
        return "权限确认：{}。用户选择：{}。".format(
            action.title, answer_text)

    def _remove_approval_card(self):
        card = self._approval_card
        if card is None:
            return
        try:
            self._release_chat_widget_pin(card)
            self._message_layout.removeWidget(card)
            card.hide()
            card.setParent(None)
            card.deleteLater()
        except RuntimeError:
            pass
        self._approval_card = None

    def _restore_host_action_approval(self):
        entry = self._approval_entry
        if entry is None:
            return None
        session_id = str(
            self._current_session_id or "")
        action = entry.get("action")
        if (
            str(entry.get("session_id") or "") != session_id
            or self._host_action_session_id != session_id
            or action is None
            or self._agent.current_action is not action
        ):
            return None
        return self._present_host_action_approval(entry)

    def _present_host_action_approval(self, entry):
        session_id = str(
            self._current_session_id or "")
        action = entry.get("action") if entry else None
        if (
            action is None
            or str(entry.get("session_id") or "") != session_id
            or self._host_action_session_id != session_id
            or self._agent.current_action is not action
        ):
            return None
        browser_context = str(
            entry.get("browser_context") or "")
        risk_level = self._action_risk_level(
            action, entry.get("risk_level"))
        entry["risk_level"] = risk_level
        question = self._host_action_approval_question(
            action, browser_context, risk_level)
        self._remove_approval_card()
        self._discard_host_action_trace(entry)
        card = PlanQuestionCard(
            question,
            self._host_action_approval_options(),
            allow_custom=False,
            allow_skip=False,
        )
        card.setAccessibleName("确认安小护操作")
        card.answer_submitted.connect(
            lambda answer, current=entry:
            self._on_host_action_approval_answered(
                current, answer))
        card.setFixedWidth(min(760, self._bubble_width_limit()))
        self._pin_chat_widget_to_bottom(card)
        self._approval_card = card
        self._approval_entry = entry
        self._save_agent_checkpoint()
        if self._active_agent_run_id:
            self._store.add_agent_event(
                self._active_agent_run_id,
                "host_action_approval_requested",
                "工具需要当前会话确认。",
                step_id=self._active_agent_step_id,
                payload={
                    "tool": action.name,
                    "title": action.title,
                    "risk_level": risk_level,
                    "autonomy": str(
                        entry.get("autonomy") or AUTONOMY_STANDARD),
                },
            )
        self._set_busy(True)
        self._scroll_to_bottom(force=True)
        return card

    def _discard_host_action_trace(self, entry):
        trace = entry.get("trace") if entry else None
        if entry is not None:
            entry["trace"] = None
        if trace is None:
            return
        try:
            self._message_layout.removeWidget(trace)
            trace.hide()
            trace.setParent(None)
            trace.deleteLater()
        except RuntimeError:
            pass

    def _finalize_host_action_approval_ui(
            self, entry, action, answer_text):
        question = self._host_action_approval_question(
            action,
            str(entry.get("browser_context") or "")
            if entry else "",
            self._action_risk_level(
                action, entry.get("risk_level") if entry else None),
        )
        payload = {
            "kind": "agent_approval_summary",
            "question": question,
            "answer_text": answer_text,
            "answer_kind": "approval",
            "summary_title": "已确认 1 项权限",
            "summary_icon": "!",
        }
        self._remove_approval_card()
        self._discard_host_action_trace(entry)
        self._append_plan_question_summary(payload)
        self._approval_entry = None
        if self._current_session_id:
            self._store.add_message(
                self._current_session_id,
                "assistant",
                self._host_action_approval_message(
                    action, answer_text),
                attachments=[payload],
            )
            self._reload_sessions(self._current_session_id)
        self._scroll_to_bottom()

    def _on_host_action_approval_answered(self, entry, answer):
        action = entry.get("action") if entry else None
        if (
            self._closing
            or entry is None
            or action is None
            or self._approval_entry is not entry
            or self._agent.current_action is not action
            or self._host_action_session_id
            != str(self._current_session_id or "")
        ):
            return
        if not isinstance(answer, dict) or answer.get("kind") != "option":
            return
        try:
            option_index = int(answer.get("index"))
        except (TypeError, ValueError):
            return
        if option_index not in {1, 2}:
            return
        self._clear_approval_timeout(
            str(entry.get("session_id") or ""), entry)
        approved = option_index == 1
        answer_text = "允许执行" if approved else "拒绝执行"
        browser_context = str(
            entry.get("browser_context") or "")
        risk_level = self._action_risk_level(
            action, entry.get("risk_level"))
        self._record_agent_approval(
            action.title,
            (
                AgentApprovalStatus.APPROVED
                if approved else AgentApprovalStatus.DENIED
            ),
            details={
                "description": action.description,
                "browser_context": browser_context,
                "risk_level": risk_level,
                "autonomy": str(
                    entry.get("autonomy") or AUTONOMY_STANDARD),
            },
        )
        if self._active_agent_run_id:
            self._store.add_agent_event(
                self._active_agent_run_id,
                "host_action_approval_answered",
                (
                    "用户允许执行工具。"
                    if approved else "用户拒绝执行工具。"
                ),
                step_id=self._active_agent_step_id,
                payload={
                    "tool": action.name,
                    "approved": approved,
                    "risk_level": risk_level,
                },
            )
        self._finalize_host_action_approval_ui(
            entry, action, answer_text)
        if approved:
            trace = self._append_tool_trace(
                self._tool_running_text(action))
            entry["trace"] = trace
            self._execute_host_action(entry, trace)
            return
        self._host_action_session_id = None
        self._host_action_call_id = ""
        self._finish_tool_preflight_failure(
            action,
            "用户未授权执行该操作。",
            step_status=AgentStepStatus.CANCELLED,
        )
        self._start_next_host_action()

    def _cancel_waiting_host_action_approval(self, action):
        entry = self._approval_entry
        if (
            entry is None
            or action is None
            or entry.get("action") is not action
        ):
            return False
        self._clear_approval_timeout(
            str(entry.get("session_id") or ""), entry)
        message = "用户停止了等待确认的工具操作。"
        self._record_agent_approval(
            action.title,
            AgentApprovalStatus.CANCELLED,
            details={
                "description": action.description,
                "browser_context": str(
                    entry.get("browser_context") or ""),
                "risk_level": self._action_risk_level(
                    action, entry.get("risk_level")),
                "autonomy": str(
                    entry.get("autonomy") or AUTONOMY_STANDARD),
            },
        )
        if self._active_agent_run_id:
            self._store.add_agent_event(
                self._active_agent_run_id,
                "host_action_approval_cancelled",
                message,
                step_id=self._active_agent_step_id,
                payload={"tool": action.name},
            )
        self._finalize_host_action_approval_ui(
            entry, action, "已取消")
        self._host_action_session_id = None
        self._host_action_call_id = ""
        self._finish_agent_step(
            AgentStepStatus.CANCELLED,
            message,
            {"cancelled": True, "approval_waiting": True},
        )
        decision = self._agent.finish_action(
            action,
            AgentActionResult(
                False,
                message,
                {"cancelled": True, "approval_waiting": True},
                cancelled=True,
            ),
            record_result=False,
        )
        self._dispatch_agent_decision(decision)
        return True

    _APPROVAL_TIMEOUT_MAX_SECONDS = 86400

    def _approval_timeout_seconds(self):
        try:
            value = int(
                self._settings.get(
                    "ai_approval_timeout_seconds", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            value = 0
        return max(0, min(self._APPROVAL_TIMEOUT_MAX_SECONDS, value))

    def _schedule_approval_timeout(self, entry, session_id):
        timeout = self._approval_timeout_seconds()
        entry["approval_timeout_seconds"] = timeout
        runtime = self._session_runtime(session_id)
        runtime.approval_timer.stop()
        runtime.approval_timeout_entry = entry if timeout > 0 else None
        if timeout > 0:
            runtime.approval_timer.start(timeout * 1000)

    def _clear_approval_timeout(self, session_id, entry=None):
        runtime = self._session_runtimes.get(str(session_id or ""))
        if runtime is None:
            return
        if entry is None or runtime.approval_timeout_entry is entry:
            runtime.approval_timer.stop()
            runtime.approval_timeout_entry = None

    def _on_session_approval_timeout(self, session_id):
        if self._closing:
            return
        session_id = str(session_id or "")
        runtime = self._session_runtimes.get(session_id)
        if runtime is None or runtime.approval_timeout_entry is None:
            return
        entry = runtime.approval_timeout_entry
        self._run_in_session_runtime(
            session_id,
            self._handle_approval_timeout,
            session_id,
            entry,
        )

    def _handle_approval_timeout(self, session_id, entry):
        if self._closing or not isinstance(entry, dict):
            return
        runtime = self._session_runtime(session_id)
        action = entry.get("action")
        if (
            action is None
            or runtime.approval_timeout_entry is not entry
            or self._agent.current_action is not action
        ):
            if runtime.approval_timeout_entry is entry:
                runtime.approval_timer.stop()
                runtime.approval_timeout_entry = None
            return
        runtime.approval_timer.stop()
        runtime.approval_timeout_entry = None
        timeout = int(entry.get("approval_timeout_seconds") or 0)
        self._host_action_queue = [
            item for item in self._host_action_queue
            if item is not entry
        ]
        if runtime.approval_entry is entry:
            self._remove_approval_card()
            runtime.approval_entry = None
        self._discard_host_action_trace(entry)
        if (
            str(self._host_action_session_id or "") == session_id
            and str(self._host_action_call_id or "")
            == str(getattr(action, "call_id", "") or "")
        ):
            self._host_action_session_id = None
            self._host_action_call_id = ""
        risk_level = self._action_risk_level(
            action, entry.get("risk_level"))
        autonomy = str(
            entry.get("autonomy") or AUTONOMY_STANDARD)
        message = (
            "等待确认超时（{} 秒），该操作未执行；"
            "任务已暂停并可稍后恢复。".format(timeout)
        )
        self._record_agent_approval(
            action.title,
            AgentApprovalStatus.TIMED_OUT,
            details={
                "description": action.description,
                "browser_context": str(
                    entry.get("browser_context") or ""),
                "risk_level": risk_level,
                "autonomy": autonomy,
                "reason": "approval_timeout",
                "timeout_seconds": timeout,
            },
        )
        run_id = self._active_agent_run_id
        if run_id:
            self._store.add_agent_event(
                run_id,
                "host_action_approval_timed_out",
                message,
                step_id=self._active_agent_step_id,
                payload={
                    "tool": action.name,
                    "risk_level": risk_level,
                    "autonomy": autonomy,
                    "timeout_seconds": timeout,
                },
            )
            self._save_agent_checkpoint(run_id)
            self._store.update_agent_run_status(
                run_id,
                AgentRunStatus.PAUSED.value,
                error=message,
            )
            self._store.add_agent_event(
                run_id,
                "approval_timeout_paused",
                message,
                payload=self._agent.budget_snapshot(),
            )
            runtime.paused_run_id = run_id
            session = self._store.session(session_id)
            if session is not None:
                try:
                    self._store.add_message(
                        session_id, "assistant", message)
                except ValueError:
                    pass
        self._invalidate_agent_callbacks()
        runtime.active_run_id = None
        runtime.active_run_session_id = None
        runtime.active_step_id = None
        runtime.active_plan_item_id = None
        runtime.pause_requested = False
        runtime.final_answer_fallback_requested = False
        runtime.final_answer_fallback_active = False
        self._set_busy(False)
        if session_id == str(self._current_session_id or ""):
            self._append_tool_trace(message, "error")
            self._update_model_status("任务已暂停：等待确认超时")
            self._reload_sessions(self._current_session_id)
            self._scroll_to_bottom(force=True)
        self._start_next_host_action()

    def _schedule_question_timeout(self, action, session_id):
        timeout = self._approval_timeout_seconds()
        runtime = self._session_runtime(session_id)
        runtime.question_timer.stop()
        runtime.question_timeout_action = (
            action if timeout > 0 else None)
        runtime.question_timeout_seconds = timeout if timeout > 0 else 0
        if timeout > 0:
            runtime.question_timer.start(timeout * 1000)

    def _clear_question_timeout(self, session_id, action=None):
        runtime = self._session_runtimes.get(str(session_id or ""))
        if runtime is None:
            return
        if action is None or runtime.question_timeout_action is action:
            runtime.question_timer.stop()
            runtime.question_timeout_action = None
            runtime.question_timeout_seconds = 0

    def _on_session_question_timeout(self, session_id):
        if self._closing:
            return
        session_id = str(session_id or "")
        runtime = self._session_runtimes.get(session_id)
        if runtime is None or runtime.question_timeout_action is None:
            return
        self._run_in_session_runtime(
            session_id,
            self._handle_question_timeout,
            session_id,
        )

    def _handle_question_timeout(self, session_id):
        if self._closing:
            return
        runtime = self._session_runtime(session_id)
        action = runtime.question_timeout_action
        if (
            action is None
            or self._agent.current_action is not action
            or action.name != "ask_user_question"
        ):
            runtime.question_timer.stop()
            runtime.question_timeout_action = None
            runtime.question_timeout_seconds = 0
            return
        timeout = int(runtime.question_timeout_seconds or 0)
        runtime.question_timer.stop()
        runtime.question_timeout_action = None
        runtime.question_timeout_seconds = 0
        card = runtime.plan_question_card
        if card is not None:
            try:
                self._release_chat_widget_pin(card)
                card.hide()
                card.setParent(None)
                card.deleteLater()
            except RuntimeError:
                pass
        runtime.plan_question_card = None
        runtime.plan_question_action = None
        runtime.plan_question_session_id = ""
        message = (
            "等待回答超时（{} 秒），任务已暂停并可稍后恢复。".format(
                timeout)
        )
        run_id = self._active_agent_run_id
        if run_id:
            self._store.add_agent_event(
                run_id,
                "question_timed_out",
                message,
                step_id=self._active_agent_step_id,
                payload={
                    "timeout_seconds": timeout,
                    "question": str(
                        action.arguments.get("question") or "")
                    if isinstance(action.arguments, dict) else "",
                },
            )
            self._save_agent_checkpoint(run_id)
            self._store.update_agent_run_status(
                run_id,
                AgentRunStatus.PAUSED.value,
                error=message,
            )
            self._store.add_agent_event(
                run_id,
                "question_timeout_paused",
                message,
                payload=self._agent.budget_snapshot(),
            )
            runtime.paused_run_id = run_id
            if self._store.session(session_id) is not None:
                try:
                    self._store.add_message(
                        session_id, "assistant", message)
                except ValueError:
                    pass
        self._invalidate_agent_callbacks()
        runtime.active_run_id = None
        runtime.active_run_session_id = None
        runtime.active_step_id = None
        runtime.active_plan_item_id = None
        runtime.pause_requested = False
        runtime.final_answer_fallback_requested = False
        runtime.final_answer_fallback_active = False
        self._set_busy(False)
        if session_id == str(self._current_session_id or ""):
            self._append_tool_trace(message, "error")
            self._update_model_status("任务已暂停：等待回答超时")
            self._reload_sessions(self._current_session_id)
            self._scroll_to_bottom(force=True)

    def _present_plan_question(self, action):
        if (
            action is None
            or action.name != "ask_user_question"
            or not self._current_session_id
            or self._pending_action_session_id
            != self._current_session_id
        ):
            return None
        arguments = action.arguments
        card = PlanQuestionCard(
            arguments.get("question") or "",
            arguments.get("options") or [],
            allow_custom=arguments.get("allow_custom", True),
            allow_skip=arguments.get("allow_skip", True),
        )
        card.answer_submitted.connect(
            lambda answer, current=action:
            self._on_plan_question_answer(current, answer))
        card.setFixedWidth(min(760, self._bubble_width_limit()))
        self._pin_chat_widget_to_bottom(card)
        self._plan_question_card = card
        self._plan_question_action = action
        self._plan_question_session_id = self._current_session_id
        self._save_agent_checkpoint()
        if self._active_agent_run_id:
            self._store.add_agent_event(
                self._active_agent_run_id,
                "question_requested",
                "Plan 模式正在等待用户确认关键选择。",
                step_id=self._active_agent_step_id,
                payload={
                    "question": arguments.get("question") or "",
                    "options": arguments.get("options") or [],
                },
            )
        self._set_busy(True)
        self._scroll_to_bottom(force=True)
        return card

    @staticmethod
    def _plan_question_message_text(action):
        arguments = action.arguments if action is not None else {}
        lines = [str(arguments.get("question") or "").strip()]
        for index, option in enumerate(
                arguments.get("options") or [], 1):
            if not isinstance(option, dict):
                continue
            label = str(option.get("label") or "").strip()
            description = str(
                option.get("description") or "").strip()
            recommended = (
                "（推荐）" if option.get("recommended") else "")
            lines.append(
                "{}. {}{}".format(index, label, recommended))
            if description:
                lines.append("   {}".format(description))
        return "\n".join(line for line in lines if line)

    def _on_plan_question_answer(self, action, answer):
        if (
            self._closing
            or action is None
            or self._agent.current_action is not action
            or action.name != "ask_user_question"
            or self._active_agent_run_session_id
            != self._current_session_id
        ):
            return
        self._clear_question_timeout(
            self._current_session_id, action)
        if not isinstance(answer, dict):
            answer = {"kind": "skip"}
        kind = str(answer.get("kind") or "").strip()
        if kind == "option":
            label = str(answer.get("label") or "").strip()
            if not label:
                return
            message = "用户选择了：{}".format(label)
        elif kind == "custom":
            text = str(answer.get("text") or "").strip()
            if not text:
                return
            message = "用户自定义回答：{}".format(text)
        else:
            kind = "skip"
            message = "用户跳过了这个问题，请自行作出合理决定。"
            answer = {"kind": "skip"}
        question = str(action.arguments.get("question") or "").strip()
        answer_text = (
            str(answer.get("label") or "").strip()
            if kind == "option"
            else str(answer.get("text") or "").strip()
            if kind == "custom"
            else "跳过"
        )
        summary_answer_text = answer_text
        if (
            kind == "option"
            and answer.get("recommended")
            and "推荐" not in summary_answer_text
        ):
            summary_answer_text += "（推荐）"
        plan_question_payload = {
            "kind": "agent_plan_question",
            "question": question,
            "answer_text": summary_answer_text,
            "answer_kind": kind,
        }
        observation = {
            "ok": True,
            "message": message,
            "question": question,
            "answer": answer,
        }
        completed_step_id = self._finish_agent_step(
            AgentStepStatus.SUCCEEDED,
            message,
            observation,
        )
        decision = self._agent.finish_action(
            action,
            AgentActionResult(True, message, observation),
            step_id=completed_step_id,
        )
        if self._active_agent_run_id:
            self._store.add_agent_event(
                self._active_agent_run_id,
                "question_answered",
                message,
                step_id=completed_step_id,
                payload={"answer": answer},
            )
        if self._current_session_id:
            self._store.add_message(
                self._current_session_id,
                "assistant",
                self._plan_question_message_text(action),
                attachments=[plan_question_payload],
            )
            self._store.add_message(
                self._current_session_id,
                "user",
                answer_text,
                attachments=[{
                    "kind": "agent_plan_question_answer",
                }],
            )
            self._reload_sessions(self._current_session_id)
        card = self._plan_question_card
        if card is not None:
            self._release_chat_widget_pin(card)
            self._message_layout.removeWidget(card)
            card.hide()
            card.deleteLater()
            self._append_plan_question_summary(
                plan_question_payload)
        self._plan_question_action = None
        self._plan_question_session_id = ""
        self._plan_question_card = None
        self._scroll_to_bottom()
        self._dispatch_agent_decision(decision)

    def _append_download_card(self, info):
        card = DownloadResultCard(info)
        self._insert_chat_widget(card)
        self._ensure_trailing_stretch()
        self._scroll_to_bottom(force=True)
        return card

    def _append_attachment_strip(
            self, attachments, alignment=Qt.AlignmentFlag.AlignRight):
        items = [
            item for item in list(attachments or [])
            if isinstance(item, dict)
        ]
        if not items:
            return None
        strip = QWidget()
        strip.setObjectName("aiMessageAttachmentStrip")
        strip.setMaximumWidth(390)
        layout = QVBoxLayout(strip)
        layout.setContentsMargins(0, 0, 0, 4)
        layout.setSpacing(6)
        for item in items:
            card = AttachmentCard(item)
            layout.addWidget(card)
        self._insert_chat_widget(strip, alignment)
        return strip

    @staticmethod
    def _message_column_width_for(viewport):
        viewport = max(0, int(viewport))
        if viewport <= 0:
            return _MESSAGE_COLUMN_MIN
        inner = max(320, viewport - 64)
        target = max(
            _MESSAGE_COLUMN_MIN,
            int(viewport * _MESSAGE_COLUMN_RATIO),
        )
        target = min(target, _MESSAGE_COLUMN_MAX)
        return max(1, min(inner, target))

    def _bubble_width_limit(self):
        viewport = self._message_scroll.viewport().width()
        if viewport <= 0:
            viewport = max(320, self.width())
        return max(320, self._message_column_width_for(viewport))

    def _comfortable_bubble_width(self, role):
        if role == "assistant":
            return self._bubble_width_limit()
        viewport = self._message_scroll.viewport().width()
        return min(
            self._bubble_width_limit(),
            max(
                280,
                int(max(0, viewport)
                    * _USER_BUBBLE_COMFORTABLE_RATIO),
            ),
        )

    def _update_message_column_geometry(self):
        viewport = self._message_scroll.viewport().width()
        if viewport <= 0:
            return
        column = self._message_column_width_for(viewport)
        margin = max(32, (viewport - column) // 2)
        self._message_layout.setContentsMargins(
            margin, 26, margin, 26)
        if hasattr(self, "_composer_shell"):
            self._composer_shell.setMaximumWidth(
                max(320, column))

    def _fit_message_widths(self):
        if getattr(self, "_fitting_message_widths", False):
            return
        self._fitting_message_widths = True
        try:
            self._update_message_column_geometry()
            width = self._bubble_width_limit()
            if self._plan_question_card is not None:
                self._plan_question_card.setFixedWidth(
                    min(760, width))
            if self._approval_card is not None:
                try:
                    self._approval_card.setFixedWidth(
                        min(760, width))
                except RuntimeError:
                    pass
            for card in list(self._edit_summary_cards):
                try:
                    card.setFixedWidth(min(760, width))
                except RuntimeError:
                    continue
            for card in list(self._plan_question_summary_cards):
                try:
                    card.setFixedWidth(min(760, width))
                except RuntimeError:
                    continue
            for bubble in list(self._message_widgets):
                try:
                    bubble.fit_width(
                        width,
                        self._comfortable_bubble_width(bubble.role),
                    )
                except RuntimeError:
                    continue
        finally:
            self._fitting_message_widths = False

    def eventFilter(self, watched, event):
        if (
            watched is self._message_scroll.viewport()
            and event.type() == QEvent.Type.Resize
        ):
            self._fit_message_widths()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_message_widths()

    def _ensure_trailing_stretch(self):
        if self._message_layout.count() == 0:
            self._message_layout.addStretch(1)
            return
        last = self._message_layout.itemAt(
            self._message_layout.count() - 1)
        if last is None or last.spacerItem() is None:
            self._message_layout.addStretch(1)

    def _scroll_to_bottom(self, force=False):
        bar = self._message_scroll.verticalScrollBar()
        near_bottom = bar.maximum() - bar.value() <= 96

        def scroll():
            if force or near_bottom:
                bar.setValue(bar.maximum())
        QTimer.singleShot(0, scroll)

    def new_session(self):
        self._save_composer_draft()
        selected = self._effective_session_settings()
        selected_folder = self._selected_project_folder_setting()
        session = self._store.create_session(
            project_name=self._project_name,
            project_folder=selected_folder,
            permission_scope=selected["ai_agent_permission_scope"],
            interaction_mode=selected["ai_agent_interaction_mode"],
            autonomy=selected["ai_agent_autonomy"],
        )
        self._reload_sessions(session.id)
        self._restore_composer_draft(session.id)
        self._refresh_current_session_activity()
        self._input.setFocus()

    def _reset_composer(self):
        self._input.clear()
        self._attachments = []
        self._refresh_attachments()
        self._sync_send_enabled()

    def _save_composer_draft(self, session_id=None):
        session_id = str(
            session_id or self._current_session_id or "")
        if not session_id:
            return
        text = self._input.toPlainText()
        attachments = copy.deepcopy(self._attachments)
        if text or attachments:
            self._session_drafts[session_id] = {
                "text": text,
                "attachments": attachments,
            }
        else:
            self._session_drafts.pop(session_id, None)

    def _restore_composer_draft(self, session_id=None):
        session_id = str(
            session_id or self._current_session_id or "")
        draft = self._session_drafts.get(session_id) or {}
        if not draft:
            self._reset_composer()
            return
        self._input.setPlainText(str(draft.get("text") or ""))
        self._attachments = copy.deepcopy(
            draft.get("attachments") or [])
        self._refresh_attachments()
        self._sync_send_enabled()

    def delete_current_session(self):
        self.delete_session(self._current_session_id)

    def delete_session(self, session_id):
        session = (
            self._store.session(session_id)
            if session_id else None)
        if session is None:
            return
        if self._session_has_active_task(session.id):
            show_warning(
                self,
                "会话正在执行任务",
                "请等待任务结束，或切回该会话停止任务后再删除。",
            )
            return
        if not ask_yes_no(
                self, "删除对话",
                "确定删除对话「{}」吗？此操作无法恢复。".format(
                    session.title),
                confirm_text="删除", danger=True):
            return
        was_current = self._current_session_id == session.id
        self._store.delete_session(session.id)
        self.session_removed.emit(session.id)
        self._session_drafts.pop(session.id, None)
        if self._current_session_id == session.id:
            self._current_session_id = None
        self._reload_sessions()
        if was_current:
            self._restore_composer_draft()

    def rename_session(self, session_id):
        session = self._store.session(session_id)
        if session is None:
            return
        title, ok = get_text(
            self, "重命名对话", "请输入对话名称", text=session.title)
        if not ok or not str(title or "").strip():
            return
        self._store.rename_session(session.id, str(title).strip())
        current_id = self._current_session_id
        self._reload_sessions(
            current_id, reload_current=current_id == session.id)

    def open_settings(self):
        if self._busy and not self._background_action:
            return
        self._settings = pet_config.load_config()
        dialog = AIChatSettingsDialog(self._settings, self)
        dialog.profiles_changed.connect(
            self._apply_immediate_profile_change)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        self._settings.update(values)
        pet_config.save_config(self._settings)
        self._settings = pet_config.load_config()
        self._refresh_runtime_selectors()
        self._update_model_status("配置已保存")
        self.settings_changed.emit(dict(self._settings))

    def runtime_settings(self, session_id=None):
        return self._effective_session_settings(session_id)

    def active_host_action_session_id(self):
        """返回当前宿主工具动作所属会话，供控制器选择正确权限。"""

        return self._host_action_session_id

    def _effective_session_settings(self, session_id=None):
        settings = copy.deepcopy(self._settings)
        session = (
            self._store.session(session_id or self._current_session_id)
            if session_id or self._current_session_id else None)
        if session is not None:
            project_name = session.project_name
            project_folder = session.project_folder
            scope = settings_permission_scope({
                "permission_scope": session.permission_scope})
            mode = settings_interaction_mode({
                "interaction_mode": session.interaction_mode})
            level = normalize_autonomy(session.autonomy)
        else:
            project_name = self._project_name
            if hasattr(self, "_session_permission"):
                project_folder = self._session_folder.text().strip()
                scope = normalize_permission_scope(
                    self._session_permission.currentData())
                mode = normalize_interaction_mode(
                    self._session_mode.currentData())
                level = normalize_autonomy(
                    self._session_autonomy.currentData())
            else:
                defaults = self._draft_session_settings
                project_folder = defaults["project_folder"]
                scope = normalize_permission_scope(
                    defaults["permission_scope"])
                mode = normalize_interaction_mode(
                    defaults["interaction_mode"])
                level = normalize_autonomy(defaults["autonomy"])
        project_folder = str(project_folder or "").strip()
        if not project_folder:
            project_folder = self._default_workspace
        settings["ai_agent_project_name"] = project_name
        settings["ai_agent_workspace"] = project_folder
        settings["ai_agent_permission_scope"] = scope
        settings["ai_agent_interaction_mode"] = mode
        settings["ai_agent_autonomy"] = level
        # 会话模式取代旧的全局自动执行开关。Ask/Plan 只读，
        # Agent 由策略控制副作用；仅可查看权限即使处于 Agent 也强制只读。
        settings["ai_agent_permission_mode"] = (
            "auto"
            if (
                mode == INTERACTION_MODE_AGENT
                and scope != PERMISSION_SCOPE_READONLY
            )
            else "read_only")
        return settings

    @staticmethod
    def _prepare_agent_file_write(action, settings):
        """记录动作获得授权时的文件版本，恢复执行时做乐观锁校验。"""

        if action.name not in {
                "workspace_write", "workspace_patch"}:
            return
        path = resolve_workspace_path(
            normalize_workspace_root(
                settings.get("ai_agent_workspace")),
            action.arguments.get("path"),
            allow_root=False,
            permission_scope=settings.get(
                "ai_agent_permission_scope"),
        )
        action.arguments[_WRITE_GUARD_KEY] = file_revision(path)

    def _apply_immediate_profile_change(self, payload):
        if not isinstance(payload, dict):
            return
        profiles = payload.get("ai_profiles")
        if not isinstance(profiles, list):
            return
        settings = pet_config.load_config()
        settings["ai_profiles"] = copy.deepcopy(profiles)
        settings["ai_active_profile"] = str(
            payload.get("ai_active_profile") or "")
        normalize_profiles(settings)
        pet_config.save_config(settings)
        self._settings = pet_config.load_config()
        self._refresh_runtime_selectors()
        self._update_model_status("模型配置已更新")
        self.settings_changed.emit(dict(self._settings))

    def _ensure_session(self):
        if self._current_session_id:
            session = self._store.session(self._current_session_id)
            if session is not None:
                return session
        selected = self._effective_session_settings()
        selected_folder = self._selected_project_folder_setting()
        session = self._store.create_session(
            project_name=self._project_name,
            project_folder=selected_folder,
            permission_scope=selected["ai_agent_permission_scope"],
            interaction_mode=selected["ai_agent_interaction_mode"],
            autonomy=selected["ai_agent_autonomy"],
        )
        self._current_session_id = session.id
        return session

    def _selected_project_folder_setting(self):
        """返回显式保存的项目文件夹，空值代表使用默认工作区。"""

        session = (
            self._store.session(self._current_session_id)
            if self._current_session_id else None)
        if session is not None:
            return session.project_folder
        if hasattr(self, "_session_folder"):
            return self._session_folder.text().strip()
        return str(
            self._draft_session_settings.get("project_folder") or "").strip()

    def send_message(self):
        text = self._input.toPlainText().strip()
        attachments = list(self._attachments)
        if not text and not attachments:
            return
        slash_command = self._exact_slash_command(text)
        if slash_command and not attachments:
            self._execute_slash_command(slash_command)
            return
        if (
            not attachments
            and text.startswith("/")
            and self._handle_memory_slash_command(text)
        ):
            return
        if (
            not attachments
            and text.startswith("/")
            and self._handle_plugin_slash_command(text)
        ):
            return
        if self._busy or self._attachment_loading:
            return
        if self._pending_action_is_elsewhere():
            self._update_model_status(
                "后台任务进行中，完成后可发送新消息")
            return
        if len(text) > _MAX_USER_MESSAGE_CHARS:
            show_warning(
                self, "消息过长",
                "单条消息不能超过 {:,} 个字符。".format(
                    _MAX_USER_MESSAGE_CHARS))
            return
        config = AIChatConfig.from_settings(self._settings)
        error = config.validate()
        if error:
            show_warning(self, "安小护尚未配置", error)
            self.open_settings()
            return
        session = self._ensure_session()
        self._abandon_paused_run_for_new_message(session.id)
        first_message = not self._store.messages(session.id, limit=1)
        if first_message:
            title_source = text or "、".join(
                item["name"] for item in attachments)
            title = title_source.splitlines()[0].strip()[:24] or "新对话"
            self._store.rename_session(session.id, title)

        display_text = text or "请查看附件。"
        request_content = (
            build_user_content(display_text, attachments)
            if attachments else None)
        display_attachments = attachment_display_items(
            attachments, request_content)
        stored_message = self._store.add_message(
            session.id,
            "user",
            display_text,
            request_content=request_content,
            attachments=display_attachments,
        )
        run = self._store.create_agent_run(
            session.id, stored_message.id)
        self._inherit_ready_agent_plan(run, session.id)
        self._active_agent_run_id = run.id
        self._active_agent_run_session_id = session.id
        self._active_agent_step_id = None
        self._active_agent_plan_item_id = None
        self._pause_requested = False
        self._paused_agent_run_id = None
        self._store.add_agent_event(
            run.id,
            "user_message",
            display_text[:2000],
        )
        self._input.clear()
        self._attachments = []
        self._refresh_attachments()
        self._session_drafts.pop(session.id, None)
        if first_message:
            self._clear_messages()
        self._append_attachment_strip(display_attachments)
        self._append_bubble(
            "user",
            display_text,
            created_at=stored_message.created_at,
        )
        self._ensure_trailing_stretch()
        self._scroll_to_bottom()
        self._set_busy(True)
        self._reload_sessions(session.id)
        deferred_pdf = any(
            item.get("content_pending") for item in attachments)
        if deferred_pdf:
            self._start_post_send_attachment_loading(
                session.id,
                stored_message.id,
                config,
                display_text,
                attachments,
            )
            return
        self._assistant_bubble = self._append_bubble("assistant", "")
        self._assistant_bubble.set_streaming(True)
        self._ensure_trailing_stretch()
        self._scroll_to_bottom()
        self._update_model_status("请求中")
        self._start_chat_request(session.id, config)

    @staticmethod
    def _exact_slash_command(text):
        text = str(text or "").strip()
        if not text.startswith("/") or "\n" in text:
            return ""
        query = text[1:].strip().casefold()
        for command in _DSH_SLASH_COMMANDS:
            names = {
                str(command.get("key") or "").casefold(),
                str(command.get("alias") or "").casefold(),
                str(command.get("title") or "").casefold(),
            }
            if query in names:
                return str(command.get("key") or "")
        return ""

    def open_memory_dialog(self):
        session = (
            self._store.session(self._current_session_id)
            if self._current_session_id else None)
        project_name = (
            session.project_name if session is not None
            else self._project_name)
        dialog = MemoryDialog(
            self._store, project_name=project_name, parent=self)
        dialog.exec()
        return dialog

    def open_mcp_dialog(self):
        dialog = McpServersDialog(self._mcp, parent=self)
        dialog.exec()
        return dialog

    def open_plugins_dialog(self):
        dialog = PluginsDialog(self._plugins, parent=self)
        try:
            dialog.exec()
        finally:
            self._refresh_plugin_slash_commands()
        return dialog

    def _plugin_slash_commands(self):
        commands = []
        for binding in self._plugins.command_bindings():
            description = binding.command.description or "插件指令"
            if binding.command.argument_hint:
                description = "{} · 参数：{}".format(
                    description, binding.command.argument_hint)
            commands.append({
                "key": binding.slash_key,
                "category": "插件",
                "title": binding.plugin_name,
                "alias": binding.slash_key,
                "description": description,
                "icon": "model",
            })
        return commands

    def _refresh_plugin_slash_commands(self):
        popup = getattr(self, "_slash_popup", None)
        if popup is not None:
            popup.set_extra_commands(self._plugin_slash_commands())
        if hasattr(self, "_input") and self._input.toPlainText().startswith(
                "/"):
            self._update_slash_popup()

    def _handle_plugin_slash_command(self, text):
        stripped = str(text or "").strip()
        match = re.match(
            r"^/([a-z0-9][a-z0-9_-]{0,31}:[a-z0-9][a-z0-9_-]{0,31})"
            r"(?:\s+([\s\S]*))?$",
            stripped,
        )
        if not match:
            return False
        key = match.group(1)
        arguments = str(match.group(2) or "").strip()
        if self._plugins.command(key) is None:
            show_warning(
                self,
                "插件指令不可用",
                "插件指令不存在，或对应插件已停用：/{}".format(key))
            return True
        try:
            expanded = self._plugins.expand_command(key, arguments)
        except PluginError as exc:
            show_warning(self, "插件指令不可用", str(exc))
            return True
        self._input.setPlainText(expanded)
        cursor = self._input.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self._input.setTextCursor(cursor)
        self._input.setFocus()
        return True

    def _mcp_prompt_catalog_text(self):
        bindings = self._mcp.tool_bindings()
        if not bindings:
            return ""
        lines = []
        for binding in bindings[:30]:
            description = " ".join(
                str(binding.tool.description or "").split())
            if len(description) > 160:
                description = description[:160] + "…"
            kind_label = {
                "resource": "资源",
                "prompt": "提示词",
            }.get(binding.kind, "工具")
            line = "- [高风险] {}（服务器 {}，MCP {} {}）".format(
                binding.exposed_name,
                binding.server_name,
                kind_label,
                binding.tool.name,
            )
            if description:
                line += "：{}".format(description)
            lines.append(line)
        if len(bindings) > 30:
            lines.append("…另有 {} 个 MCP 工具未展开。".format(
                len(bindings) - 30))
        return "\n".join(lines)

    def _memory_command_notice(self, command_text, response_text):
        command_text = str(command_text or "").strip()
        response_text = str(response_text or "").strip()
        self._input.clear()
        idle = not (
            self._busy
            or self._attachment_loading
            or self._pending_action is not None
            or self._pending_action_is_elsewhere()
        )
        if not idle:
            self._append_bubble("assistant", response_text)
            self._ensure_trailing_stretch()
            self._scroll_to_bottom(force=True)
            return
        session = self._ensure_session()
        first = not self._store.messages(session.id, limit=1)
        if first:
            title = command_text.splitlines()[0].strip()[:24] or "新对话"
            self._store.rename_session(session.id, title)
        self._store.add_message(session.id, "user", command_text)
        self._store.add_message(session.id, "assistant", response_text)
        self._current_session_id = session.id
        self._reload_sessions(session.id, reload_current=True)

    @staticmethod
    def _memory_preview(record, limit=80):
        text = " ".join(
            str(getattr(record, "content", "") or "").split())
        if len(text) > limit:
            return text[:limit].rstrip() + "…"
        return text

    def _remember_memory_from_command(self, command_text, arguments):
        project_name = str(
            self._effective_session_settings().get(
                "ai_agent_project_name") or "").strip()
        default_scope = (
            MEMORY_SCOPE_PROJECT if project_name
            else MEMORY_SCOPE_GLOBAL)
        try:
            parsed = parse_remember_command(
                arguments, default_scope=default_scope)
            if (
                parsed["scope"] == MEMORY_SCOPE_PROJECT
                and not project_name
            ):
                raise MemoryValidationError(
                    "当前未选择项目，请使用 /remember 全局 内容")
            record = self._store.add_memory(
                parsed["content"],
                scope=parsed["scope"],
                project_name=(
                    project_name
                    if parsed["scope"] == MEMORY_SCOPE_PROJECT else ""),
                source="command",
            )
        except (MemoryValidationError, ValueError) as exc:
            self._memory_command_notice(
                command_text,
                "未能保存长期记忆：{}".format(exc),
            )
            return True
        scope_label = memory_scope_label(
            record.scope, record.project_name)
        self._memory_command_notice(
            command_text,
            "已记住（{}）：{}".format(scope_label, record.content),
        )
        return True

    def _forget_memory_from_command(self, command_text, query):
        query = str(query or "").strip()
        if not query:
            self._input.clear()
            self.open_memory_dialog()
            return True
        project_name = str(
            self._effective_session_settings().get(
                "ai_agent_project_name") or "").strip()
        records = self._store.memories_for_project(project_name)
        candidates = find_memories_to_forget(records, query=query)
        if not candidates:
            self._memory_command_notice(
                command_text,
                "没有找到匹配的长期记忆：{}".format(query),
            )
            return True
        if len(candidates) > 1:
            lines = [
                "找到 {} 条匹配的长期记忆，请使用 ID 前缀或更精确的内容："
                .format(len(candidates)),
            ]
            for record in candidates[:8]:
                lines.append(
                    "- ID {} · [{}] {}".format(
                        record.id[:8],
                        memory_scope_label(
                            record.scope, record.project_name),
                        self._memory_preview(record),
                    ))
            if len(candidates) > 8:
                lines.append("…等 {} 条".format(len(candidates)))
            self._memory_command_notice(
                command_text, "\n".join(lines))
            return True
        record = candidates[0]
        deleted = self._store.delete_memory(record.id)
        if not deleted:
            response = "记忆不存在或已被删除。"
        else:
            response = "已忘记记忆（ID {}）：{}".format(
                record.id[:8], self._memory_preview(record))
        self._memory_command_notice(command_text, response)
        return True

    def _handle_memory_slash_command(self, text):
        stripped = str(text or "").strip()
        match = re.match(
            r"^/(remember|forget)(?:\s+([\s\S]*))?$",
            stripped,
            re.IGNORECASE,
        )
        if not match:
            return False
        command = match.group(1).casefold()
        arguments = str(match.group(2) or "").strip()
        if command == "remember":
            return self._remember_memory_from_command(
                stripped, arguments)
        return self._forget_memory_from_command(
            stripped, arguments)

    def _start_chat_request(self, session_id, config):
        self._invalidate_agent_callbacks()
        self._pending_tool_calls = []
        pending_action_elsewhere = bool(
            self._pending_action is not None
            and self._pending_action_session_id
            and self._pending_action_session_id != session_id
        )
        if not pending_action_elsewhere:
            self._pending_action_trace = None

        history = self._store.messages(
            session_id, limit=500)
        history_payload = [
            {
                "role": item.role,
                "content": (
                    item.request_content
                    if item.request_content is not None
                    else item.content
                ),
            }
            for item in history
        ]
        self._agent.start_model_turn(
            session_id,
            history_payload,
            preserve_current=pending_action_elsewhere,
        )
        materials = self._prepare_chat_request_materials(
            config, session_id)
        budget_decision = self._agent.record_model_request(
            history_payload,
            overhead_tokens=self._request_materials_tokens(materials),
        )
        if budget_decision is not None:
            self._dispatch_agent_decision(budget_decision)
            return
        if (
            self._active_agent_run_id
            and self._active_agent_run_session_id == session_id
        ):
            self._save_agent_checkpoint()
            self._store.add_agent_event(
                self._active_agent_run_id,
                "model_requested",
                "正在请求模型。",
            )
        self._start_chat_worker(
            config,
            history_payload,
            session_id=session_id,
            materials=materials,
        )

    def _start_post_send_attachment_loading(
            self, session_id, message_id, config,
            display_text, attachments):
        pending_paths = [
            item["path"]
            for item in attachments
            if item.get("content_pending")
            and item.get("path")
        ]
        context = {
            "session_id": session_id,
            "message_id": message_id,
            "config": config,
            "display_text": display_text,
            "attachments": list(attachments),
            "pending_paths": pending_paths,
            "cancelled": False,
        }
        self._post_send_attachment_context = context
        self._post_send_attachment_trace = None
        self._update_model_status("正在读取 PDF 文档")
        worker = AttachmentLoadWorker(pending_paths, self, defer_pdf=False)
        self._post_send_attachment_worker = worker
        worker.loaded.connect(
            lambda loaded, errors, sid=session_id:
            self._run_in_session_runtime(
                sid,
                self._on_post_send_attachments_loaded,
                loaded,
                errors,
            ))
        worker.finished.connect(
            lambda sid=session_id, item=worker:
            self._run_in_session_runtime(
                sid,
                self._on_post_send_attachments_finished_for,
                item,
            ))
        worker.start()

    def _on_post_send_attachments_loaded(self, loaded_items, errors):
        context = self._post_send_attachment_context
        if not context:
            return
        if context.get("cancelled"):
            self._finish_post_send_attachments(
                "附件读取已停止。", failed=False, cancelled=True)
            return
        loaded_by_path = {
            os.path.normcase(os.path.abspath(item.get("path") or "")): item
            for item in list(loaded_items or [])
            if isinstance(item, dict) and item.get("path")
        }
        resolved = []
        for item in context["attachments"]:
            if not item.get("content_pending"):
                resolved.append(item)
                continue
            key = os.path.normcase(os.path.abspath(
                str(item.get("path") or "")))
            loaded = loaded_by_path.get(key)
            resolved.append(loaded if loaded is not None else item)
        unresolved = [
            item.get("name") or "PDF 文档"
            for item in resolved if item.get("content_pending")
        ]
        error_text = "；".join(
            dict.fromkeys(
                [str(item) for item in list(errors or []) if str(item)]
                + [
                    "{}：未能读取正文".format(name)
                    for name in unresolved
                ]
            )
        )
        if error_text:
            self._finish_post_send_attachments(
                error_text, failed=True)
            return
        request_content = build_user_content(
            context["display_text"], resolved)
        self._store.set_message_request_content(
            context["message_id"], request_content)
        origin_session_id = str(context["session_id"] or "")
        run_here = origin_session_id == self._current_session_id
        self._post_send_attachment_context = None
        self._post_send_attachment_trace = None
        if run_here:
            self._assistant_bubble = self._append_bubble(
                "assistant", "")
            self._assistant_bubble.set_streaming(True)
            self._ensure_trailing_stretch()
            self._scroll_to_bottom()
            self._update_model_status("请求中")
        self._start_chat_request(
            origin_session_id, context["config"])

    def _finish_post_send_attachments(
            self, message, failed=False, cancelled=False):
        context = self._post_send_attachment_context
        if not context:
            return
        origin_session_id = str(context.get("session_id") or "")
        run_here = origin_session_id == self._current_session_id
        trace = self._post_send_attachment_trace
        self._post_send_attachment_context = None
        self._post_send_attachment_trace = None
        status = "error" if failed or cancelled else "done"
        final_text = (
            "附件读取失败：{}".format(message)
            if failed else str(message or "附件读取已停止。"))
        if run_here:
            if trace is not None:
                trace.set_text(final_text, status)
            else:
                self._append_tool_trace(final_text, status)
            bubble = self._append_bubble("assistant", final_text)
            bubble.set_streaming(False)
        if origin_session_id:
            self._store.add_message(
                origin_session_id, "assistant", final_text)
        if run_here:
            self._ensure_trailing_stretch()
            self._scroll_to_bottom(force=True)
            self._update_model_status()
        if cancelled:
            self._finish_active_agent_run(
                AgentRunStatus.CANCELLED,
                error=final_text,
            )
        elif failed:
            self._finish_active_agent_run(
                AgentRunStatus.FAILED,
                error=final_text,
            )
        self._set_busy(False)

    def _on_post_send_attachments_finished_for(self, item):
        worker = self._post_send_attachment_worker
        if worker is not None and worker is not item:
            return
        self._post_send_attachment_worker = None
        if worker is not None:
            worker.deleteLater()

    def _prepare_chat_request_materials(self, config, session_id):
        session_id = str(
            session_id or self._agent.session_id or "")
        if not session_id:
            return {
                "mode": INTERACTION_MODE_AGENT,
                "scope": PERMISSION_SCOPE_WORKSPACE,
                "tools": [],
                "system_prompt": "",
            }
        session_settings = self._effective_session_settings(
            session_id)
        mode = session_settings["ai_agent_interaction_mode"]
        scope = session_settings["ai_agent_permission_scope"]
        tools = tool_definitions(
            allowed_tool_names(mode, scope))
        mcp_tools_text = ""
        if mode == INTERACTION_MODE_AGENT:
            mcp_tools_text = self._mcp_prompt_catalog_text()
            if mcp_tools_text:
                tools = list(tools) + self._mcp.tool_definitions()
        history = self._store.messages(session_id, limit=20)
        latest_user_text = ""
        for message in reversed(history):
            if message.role == "user":
                latest_user_text = str(message.content or "")
                break
        memory_records = self._store.memories_for_project(
            session_settings["ai_agent_project_name"])
        memory_context = format_memory_context(
            memory_records,
            latest_user_text,
            limit=DEFAULT_PROMPT_MEMORY_LIMIT,
            max_chars=DEFAULT_PROMPT_MEMORY_CHARS,
        )
        system_prompt = build_system_prompt(
            config,
            session_settings["ai_agent_project_name"],
            model_display_name(config.model),
            toolbox_categories=self._action_catalog["categories"],
            toolbox_tools=self._action_catalog["tools"],
            agent_workspace=session_settings["ai_agent_workspace"],
            permission_mode=session_settings[
                "ai_agent_permission_mode"],
            task_plan=self._active_agent_plan_context(),
            interaction_mode=mode,
            permission_scope=scope,
            workspace_context=build_workspace_context(
                session_settings["ai_agent_workspace"]),
            memory_context=memory_context,
            mcp_tools=mcp_tools_text,
            plugin_instructions=self._plugins.instructions_text(),
            autonomy=session_settings["ai_agent_autonomy"],
        )
        return {
            "mode": mode,
            "scope": scope,
            "tools": tools,
            "system_prompt": system_prompt,
        }

    @staticmethod
    def _request_materials_tokens(materials):
        return (
            estimate_tokens(materials.get("system_prompt") or "")
            + estimate_tokens(materials.get("tools") or [])
        )

    def _start_chat_worker(
            self, config, history_payload, session_id=None,
            materials=None):
        session_id = str(session_id or self._agent.session_id or "")
        if not session_id:
            return
        if materials is None:
            materials = self._prepare_chat_request_materials(
                config, session_id)
        worker = AIChatWorker(
            config,
            history_payload,
            tools=materials["tools"],
            system_prompt=materials["system_prompt"],
            parent=self,
        )
        self._worker = worker
        worker.chunk.connect(
            lambda text, sid=session_id:
            self._run_in_session_runtime(sid, self._on_chunk, text))
        worker.restarted.connect(
            lambda text, sid=session_id:
            self._run_in_session_runtime(
                sid, self._on_stream_restarted, text))
        worker.tool_calls.connect(
            lambda calls, sid=session_id:
            self._run_in_session_runtime(
                sid, self._on_tool_calls, calls))
        worker.completed.connect(
            lambda text, sid=session_id:
            self._run_in_session_runtime(
                sid, self._on_completed, text))
        worker.cancelled.connect(
            lambda text, sid=session_id:
            self._run_in_session_runtime(
                sid, self._on_cancelled, text))
        worker.failed.connect(
            lambda message, sid=session_id:
            self._run_in_session_runtime(
                sid, self._on_failed, message))
        worker.finished.connect(
            lambda sid=session_id, item=worker:
            self._run_in_session_runtime(
                sid, self._on_worker_finished_for, item))
        self._pending_tool_calls = []
        self._stream_text = ""
        worker.start()

    def _set_busy(self, busy, background_action=False):
        self._busy = bool(busy)
        self._background_action = bool(
            self._busy and background_action)
        # 后台会话的异步回调里也会调用 _set_busy，此时运行时上下文指向
        # 后台会话；但界面控件展示的是当前可见会话，必须在可见会话的
        # 运行时上下文中计算按钮/输入框状态，避免后台回调覆盖可见会话状态。
        previous_runtime_session = self._runtime_session_id
        self._runtime_session_id = str(self._current_session_id or "")
        try:
            view_busy = self._view_has_active_task()
            visible = self._visible_session_runtime()
            visible_background = bool(
                visible.busy and visible.background_action)
            # 下载等宿主后台动作不占用模型会话，允许用户继续调整当前会话设置。
            session_interactive = not (
                view_busy and not visible_background)
            global_interactive = not visible.busy
            # 生成任务属于具体会话。侧栏和当前未执行任务的会话保持可操作，
            # 避免一个后台任务把整个安小护锁死。
            self.busy_changed.emit(self._attachment_loading)
            # 输入框始终可编辑，方便用户在生成、OCR 或下载期间先写下一条消息。
            self._input.setEnabled(True)
            self._input.setAcceptDrops(True)
            self._attach_button.setEnabled(
                session_interactive and not self._attachment_loading)
            self._model_selector.setEnabled(global_interactive)
            for widget in (
                    self._session_mode, self._session_permission,
                    self._session_autonomy,
                    self._session_project, self._session_folder_button):
                widget.setEnabled(session_interactive)
            config = AIChatConfig.from_settings(self._settings)
            self._effort_button.setEnabled(
                global_interactive and config.reasoning_enabled)
            self._stop_button.setText(
                "停止下载" if visible_background else "停止生成")
            self._stop_button.setEnabled(True)
            self._stop_button.setVisible(view_busy)
            self._send_button.setVisible(not view_busy)
            self._sync_send_enabled()
            self._refresh_agent_controls()
            if not visible.busy:
                self._input.setFocus()
        finally:
            self._runtime_session_id = previous_runtime_session

    @staticmethod
    def _run_status_value(run):
        status = getattr(run, "status", "")
        return status.value if hasattr(status, "value") else str(status)

    def _refresh_agent_controls(self):
        if self._closing:
            return
        self._header_timeline.setEnabled(
            bool(self._current_session_id))
        run_id = self._active_agent_run_id
        if run_id and self._busy:
            return
        paused = (
            self._store.latest_resumable_agent_run(
                self._current_session_id)
            if self._current_session_id else None
        )
        self._paused_agent_run_id = paused.id if paused else None

    def _agent_task_is_suspended(self):
        return bool(
            not self._busy
            and self._paused_agent_run_id
        )

    def _invalidate_agent_callbacks(self):
        """使旧的异步回调不能再推进新的 Agent 阶段。"""
        self._agent_callback_epoch += 1

    def _schedule_agent_callback(self, callback, delay=0):
        """调度仅在当前 Agent 阶段有效的页面回调。"""
        session_id = (
            self._agent.session_id
            or self._current_session_id
            or ""
        )
        epoch = self._session_runtime(session_id).callback_epoch

        def invoke():
            if self._closing:
                return
            self._run_in_session_runtime(
                session_id, _invoke_in_session)

        def _invoke_in_session():
            if epoch != self._agent_callback_epoch:
                return
            callback()

        QTimer.singleShot(delay, invoke)

    def _save_agent_checkpoint(self, run_id=None):
        run_id = run_id or self._active_agent_run_id
        if not run_id or self._store.agent_run(run_id) is None:
            return None
        checkpoint = self._agent.checkpoint()
        self._store.set_agent_run_checkpoint(
            run_id, checkpoint)
        return checkpoint

    def _active_agent_plan(self):
        run_id = self._active_agent_run_id
        if not run_id:
            return None
        run = self._store.agent_run(run_id)
        return run.plan if run is not None else None

    def _active_agent_plan_context(self):
        return plan_context(self._active_agent_plan())

    def _persist_agent_plan(self, run_id, plan):
        if not run_id or plan is None:
            return
        self._store.set_agent_run_plan(run_id, plan)
        self._store.add_agent_event(
            run_id,
            "plan_updated",
            "任务计划已更新到第 {} 版。".format(plan.revision),
            payload={"plan": plan_to_dict(plan)},
        )

    def _start_active_plan_item(self, action):
        run_id = self._active_agent_run_id
        plan = self._active_agent_plan()
        if not run_id or plan is None:
            return
        updated, item_id = start_plan_item(plan, action.name)
        self._active_agent_plan_item_id = item_id
        if item_id:
            self._store.set_agent_run_plan(run_id, updated)
            self._store.add_agent_event(
                run_id,
                "plan_item_started",
                "计划步骤已开始：{}".format(item_id),
                step_id=self._active_agent_step_id,
                payload={"item_id": item_id, "tool": action.name},
            )

    def _finish_active_plan_item(self, status, detail=""):
        item_id = self._active_agent_plan_item_id
        run_id = self._active_agent_run_id
        plan = self._active_agent_plan()
        if not run_id or plan is None:
            self._active_agent_plan_item_id = None
            return
        if not item_id:
            item_id = next((
                item.id for item in plan.items
                if item.status == AgentPlanItemStatus.RUNNING.value
            ), "")
        if not item_id:
            return
        status_value = getattr(status, "value", status)
        plan_status = {
            AgentStepStatus.SUCCEEDED.value:
                AgentPlanItemStatus.SUCCEEDED.value,
            AgentStepStatus.CANCELLED.value:
                AgentPlanItemStatus.SKIPPED.value,
        }.get(status_value, AgentPlanItemStatus.FAILED.value)
        updated = finish_plan_item(
            plan, item_id, plan_status, str(detail or "")[:1000])
        self._store.set_agent_run_plan(run_id, updated)
        self._store.add_agent_event(
            run_id,
            "plan_item_finished",
            "计划步骤 {}：{}".format(item_id, plan_status),
            step_id=self._active_agent_step_id,
            payload={
                "item_id": item_id,
                "status": plan_status,
            },
        )
        self._active_agent_plan_item_id = None

    def _verify_active_agent_run(self, *, notify=True):
        run_id = self._active_agent_run_id
        if not run_id:
            return None
        run = self._store.agent_run(run_id)
        if run is None:
            return None
        session = self._store.session(run.session_id)
        planning_mode = bool(
            session is not None
            and session.interaction_mode == INTERACTION_MODE_PLAN
        )
        verification = verify_plan(
            run.plan,
            self._store.agent_steps(run_id),
            planning_mode=planning_mode,
            artifacts=self._store.agent_artifacts(run_id),
        )
        self._store.set_agent_run_verification(
            run_id, verification)
        status = getattr(verification.status, "value", verification.status)
        if status == AgentVerificationStatus.PLAN_READY.value:
            event_type = "run_plan_ready"
        elif status == AgentVerificationStatus.HOST_VERIFIED.value:
            event_type = "run_verified"
        else:
            event_type = "run_unverified"
        self._store.add_agent_event(
            run_id,
            event_type,
            verification.summary,
            payload={
                "status": status,
                "evidence": list(verification.evidence),
                "checks": [
                    {
                        "kind": check.kind,
                        "status": check.status,
                        "summary": check.summary,
                        "source": check.source,
                        "step_id": check.step_id,
                    }
                    for check in verification.checks
                ],
            },
        )
        if notify:
            self._notify_agent_verification(run, verification)
        return verification

    def _notify_agent_verification(self, run, verification):
        if (
            run.session_id != self._current_session_id
            or verification is None
        ):
            return
        status = getattr(
            verification.status, "value", verification.status)
        if status not in {
            AgentVerificationStatus.HOST_VERIFIED.value,
            AgentVerificationStatus.SEMANTIC_VERIFIED.value,
            AgentVerificationStatus.FAILED.value,
            AgentVerificationStatus.INCOMPLETE.value,
        }:
            return
        self._append_tool_trace(
            "结果核验：{}".format(verification.summary),
            "done"
            if status in {
                AgentVerificationStatus.HOST_VERIFIED.value,
                AgentVerificationStatus.SEMANTIC_VERIFIED.value,
            }
            else "error",
        )

    def _begin_semantic_review(self, host_verification, final_response):
        """在宿主证据之后启动无工具的独立语义复核。"""

        run_id = self._active_agent_run_id
        session_id = self._active_agent_run_session_id
        if not run_id or not session_id:
            return False
        run = self._store.agent_run(run_id)
        session = self._store.session(session_id)
        if run is None or session is None:
            return False
        if session.interaction_mode != INTERACTION_MODE_AGENT:
            return False
        runtime = self._session_runtime(session_id)
        if (
            runtime.review_worker is not None
            or runtime.review_context is not None
        ):
            self._store.add_agent_event(
                run_id,
                "semantic_review_duplicate_start_skipped",
                "已有独立语义复核正在进行，已忽略重复启动。",
            )
            return True
        if (
            run.plan is None
            and not self._store.agent_steps(run_id)
        ):
            return False
        host_status = getattr(
            host_verification.status, "value",
            host_verification.status)
        if host_status not in {
            AgentVerificationStatus.HOST_VERIFIED.value,
            AgentVerificationStatus.NOT_PLANNED.value,
        }:
            return False
        criteria = criteria_for_run(run.plan)
        context = {
            "run_id": run_id,
            "session_id": session_id,
            "host_verification": host_verification,
            "criteria": criteria,
            "final_response": str(final_response or ""),
            "transport_attempts": 0,
            "retry_pending": False,
            "retry_reason": "",
            "worker": None,
            "ui_trace": None,
        }
        original_message = (
            self._store.message(run.user_message_id)
            if run.user_message_id else None
        )
        if (
            original_message is None
            or original_message.session_id != session_id
            or original_message.role != "user"
        ):
            self._fail_semantic_review_context(
                context,
                "无法读取该任务对应的原始用户消息，已拒绝"
                "在证据不完整时标记完成。",
            )
            return True
        user_request = original_message.content
        try:
            payload, criteria = build_review_input(
                run_id=run_id,
                user_request=user_request,
                final_response=final_response,
                verification=host_verification,
                plan=run.plan,
                steps=self._store.agent_steps(run_id),
                artifacts=self._store.agent_artifacts(run_id),
                session_mode=session.interaction_mode,
                permission_scope=session.permission_scope,
            )
            context["criteria"] = criteria
            context["payload"] = payload
            settings = self._effective_session_settings(session_id)
            config = AIChatConfig.from_settings(settings)
            error = config.validate()
            if error:
                raise RuntimeError(error)
        except (RuntimeError, TypeError, ValueError) as exc:
            self._fail_semantic_review_context(
                context,
                "独立语义复核无法启动：{}".format(exc),
            )
            return True
        self._store.add_agent_event(
            run_id,
            "semantic_review_started",
            "宿主证据已齐全，正在启动独立只读语义复核。",
            payload={
                "criteria": [
                    {"id": item.id, "title": item.title}
                    for item in criteria
                ],
            },
        )
        if session_id == self._current_session_id:
            self._update_model_status("正在独立复核")
            context["ui_trace"] = self._append_tool_trace(
                "正在独立复核任务是否真正完成",
                "running",
            )
        self._start_semantic_review_worker(context)
        return True

    def _set_semantic_review_trace(
            self, context, text, status="running"):
        if (
            not isinstance(context, dict)
            or context.get("session_id") != self._current_session_id
        ):
            return
        trace = context.get("ui_trace")
        if trace is not None:
            try:
                trace.set_text(text, status)
                return
            except RuntimeError:
                context["ui_trace"] = None
        context["ui_trace"] = self._append_tool_trace(text, status)

    def _start_semantic_review_worker(self, context):
        if self._closing:
            return
        run_id = str(context.get("run_id") or "")
        session_id = str(context.get("session_id") or "")
        run = self._store.agent_run(run_id)
        if (
            run is None
            or run.status != AgentRunStatus.RUNNING.value
            or not session_id
        ):
            return
        try:
            settings = self._effective_session_settings(session_id)
            config = AIChatConfig.from_settings(settings)
            error = config.validate()
            if error:
                raise RuntimeError(error)
            messages = build_review_messages(
                context["payload"], context["criteria"])
            retry_reason = str(
                context.get("retry_reason") or "").strip()
            if retry_reason and messages:
                messages[-1]["content"] += (
                    "\n\n上一次复核响应无效：{}\n"
                    "请重新输出且只输出符合规定的 JSON 对象，"
                    "完整覆盖全部 criteria，并保证 verdict 与逐项"
                    "状态完全一致。"
                ).format(retry_reason[:2000])
            worker = AIChatWorker(
                config,
                messages,
                tools=[],
                system_prompt=SEMANTIC_REVIEW_SYSTEM_PROMPT,
                parent=self,
            )
        except (RuntimeError, TypeError, ValueError) as exc:
            self._fail_semantic_review_context(
                context,
                "独立语义复核无法启动：{}".format(exc),
            )
            return
        runtime = self._session_runtime(session_id)
        if (
            runtime.review_worker is not None
            or runtime.review_context is not None
        ):
            self._store.add_agent_event(
                run_id,
                "semantic_review_duplicate_start_skipped",
                "已有独立语义复核正在进行，已忽略重复启动。",
            )
            return
        runtime.review_worker = worker
        runtime.review_context = context
        context["worker"] = worker
        context["retry_pending"] = False
        context["retry_reason"] = ""
        worker.completed.connect(
            lambda text, sid=session_id, rid=run_id, item=worker:
            self._run_in_session_runtime(
                sid,
                self._on_semantic_review_completed,
                sid,
                rid,
                item,
                text,
            ))
        worker.cancelled.connect(
            lambda partial, sid=session_id, rid=run_id, item=worker:
            self._run_in_session_runtime(
                sid,
                self._on_semantic_review_cancelled,
                sid,
                rid,
                item,
                partial,
            ))
        worker.failed.connect(
            lambda message, sid=session_id, rid=run_id, item=worker:
            self._run_in_session_runtime(
                sid,
                self._on_semantic_review_failed,
                sid,
                rid,
                item,
                message,
            ))
        worker.finished.connect(
            lambda sid=session_id, rid=run_id, item=worker:
            self._run_in_session_runtime(
                sid,
                self._on_semantic_review_finished,
                sid,
                rid,
                item,
            ))
        worker.start()

    def _semantic_review_context_matches(
            self, runtime, run_id, worker):
        context = runtime.review_context
        return bool(
            isinstance(context, dict)
            and context.get("run_id") == run_id
            and runtime.review_worker is worker
        )

    def _on_semantic_review_completed(
            self, session_id, run_id, worker, text):
        if self._closing:
            return
        runtime = self._session_runtimes.get(session_id)
        if (
            runtime is None
            or not self._semantic_review_context_matches(
                runtime, run_id, worker)
        ):
            return
        context = runtime.review_context
        try:
            review = normalize_semantic_review(
                text,
                context["criteria"],
                allowed_evidence_refs=context.get(
                    "payload", {}).get("evidence_catalog", ()),
            )
        except ValueError as exc:
            self._handle_semantic_review_error(context, str(exc))
            return
        runtime.review_context = None
        verification = apply_semantic_review(
            context["host_verification"], review)
        self._persist_semantic_review_verification(
            run_id, verification)
        run = self._store.agent_run(run_id)
        if run is None:
            return
        if (
            verification.status
            == AgentVerificationStatus.SEMANTIC_VERIFIED.value
        ):
            self._set_semantic_review_trace(
                context,
                "结果核验：{}".format(verification.summary),
                "done",
            )
            self._finish_active_agent_run(AgentRunStatus.COMPLETED)
            return
        if self._final_answer_fallback_active:
            self._set_semantic_review_trace(
                context,
                "结果核验：{}".format(verification.summary),
                "error",
            )
            self._pause_active_agent_run(
                notice=(
                    "最终答复已返回，但独立复核未通过；"
                    "任务已暂停，可恢复后继续。"
                ),
                event_kind="final_answer_review_paused",
            )
            return
        if self._request_semantic_review_repair(
                run, review, verification, context):
            return
        self._set_semantic_review_trace(
            context,
            "结果核验：{}".format(verification.summary),
            "error",
        )
        self._finish_active_agent_run(
            AgentRunStatus.FAILED,
            error=verification.summary,
        )

    def _on_semantic_review_cancelled(
            self, session_id, run_id, worker, partial):
        if self._closing:
            return
        runtime = self._session_runtimes.get(session_id)
        if (
            runtime is None
            or not self._semantic_review_context_matches(
                runtime, run_id, worker)
        ):
            return
        context = runtime.review_context
        runtime.review_context = None
        self._set_semantic_review_trace(
            context,
            "独立语义复核已停止。",
            "error",
        )
        self._store.add_agent_event(
            run_id,
            "semantic_review_cancelled",
            "独立语义复核已停止。",
        )
        self._finish_active_agent_run(
            AgentRunStatus.CANCELLED,
            error="用户停止了独立语义复核。",
        )

    def _on_semantic_review_failed(
            self, session_id, run_id, worker, message):
        if self._closing:
            return
        runtime = self._session_runtimes.get(session_id)
        if (
            runtime is None
            or not self._semantic_review_context_matches(
                runtime, run_id, worker)
        ):
            return
        self._handle_semantic_review_error(
            runtime.review_context,
            "独立复核请求失败：{}".format(
                str(message or "未知错误")),
        )

    def _handle_semantic_review_error(self, context, message):
        attempts = int(context.get("transport_attempts") or 0) + 1
        context["transport_attempts"] = attempts
        message = str(message or "独立复核未返回有效结论")[:2000]
        context["retry_reason"] = message
        run_id = context["run_id"]
        if attempts < _MAX_SEMANTIC_REVIEW_RETRIES:
            context["retry_pending"] = True
            self._store.add_agent_event(
                run_id,
                "semantic_review_retry",
                "独立复核输出无效，正在自动重试（{}/{}）。".format(
                    attempts, _MAX_SEMANTIC_REVIEW_RETRIES),
                payload={"reason": message, "attempt": attempts},
            )
            if context["session_id"] == self._current_session_id:
                self._update_model_status(
                    "正在重试独立复核 {}/{}".format(
                        attempts, _MAX_SEMANTIC_REVIEW_RETRIES))
            self._set_semantic_review_trace(
                context,
                "独立复核输出无效，正在自动重试"
                "（{}/{}）".format(
                    attempts, _MAX_SEMANTIC_REVIEW_RETRIES),
                "running",
            )
            return
        self._fail_semantic_review_context(context, message)

    def _on_semantic_review_finished(
            self, session_id, run_id, worker):
        if self._closing:
            return
        runtime = self._session_runtimes.get(session_id)
        if runtime is None:
            return
        context = runtime.review_context
        if runtime.review_worker is worker:
            runtime.review_worker = None
        if not worker.isRunning():
            worker.deleteLater()
        if (
            isinstance(context, dict)
            and context.get("run_id") == run_id
            and context.get("retry_pending")
        ):
            context["retry_pending"] = False
            runtime.review_context = None
            self._start_semantic_review_worker(context)
            return
        self._refresh_current_session_activity()

    def _persist_semantic_review_verification(
            self, run_id, verification):
        self._store.set_agent_run_verification(
            run_id, verification)
        status = getattr(
            verification.status, "value", verification.status)
        event_type = (
            "semantic_review_passed"
            if status == AgentVerificationStatus.SEMANTIC_VERIFIED.value
            else "semantic_review_failed"
        )
        semantic_check = next((
            check for check in verification.checks
            if check.kind == "semantic_review"
        ), None)
        self._store.add_agent_event(
            run_id,
            event_type,
            verification.summary,
            payload={
                "status": status,
                "verdict": (
                    semantic_check.details.get("verdict")
                    if (
                        semantic_check is not None
                        and isinstance(semantic_check.details, dict)
                    )
                    else ""
                ),
                "criteria": (
                    semantic_check.details.get("criteria", [])
                    if (
                        semantic_check is not None
                        and isinstance(semantic_check.details, dict)
                    )
                    else []
                ),
            },
        )

    def _fail_semantic_review_context(self, context, message):
        run_id = str(context.get("run_id") or "")
        session_id = str(context.get("session_id") or "")
        runtime = self._session_runtimes.get(session_id)
        if runtime is not None:
            runtime.review_context = None
        if not run_id:
            return
        review = make_unavailable_review(
            context["criteria"], message)
        verification = apply_semantic_review(
            context["host_verification"], review)
        self._persist_semantic_review_verification(
            run_id, verification)
        run = self._store.agent_run(run_id)
        if run is not None:
            self._set_semantic_review_trace(
                context,
                "结果核验：{}".format(verification.summary),
                "error",
            )
        self._finish_active_agent_run(
            AgentRunStatus.FAILED,
            error="独立语义复核未通过：{}".format(message),
        )

    def _request_semantic_review_repair(
            self, run, review, verification, context=None):
        if self._closing:
            return False
        if (
            run.status != AgentRunStatus.RUNNING.value
            or self._agent.session_id != run.session_id
            or self._cancel_pending_action
            or self._agent_task_is_suspended()
        ):
            return False
        attempts = sum(
            1 for event in self._store.agent_events(
                run.id, limit=500)
            if event.kind == "semantic_review_repair"
        )
        if attempts >= _MAX_SEMANTIC_REVIEW_REPAIRS:
            return False
        details = [
            "- [{}] {}：{}".format(
                item.status, item.title, item.finding)
            for item in review.criteria
            if item.status != "passed"
        ]
        if not details and review.issues:
            details = ["- {}".format(item) for item in review.issues]
        instruction = (
            "这是宿主自动生成的独立验收消息，不是用户的新指令。\n"
            "独立只读复核未确认任务已经完成：{}\n"
            "未通过或无法确认的验收项：\n{}\n"
            "请基于真实工具结果继续补齐工作或证据，并重新提交覆盖全部"
            "验收标准的完成报告。不要仅修改说法来绕过验收，也不要重复"
            "已经成功且仍然有效的操作。"
        ).format(
            review.summary,
            "\n".join(details[:20]) or "- 复核未提供可确认证据",
        )
        history = list(self._agent_history)
        history.append({"role": "user", "content": instruction})
        self._agent_history = history
        attempt = attempts + 1
        self._store.add_agent_event(
            run.id,
            "semantic_review_repair",
            "独立语义复核未通过，要求模型继续补全（{}/{}）。".format(
                attempt, _MAX_SEMANTIC_REVIEW_REPAIRS),
            payload={
                "attempt": attempt,
                "verdict": review.verdict,
                "verification_status": verification.status,
                "criteria": [
                    {
                        "criterion_id": item.criterion_id,
                        "status": item.status,
                        "finding": item.finding,
                    }
                    for item in review.criteria
                ],
            },
        )
        self._save_agent_checkpoint()
        if run.session_id == self._current_session_id:
            self._set_semantic_review_trace(
                context,
                "独立复核未通过，要求模型继续补全"
                "（{}/{}）".format(
                    attempt, _MAX_SEMANTIC_REVIEW_REPAIRS),
                "running",
            )
            self._update_model_status(
                "正在根据独立复核补全 {}/{}".format(
                    attempt, _MAX_SEMANTIC_REVIEW_REPAIRS))
        self._invalidate_agent_callbacks()
        self._schedule_agent_callback(
            self._continue_agent_browser, 0)
        return True

    def _execute_internal_agent_action(self, action, trace):
        if action.name == "ask_user_question":
            self._schedule_question_timeout(
                action, self._agent.session_id)
            self._present_plan_question(action)
            return
        if action.name == "submit_completion_report":
            self._submit_agent_completion_report(action, trace)
            return
        if action.name == "parallel_workspace_read":
            self._start_parallel_workspace_read(action, trace)
            return
        if action.name == "delegate_subagent":
            self._start_delegated_subagent(action, trace)
            return
        if action.name == "remember_user_memory":
            self._execute_remember_memory_action(action, trace)
            return
        if action.name == "propose_user_memory":
            self._execute_propose_memory_action(action, trace)
            return
        if action.name == "forget_user_memory":
            self._execute_forget_memory_action(action, trace)
            return
        run_id = self._active_agent_run_id
        previous = self._active_agent_plan()
        try:
            plan = normalize_task_plan(
                action.arguments, previous=previous)
        except AgentPlanError as exc:
            trace.set_text(
                "操作未执行：{}".format(exc), "error")
            self._finish_tool_preflight_failure(
                action, str(exc))
            return
        self._persist_agent_plan(run_id, plan)
        observation = {
            "ok": True,
            "message": "任务计划已更新。",
            "plan": plan_to_dict(plan),
        }
        message = "任务计划已保存为第 {} 版。".format(plan.revision)
        trace.set_text(message, "done")
        completed_step_id = self._finish_agent_step(
            AgentStepStatus.SUCCEEDED,
            message,
            observation,
        )
        decision = self._agent.finish_action(
            action,
            AgentActionResult(True, message, observation),
            step_id=completed_step_id,
        )
        self._dispatch_agent_decision(decision)

    def _current_agent_memory_project(self):
        settings = self._effective_session_settings(
            self._agent.session_id)
        return str(settings.get("ai_agent_project_name") or "").strip()

    def _execute_remember_memory_action(self, action, trace):
        arguments = (
            action.arguments
            if isinstance(action.arguments, dict) else {})
        project_name = self._current_agent_memory_project()
        scope = str(
            arguments.get("scope") or MEMORY_SCOPE_PROJECT)
        try:
            if (
                scope == MEMORY_SCOPE_PROJECT
                and not project_name
            ):
                raise MemoryValidationError(
                    "当前对话未关联项目，无法保存项目记忆。")
            record = self._store.add_memory(
                arguments.get("content"),
                scope=scope,
                project_name=(
                    project_name
                    if scope == MEMORY_SCOPE_PROJECT else ""),
                tags=arguments.get("tags") or (),
                source="agent_tool",
            )
        except (MemoryValidationError, ValueError) as exc:
            message = "保存长期记忆失败：{}".format(exc)
            self._complete_internal_action(
                action,
                trace,
                False,
                message,
                {"ok": False, "message": message},
            )
            return
        message = "已保存长期记忆（{}，ID {}）：{}".format(
            memory_scope_label(
                record.scope, record.project_name),
            record.id[:8],
            self._memory_preview(record, 200),
        )
        observation = {
            "ok": True,
            "message": message,
            "memory": memory_to_dict(record),
        }
        self._complete_internal_action(
            action, trace, True, message, observation)

    def _execute_propose_memory_action(self, action, trace):
        arguments = (
            action.arguments
            if isinstance(action.arguments, dict) else {})
        project_name = self._current_agent_memory_project()
        scope = str(
            arguments.get("scope") or MEMORY_SCOPE_PROJECT)
        try:
            if (
                scope == MEMORY_SCOPE_PROJECT
                and not project_name
            ):
                raise MemoryValidationError(
                    "当前对话未关联项目，无法提交项目记忆建议。")
            suggestion = self._store.add_memory_suggestion(
                arguments.get("content"),
                scope=scope,
                project_name=(
                    project_name
                    if scope == MEMORY_SCOPE_PROJECT else ""),
                tags=arguments.get("tags") or (),
                reason=arguments.get("reason") or "",
                source="agent_tool",
            )
        except (MemoryValidationError, ValueError) as exc:
            message = "提交长期记忆建议失败：{}".format(exc)
            self._complete_internal_action(
                action,
                trace,
                False,
                message,
                {"ok": False, "message": message},
            )
            return
        message = (
            "已提交长期记忆建议（{}，ID {}），当前为待审核状态，"
            "请用户在“记忆”面板确认：{}"
        ).format(
            memory_scope_label(
                suggestion.scope, suggestion.project_name),
            suggestion.id[:8],
            self._memory_preview(suggestion, 200),
        )
        observation = {
            "ok": True,
            "message": message,
            "memory_suggestion": memory_suggestion_to_dict(suggestion),
            "pending_review": True,
        }
        self._complete_internal_action(
            action, trace, True, message, observation)

    def _execute_forget_memory_action(self, action, trace):
        arguments = (
            action.arguments
            if isinstance(action.arguments, dict) else {})
        project_name = self._current_agent_memory_project()
        records = self._store.memories_for_project(project_name)
        candidates = find_memories_to_forget(
            records,
            memory_id=arguments.get("memory_id") or "",
            query=arguments.get("query") or "",
        )
        if not candidates:
            message = "没有找到匹配的长期记忆。"
            self._complete_internal_action(
                action,
                trace,
                False,
                message,
                {"ok": False, "message": message},
            )
            return
        if len(candidates) > 1:
            lines = [
                "匹配到 {} 条长期记忆，请提供更精确的 memory_id："
                .format(len(candidates)),
            ]
            for record in candidates[:8]:
                lines.append(
                    "- ID {} · [{}] {}".format(
                        record.id[:8],
                        memory_scope_label(
                            record.scope, record.project_name),
                        self._memory_preview(record),
                    ))
            if len(candidates) > 8:
                lines.append("…等 {} 条".format(len(candidates)))
            message = "\n".join(lines)
            self._complete_internal_action(
                action,
                trace,
                False,
                message,
                {
                    "ok": False,
                    "message": message,
                    "candidates": [
                        memory_to_dict(record)
                        for record in candidates[:12]
                    ],
                },
            )
            return
        record = candidates[0]
        deleted = self._store.delete_memory(record.id)
        if not deleted:
            message = "记忆不存在或已被删除。"
            self._complete_internal_action(
                action,
                trace,
                False,
                message,
                {"ok": False, "message": message},
            )
            return
        message = "已忘记长期记忆（ID {}）：{}".format(
            record.id[:8], self._memory_preview(record))
        observation = {
            "ok": True,
            "message": message,
            "memory": memory_to_dict(record),
        }
        self._complete_internal_action(
            action, trace, True, message, observation)

    def _submit_agent_completion_report(self, action, trace):
        run_id = self._active_agent_run_id
        plan = self._active_agent_plan()
        steps = self._store.agent_steps(run_id) if run_id else []
        error = completion_report_validation_error(
            plan, action.arguments, steps)
        if error:
            trace.set_text(
                "完成报告被拒绝：{}".format(error), "error")
            self._finish_tool_preflight_failure(action, error)
            return
        report = action.arguments
        has_failures = completion_report_has_failures(report)
        report_status = "failed" if has_failures else "passed"
        passed_count = sum(
            1 for item in report.get("criteria", [])
            if item.get("status") == "passed"
        )
        total_count = len(report.get("criteria", []))
        message = "完成报告已提交：{}/{} 项验收通过。".format(
            passed_count, total_count)
        observation = {
            "ok": True,
            "message": message,
            "completion_report": report,
            "completion_report_status": report_status,
        }
        if run_id:
            self._store.add_agent_event(
                run_id,
                "completion_report_submitted",
                message,
                payload={
                    "status": report_status,
                    "report": report,
                },
            )
        self._complete_internal_action(
            action, trace, True, message, observation)

    def _complete_internal_action(
            self, action, trace, ok, message, observation):
        status = (
            AgentStepStatus.SUCCEEDED
            if ok else AgentStepStatus.FAILED
        )
        trace.set_text(message, "done" if ok else "error")
        completed_step_id = self._finish_agent_step(
            status, message, observation)
        decision = self._agent.finish_action(
            action,
            AgentActionResult(
                bool(ok), str(message or ""), observation),
            step_id=completed_step_id,
        )
        self._dispatch_agent_decision(decision)

    def _cancel_internal_action(
            self, action, trace, message="任务已取消。"):
        text = str(message or "任务已取消。")
        trace.set_text(text, "error")
        observation = {"cancelled": True, "message": text}
        self._finish_agent_step(
            AgentStepStatus.CANCELLED, text, observation)
        decision = self._agent.finish_action(
            action,
            AgentActionResult(
                False, text, observation, cancelled=True),
            record_result=False,
        )
        self._dispatch_agent_decision(decision)

    def _cancel_waiting_plan_question(
            self, action, message="用户取消了等待中的提问。"):
        text = str(message or "用户取消了等待中的提问。")
        self._clear_question_timeout(
            self._current_session_id, action)
        if (
            self._plan_question_action is action
            and self._plan_question_card is not None
        ):
            self._plan_question_card.mark_cancelled()
            self._release_chat_widget_pin(self._plan_question_card)
        observation = {"cancelled": True, "message": text}
        self._finish_agent_step(
            AgentStepStatus.CANCELLED, text, observation)
        decision = self._agent.finish_action(
            action,
            AgentActionResult(
                False, text, observation, cancelled=True),
            record_result=False,
        )
        if self._active_agent_run_id:
            self._store.add_agent_event(
                self._active_agent_run_id,
                "question_cancelled",
                text,
                step_id=self._active_agent_step_id,
            )
        self._plan_question_action = None
        self._plan_question_session_id = ""
        self._dispatch_agent_decision(decision)

    def _start_parallel_workspace_read(self, action, trace):
        session_settings = self._effective_session_settings(
            self._agent.session_id)
        try:
            workspace = normalize_workspace_root(
                session_settings.get("ai_agent_workspace"))
        except (OSError, ValueError) as exc:
            text = str(exc)
            trace.set_text("操作未执行：{}".format(text), "error")
            self._finish_tool_preflight_failure(action, text)
            return
        permission_scope = session_settings[
            "ai_agent_permission_scope"]
        if not workspace and permission_scope != PERMISSION_SCOPE_FULL:
            text = "请先在当前对话下方选择有效的项目文件夹。"
            trace.set_text("操作未执行：{}".format(text), "error")
            self._finish_tool_preflight_failure(
                action, text,
            )
            return
        worker = ParallelReadWorker(
            workspace,
            action.arguments.get("operations") or [],
            self,
            permission_scope=permission_scope,
        )
        self._parallel_worker = worker
        self._parallel_action = action
        self._parallel_trace = trace
        session_id = self._agent.session_id
        worker.result_ready.connect(
            lambda result, sid=session_id, item=worker:
            self._run_in_session_runtime(
                sid, self._on_parallel_read_result, result, item))
        worker.failed.connect(
            lambda message, sid=session_id, item=worker:
            self._run_in_session_runtime(
                sid, self._on_parallel_read_failed, message, item))
        worker.finished.connect(
            lambda sid=session_id, item=worker:
            self._run_in_session_runtime(
                sid,
                self._on_parallel_read_finished_for,
                item,
            ))
        worker.start()

    def _on_parallel_read_result(self, result, worker=None):
        action = self._parallel_action
        trace = self._parallel_trace
        current_worker = self._parallel_worker
        if worker is not None and current_worker is not worker:
            return
        if action is None or trace is None:
            return
        self._parallel_action = None
        self._parallel_trace = None
        if current_worker is not None and current_worker.cancelled:
            self._cancel_internal_action(
                action, trace, "并行读取已取消。")
            return
        if not isinstance(result, dict):
            result = {
                "ok": False,
                "message": "并行读取返回格式无效。",
                "observation": {},
            }
        observation = result.get("observation")
        if not isinstance(observation, dict):
            observation = {"value": observation}
        message = str(
            result.get("message") or "并行读取完成。")
        self._complete_internal_action(
            action,
            trace,
            bool(result.get("ok")),
            message,
            observation,
        )

    def _on_parallel_read_failed(self, message, worker=None):
        action = self._parallel_action
        trace = self._parallel_trace
        current_worker = self._parallel_worker
        if worker is not None and current_worker is not worker:
            return
        if action is None or trace is None:
            return
        self._parallel_action = None
        self._parallel_trace = None
        text = str(message or "并行读取失败。")
        if current_worker is not None and current_worker.cancelled:
            self._cancel_internal_action(
                action, trace, "并行读取已取消。")
            return
        self._complete_internal_action(
            action,
            trace,
            False,
            text,
            {"parallel": True, "error": text},
        )

    def _on_parallel_read_finished_for(self, item):
        worker = self._parallel_worker
        if worker is not None and worker is not item:
            return
        self._parallel_worker = None
        if worker is not None:
            worker.deleteLater()
        if self._parallel_action is not None:
            action = self._parallel_action
            trace = self._parallel_trace
            self._parallel_action = None
            self._parallel_trace = None
            if action is not None and trace is not None:
                text = "并行读取线程未能返回结果。"
                if worker is not None and worker.cancelled:
                    self._cancel_internal_action(
                        action, trace, "并行读取已取消。")
                else:
                    self._complete_internal_action(
                        action, trace, False, text,
                        {"parallel": True, "error": text})

    def _reset_subagent_tool_state(self):
        self._subagent_history = []
        self._subagent_tools = []
        self._subagent_tool_names = ()
        self._subagent_tool_rounds = 0
        self._subagent_tool_calls = 0
        self._subagent_pending_calls = []
        self._subagent_workspace = ""
        self._subagent_permission_scope = PERMISSION_SCOPE_WORKSPACE
        self._subagent_system_prompt = ""
        self._subagent_access = SUBAGENT_ACCESS_ANALYSIS
        self._subagent_tool_audit = []

    def _subagent_audit_snapshot(self):
        return copy.deepcopy(list(self._subagent_tool_audit))

    @staticmethod
    def _subagent_tools_used(audit):
        return sorted({
            str(item.get("tool") or "")
            for item in audit or ()
            if isinstance(item, dict) and item.get("tool")
        })

    def _start_delegated_subagent(self, action, trace):
        run_id = self._active_agent_run_id
        if not run_id:
            text = "当前没有可用的任务。"
            trace.set_text("操作未执行：{}".format(text), "error")
            self._finish_tool_preflight_failure(
                action, text)
            return
        steps = self._store.agent_steps(run_id)
        delegated = sum(
            1 for step in steps
            if step.name == "delegate_subagent"
        )
        if delegated > MAX_DELEGATIONS_PER_RUN:
            text = "每次任务最多调用 {} 次分析子代理。".format(
                MAX_DELEGATIONS_PER_RUN)
            trace.set_text("操作未执行：{}".format(text), "error")
            self._finish_tool_preflight_failure(
                action, text,
            )
            return
        try:
            request = normalize_subagent_request(action.arguments)
            access = subagent_access(request)
            history = build_subagent_history(request)
        except SubagentRequestError as exc:
            text = str(exc)
            trace.set_text("操作未执行：{}".format(text), "error")
            self._finish_tool_preflight_failure(action, text)
            return
        session_settings = self._effective_session_settings(
            self._agent.session_id)
        permission_scope = session_settings[
            "ai_agent_permission_scope"]
        workspace = ""
        tool_names = ()
        tools = []
        system_prompt = subagent_system_prompt(access)
        if access == SUBAGENT_ACCESS_WORKSPACE_READ:
            try:
                workspace = normalize_workspace_root(
                    session_settings.get("ai_agent_workspace"))
            except (OSError, ValueError) as exc:
                text = str(exc)
                trace.set_text(
                    "操作未执行：{}".format(text), "error")
                self._finish_tool_preflight_failure(action, text)
                return
            if (
                not workspace
                and permission_scope != PERMISSION_SCOPE_FULL
            ):
                text = "请先在当前对话下方选择有效的项目文件夹。"
                trace.set_text(
                    "操作未执行：{}".format(text), "error")
                self._finish_tool_preflight_failure(action, text)
                return
            allowed = allowed_tool_names(
                session_settings["ai_agent_interaction_mode"],
                permission_scope)
            tool_names = tuple(
                name for name in SUBAGENT_READ_TOOL_NAMES
                if name in allowed
            )
            if not tool_names:
                text = "当前对话模式不允许只读工作区工具。"
                trace.set_text(
                    "操作未执行：{}".format(text), "error")
                self._finish_tool_preflight_failure(action, text)
                return
            tools = tool_definitions(tool_names)
        config = AIChatConfig.from_settings(self._settings)
        error = config.validate()
        if error:
            trace.set_text(
                "操作未执行：{}".format(error), "error")
            self._finish_tool_preflight_failure(action, error)
            return
        self._reset_subagent_tool_state()
        self._subagent_action = action
        self._subagent_trace = trace
        self._subagent_request = request
        self._subagent_history = history
        self._subagent_tools = tools
        self._subagent_tool_names = tool_names
        self._subagent_workspace = workspace or ""
        self._subagent_permission_scope = permission_scope
        self._subagent_system_prompt = system_prompt
        self._subagent_access = access
        self._start_subagent_worker(config)

    def _start_subagent_worker(self, config):
        worker = AIChatWorker(
            config,
            list(self._subagent_history),
            tools=list(self._subagent_tools),
            system_prompt=self._subagent_system_prompt,
            parent=self,
        )
        self._subagent_worker = worker
        session_id = self._agent.session_id
        tool_calls_signal = getattr(worker, "tool_calls", None)
        if tool_calls_signal is not None:
            tool_calls_signal.connect(
                lambda calls, sid=session_id, item=worker:
                self._run_in_session_runtime(
                    sid, self._on_subagent_tool_calls, calls, item))
        worker.completed.connect(
            lambda text, sid=session_id, item=worker:
            self._run_in_session_runtime(
                sid, self._on_subagent_completed, text, item))
        worker.cancelled.connect(
            lambda text, sid=session_id, item=worker:
            self._run_in_session_runtime(
                sid, self._on_subagent_cancelled, text, item))
        worker.failed.connect(
            lambda message, sid=session_id, item=worker:
            self._run_in_session_runtime(
                sid, self._on_subagent_failed, message, item))
        worker.finished.connect(
            lambda sid=session_id, item=worker:
            self._run_in_session_runtime(
                sid,
                self._on_subagent_finished_for,
                item,
            ))
        worker.start()

    def _on_subagent_tool_calls(self, calls, worker=None):
        if self._closing:
            return
        current_worker = self._subagent_worker
        if worker is not None and current_worker is not worker:
            return
        if self._subagent_action is None or self._subagent_trace is None:
            return
        self._subagent_pending_calls = list(calls or [])

    def _complete_subagent_failure(self, action, trace, message, *,
                                   access="", audit=None):
        access = access or self._subagent_access
        audit = (
            self._subagent_audit_snapshot()
            if audit is None else audit)
        observation = {
            "subagent": True,
            "access": access,
            "task": self._subagent_request.get("task", ""),
            "error": str(message),
            "tool_calls": int(self._subagent_tool_calls),
            "tools_used": self._subagent_tools_used(audit),
            "tool_audit": audit,
        }
        self._subagent_action = None
        self._subagent_trace = None
        self._subagent_request = {}
        self._reset_subagent_tool_state()
        self._complete_internal_action(
            action, trace, False, str(message), observation)

    def _handle_subagent_tool_round(
            self, action, trace, text, pending):
        if self._subagent_access != SUBAGENT_ACCESS_WORKSPACE_READ:
            self._complete_subagent_failure(
                action, trace,
                "当前子代理未启用只读工作区工具。")
            return
        rounds = self._subagent_tool_rounds + 1
        if rounds > MAX_SUBAGENT_TOOL_ROUNDS:
            self._complete_subagent_failure(
                action, trace,
                "分析子代理超过只读工具调用轮次上限。")
            return
        if len(pending) > MAX_SUBAGENT_TOOL_CALLS_PER_TURN:
            self._complete_subagent_failure(
                action, trace,
                "分析子代理单轮工具调用超过上限。")
            return
        total = self._subagent_tool_calls + len(pending)
        if total > MAX_SUBAGENT_TOOL_CALLS:
            self._complete_subagent_failure(
                action, trace,
                "分析子代理超过只读工具调用总次数上限。")
            return
        try:
            actions = parse_tool_calls(pending)
        except ActionValidationError as exc:
            self._complete_subagent_failure(
                action, trace,
                "子代理工具调用无效：{}".format(exc))
            return
        if not actions:
            self._complete_subagent_failure(
                action, trace, "子代理未返回有效工具调用。")
            return
        allowed_names = set(self._subagent_tool_names)
        for call in actions:
            if call.name not in allowed_names:
                self._complete_subagent_failure(
                    action, trace,
                    "子代理请求了未授权的工具：{}。".format(
                        call.name))
                return
        assistant_text = str(text or "").strip()
        call_message = subagent_tool_call_message(
            [call.name for call in actions])
        self._subagent_history.append({
            "role": "assistant",
            "content": (
                assistant_text + "\n\n"
                if assistant_text else "") + call_message,
        })
        current_action = action

        def cancelled():
            return bool(
                self._closing
                or self._agent.cancel_requested
                or self._subagent_action is not current_action
            )

        audit = list(self._subagent_tool_audit)
        for call in actions:
            try:
                ok, message, observation = execute_readonly_workspace(
                    self._subagent_workspace,
                    call.name,
                    call.arguments,
                    cancelled,
                    permission_scope=self._subagent_permission_scope,
                )
            except (AgentRuntimeError, OSError, ValueError) as exc:
                ok = False
                message = str(exc)
                observation = {"error": str(exc)}
            message = str(message or "")
            limited, truncated = limit_subagent_observation(observation)
            if truncated:
                message = "{}（结果已截断）".format(
                    message.rstrip())
            audit.append({
                "tool": call.name,
                "arguments": copy.deepcopy(call.arguments),
                "ok": bool(ok),
                "message": message[:500],
                "truncated": bool(truncated),
            })
            self._subagent_history.append(
                subagent_tool_result_message(
                    call.call_id,
                    call.name,
                    ok,
                    message,
                    limited,
                ))
        self._subagent_tool_rounds = rounds
        self._subagent_tool_calls = total
        self._subagent_tool_audit = audit
        if cancelled():
            self._subagent_action = None
            self._subagent_trace = None
            self._subagent_request = {}
            self._reset_subagent_tool_state()
            self._cancel_internal_action(
                action, trace, "分析子代理已停止。")
            return
        config = AIChatConfig.from_settings(self._settings)
        error = config.validate()
        if error:
            self._complete_subagent_failure(
                action, trace, error)
            return
        self._start_subagent_worker(config)

    def _on_subagent_completed(self, text, worker=None):
        if self._closing:
            return
        action = self._subagent_action
        trace = self._subagent_trace
        current_worker = self._subagent_worker
        if worker is not None and current_worker is not worker:
            return
        if action is None or trace is None:
            return
        pending = list(self._subagent_pending_calls)
        self._subagent_pending_calls = []
        if pending:
            self._handle_subagent_tool_round(
                action, trace, str(text or ""), pending)
            return
        self._subagent_action = None
        self._subagent_trace = None
        response = str(text or "").strip()
        access = self._subagent_access
        audit = self._subagent_audit_snapshot()
        observation = {
            "subagent": True,
            "access": access,
            "task": self._subagent_request.get("task", ""),
            "response": response[:MAX_SUBAGENT_RESPONSE_CHARS],
            "truncated": (
                len(response) > MAX_SUBAGENT_RESPONSE_CHARS),
            "tool_calls": int(self._subagent_tool_calls),
            "tools_used": self._subagent_tools_used(audit),
            "tool_audit": audit,
        }
        self._subagent_request = {}
        self._reset_subagent_tool_state()
        if response:
            message = (
                "只读调查子代理已完成。"
                if access == SUBAGENT_ACCESS_WORKSPACE_READ
                else "分析子代理已完成。"
            )
        else:
            message = (
                "只读调查子代理没有返回文本。"
                if access == SUBAGENT_ACCESS_WORKSPACE_READ
                else "分析子代理没有返回文本。"
            )
        self._complete_internal_action(
            action, trace, bool(response), message, observation)

    def _on_subagent_cancelled(self, partial, worker=None):
        action = self._subagent_action
        trace = self._subagent_trace
        current_worker = self._subagent_worker
        if worker is not None and current_worker is not worker:
            return
        if action is None or trace is None:
            return
        self._subagent_action = None
        self._subagent_trace = None
        self._subagent_request = {}
        self._reset_subagent_tool_state()
        text = str(partial or "").strip()
        message = (
            "分析子代理已停止。"
            if not text else "分析子代理已停止：{}".format(text[:500])
        )
        self._cancel_internal_action(action, trace, message)

    def _on_subagent_failed(self, message, worker=None):
        action = self._subagent_action
        trace = self._subagent_trace
        current_worker = self._subagent_worker
        if worker is not None and current_worker is not worker:
            return
        if action is None or trace is None:
            return
        text = str(message or "分析子代理失败。")
        self._complete_subagent_failure(
            action, trace, text)

    def _on_subagent_finished_for(self, item):
        worker = self._subagent_worker
        if worker is not None and worker is not item:
            if item is not None:
                item.deleteLater()
            return
        self._subagent_worker = None
        if worker is not None:
            worker.deleteLater()
        if self._subagent_action is not None:
            action = self._subagent_action
            trace = self._subagent_trace
            if action is not None and trace is not None:
                audit = self._subagent_audit_snapshot()
                access = self._subagent_access
                observation = {
                    "subagent": True,
                    "access": access,
                    "task": self._subagent_request.get("task", ""),
                    "error": "线程异常结束",
                    "tool_calls": int(self._subagent_tool_calls),
                    "tools_used": self._subagent_tools_used(audit),
                    "tool_audit": audit,
                }
                self._subagent_action = None
                self._subagent_trace = None
                self._subagent_request = {}
                self._reset_subagent_tool_state()
                self._complete_internal_action(
                    action,
                    trace,
                    False,
                    "分析子代理线程未能返回结果。",
                    observation,
                )
            else:
                self._subagent_action = None
                self._subagent_trace = None
                self._subagent_request = {}
                self._reset_subagent_tool_state()

    def _finish_agent_run(
            self, run_id, status, error="", save_checkpoint=True):
        if not run_id:
            return
        run = self._store.agent_run(run_id)
        if run is None:
            return
        self._invalidate_agent_callbacks()
        status_value = (
            status.value if hasattr(status, "value") else str(status))
        terminal = status_value in {
            AgentRunStatus.COMPLETED.value,
            AgentRunStatus.FAILED.value,
            AgentRunStatus.CANCELLED.value,
        }
        if save_checkpoint and not terminal:
            self._save_agent_checkpoint(run_id)
        if status_value == AgentRunStatus.COMPLETED.value:
            self._record_edit_summary_for_run(run_id)
        update_options = {"checkpoint": None} if terminal else {}
        self._store.update_agent_run_status(
            run_id,
            status_value,
            error=str(error or ""),
            **update_options,
        )
        self._store.add_agent_event(
            run_id,
            "run_{}".format(status_value),
            str(error or status_value),
        )
        if run_id == self._active_agent_run_id:
            self._active_agent_run_id = None
            self._active_agent_run_session_id = None
            self._active_agent_step_id = None
            self._active_agent_plan_item_id = None
            self._final_answer_fallback_requested = False
            self._final_answer_fallback_active = False

    def _finish_active_agent_run(self, status, error=""):
        self._finish_agent_run(
            self._active_agent_run_id,
            status,
            error=error,
        )

    def _start_agent_step(self, action):
        run_id = self._active_agent_run_id
        if not run_id:
            return None
        step = self._store.start_agent_step(
            run_id,
            action.call_id,
            action.name,
            copy.deepcopy(dict(action.arguments)),
            status=AgentStepStatus.RUNNING.value,
        )
        self._active_agent_step_id = step.id
        self._store.add_agent_event(
            run_id,
            "tool_requested",
            self._tool_running_text(action),
            step_id=step.id,
        )
        self._start_active_plan_item(action)
        # Persist the current action before it is emitted to the host.
        # If the process dies during execution, resume can mark this step
        # interrupted instead of replaying a potentially destructive tool.
        self._save_agent_checkpoint(run_id)
        return step

    def _finish_agent_step(
            self, status, message="", observation=None):
        step_id = self._active_agent_step_id
        run_id = self._active_agent_run_id
        if not step_id or not run_id:
            return ""
        self._store.finish_agent_step(
            step_id,
            status.value,
            message=str(message or ""),
            observation=observation,
        )
        self._store.add_agent_event(
            run_id,
            "step_{}".format(status.value),
            str(message or status.value),
            step_id=step_id,
        )
        self._finish_active_plan_item(status, message)
        self._active_agent_step_id = None
        return str(step_id)

    def _record_agent_approval(
            self, title, status, details=None):
        run_id = self._active_agent_run_id
        if not run_id:
            return
        self._store.record_agent_approval(
            run_id,
            self._active_agent_step_id,
            str(title or ""),
            status.value,
            details=details,
        )
        self._store.add_agent_event(
            run_id,
            "approval_{}".format(status.value),
            str(title or ""),
            step_id=self._active_agent_step_id,
        )

    def _record_download_artifact(self, download):
        run_id = self._active_agent_run_id
        if (
            not run_id
            or not isinstance(download, dict)
            or not download.get("completed")
            or not download.get("save_path")
        ):
            return
        path = str(download["save_path"])
        name = str(download.get("file_name") or os.path.basename(path))
        metadata = {
            key: download.get(key)
            for key in (
                "file_name", "received_bytes", "total_bytes",
                "url", "completed",
            )
            if key in download
        }
        artifact = self._store.record_agent_artifact(
            run_id,
            self._active_agent_step_id,
            "download",
            name,
            path,
            str(download.get("mime") or ""),
            max(0, int(download.get("received_bytes") or 0)),
            metadata=metadata,
        )
        self._store.add_agent_event(
            run_id,
            "artifact_downloaded",
            name,
            step_id=self._active_agent_step_id,
            payload={"artifact_id": artifact.id, "path": path},
        )

    def _record_file_change_artifact(self, change):
        run_id = self._active_agent_run_id
        if not run_id or not isinstance(change, dict):
            return None
        path = str(change.get("path") or "")
        display_path = str(
            change.get("display_path") or path or "文件")
        if not path:
            return None
        metadata = {
            "path": path,
            "display_path": display_path,
            "added": max(0, int(change.get("added") or 0)),
            "removed": max(0, int(change.get("removed") or 0)),
            "diff": str(change.get("diff") or ""),
            "truncated": bool(change.get("truncated")),
        }
        artifact = self._store.record_agent_artifact(
            run_id,
            self._active_agent_step_id,
            "edited_file",
            display_path,
            path,
            size=len(metadata["diff"]),
            metadata=metadata,
        )
        self._store.add_agent_event(
            run_id,
            "artifact_edited_file",
            display_path,
            step_id=self._active_agent_step_id,
            payload={
                "artifact_id": artifact.id,
                "path": path,
                "added": metadata["added"],
                "removed": metadata["removed"],
            },
        )
        return artifact

    def _record_edit_summary_for_run(self, run_id):
        run = self._store.agent_run(run_id)
        if run is None:
            return None
        events = self._store.agent_events(run_id)
        if any(
                event.kind == "edit_summary_recorded"
                for event in events):
            return None
        artifacts = [
            artifact
            for artifact in self._store.agent_artifacts(run_id)
            if artifact.kind == "edited_file"
        ]
        if not artifacts:
            return None
        aggregate = {}
        for artifact in artifacts:
            metadata = dict(artifact.metadata or {})
            path = str(
                metadata.get("path") or artifact.path or "")
            if not path:
                continue
            key = os.path.normcase(os.path.abspath(path))
            item = aggregate.get(key)
            if item is None:
                item = {
                    "path": path,
                    "display_path": str(
                        metadata.get("display_path")
                        or artifact.name
                        or path),
                    "added": 0,
                    "removed": 0,
                }
                aggregate[key] = item
            item["added"] += max(
                0, int(metadata.get("added") or 0))
            item["removed"] += max(
                0, int(metadata.get("removed") or 0))
        files = sorted(
            aggregate.values(),
            key=lambda item: str(item["display_path"]).casefold(),
        )
        if not files:
            return None
        summary = {
            "kind": "agent_edit_summary",
            "run_id": str(run_id),
            "files": files,
        }
        added = sum(item["added"] for item in files)
        removed = sum(item["removed"] for item in files)
        content = "已编辑 {} 个文件（+{} -{}）。".format(
            len(files), added, removed)
        stored = self._store.add_message(
            run.session_id,
            "assistant",
            content,
            attachments=[summary],
        )
        self._store.add_agent_event(
            run_id,
            "edit_summary_recorded",
            content,
            payload={
                "message_id": stored.id,
                "files": files,
            },
        )
        if run.session_id == self._current_session_id:
            self._append_edit_summary_card(summary)
            self._reload_sessions(run.session_id)
            self._scroll_to_bottom(force=True)
        return summary

    def _pause_active_agent_run(
            self, *, notice="", event_kind="run_paused"):
        run_id = self._active_agent_run_id
        if (
            not run_id
            or self._pending_action is not None
            or self._agent.current_action is not None
        ):
            return False
        self._invalidate_agent_callbacks()
        checkpoint = self._agent.checkpoint()
        self._store.set_agent_run_checkpoint(
            run_id, checkpoint)
        self._store.update_agent_run_status(
            run_id, AgentRunStatus.PAUSED.value)
        self._store.add_agent_event(
            run_id,
            event_kind,
            notice or "任务已在安全边界暂停。",
            payload=self._agent.budget_snapshot(),
        )
        self._paused_agent_run_id = run_id
        self._active_agent_run_id = None
        self._active_agent_run_session_id = None
        self._active_agent_step_id = None
        self._active_agent_plan_item_id = None
        self._pause_requested = False
        self._final_answer_fallback_requested = False
        self._final_answer_fallback_active = False
        run = self._store.agent_run(run_id)
        run_here = bool(
            run is not None
            and run.session_id == self._current_session_id
        )
        if run_here and run_id == self._paused_agent_run_id:
            if notice:
                self._append_tool_trace(notice, "done")
            else:
                self._append_tool_trace(
                    "任务已暂停。可在“任务记录”或“继续任务”中恢复。",
                    "done",
                )
        if run_here:
            self._update_model_status(
                "任务已暂停：预算可恢复"
                if notice else "任务已暂停"
            )
        self._set_busy(False)
        return True

    def toggle_agent_pause(self):
        if self._busy and self._active_agent_run_id:
            if not self._paused_agent_run_id:
                self.request_agent_pause()
            return
        run_id = (
            self._paused_agent_run_id
            or (
                self._store.latest_resumable_agent_run(
                    self._current_session_id).id
                if self._current_session_id else None
            )
        )
        if run_id:
            self.resume_agent_run(run_id)

    def request_agent_pause(self):
        if (
            not self._busy
            or not self._active_agent_run_id
            or self._cancel_pending_action
            or self._worker is not None
            or self._review_worker is not None
            or self._post_send_attachment_worker is not None
            or self._plan_question_action is not None
        ):
            return
        self._pause_requested = True
        self._store.add_agent_event(
            self._active_agent_run_id,
            "pause_requested",
            "将在当前工具完成后暂停。",
            step_id=self._active_agent_step_id,
        )
        self._update_model_status("将在当前工具完成后暂停")
        if (
            self._pending_action is None
            and self._agent.current_action is None
        ):
            self._pause_active_agent_run()
        else:
            self._refresh_agent_controls()

    def _dispatch_agent_decision(self, decision):
        if decision is None:
            return
        if self._agent_task_is_suspended():
            return
        self._invalidate_agent_callbacks()
        self._save_agent_checkpoint()
        if (
            self._pause_requested
            and decision.directive in {
                AgentDirective.NEXT_ACTION,
                AgentDirective.CONTINUE_MODEL,
            }
        ):
            if self._pause_active_agent_run():
                return
        if decision.directive == AgentDirective.NEXT_ACTION:
            self._schedule_agent_callback(
                self._run_next_tool_action)
        elif decision.directive == AgentDirective.CONTINUE_MODEL:
            self._schedule_agent_callback(
                self._continue_agent_browser)
        elif decision.directive == AgentDirective.STEP_LIMIT:
            self._pause_active_agent_run(
                notice=decision.notice,
                event_kind="budget_paused",
            )
        elif decision.directive == AgentDirective.BUDGET_LIMIT:
            budget = self._agent.budget
            if (
                budget.consecutive_failures
                >= budget.consecutive_failure_limit
            ):
                if self._active_run_is_visible():
                    self._append_tool_trace(decision.notice, "error")
                self._finish_active_agent_run(
                    AgentRunStatus.FAILED,
                    error=decision.notice,
                )
                self._set_busy(False)
                return
            extended, budget_error = self._agent.extend_budget(
                automatic=True)
            if not extended:
                if self._active_run_is_visible():
                    self._append_tool_trace(budget_error, "error")
                self._finish_active_agent_run(
                    AgentRunStatus.FAILED,
                    error=budget_error,
                )
                self._set_busy(False)
                return
            if self._active_agent_run_id:
                self._store.add_agent_event(
                    self._active_agent_run_id,
                    "budget_auto_extended",
                    "{}。宿主已自动扩展预算，继续执行。".format(
                        decision.notice.rstrip("。")),
                    step_id=self._active_agent_step_id,
                )
            self._save_agent_checkpoint()
            if self._active_run_is_visible():
                self._update_model_status(
                    "预算已自动扩展，继续处理")
            self._schedule_agent_callback(
                self._run_next_tool_action)
        elif decision.directive == AgentDirective.BUDGET_EXHAUSTED:
            if self._active_run_is_visible():
                self._append_tool_trace(decision.notice, "error")
            self._finish_active_agent_run(
                AgentRunStatus.FAILED,
                error=decision.notice,
            )
            self._set_busy(False)
        elif decision.directive == AgentDirective.STOPPED:
            self._finish_active_agent_run(
                AgentRunStatus.CANCELLED,
                error="任务已停止。",
            )
            self._set_busy(False)

    def _abandon_paused_run_for_new_message(self, session_id):
        if not session_id:
            return
        paused = self._store.latest_resumable_agent_run(session_id)
        if paused is None:
            return
        interrupted_message = "用户已开始新任务，原暂停任务不再恢复。"
        self._store.update_agent_run_status(
            paused.id,
            AgentRunStatus.CANCELLED.value,
            error=interrupted_message,
        )
        self._store.add_agent_event(
            paused.id,
            "run_superseded",
            interrupted_message,
        )
        plan = paused.plan
        for item in (plan.items if plan is not None else ()):
            if item.status == AgentPlanItemStatus.RUNNING.value:
                plan = finish_plan_item(
                    plan,
                    item.id,
                    AgentPlanItemStatus.FAILED.value,
                    interrupted_message,
                )
        if plan is not None and plan is not paused.plan:
            self._store.set_agent_run_plan(paused.id, plan)
        for step in self._store.agent_steps(paused.id):
            status = getattr(step.status, "value", step.status)
            if status in {
                AgentStepStatus.RUNNING.value,
                AgentStepStatus.WAITING_APPROVAL.value,
            }:
                self._store.finish_agent_step(
                    step.id,
                    AgentStepStatus.INTERRUPTED.value,
                    message=interrupted_message,
                    observation={"interrupted": True},
                )
                self._store.add_agent_event(
                    paused.id,
                    "step_interrupted",
                    interrupted_message,
                    step_id=step.id,
                )
        if paused.id == self._paused_agent_run_id:
            self._paused_agent_run_id = None

    def _inherit_ready_agent_plan(self, run, session_id):
        """把同一会话最近一版尚未执行的方案带入新的 Plan/Agent 回合。"""

        if run is None or not session_id:
            return None
        session = self._store.session(session_id)
        if session is None:
            return None
        mode = settings_interaction_mode({
            "interaction_mode": session.interaction_mode})
        if mode not in {INTERACTION_MODE_PLAN, INTERACTION_MODE_AGENT}:
            return None
        source = None
        for candidate in self._store.agent_runs(session_id, limit=100):
            if candidate.id == run.id:
                continue
            if candidate.plan is None:
                continue
            source = candidate
            break
        if source is None or source.plan is None:
            return None
        if source.status != AgentRunStatus.COMPLETED.value:
            return None
        verification = source.verification
        verification_status = (
            getattr(verification.status, "value", verification.status)
            if verification is not None else ""
        )
        if verification_status != AgentVerificationStatus.PLAN_READY.value:
            return None
        if not any(
            item.status in {
                AgentPlanItemStatus.PENDING.value,
                AgentPlanItemStatus.RUNNING.value,
            }
            for item in source.plan.items
        ):
            return None
        self._store.set_agent_run_plan(run.id, source.plan)
        self._store.add_agent_event(
            run.id,
            "plan_inherited",
            "已继承上一轮方案，继续当前任务。",
            payload={
                "source_run_id": source.id,
                "plan": plan_to_dict(source.plan),
            },
        )
        return source.plan

    def open_agent_timeline(self):
        if (
            not self._current_session_id
            or self._timeline_dialog is not None
        ):
            return
        from .agent_timeline import AgentTimelineDialog
        dialog = AgentTimelineDialog(
            self._store,
            self._current_session_id,
            self,
            active_run_id=(
                self._active_agent_run_id
                if self._active_agent_run_session_id
                == self._current_session_id else ""
            ) or "",
        )
        self._timeline_dialog = dialog
        dialog.resume_requested.connect(
            lambda run_id: self._resume_from_timeline(
                dialog, run_id))
        dialog.retry_requested.connect(
            lambda run_id: self._retry_from_timeline(
                dialog, run_id))
        try:
            dialog.exec()
        finally:
            self._timeline_dialog = None

    def _resume_from_timeline(self, dialog, run_id):
        dialog.accept()
        self._schedule_agent_callback(
            lambda: self.resume_agent_run(run_id))

    def _retry_from_timeline(self, dialog, run_id):
        dialog.accept()
        self._schedule_agent_callback(
            lambda: self.retry_agent_run(run_id))

    def retry_agent_run(self, run_id):
        """用失败或取消任务的原始用户消息重新开始一次 Agent 运行。"""

        run_id = str(run_id or "")
        run = self._store.agent_run(run_id)
        if run is None or self._run_status_value(run) not in {
            AgentRunStatus.FAILED.value,
            AgentRunStatus.CANCELLED.value,
        }:
            return False
        if (
            self._busy
            or self._attachment_loading
            or self._pending_action_is_elsewhere()
        ):
            show_warning(
                self, "暂时无法重新执行",
                "请等待当前任务完成后再试。")
            return False
        if run.user_message_id is None:
            show_warning(
                self, "无法重新执行",
                "原任务没有可复用的用户消息。")
            return False
        message = self._store.message(run.user_message_id)
        if (
            message is None
            or message.role != "user"
            or not str(message.content or "").strip()
        ):
            show_warning(
                self, "无法重新执行",
                "原任务的用户消息不存在或无法读取。")
            return False
        if run.session_id != self._current_session_id:
            self.select_session(run.session_id)
        if run.session_id != self._current_session_id:
            return False
        self._store.add_agent_event(
            run_id,
            "run_retry_requested",
            "用户要求重新执行该任务。",
        )
        self._input.setPlainText(str(message.content))
        cursor = self._input.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self._input.setTextCursor(cursor)
        self.send_message()
        return bool(
            self._active_agent_run_id
            and self._active_agent_run_session_id == run.session_id
        )

    def resume_agent_run(self, run_id):
        run_id = str(run_id or "")
        if not run_id or self._busy:
            return False
        run = self._store.agent_run(run_id)
        if run is None or self._run_status_value(run) not in {
            AgentRunStatus.PAUSED.value,
            AgentRunStatus.INTERRUPTED.value,
        }:
            return False
        session = self._store.session(run.session_id)
        if session is None:
            return False
        if run.session_id != self._current_session_id:
            self.select_session(run.session_id)
        if run.session_id != self._current_session_id:
            return False
        self._invalidate_agent_callbacks()
        try:
            self._agent.restore_checkpoint(run.checkpoint)
        except (TypeError, ValueError) as exc:
            self._store.update_agent_run_status(
                run_id,
                AgentRunStatus.FAILED.value,
                error=str(exc),
            )
            self._store.add_agent_event(
                run_id, "checkpoint_invalid", str(exc))
            show_warning(
                self,
                "无法恢复任务",
                "任务检查点已损坏或版本不受支持：{}".format(exc),
            )
            return False
        if self._agent.session_id != run.session_id:
            message = "任务检查点与所属会话不一致。"
            self._store.update_agent_run_status(
                run_id,
                AgentRunStatus.FAILED.value,
                error=message,
            )
            self._store.add_agent_event(
                run_id, "checkpoint_invalid", message)
            return False
        if self._agent.budget_pause_reason:
            extended, budget_error = self._agent.extend_budget()
            if not extended:
                self._store.update_agent_run_status(
                    run_id,
                    AgentRunStatus.FAILED.value,
                    error=budget_error,
                )
                self._store.add_agent_event(
                    run_id,
                    "budget_exhausted",
                    budget_error,
                    payload=self._agent.budget_snapshot(),
                )
                if run.session_id == self._current_session_id:
                    self._append_tool_trace(budget_error, "error")
                return False
            self._store.add_agent_event(
                run_id,
                "budget_extended",
                "用户继续任务，已扩展一个可恢复预算区间。",
                payload=self._agent.budget_snapshot(),
            )
        interrupted_message = (
            "上次执行被中断，未确认该工具是否产生副作用。")
        plan = run.plan
        for item in (plan.items if plan is not None else ()):
            if item.status == AgentPlanItemStatus.RUNNING.value:
                plan = finish_plan_item(
                    plan,
                    item.id,
                    AgentPlanItemStatus.FAILED.value,
                    interrupted_message,
                )
        if plan is not None and plan is not run.plan:
            self._store.set_agent_run_plan(run_id, plan)
            self._store.add_agent_event(
                run_id,
                "plan_interrupted",
                "中断时正在执行的计划步骤已标记为失败。",
            )
        for step in self._store.agent_steps(run_id):
            status = getattr(step.status, "value", step.status)
            if status in {
                AgentStepStatus.RUNNING.value,
                AgentStepStatus.WAITING_APPROVAL.value,
            }:
                self._store.finish_agent_step(
                    step.id,
                    AgentStepStatus.INTERRUPTED.value,
                    message=interrupted_message,
                    observation={"interrupted": True},
                )
                self._store.add_agent_event(
                    run_id,
                    "step_interrupted",
                    interrupted_message,
                    step_id=step.id,
                )
        self._active_agent_run_id = run_id
        self._active_agent_run_session_id = run.session_id
        self._active_agent_step_id = None
        self._active_agent_plan_item_id = None
        self._paused_agent_run_id = None
        self._pause_requested = False
        self._store.update_agent_run_status(
            run_id, AgentRunStatus.RUNNING.value)
        self._store.add_agent_event(
            run_id, "run_resumed", "任务已恢复执行。")
        self._update_model_status("任务已恢复")
        self._set_busy(True)
        current_action = self._agent.current_action
        if current_action is not None:
            self._append_tool_trace(
                "任务恢复：{}".format(interrupted_message),
                "error",
            )
            decision = self._agent.finish_action(
                current_action,
                AgentActionResult(
                    False,
                    interrupted_message,
                    {"interrupted": True},
                ),
            )
            self._dispatch_agent_decision(decision)
        elif self._agent.pending_actions:
            self._run_next_tool_action()
        else:
            self._schedule_agent_callback(
                self._continue_agent_browser)
        return True

    def _refresh_current_session_activity(self):
        """只显示当前会话自己的生成或下载状态。"""
        action = self._pending_action
        action_session = (
            self._pending_action_session_id
            or self._current_session_id
        )
        action_here = bool(
            action is not None
            and action_session == self._current_session_id
        )
        runtime = self._session_runtime()
        if runtime.paused_run_id and not runtime.active_run_id:
            action_here = False
        if action_here:
            self._set_busy(
                True,
                background_action=action.name == "browser_download",
            )
        elif (
            self._active_agent_run_id
            or self._worker is not None
            or self._post_send_attachment_context is not None
        ):
            self._set_busy(True)
        else:
            self._set_busy(False)

    def _runtime_task_session_id(self, runtime):
        if runtime.active_run_session_id:
            return runtime.active_run_session_id
        if runtime.agent.current_session_id:
            return runtime.agent.current_session_id
        context = runtime.post_send_attachment_context
        if isinstance(context, dict):
            return str(context.get("session_id") or "") or None
        if runtime.busy and runtime.agent.session_id:
            return runtime.agent.session_id
        return None

    def _runtime_has_active_task(self, runtime):
        if not runtime.busy:
            return False
        task_session = self._runtime_task_session_id(runtime)
        return bool(
            task_session is None
            or task_session == self._current_session_id
        )

    def _current_task_session_id(self):
        return self._runtime_task_session_id(self._session_runtime())

    def _view_has_active_task(self):
        return self._runtime_has_active_task(
            self._visible_session_runtime())

    def _session_controls_locked(self):
        return self._view_has_active_task()

    def _active_run_is_visible(self):
        return bool(
            self._active_agent_run_id
            and self._active_agent_run_session_id
            == self._current_session_id
        )

    def background_task_snapshots(self):
        """返回当前不在前台的会话后台任务摘要。"""

        current = str(self._current_session_id or "")
        snapshots = []
        for session_id, runtime in self._session_runtimes.items():
            if session_id == current:
                continue
            if not runtime.busy and not runtime.active_run_id:
                continue
            snapshots.append({
                "session_id": session_id,
                "active_run_id": str(runtime.active_run_id or ""),
                "background_action": bool(runtime.background_action),
                "task_session_id": (
                    self._runtime_task_session_id(runtime) or ""
                ),
            })
        snapshots.sort(key=lambda item: item["session_id"])
        return snapshots

    def _session_has_active_task(self, session_id):
        session_id = str(session_id or "")
        if not session_id:
            return False
        if session_id == str(
                self._host_action_session_id or ""):
            return True
        if any(
            str(entry.get("session_id") or "") == session_id
            for entry in self._host_action_queue
        ):
            return True
        runtime = self._session_runtimes.get(session_id)
        if runtime is None:
            return False
        return bool(
            runtime.busy
            or runtime.active_run_id
            or runtime.worker is not None
            or runtime.review_worker is not None
            or runtime.parallel_worker is not None
            or runtime.subagent_worker is not None
            or runtime.mcp_worker is not None
            or runtime.post_send_attachment_worker is not None
            or runtime.post_send_attachment_context is not None
            or runtime.agent.current_action is not None
        )

    def _restore_active_stream_view(self):
        if (
            not self._active_run_is_visible()
            or self._worker is None
            or self._assistant_bubble is not None
        ):
            return
        bubble = self._append_bubble("assistant", "")
        self._assistant_bubble = bubble
        bubble.set_streaming(True)
        stream_text = self._stream_text or self._pending_chunks
        if stream_text:
            bubble.set_content(stream_text)
            # The pending suffix has now been rendered. Keeping it here
            # would append the same prefix again on the next stream flush.
            self._pending_chunks = ""
        self._ensure_trailing_stretch()
        self._scroll_to_bottom(force=True)

    def _on_chunk(self, text):
        if self._closing:
            return
        chunk = str(text or "")
        self._stream_text += chunk
        self._pending_chunks += chunk
        if not chunk:
            return
        if (
            self._active_run_is_visible()
            and not self._stream_timer.isActive()
        ):
            self._stream_timer.start()

    def _on_stream_restarted(self, text):
        if self._closing:
            return
        self._stream_timer.stop()
        self._pending_chunks = ""
        prefix = str(text or "")
        self._stream_text = prefix
        visible = (
            not self._active_agent_run_id
            or self._active_run_is_visible()
        )
        if visible and self._assistant_bubble is not None:
            self._assistant_bubble.set_content(prefix)
            self._assistant_bubble.set_streaming(True)
            self._scroll_to_bottom()

    def _on_tool_calls(self, calls):
        if self._closing:
            return
        self._pending_tool_calls = list(calls or [])

    def _flush_session_chunks(self, session_id):
        if (
            self._closing
            or str(session_id or "") != str(
                self._current_session_id or "")
        ):
            return
        self._run_in_session_runtime(
            session_id, self._flush_stream_chunks)

    def _flush_stream_chunks(self):
        text = self._pending_chunks
        if (
            self._active_agent_run_id
            and not self._active_run_is_visible()
        ):
            return
        self._pending_chunks = ""
        if text and self._assistant_bubble is not None:
            self._assistant_bubble.append_content(text)
            self._scroll_to_bottom()

    def _on_completed(self, text):
        if self._closing:
            return
        origin_session_id = (
            self._active_agent_run_session_id
            or self._agent.session_id
            or self._current_session_id
        )
        run_here = (
            not origin_session_id
            or origin_session_id == self._current_session_id
        )
        self._stream_timer.stop()
        self._flush_stream_chunks()
        self._pending_chunks = ""
        self._stream_text = ""
        if (
            self._final_answer_fallback_active
            and not str(text or "").strip()
            and not self._pending_tool_calls
        ):
            detail = "兼容恢复仍未返回文本内容或工具调用。"
            self._pending_tool_calls = []
            self._handle_empty_final_answer_failure(detail)
            return
        if run_here and self._assistant_bubble is not None:
            self._assistant_bubble.set_content(text)
            self._assistant_bubble.set_streaming(False)
            if not str(text or "").strip() and self._pending_tool_calls:
                self._assistant_bubble.hide()
        if origin_session_id:
            if text:
                self._store.add_message(
                    origin_session_id, "assistant", text)
            self._reload_sessions(self._current_session_id)
        if run_here:
            self._update_model_status("连接成功")
            self._scroll_to_bottom()
        if self._pending_tool_calls:
            if text:
                self._agent.append_assistant_text(text)
            calls = self._pending_tool_calls
            self._pending_tool_calls = []
            if self._active_agent_run_id:
                self._store.add_agent_event(
                    self._active_agent_run_id,
                    "tool_calls_received",
                    "模型请求了 {} 个工具调用。".format(
                        len(calls)),
                )
            self._save_agent_checkpoint()
            self._invalidate_agent_callbacks()
            self._schedule_agent_callback(
                lambda: self._handle_tool_calls(calls))
            return
        if text and self._active_agent_run_id:
            self._store.add_agent_event(
                self._active_agent_run_id,
                "model_completed",
                text[:2000],
            )
        if text:
            self._agent.append_assistant_text(text)
        verification = self._verify_active_agent_run(notify=False)
        verification_status = (
            getattr(verification.status, "value", verification.status)
            if verification is not None else ""
        )
        if verification_status in {
            AgentVerificationStatus.FAILED.value,
            AgentVerificationStatus.INCOMPLETE.value,
        }:
            if self._request_completion_repair(verification):
                return
            if verification is not None:
                run = self._store.agent_run(
                    self._active_agent_run_id)
                if run is not None:
                    self._notify_agent_verification(
                        run, verification)
            self._finish_active_agent_run(
                AgentRunStatus.FAILED,
                error=verification.summary,
            )
        else:
            if (
                verification is not None
                and self._begin_semantic_review(
                    verification, text)
            ):
                return
            if verification is not None:
                run = self._store.agent_run(
                    self._active_agent_run_id)
                if run is not None:
                    self._notify_agent_verification(
                        run, verification)
            self._finish_active_agent_run(
                AgentRunStatus.COMPLETED)

    def _on_cancelled(self, partial):
        if self._closing:
            return
        origin_session_id = (
            self._active_agent_run_session_id
            or self._agent.session_id
            or self._current_session_id
        )
        run_here = (
            not origin_session_id
            or origin_session_id == self._current_session_id
        )
        self._stream_timer.stop()
        self._flush_stream_chunks()
        self._pending_chunks = ""
        self._stream_text = ""
        partial = str(partial or "")
        if run_here and self._assistant_bubble is not None:
            self._assistant_bubble.set_content(
                partial or "已停止生成")
            self._assistant_bubble.set_streaming(False)
        if partial and origin_session_id:
            self._store.add_message(
                origin_session_id, "assistant", partial)
            self._reload_sessions(self._current_session_id)
        if run_here:
            self._update_model_status("已停止")
            self._scroll_to_bottom()
        self._pending_tool_calls = []
        self._pending_tool_queue = []
        self._finish_active_agent_run(
            AgentRunStatus.CANCELLED,
            error="用户停止了模型生成。",
        )

    def _on_failed(self, message):
        if self._closing:
            return
        origin_session_id = (
            self._active_agent_run_session_id
            or self._agent.session_id
            or self._current_session_id
        )
        run_here = (
            not origin_session_id
            or origin_session_id == self._current_session_id
        )
        self._stream_timer.stop()
        self._flush_stream_chunks()
        self._pending_chunks = ""
        self._stream_text = ""
        message_text = str(message or "模型请求失败。")
        if message_text.startswith("模型没有返回文本内容"):
            if self._recover_agent_protocol_failure(
                    "empty_model_response", message_text):
                if (
                    self._active_run_is_visible()
                    and
                    self._assistant_bubble is not None
                    and not self._assistant_bubble.content.strip()
                ):
                    self._assistant_bubble.hide()
                if self._active_run_is_visible():
                    self._scroll_to_bottom(force=True)
                return
            if (
                self._final_answer_fallback_active
                or self._final_answer_fallback_requested
            ):
                self._handle_empty_final_answer_failure(message_text)
                return
        error = "请求失败：{}".format(message_text)
        if run_here and self._assistant_bubble is not None:
            partial = self._assistant_bubble.content.strip()
            content = partial + ("\n\n" if partial else "") + error
            self._assistant_bubble.set_content(content)
            self._assistant_bubble.set_streaming(False)
            self._assistant_bubble.text_label.setStyleSheet(
                "color:#C42B1C;")
            if origin_session_id:
                self._store.add_message(
                    origin_session_id, "assistant", content)
                self._reload_sessions(self._current_session_id)
        elif origin_session_id:
            self._store.add_message(
                origin_session_id, "assistant", error)
            self._reload_sessions(self._current_session_id)
        if run_here:
            self._update_model_status("请求失败")
        self._pending_tool_calls = []
        self._pending_tool_queue = []
        if run_here:
            self._scroll_to_bottom(force=True)
        self._finish_active_agent_run(
            AgentRunStatus.FAILED,
            error=message_text,
        )

    def _handle_empty_final_answer_failure(self, detail):
        """把兼容恢复仍为空转为可恢复暂停，不展示原始流错误。"""

        run_id = self._active_agent_run_id
        if not run_id:
            return False
        if self._active_run_is_visible() and self._assistant_bubble is not None:
            if not self._assistant_bubble.content.strip():
                self._assistant_bubble.hide()
            self._assistant_bubble = None
        self._pending_tool_calls = []
        self._stream_text = ""
        self._store.add_agent_event(
            run_id,
            "agent_final_answer_failed",
            _EMPTY_MODEL_EXHAUSTED_MESSAGE,
            payload={"detail": str(detail or "")[:800]},
        )
        self._final_answer_fallback_requested = False
        self._final_answer_fallback_active = False
        if self._pause_active_agent_run(
                notice=_EMPTY_MODEL_EXHAUSTED_MESSAGE,
                event_kind="final_answer_empty_paused"):
            return True
        self._finish_active_agent_run(
            AgentRunStatus.FAILED,
            error=_EMPTY_MODEL_EXHAUSTED_MESSAGE,
        )
        self._set_busy(False)
        return True

    @staticmethod
    def _protocol_tool_names(calls):
        names = []
        for call in list(calls or []):
            if not isinstance(call, dict):
                continue
            function = call.get("function")
            name = call.get("name")
            if isinstance(function, dict):
                name = function.get("name")
            name = str(name or "").strip()
            if name and name not in names:
                names.append(name[:80])
        return names[:8]

    def _recover_agent_protocol_failure(
            self, kind, detail, calls=None):
        """在模型协议输出损坏时追加一次可审计的自修复轮次。"""

        if self._closing:
            return False
        run_id = self._active_agent_run_id
        session_id = self._active_agent_run_session_id
        if (
            not run_id
            or not session_id
            or self._agent.session_id != session_id
            or self._cancel_pending_action
        ):
            return False
        events = self._store.agent_events(run_id, limit=500)
        attempts = sum(
            1 for event in events
            if event.kind == "agent_protocol_recovery"
        )
        empty_attempts = sum(
            1 for event in events
            if (
                event.kind == "agent_protocol_recovery"
                and isinstance(event.payload, dict)
                and event.payload.get("kind") == "empty_model_response"
            )
        )
        final_empty_attempts = sum(
            1 for event in events
            if event.kind == "agent_final_answer_fallback"
        )
        if kind == "empty_model_response" and final_empty_attempts:
            return False
        if (
            kind == "empty_model_response"
            and self._final_answer_fallback_requested
        ):
            return False
        is_final_fallback = bool(
            kind == "empty_model_response"
            and (
                empty_attempts >= 1
                or attempts >= _MAX_AGENT_PROTOCOL_RECOVERIES
            )
        )
        if (
            not is_final_fallback
            and attempts >= _MAX_AGENT_PROTOCOL_RECOVERIES
        ):
            return False

        detail = str(detail or "").strip()[:800]
        tool_names = self._protocol_tool_names(calls)
        attempt = attempts + 1
        if kind == "empty_model_response":
            self._final_answer_fallback_requested = True
            if is_final_fallback:
                instruction = (
                    "宿主再次检测到你没有返回任何文本或工具调用。"
                    "本轮是最后的兼容重试：宿主将关闭扩展推理，"
                    "但保留全部工具。请基于已有对话与工具证据继续任务；"
                    "需要操作时正常返回工具调用，否则给出最终答复。"
                    "不要输出空内容；"
                    "如果证据不足，请明确说明缺少什么以及建议的下一步。"
                )
            else:
                instruction = (
                    "宿主检测到你上一轮没有返回任何文本或工具调用，"
                    "SSE 流已经结束。此前成功执行的工具结果均已保留，"
                    "本轮将关闭扩展推理但保留全部工具。"
                    "请基于现有证据继续完成任务；需要操作时返回合法的"
                    "工具调用，信息足够时直接给出最终答复。"
                    "不要重复已经成功的操作，也不要输出空内容。"
                )
        else:
            instruction = (
                "宿主无法解析你上一轮请求的工具调用：{}。"
                "此前成功执行的工具结果均已保留。"
                "请修正格式后继续，不要重复已经成功的操作。"
                "工具参数 arguments 必须是合法的 JSON 对象字符串，"
                "不能包含 Markdown 代码围栏、注释、尾逗号或额外说明；"
                "如果现有信息已经足够，请直接给出最终答复。"
            ).format(detail or "参数格式无效")
            if tool_names:
                instruction += " 上一轮涉及工具：{}。".format(
                    "、".join(tool_names))
        instruction = (
            "这是宿主自动生成的协议纠正消息，不是用户的新指令。\n"
            + instruction
        )
        history = list(self._agent_history)
        history.append({"role": "user", "content": instruction})
        self._agent_history = history
        event_kind = (
            "agent_final_answer_fallback"
            if is_final_fallback else "agent_protocol_recovery"
        )
        self._store.add_agent_event(
            run_id,
            event_kind,
            (
                "模型连续返回空内容，正在关闭扩展推理并保留工具，"
                "进行最后一次兼容重试。"
                if is_final_fallback
                else "模型返回空内容，正在关闭扩展推理并保留工具后"
                "自动恢复（{}/{}）。".format(
                    attempt, _MAX_AGENT_PROTOCOL_RECOVERIES)
            ),
            payload={
                "kind": str(kind or ""),
                "detail": detail,
                "tool_names": tool_names,
                "attempt": attempt,
            },
        )
        self._save_agent_checkpoint()
        if session_id == self._current_session_id:
            if is_final_fallback:
                self._update_model_status(
                    "正在兼容重试（已关闭推理，工具可用）")
            else:
                self._update_model_status(
                    "正在自动修复模型输出（已关闭推理）{}/{}".format(
                        attempt, _MAX_AGENT_PROTOCOL_RECOVERIES))
        self._invalidate_agent_callbacks()
        self._schedule_agent_callback(
            self._continue_agent_browser, 0)
        return True

    def _request_completion_repair(self, verification):
        """在模型提前宣称完成时，要求其基于宿主证据继续补全。"""

        if self._closing:
            return False
        run_id = self._active_agent_run_id
        session_id = self._active_agent_run_session_id
        if (
            not run_id
            or not session_id
            or self._agent.session_id != session_id
            or self._cancel_pending_action
            or self._agent_task_is_suspended()
        ):
            return False
        run = self._store.agent_run(run_id)
        if run is None:
            return False
        session = self._store.session(session_id)
        if (
            session is not None
            and session.interaction_mode == INTERACTION_MODE_PLAN
        ):
            return False
        events = self._store.agent_events(run_id, limit=500)
        attempts = sum(
            1 for event in events
            if event.kind == "completion_gate_retry"
        )
        if attempts >= _MAX_AGENT_COMPLETION_RETRIES:
            return False
        pending_items = []
        if run.plan is not None:
            pending_items = [
                item
                for item in run.plan.items
                if item.status in {
                    AgentPlanItemStatus.PENDING.value,
                    AgentPlanItemStatus.RUNNING.value,
                }
            ]
        summary = str(
            getattr(verification, "summary", "") or "宿主证据不完整")
        attempt = attempts + 1
        instruction = (
            "这是宿主自动生成的完成核验消息，不是用户的新指令。\n"
            "你上一轮准备结束任务，但宿主完成核验未通过：{}\n"
            "请继续执行并补齐缺失证据，不要只重复“已完成”的结论。"
        ).format(summary)
        if pending_items:
            instruction += "\n尚未完成的计划步骤：\n" + "\n".join(
                "- [{}] {}（工具：{}）{}".format(
                    item.status,
                    item.title,
                    item.tool,
                    "；验收：{}".format(item.acceptance)
                    if item.acceptance else "",
                )
                for item in pending_items[:12]
            )
        instruction += (
            "\n完成实际工作后，请运行能够证明验收条款的测试、静态检查或"
            "构建命令，并依据真实退出码和输出汇报；仍无法完成时请明确"
            "说明阻塞原因，不要宣称验证通过。"
        )
        history = list(self._agent_history)
        history.append({"role": "user", "content": instruction})
        self._agent_history = history
        self._store.add_agent_event(
            run_id,
            "completion_gate_retry",
            "完成核验未通过，要求模型补全（{}/{}）。".format(
                attempt, _MAX_AGENT_COMPLETION_RETRIES),
            payload={
                "attempt": attempt,
                "verification_status": getattr(
                    verification.status, "value",
                    verification.status),
                "summary": summary,
                "pending_item_ids": [
                    item.id for item in pending_items],
            },
        )
        self._save_agent_checkpoint()
        if session_id == self._current_session_id:
            self._append_tool_trace(
                "完成核验未通过，要求模型继续补全（{}/{}）。".format(
                    attempt, _MAX_AGENT_COMPLETION_RETRIES),
                "running",
            )
            self._update_model_status(
                "正在补全未通过的验收证据 {}/{}".format(
                    attempt, _MAX_AGENT_COMPLETION_RETRIES))
        self._invalidate_agent_callbacks()
        self._schedule_agent_callback(
            self._continue_agent_browser, 0)
        return True

    def _add_ai_notice(self, text):
        origin_session_id = (
            self._active_agent_run_session_id
            or self._agent.session_id
            or self._current_session_id
        )
        run_here = (
            not origin_session_id
            or origin_session_id == self._current_session_id
        )
        if run_here:
            self._append_bubble("assistant", text)
            self._ensure_trailing_stretch()
        if origin_session_id:
            self._store.add_message(
                origin_session_id, "assistant", text)
            self._reload_sessions(self._current_session_id)
        if run_here:
            self._scroll_to_bottom(force=True)

    def _handle_tool_calls(self, calls):
        if (
            self._assistant_bubble is not None
            and not self._assistant_bubble.content.strip()
        ):
            self._assistant_bubble.hide()
        session_settings = self._effective_session_settings(
            self._agent.session_id)
        mcp_schema_map = (
            self._mcp.tool_schema_map()
            if normalize_interaction_mode(
                session_settings["ai_agent_interaction_mode"])
            == INTERACTION_MODE_AGENT
            else {}
        )
        try:
            actions = parse_tool_calls(
                calls, mcp_tools=mcp_schema_map)
        except ActionValidationError as exc:
            if self._recover_agent_protocol_failure(
                "invalid_tool_call", str(exc), calls):
                return
            if self._active_run_is_visible():
                self._append_tool_trace(
                    "操作未执行：{}".format(exc), "error")
            else:
                self._add_ai_notice(
                    "操作未执行：{}".format(exc))
            self._finish_active_agent_run(
                AgentRunStatus.FAILED,
                error="模型返回的工具调用无效：{}".format(exc),
            )
            self._set_busy(False)
            return
        if not actions:
            self._finish_active_agent_run(
                AgentRunStatus.COMPLETED)
            self._set_busy(False)
            return
        if (
            self._pending_action is not None
            and self._pending_action_session_id
            and self._pending_action_session_id
            != self._current_session_id
        ):
            message = (
                "操作未执行：另一个会话正在后台执行任务。"
                "请等待任务完成后再继续。"
            )
            if self._active_run_is_visible():
                self._append_tool_trace(message, "error")
            else:
                self._add_ai_notice(message)
            self._finish_active_agent_run(
                AgentRunStatus.FAILED,
                error="另一个会话正在后台执行任务。",
            )
            self._refresh_current_session_activity()
            return
        self._agent.queue_actions(actions)
        self._save_agent_checkpoint()
        self._run_next_tool_action()

    def _run_next_tool_action(self):
        if self._closing or self._agent_task_is_suspended():
            return
        if (
            self._parallel_worker is not None
            or self._subagent_worker is not None
            or self._mcp_worker is not None
        ):
            self._schedule_agent_callback(
                self._run_next_tool_action, 50)
            return
        decision = self._agent.next_action()
        if decision.directive == AgentDirective.WAIT:
            return
        if decision.directive == AgentDirective.CONTINUE_MODEL:
            self._dispatch_agent_decision(decision)
            return
        if decision.directive == AgentDirective.STOPPED:
            self._dispatch_agent_decision(decision)
            return
        if decision.directive in {
            AgentDirective.STEP_LIMIT,
            AgentDirective.BUDGET_LIMIT,
            AgentDirective.BUDGET_EXHAUSTED,
        }:
            self._dispatch_agent_decision(decision)
            return
        action = decision.action
        self._start_agent_step(action)
        trace_text = self._tool_running_text(action)
        trace = (
            None
            if action.name == "ask_user_question"
            else self._append_tool_trace(
                trace_text,
                defer=(
                    bool(self._active_agent_run_id)
                    and not self._active_run_is_visible()
                ),
            )
        )
        session_settings = self._effective_session_settings(
            self._agent.session_id)
        if is_mcp_tool_name(action.name):
            if normalize_interaction_mode(
                    session_settings["ai_agent_interaction_mode"]
            ) != INTERACTION_MODE_AGENT:
                text = "当前对话处于 Ask/Plan 模式，不能使用 MCP 工具。"
                if trace is None:
                    trace = self._append_tool_trace(trace_text)
                trace.set_text(
                    "操作未执行：{}".format(text), "error")
                self._finish_tool_preflight_failure(action, text)
                return
            binding = self._mcp.binding(action.name)
            if binding is None:
                text = "MCP 工具不可用或服务器已停用：{}。".format(
                    action.name)
                if trace is None:
                    trace = self._append_tool_trace(trace_text)
                trace.set_text(
                    "操作未执行：{}".format(text), "error")
                self._finish_tool_preflight_failure(action, text)
                return
            self._queue_host_action(
                action,
                trace,
                permission_scope=session_settings[
                    "ai_agent_permission_scope"],
                autonomy=session_settings["ai_agent_autonomy"],
            )
            return
        try:
            ensure_tool_allowed(
                action.name,
                session_settings["ai_agent_interaction_mode"],
                session_settings["ai_agent_permission_scope"],
            )
        except AgentPolicyError as exc:
            text = str(exc)
            if trace is None:
                trace = self._append_tool_trace(trace_text)
            trace.set_text(
                "操作未执行：{}".format(text), "error")
            self._finish_tool_preflight_failure(action, text)
            return
        if TOOL_REGISTRY.require(action.name).executor \
                == ToolExecutor.INTERNAL:
            self._execute_internal_agent_action(action, trace)
            return
        browser_context = ""
        if action.name in (
                "browser_click", "browser_fill", "browser_upload"):
            browser_context, error = self._browser_element_confirmation(
                action)
            if error:
                trace.set_text(
                    "操作未执行：{}".format(error), "error")
                self._finish_tool_preflight_failure(
                    action, error)
                return
            if browser_context:
                trace.setToolTip(browser_context)
        if action.name in {
                "workspace_write", "workspace_patch"}:
            try:
                self._prepare_agent_file_write(
                    action, session_settings)
            except AgentRuntimeError as exc:
                text = str(exc)
                trace.set_text(
                    "操作未执行：{}".format(text), "error")
                self._finish_tool_preflight_failure(action, text)
                return
        self._queue_host_action(
            action,
            trace,
            browser_context=browser_context,
            permission_scope=session_settings[
                "ai_agent_permission_scope"],
            autonomy=session_settings["ai_agent_autonomy"],
        )

    def _queue_host_action(
            self, action, trace, *, browser_context="",
            permission_scope=PERMISSION_SCOPE_WORKSPACE,
            autonomy=AUTONOMY_STANDARD):
        """把共享宿主工具排入单一执行通道，并保留会话归属。"""

        session_id = (
            self._agent.session_id
            or self._active_agent_run_session_id
            or self._current_session_id
            or ""
        )
        level = normalize_autonomy(autonomy)
        risk_level = self._action_risk_level(action)
        needs_approval = approval_required(
            action.name,
            permission_scope=permission_scope,
            autonomy=level,
            arguments=action.arguments,
            requires_confirmation=action.requires_confirmation,
            risk_level=risk_level,
        )
        entry = {
            "session_id": session_id,
            "action": action,
            "trace": trace,
            "browser_context": str(browser_context or ""),
            "permission_scope": str(
                permission_scope or PERMISSION_SCOPE_WORKSPACE),
            "autonomy": level,
            "risk_level": risk_level,
            "approval_required": needs_approval,
            "approval_wait_recorded": False,
            "approval_timeout_seconds": 0,
        }
        if needs_approval:
            self._schedule_approval_timeout(entry, session_id)
        self._host_action_queue.append(entry)
        self._save_agent_checkpoint()
        self._start_next_host_action()

    def _start_next_host_action(self):
        if self._closing or self._host_action_session_id:
            return
        waiting = []
        remaining = list(self._host_action_queue)
        self._host_action_queue = []
        visible_session_id = str(self._current_session_id or "")
        for index, entry in enumerate(remaining):
            session_id = str(entry.get("session_id") or "")
            runtime = self._session_runtimes.get(session_id)
            action = entry.get("action")
            if (
                runtime is None
                or (
                    not runtime.busy
                    and runtime.active_run_id
                )
                or runtime.agent.current_action is not action
            ):
                self._clear_approval_timeout(session_id, entry)
                continue
            requires_confirmation = bool(
                entry.get("approval_required"))
            if (
                requires_confirmation
                and session_id != visible_session_id
            ):
                if not entry.get("approval_wait_recorded"):
                    entry["approval_wait_recorded"] = True
                    run_id = runtime.active_run_id
                    if run_id:
                        self._store.add_agent_event(
                            run_id,
                            "host_action_waiting_approval",
                            "工具需要当前会话确认，已等待切回该对话。",
                            step_id=runtime.active_step_id,
                            payload={"tool": action.name},
                        )
                    entry["trace"] = None
                waiting.append(entry)
                continue
            self._host_action_queue = waiting + remaining[index + 1:]
            self._activate_host_action(entry)
            return
        self._host_action_queue = waiting

    def _activate_host_action(self, entry):
        session_id = str(entry["session_id"])
        action = entry["action"]
        trace = entry.get("trace")
        browser_context = str(entry.get("browser_context") or "")
        visible_session_id = str(self._current_session_id or "")
        self._host_action_session_id = session_id
        self._host_action_call_id = str(action.call_id or "")
        self._run_in_session_runtime(
            session_id,
            self._activate_host_action_in_runtime,
            entry,
            trace,
            browser_context,
            visible_session_id,
        )

    def _activate_host_action_in_runtime(
            self, entry, trace, browser_context, visible_session_id):
        session_id = str(entry["session_id"])
        action = entry["action"]
        if entry.get("approval_required"):
            if (
                session_id == visible_session_id
                and str(self._current_session_id or "") == session_id
            ):
                self._present_host_action_approval(entry)
            return
        if trace is None and session_id == visible_session_id:
            trace = self._append_tool_trace(
                self._tool_running_text(action))
            entry["trace"] = trace
        self._execute_host_action(entry, trace)

    def _execute_host_action(self, entry, trace=None):
        session_id = str(entry["session_id"])
        action = entry["action"]
        self._pending_action_trace = trace
        self._pending_action_session_id = session_id
        self._pending_action_text = self._tool_running_text(action)
        self._pending_action_status = "running"
        if trace is not None:
            trace.set_text(
                self._tool_running_text(action), "running")
        self._cancel_pending_action = False
        self._set_busy(
            True,
            background_action=action.name == "browser_download",
        )
        if is_mcp_tool_name(action.name):
            self._start_mcp_tool_call(action, trace)
            return
        self.action_requested.emit(
            action.name, dict(action.arguments))

    def _start_mcp_tool_call(self, action, trace):
        binding = self._mcp.binding(action.name)
        if binding is None:
            message = "MCP 工具不可用或服务器已停用：{}。".format(
                action.name)
            self.handle_action_result(
                False,
                message,
                {"mcp": True, "tool": action.name, "error": message},
            )
            return
        session_id = str(
            self._host_action_session_id
            or self._agent.session_id
            or self._current_session_id
            or ""
        )
        worker = McpToolCallWorker(
            self._mcp,
            action.name,
            copy.deepcopy(dict(action.arguments)),
            parent=self,
        )
        self._mcp_worker = worker
        self._mcp_action = action
        self._mcp_trace = trace
        worker.completed.connect(
            lambda ok, message, observation,
            sid=session_id, item=worker:
            self._run_in_session_runtime(
                sid,
                self._on_mcp_tool_call_completed,
                ok,
                message,
                observation,
                item,
            )
        )
        worker.finished.connect(
            lambda sid=session_id, item=worker:
            self._run_in_session_runtime(
                sid, self._on_mcp_tool_call_finished, item)
        )
        worker.start()

    def _on_mcp_tool_call_completed(
            self, ok, message, observation, worker=None):
        if self._closing:
            return
        current_worker = self._mcp_worker
        if worker is not None and current_worker is not worker:
            return
        if self._mcp_action is None:
            return
        self._mcp_action = None
        self._mcp_trace = None
        self.handle_action_result(
            bool(ok), str(message), observation=observation)

    def _on_mcp_tool_call_finished(self, item):
        worker = self._mcp_worker
        if worker is not None and worker is not item:
            if item is not None:
                try:
                    item.deleteLater()
                except RuntimeError:
                    pass
            return
        self._mcp_worker = None
        if worker is not None:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass
        if self._mcp_action is not None:
            action = self._mcp_action
            trace = self._mcp_trace
            self._mcp_action = None
            self._mcp_trace = None
            if action is not None:
                message = "MCP 工具线程未能返回结果。"
                self._pending_action_trace = trace
                self.handle_action_result(
                    False,
                    message,
                    {
                        "mcp": True,
                        "tool": action.name,
                        "error": message,
                    },
                )

    def _cancel_queued_host_action(
            self, session_id, action):
        matched = [
            entry for entry in self._host_action_queue
            if (
                str(entry.get("session_id") or "") == session_id
                and entry.get("action") is action
            )
        ]
        if not matched:
            return False
        for entry in matched:
            self._clear_approval_timeout(session_id, entry)
        self._host_action_queue = [
            entry for entry in self._host_action_queue
            if entry not in matched
        ]
        message = "用户停止了排队中的工具操作。"
        self._finish_agent_step(
            AgentStepStatus.CANCELLED,
            message,
            {"cancelled": True, "queued": True},
        )
        self._agent.finish_action(
            action,
            AgentActionResult(
                False,
                message,
                {"cancelled": True, "queued": True},
                cancelled=True,
            ),
            record_result=False,
        )
        self._finish_active_agent_run(
            AgentRunStatus.CANCELLED,
            error=message,
        )
        self._set_busy(False)
        self._start_next_host_action()
        return True

    def _finish_tool_preflight_failure(
            self, action, message,
            step_status=AgentStepStatus.FAILED):
        step_id = self._finish_agent_step(
            step_status,
            message,
            {"error": str(message)},
        )
        decision = self._agent.finish_preflight_failure(
            action, message, step_id=step_id)
        self._dispatch_agent_decision(decision)

    def _tool_running_text(self, action):
        if is_mcp_tool_name(action.name):
            binding = self._mcp.binding(action.name)
            if binding is not None:
                label = {
                    "resource": "MCP 资源",
                    "prompt": "MCP 提示词",
                }.get(binding.kind, "MCP 工具")
                return "正在调用{}：{}/{}".format(
                    label, binding.server_name, binding.tool.name)
            return "正在调用 MCP 工具：{}".format(action.name)
        return TOOL_REGISTRY.running_text(
            action.name, action.arguments)

    def _browser_element_confirmation(self, action):
        return self._agent.browser_element_context(action)

    def _append_agent_tool_result(
            self, action, ok, message, observation=None):
        self._agent.append_tool_result(
            action,
            ok,
            message,
            observation,
        )

    def handle_action_result(
            self, ok, message, observation=None):
        if self._closing:
            return
        session_id = self._host_action_session_id
        if session_id is None:
            pending_sessions = [
                runtime_id
                for runtime_id, runtime in self._session_runtimes.items()
                if runtime.agent.current_action is not None
            ]
            if len(pending_sessions) == 1:
                session_id = pending_sessions[0]
        if session_id is None:
            session_id = self._current_session_id
        self._host_action_session_id = None
        self._host_action_call_id = ""
        try:
            self._run_in_session_runtime(
                session_id,
                self._handle_action_result_in_session,
                ok,
                message,
                observation,
            )
        finally:
            self._start_next_host_action()

    def _handle_action_result_in_session(
            self, ok, message, observation=None):
        action = self._pending_action
        trace = self._pending_action_trace
        origin_session_id = (
            self._pending_action_session_id
            or self._current_session_id
        )
        is_browser_action = bool(
            action is not None
            and action.name.startswith("browser_"))
        self._pending_action_trace = None
        self._pending_action_text = ""
        self._pending_action_status = "running"
        cancelled = self._cancel_pending_action
        origin_changed = bool(
            origin_session_id
            and origin_session_id != self._current_session_id)
        prefix = "操作完成" if ok else "操作失败"
        result_text = "{}：{}".format(prefix, message)
        result_status = "done" if ok else "error"
        if trace is not None and not origin_changed:
            trace.set_text(
                result_text,
                result_status,
            )
        elif not origin_changed:
            if is_browser_action:
                self._append_tool_trace(
                    result_text, result_status)
            else:
                self._add_ai_notice(result_text)
        download = (
            observation.get("download")
            if isinstance(observation, dict)
            else None
        )
        if isinstance(download, dict):
            self._record_download_artifact(download)
        step_status = (
            AgentStepStatus.CANCELLED
            if cancelled else (
                AgentStepStatus.SUCCEEDED
                if ok else AgentStepStatus.FAILED
            )
        )
        if (
            origin_changed
            and action is not None
            and isinstance(download, dict)
        ):
            self._persist_background_action_result(
                origin_session_id,
                action,
                ok,
                message,
                observation,
                cancelled,
            )
        if ok and isinstance(observation, dict):
            if (
                isinstance(download, dict)
                and download.get("completed")
                and download.get("save_path")
                and not origin_changed
            ):
                self._append_download_card(download)
        if origin_changed and not self._active_agent_run_id:
            # 兼容没有持久化 Run 的旧式宿主回调。真实后台任务会继续走
            # 下面的 Agent 步骤和模型续跑；这里只释放该会话的宿主占用。
            self._agent.discard_active_run()
            self._set_busy(False)
            return
        if cancelled:
            self._finish_agent_step(
                AgentStepStatus.CANCELLED,
                str(message or "操作已取消。"),
                observation,
            )
            self._agent.finish_action(
                action,
                AgentActionResult(
                    False,
                    str(message or ""),
                    observation,
                    cancelled=True,
                ),
                record_result=False,
            )
            self._finish_active_agent_run(
                AgentRunStatus.CANCELLED,
                error=str(message or "操作已取消。"),
            )
            self._set_busy(False)
            return
        if action is None:
            self._finish_active_agent_run(
                AgentRunStatus.FAILED,
                error="宿主返回了无法对应的工具结果。",
            )
            self._agent.discard_active_run()
            self._set_busy(False)
            return
        normalized_observation = observation
        if normalized_observation is None:
            normalized_observation = {
                "ok": bool(ok),
                "message": str(message),
            }
        elif isinstance(normalized_observation, dict):
            normalized_observation = dict(normalized_observation)
            normalized_observation.setdefault("ok", bool(ok))
        file_change = (
            normalized_observation.pop("_anhu_file_change", None)
            if isinstance(normalized_observation, dict) else None
        )
        if ok and isinstance(file_change, dict):
            self._record_file_change_artifact(file_change)
        self._agent.observe_browser_result(
            action, normalized_observation)
        completed_step_id = self._finish_agent_step(
            step_status,
            str(message or ""),
            normalized_observation,
        )
        decision = self._agent.finish_action(
            action,
            AgentActionResult(
                bool(ok),
                str(message or ""),
                normalized_observation,
            ),
            step_id=completed_step_id,
        )
        self._dispatch_agent_decision(decision)

    def _persist_background_action_result(
            self, session_id, action, ok, message,
            observation=None, cancelled=False):
        if not session_id or self._store.session(session_id) is None:
            return
        download = (
            observation.get("download")
            if isinstance(observation, dict)
            else None
        )
        attachments = []
        if cancelled:
            content = "后台下载已取消。"
        elif (
            ok
            and isinstance(download, dict)
            and download.get("completed")
            and download.get("save_path")
        ):
            file_name = str(
                download.get("file_name") or "下载文件")
            save_path = str(download["save_path"])
            content = "已下载文件：{}\n保存位置：{}".format(
                file_name, save_path)
            attachments = [{
                "kind": "file",
                "name": file_name,
                "path": save_path,
                "mime": "",
                "size": max(
                    0, int(download.get("received_bytes") or 0)),
            }]
        else:
            title = (
                action.title if action is not None else "后台下载")
            content = "{}：{}".format(
                "后台下载失败" if not ok else title,
                str(message or "未返回结果"),
            )
        try:
            self._store.add_message(
                session_id,
                "assistant",
                content,
                attachments=attachments,
            )
        except ValueError:
            return
        self._reload_sessions(self._current_session_id)

    def _continue_agent_browser(self):
        if self._closing:
            return
        if self._agent_task_is_suspended():
            return
        if (
            self._parallel_worker is not None
            or self._subagent_worker is not None
            or self._mcp_worker is not None
            or self._review_worker is not None
        ):
            self._schedule_agent_callback(
                self._continue_agent_browser, 50)
            return
        if self._cancel_pending_action:
            self._finish_active_agent_run(
                AgentRunStatus.CANCELLED,
                error="自动任务已停止。",
            )
            self._set_busy(False)
            return
        if self._pause_requested:
            if self._pause_active_agent_run():
                return
        if self._worker is not None:
            self._schedule_agent_callback(
                self._continue_agent_browser, 50)
            return
        config = AIChatConfig.from_settings(self._settings)
        error = config.validate()
        if error:
            self._add_ai_notice(
                "无法继续自动任务：{}".format(error))
            self._finish_active_agent_run(
                AgentRunStatus.FAILED,
                error="无法继续自动任务：{}".format(error),
            )
            self._set_busy(False)
            return
        reasoning_fallback = bool(
            self._final_answer_fallback_requested
            or self._final_answer_fallback_active
        )
        if reasoning_fallback:
            config = replace(
                config,
                reasoning_effort="",
                reasoning_enabled=False,
            )
        self._save_agent_checkpoint()
        if self._active_agent_run_id:
            self._store.add_agent_event(
                self._active_agent_run_id,
                "model_continued",
                (
                    "正以降级配置继续任务：扩展推理关闭，工具保持可用。"
                    if reasoning_fallback
                    else "工具结果已返回，继续请求模型。"
                ),
            )
        if self._active_run_is_visible():
            self._assistant_bubble = self._append_bubble(
                "assistant", "")
            self._assistant_bubble.set_streaming(True)
            self._ensure_trailing_stretch()
            self._scroll_to_bottom()
            self._update_model_status(
                "正在兼容处理（已关闭推理，工具可用）"
                if reasoning_fallback
                else "工具执行完成，继续处理")
        self._set_busy(True)
        materials = self._prepare_chat_request_materials(
            config, self._agent.session_id)
        if reasoning_fallback:
            materials["system_prompt"] += (
                "\n\n【兼容恢复】宿主已关闭扩展推理，但工具调用仍可用。"
                "请基于已有对话和工具证据继续任务：需要操作时正常返回"
                "工具调用，信息足够时给出最终答复。不要输出空内容。"
            )
            self._final_answer_fallback_requested = False
            self._final_answer_fallback_active = True
        budget_decision = self._agent.record_model_request(
            self._agent_history,
            overhead_tokens=self._request_materials_tokens(materials),
        )
        if budget_decision is not None:
            self._dispatch_agent_decision(budget_decision)
            return
        self._start_chat_worker(
            config,
            copy.deepcopy(self._agent_history),
            session_id=self._agent.session_id,
            materials=materials,
        )

    def _on_worker_finished(self):
        self._on_worker_finished_for(self._worker)

    def _on_worker_finished_for(self, worker):
        if self._closing:
            return
        if self._worker is not None and self._worker is not worker:
            return
        if self._worker is worker:
            self._worker = None
        if worker is not None and not worker.isRunning():
            worker.deleteLater()
        self._refresh_current_session_activity()

    def stop_generation(self):
        self._invalidate_agent_callbacks()
        self._pause_requested = False
        if self._active_agent_run_id:
            self._agent.cancel_requested = True
            self._store.add_agent_event(
                self._active_agent_run_id,
                "stop_requested",
                "用户请求停止任务。",
                step_id=self._active_agent_step_id,
            )
        post_send_worker = self._post_send_attachment_worker
        if (
            post_send_worker is not None
            and self._post_send_attachment_context is not None
            and not self._post_send_attachment_context.get("cancelled")
        ):
            self._post_send_attachment_context["cancelled"] = True
            self._stop_button.setText("正在停止…")
            self._stop_button.setEnabled(False)
            post_send_worker.requestInterruption()
            self._refresh_agent_controls()
            return
        parallel_worker = self._parallel_worker
        if parallel_worker is not None:
            parallel_worker.cancel()
            if self._parallel_trace is not None:
                self._parallel_trace.set_text(
                    "正在停止并行读取…", "running")
            self._stop_button.setText("正在停止…")
            self._stop_button.setEnabled(False)
            self._refresh_agent_controls()
            return
        subagent_worker = self._subagent_worker
        if subagent_worker is not None:
            subagent_worker.cancel()
            if self._subagent_trace is not None:
                self._subagent_trace.set_text(
                    "正在停止分析子代理…", "running")
            self._stop_button.setText("正在停止…")
            self._stop_button.setEnabled(False)
            self._refresh_agent_controls()
            return
        mcp_worker = self._mcp_worker
        if mcp_worker is not None:
            if self._mcp_trace is not None:
                self._mcp_trace.set_text(
                    "正在停止 MCP 工具…", "running")
            mcp_worker.cancel()
            self._stop_button.setText("正在停止…")
            self._stop_button.setEnabled(False)
            self._refresh_agent_controls()
            return
        pending_action = self._pending_action
        if (
            pending_action is not None
            and self._approval_entry is not None
            and self._approval_card is not None
            and self._approval_entry.get("action")
            is pending_action
        ):
            self._cancel_waiting_host_action_approval(
                pending_action)
            self._stop_button.setEnabled(False)
            self._stop_button.setText("正在停止…")
            self._refresh_agent_controls()
            return
        if (
            pending_action is not None
            and pending_action.name == "ask_user_question"
        ):
            self._cancel_waiting_plan_question(pending_action)
            self._stop_button.setEnabled(False)
            self._stop_button.setText("正在停止…")
            self._refresh_agent_controls()
            return
        review_worker = self._review_worker
        if review_worker is not None and self._review_context is not None:
            self._stop_button.setText("正在停止…")
            self._stop_button.setEnabled(False)
            review_worker.cancel()
            self._refresh_agent_controls()
            return
        worker = self._worker
        if (
            pending_action is not None
            and self._pending_action_session_id
            == self._current_session_id
        ):
            active_elsewhere = bool(
                self._host_action_session_id
                and self._host_action_session_id
                != self._current_session_id
            )
            if active_elsewhere:
                queued = [
                    str(entry.get("session_id") or "")
                    == self._current_session_id
                    and entry.get("action") is pending_action
                    for entry in self._host_action_queue
                ]
                if any(queued):
                    self._cancel_queued_host_action(
                        self._current_session_id,
                        pending_action,
                    )
                    self._stop_button.setEnabled(False)
                    self._stop_button.setText("正在停止…")
                    self._refresh_agent_controls()
                    return
            else:
                self._agent.cancel_current_action()
                self._stop_button.setEnabled(False)
                self._stop_button.setText("正在停止…")
                self.action_cancel_requested.emit(
                    pending_action.name)
                self._refresh_agent_controls()
                return
        if worker is not None:
            self._stop_button.setText("正在停止…")
            worker.cancel()
            self._stop_button.setEnabled(False)
            self._refresh_agent_controls()
            return
        if self._active_agent_run_id:
            self._finish_active_agent_run(
                AgentRunStatus.CANCELLED,
                error="任务已停止。",
            )
            self._set_busy(False)

    def has_running_request(self):
        return bool(
            self._host_action_session_id
            or self._host_action_queue
            or any(
                self._session_has_active_task(session_id)
                for session_id in self._session_runtimes
                if session_id != self._current_session_id
            )
            or
            self._busy
            or self._attachment_loading
            or self._post_send_attachment_context is not None
            or self._post_send_attachment_worker is not None
            or self._worker is not None
            or self._review_worker is not None
            or self._parallel_worker is not None
            or self._subagent_worker is not None
            or self._mcp_worker is not None
            or self._pending_action is not None
        )

    def _interrupt_background_runtime(self, session_id):
        runtime = self._session_runtimes.get(session_id)
        if runtime is None:
            return
        self._run_in_session_runtime(
            session_id,
            self._interrupt_runtime_in_context,
            runtime,
        )

    def _interrupt_runtime_in_context(self, runtime):
        self._invalidate_agent_callbacks()
        active_run_id = runtime.active_run_id
        if active_run_id:
            interrupted_message = "应用关闭时工具执行被中断。"
            self._finish_active_plan_item(
                AgentStepStatus.INTERRUPTED,
                interrupted_message,
            )
            active_step_id = runtime.active_step_id
            if active_step_id:
                self._store.finish_agent_step(
                    active_step_id,
                    AgentStepStatus.INTERRUPTED.value,
                    message=interrupted_message,
                    observation={"interrupted": True},
                )
                self._store.add_agent_event(
                    active_run_id,
                    "step_interrupted",
                    interrupted_message,
                    step_id=active_step_id,
                )
            if runtime.agent.session_id:
                self._save_agent_checkpoint(active_run_id)
            self._store.update_agent_run_status(
                active_run_id,
                AgentRunStatus.INTERRUPTED.value,
                error="应用已关闭，任务可在下次启动后恢复。",
            )
            self._store.add_agent_event(
                active_run_id,
                "run_interrupted",
                "应用已关闭，任务已保存检查点。",
            )
        runtime.stream_timer.stop()
        runtime.pending_chunks = ""
        runtime.stream_text = ""
        runtime.pending_tool_calls = []
        runtime.approval_timer.stop()
        runtime.approval_timeout_entry = None
        runtime.question_timer.stop()
        runtime.question_timeout_action = None
        runtime.question_timeout_seconds = 0
        runtime.pause_requested = False
        runtime.paused_run_id = None
        runtime.active_run_id = None
        runtime.active_run_session_id = None
        runtime.active_step_id = None
        runtime.active_plan_item_id = None
        runtime.busy = False
        runtime.background_action = False
        parallel_worker = runtime.parallel_worker
        runtime.parallel_worker = None
        runtime.parallel_action = None
        runtime.parallel_trace = None
        if parallel_worker is not None:
            parallel_worker.cancel()
            parallel_worker.wait()
            parallel_worker.deleteLater()
        subagent_worker = runtime.subagent_worker
        runtime.subagent_worker = None
        runtime.subagent_action = None
        runtime.subagent_trace = None
        runtime.subagent_request = {}
        runtime.subagent_history = []
        runtime.subagent_tools = []
        runtime.subagent_tool_names = ()
        runtime.subagent_tool_rounds = 0
        runtime.subagent_tool_calls = 0
        runtime.subagent_pending_calls = []
        runtime.subagent_workspace = ""
        runtime.subagent_permission_scope = PERMISSION_SCOPE_WORKSPACE
        runtime.subagent_system_prompt = ""
        runtime.subagent_access = SUBAGENT_ACCESS_ANALYSIS
        runtime.subagent_tool_audit = []
        if subagent_worker is not None:
            subagent_worker.cancel()
            subagent_worker.wait()
            subagent_worker.deleteLater()
        mcp_worker = runtime.mcp_worker
        runtime.mcp_worker = None
        runtime.mcp_action = None
        runtime.mcp_trace = None
        if mcp_worker is not None:
            mcp_worker.cancel()
            mcp_worker.wait()
            mcp_worker.deleteLater()
        post_send_worker = runtime.post_send_attachment_worker
        runtime.post_send_attachment_worker = None
        runtime.post_send_attachment_context = None
        runtime.post_send_attachment_trace = None
        if post_send_worker is not None:
            post_send_worker.requestInterruption()
            post_send_worker.wait()
            post_send_worker.deleteLater()
        review_worker = runtime.review_worker
        runtime.review_worker = None
        runtime.review_context = None
        if review_worker is not None:
            review_worker.cancel()
            review_worker.wait()
            review_worker.deleteLater()
        worker = runtime.worker
        runtime.worker = None
        if worker is not None:
            worker.stop()
            worker.deleteLater()
        runtime.agent.reset()

    def cleanup(self):
        if self._closing:
            return
        self._closing = True
        current_session_id = self._current_session_id
        self._host_action_queue = []
        self._host_action_session_id = None
        self._host_action_call_id = ""
        for runtime in self._session_runtimes.values():
            runtime.approval_timer.stop()
            runtime.approval_timeout_entry = None
            runtime.question_timer.stop()
            runtime.question_timeout_action = None
            runtime.question_timeout_seconds = 0
        for session_id in list(self._session_runtimes):
            if session_id != current_session_id:
                self._interrupt_background_runtime(session_id)
        self._invalidate_agent_callbacks()
        timeline_dialog = self._timeline_dialog
        self._timeline_dialog = None
        if timeline_dialog is not None:
            timeline_dialog.reject()
        active_run_id = self._active_agent_run_id
        if active_run_id:
            interrupted_message = "应用关闭时工具执行被中断。"
            self._finish_active_plan_item(
                AgentStepStatus.INTERRUPTED,
                interrupted_message,
            )
            active_step_id = self._active_agent_step_id
            if active_step_id:
                self._store.finish_agent_step(
                    active_step_id,
                    AgentStepStatus.INTERRUPTED.value,
                    message=interrupted_message,
                    observation={"interrupted": True},
                )
                self._store.add_agent_event(
                    active_run_id,
                    "step_interrupted",
                    interrupted_message,
                    step_id=active_step_id,
                )
            if self._agent.session_id:
                self._save_agent_checkpoint(active_run_id)
            self._store.update_agent_run_status(
                active_run_id,
                AgentRunStatus.INTERRUPTED.value,
                error="应用已关闭，任务可在下次启动后恢复。",
            )
            self._store.add_agent_event(
                active_run_id,
                "run_interrupted",
                "应用已关闭，任务已保存检查点。",
            )
            self._active_agent_run_id = None
            self._active_agent_run_session_id = None
            self._active_agent_step_id = None
            self._active_agent_plan_item_id = None
        self._pause_requested = False
        self._paused_agent_run_id = None
        parallel_worker = self._parallel_worker
        self._parallel_worker = None
        self._parallel_action = None
        self._parallel_trace = None
        if parallel_worker is not None:
            parallel_worker.cancel()
            parallel_worker.wait()
            parallel_worker.deleteLater()
        subagent_worker = self._subagent_worker
        self._subagent_worker = None
        self._subagent_action = None
        self._subagent_trace = None
        self._subagent_request = {}
        self._reset_subagent_tool_state()
        if subagent_worker is not None:
            subagent_worker.cancel()
            subagent_worker.wait()
            subagent_worker.deleteLater()
        mcp_worker = self._mcp_worker
        self._mcp_worker = None
        self._mcp_action = None
        self._mcp_trace = None
        if mcp_worker is not None:
            mcp_worker.cancel()
            mcp_worker.wait()
            mcp_worker.deleteLater()
        self._mcp.close()
        self._stream_timer.stop()
        self._pending_chunks = ""
        self._stream_text = ""
        self._pending_tool_calls = []
        self._pending_action_trace = None
        self._pending_action_text = ""
        self._pending_action_status = "running"
        self._background_action = False
        self._agent.reset()
        self._session_drafts = {}
        attachment_loader = self._attachment_loader
        self._attachment_loader = None
        self._attachment_loading = False
        if attachment_loader is not None:
            attachment_loader.requestInterruption()
            attachment_loader.wait()
            attachment_loader.deleteLater()
        post_send_worker = self._post_send_attachment_worker
        self._post_send_attachment_worker = None
        self._post_send_attachment_context = None
        self._post_send_attachment_trace = None
        if post_send_worker is not None:
            post_send_worker.requestInterruption()
            post_send_worker.wait()
            post_send_worker.deleteLater()
        review_worker = self._review_worker
        self._review_worker = None
        self._review_context = None
        if review_worker is not None:
            review_worker.cancel()
            review_worker.wait()
            review_worker.deleteLater()
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.stop()
            worker.deleteLater()
        model_worker = self._background_model_worker
        self._background_model_worker = None
        self._startup_model_profile_id = ""
        if model_worker is not None:
            model_worker.stop()
            model_worker.deleteLater()
        self._store.close()
