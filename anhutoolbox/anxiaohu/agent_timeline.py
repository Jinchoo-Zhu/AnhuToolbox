# -*- coding: utf-8 -*-
"""安小护 Agent 任务时间线。"""

from datetime import datetime
import os

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from ..ui.styles import _find_assets_dir
from .agent_models import (
    AgentPlanItemStatus, AgentRunStatus,
    AgentVerificationStatus,
)


_CANVAS = "#FAF9F6"
_CARD = "#FFFFFF"
_TEXT = "#242321"
_TEXT_SECONDARY = "#5D5A54"
_TEXT_MUTED = "#7D7A73"
_BORDER = "#E5E1D8"
_BORDER_STRONG = "#D5D0C5"
_SUBTLE = "#F7F5EF"
_HOVER = "#F1EFE9"
_SELECTED = "#F1EEE6"
_ACCENT = "#B4572F"
_SUCCESS = "#2F7D4A"
_WARNING = "#9A6B1F"
_DANGER = "#B42318"
_TIMELINE_ARROW = os.path.join(
    _find_assets_dir(), "down_arrow.png").replace("\\", "/")
_STATUS_COLORS = {
    "执行中": _ACCENT,
    "已暂停": _WARNING,
    "已中断": _WARNING,
    "已完成": _SUCCESS,
    "成功": _SUCCESS,
    "通过": _SUCCESS,
    "可恢复": _WARNING,
    "失败": _DANGER,
    "已取消": _TEXT_MUTED,
    "已跳过": _TEXT_MUTED,
    "待执行": _TEXT_MUTED,
}


_RUN_STATUS_LABELS = {
    AgentRunStatus.RUNNING.value: "执行中",
    AgentRunStatus.PAUSED.value: "已暂停",
    AgentRunStatus.INTERRUPTED.value: "已中断",
    AgentRunStatus.COMPLETED.value: "已完成",
    AgentRunStatus.FAILED.value: "失败",
    AgentRunStatus.CANCELLED.value: "已取消",
}
_PLAN_ITEM_STATUS_LABELS = {
    AgentPlanItemStatus.PENDING.value: "待执行",
    AgentPlanItemStatus.RUNNING.value: "执行中",
    AgentPlanItemStatus.SUCCEEDED.value: "成功",
    AgentPlanItemStatus.FAILED.value: "失败",
    AgentPlanItemStatus.SKIPPED.value: "已跳过",
}
_VERIFICATION_STATUS_LABELS = {
    AgentVerificationStatus.NOT_PLANNED.value: "未建立计划",
    AgentVerificationStatus.PLAN_READY.value: "方案已就绪",
    AgentVerificationStatus.HOST_VERIFIED.value: "宿主证据完整",
    AgentVerificationStatus.SEMANTIC_VERIFIED.value: "独立复核通过",
    AgentVerificationStatus.INCOMPLETE.value: "证据不完整",
    AgentVerificationStatus.FAILED.value: "核验失败",
}


class AgentTimelineDialog(QDialog):
    """查看可持久化任务，并恢复暂停或中断的运行。"""

    resume_requested = Signal(str)
    retry_requested = Signal(str)

    def __init__(self, store, session_id, parent=None, *,
                 active_run_id=""):
        super().__init__(parent)
        self._store = store
        self._session_id = str(session_id or "")
        self._active_run_id = str(active_run_id or "")
        self._all_runs = []
        self._runs = []
        self.setWindowTitle("安小护任务记录")
        self.setObjectName("agentTimelineDialog")
        self.resize(980, 700)
        self.setMinimumSize(760, 520)
        self.setStyleSheet(self._style_sheet())
        self._build_ui()
        self.refresh()

    @staticmethod
    def _style_sheet():
        return f"""
            QDialog#agentTimelineDialog {{
                background: {_CANVAS};
                color: {_TEXT};
            }}
            QDialog#agentTimelineDialog QLabel {{
                background: transparent;
                color: {_TEXT_SECONDARY};
                font-size: 13px;
            }}
            QLabel#agentTimelineTitle {{
                color: {_TEXT};
                font-size: 22px;
                font-weight: 700;
            }}
            QLabel#agentTimelineHint {{
                color: {_TEXT_MUTED};
                font-size: 12px;
            }}
            QLabel#agentTimelineFieldLabel {{
                color: {_TEXT_SECONDARY};
                font-size: 12px;
                font-weight: 600;
            }}
            QFrame#agentTimelineToolbar {{
                background: {_CARD};
                border: 1px solid {_BORDER};
                border-radius: 12px;
            }}
            QDialog#agentTimelineDialog QComboBox {{
                background: {_CARD};
                color: {_TEXT};
                border: 1px solid {_BORDER_STRONG};
                border-radius: 8px;
                min-height: 32px;
                padding: 0 32px 0 10px;
                font-size: 13px;
                combobox-popup: 0;
            }}
            QDialog#agentTimelineDialog QComboBox:hover {{
                border-color: #BDB7AA;
            }}
            QDialog#agentTimelineDialog QComboBox:focus {{
                border-color: {_ACCENT};
            }}
            QDialog#agentTimelineDialog QComboBox:disabled {{
                background: {_SUBTLE};
                color: #A7A299;
                border-color: #E8E4DA;
            }}
            QDialog#agentTimelineDialog QComboBox::drop-down {{
                subcontrol-origin: padding;
                subcontrol-position: center right;
                width: 28px;
                border: none;
                background: transparent;
            }}
            QDialog#agentTimelineDialog QComboBox::down-arrow {{
                image: url({_TIMELINE_ARROW});
                width: 12px;
                height: 8px;
            }}
            QDialog#agentTimelineDialog QComboBox QAbstractItemView {{
                background: {_CARD};
                color: {_TEXT};
                border: 1px solid {_BORDER_STRONG};
                border-radius: 8px;
                padding: 4px;
                outline: 0;
                selection-background-color: {_HOVER};
                selection-color: {_TEXT};
            }}
            QDialog#agentTimelineDialog QComboBox QAbstractItemView::item {{
                min-height: 30px;
                padding: 2px 8px;
                border-radius: 6px;
            }}
            QTreeWidget#agentTimelineTree {{
                background: {_CARD};
                alternate-background-color: #FCFBF9;
                color: {_TEXT};
                border: 1px solid {_BORDER};
                border-radius: 12px;
                padding: 4px;
                outline: 0;
                font-size: 13px;
                selection-background-color: {_SELECTED};
                selection-color: {_TEXT};
            }}
            QTreeWidget#agentTimelineTree::item {{
                padding: 5px 4px;
                border: none;
                border-radius: 6px;
            }}
            QTreeWidget#agentTimelineTree::item:hover {{
                background: {_SUBTLE};
            }}
            QTreeWidget#agentTimelineTree::item:selected {{
                background: {_SELECTED};
                color: {_TEXT};
            }}
            QTreeWidget#agentTimelineTree QHeaderView::section {{
                background: {_SUBTLE};
                color: {_TEXT_MUTED};
                border: none;
                border-bottom: 1px solid {_BORDER};
                padding: 8px 10px;
                font-size: 12px;
                font-weight: 600;
            }}
            QTreeWidget#agentTimelineTree QScrollBar:vertical {{
                background: transparent;
                width: 10px;
                margin: 2px;
                border: none;
            }}
            QTreeWidget#agentTimelineTree QScrollBar::handle:vertical {{
                background: {_BORDER_STRONG};
                min-height: 32px;
                margin: 0 2px;
                border-radius: 3px;
            }}
            QTreeWidget#agentTimelineTree QScrollBar::handle:vertical:hover {{
                background: {_TEXT_MUTED};
            }}
            QTreeWidget#agentTimelineTree QScrollBar::add-line:vertical,
            QTreeWidget#agentTimelineTree QScrollBar::sub-line:vertical {{
                height: 0;
                background: transparent;
            }}
            QDialog#agentTimelineDialog QPushButton {{
                background: {_CARD};
                color: {_TEXT};
                border: 1px solid {_BORDER_STRONG};
                border-radius: 8px;
                padding: 0 16px;
                min-height: 32px;
                font-size: 13px;
                font-weight: 500;
            }}
            QDialog#agentTimelineDialog QPushButton:hover {{
                background: {_SUBTLE};
                border-color: #BDB7AA;
            }}
            QDialog#agentTimelineDialog QPushButton:pressed {{
                background: {_HOVER};
            }}
            QDialog#agentTimelineDialog QPushButton:disabled {{
                background: {_SUBTLE};
                color: #A7A299;
                border-color: #E8E4DA;
            }}
            QDialog#agentTimelineDialog QPushButton#agentTimelineRefresh {{
                background: transparent;
                border-color: transparent;
                color: {_ACCENT};
                padding: 0 10px;
                font-weight: 600;
            }}
            QDialog#agentTimelineDialog QPushButton#agentTimelineRefresh:hover {{
                background: #F7F1EC;
            }}
            QDialog#agentTimelineDialog QPushButton#agentTimelineResume {{
                background: {_TEXT};
                color: #FFFFFF;
                border: 1px solid {_TEXT};
                min-width: 88px;
                font-weight: 600;
            }}
            QDialog#agentTimelineDialog QPushButton#agentTimelineResume:hover {{
                background: #3A3732;
                border-color: #3A3732;
            }}
            QDialog#agentTimelineDialog QPushButton#agentTimelineResume:disabled {{
                background: #DAD6CC;
                border-color: #DAD6CC;
                color: #FFFFFF;
            }}
        """

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(14)
        title = QLabel("任务记录")
        title.setObjectName("agentTimelineTitle")
        layout.addWidget(title)
        hint = QLabel(
            "任务步骤、审批、产物和事件保存在本机数据库中。")
        hint.setObjectName("agentTimelineHint")
        hint.setWordWrap(True)
        self._hint_label = hint
        layout.addWidget(hint)

        toolbar = QFrame()
        toolbar.setObjectName("agentTimelineToolbar")
        selector = QHBoxLayout(toolbar)
        selector.setContentsMargins(14, 10, 14, 10)
        selector.setSpacing(8)
        run_label = QLabel("任务")
        run_label.setObjectName("agentTimelineFieldLabel")
        selector.addWidget(run_label)
        self._run_combo = QComboBox()
        self._run_combo.setMinimumWidth(360)
        self._run_combo.currentIndexChanged.connect(
            self._on_run_selected)
        selector.addWidget(self._run_combo, 1)
        filter_label = QLabel("筛选")
        filter_label.setObjectName("agentTimelineFieldLabel")
        selector.addWidget(filter_label)
        self._filter_combo = QComboBox()
        self._filter_combo.setMinimumWidth(128)
        for label, key in (
            ("全部状态", "all"),
            ("可恢复", "resumable"),
            ("已完成", "completed"),
            ("失败/取消", "failed"),
            ("执行中", "running"),
        ):
            self._filter_combo.addItem(label, key)
        self._filter_combo.currentIndexChanged.connect(
            self._on_filter_changed)
        selector.addWidget(self._filter_combo)
        self._refresh_button = QPushButton("刷新")
        self._refresh_button.setObjectName("agentTimelineRefresh")
        self._refresh_button.setAutoDefault(False)
        self._refresh_button.clicked.connect(self.refresh)
        selector.addWidget(self._refresh_button)
        layout.addWidget(toolbar)

        self._tree = QTreeWidget()
        self._tree.setObjectName("agentTimelineTree")
        self._tree.setColumnCount(4)
        self._tree.setHeaderLabels(
            ["时间", "类型", "状态", "详情"])
        self._tree.setAlternatingRowColors(True)
        self._tree.setRootIsDecorated(True)
        self._tree.setUniformRowHeights(False)
        self._tree.setAnimated(True)
        self._tree.header().setStretchLastSection(True)
        self._tree.header().setFixedHeight(36)
        self._tree.setColumnWidth(0, 200)
        self._tree.setColumnWidth(1, 220)
        self._tree.setColumnWidth(2, 120)
        layout.addWidget(self._tree, 1)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(8)
        self._summary = QLabel("")
        self._summary.setObjectName("agentTimelineHint")
        actions.addWidget(self._summary, 1)
        self._retry_button = QPushButton("重新执行")
        self._retry_button.setAutoDefault(False)
        self._retry_button.clicked.connect(self._request_retry)
        actions.addWidget(self._retry_button)
        self._resume_button = QPushButton("恢复任务")
        self._resume_button.setObjectName("agentTimelineResume")
        self._resume_button.setAutoDefault(False)
        self._resume_button.clicked.connect(self._request_resume)
        actions.addWidget(self._resume_button)
        close_button = QPushButton("关闭")
        close_button.setAutoDefault(False)
        close_button.clicked.connect(self.reject)
        actions.addWidget(close_button)
        layout.addLayout(actions)

    @staticmethod
    def _status_value(record):
        status = getattr(record, "status", "")
        return status.value if hasattr(status, "value") else str(status)

    @staticmethod
    def _format_time(value):
        try:
            return datetime.fromtimestamp(float(value)).strftime(
                "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError, OSError):
            return ""

    @classmethod
    def _status_label(cls, record):
        status = cls._status_value(record)
        return _RUN_STATUS_LABELS.get(
            status, status or "未知")

    def _current_run(self):
        index = self._run_combo.currentIndex()
        if 0 <= index < len(self._runs):
            return self._runs[index]
        return None

    @classmethod
    def _matches_filter(cls, run, key):
        key = str(key or "all")
        status = cls._status_value(run)
        checkpoint = getattr(run, "checkpoint", None)
        if key == "resumable":
            return bool(
                status in {
                    AgentRunStatus.PAUSED.value,
                    AgentRunStatus.INTERRUPTED.value,
                }
                and checkpoint
            )
        if key == "completed":
            return status == AgentRunStatus.COMPLETED.value
        if key == "failed":
            return status in {
                AgentRunStatus.FAILED.value,
                AgentRunStatus.CANCELLED.value,
            }
        if key == "running":
            return status == AgentRunStatus.RUNNING.value
        return True

    def refresh(self):
        previous = self._current_run()
        previous_id = (
            str(getattr(previous, "id", "")) if previous else "")
        self._all_runs = list(self._store.agent_runs(
            self._session_id, limit=100) or [])
        filter_key = str(self._filter_combo.currentData() or "all")
        self._runs = [
            run for run in self._all_runs
            if self._matches_filter(run, filter_key)
        ]
        statuses = [
            self._status_value(run) for run in self._all_runs
        ]
        self._hint_label.setText(
            "任务步骤、审批、产物和事件保存在本机数据库中。"
            " 共 {} 条 · 可恢复 {} · 已完成 {} · 失败/取消 {} · 执行中 {}".format(
                len(self._all_runs),
                sum(
                    1 for run in self._all_runs
                    if self._matches_filter(run, "resumable")),
                statuses.count(AgentRunStatus.COMPLETED.value),
                sum(
                    1 for status in statuses
                    if status in {
                        AgentRunStatus.FAILED.value,
                        AgentRunStatus.CANCELLED.value,
                    }),
                statuses.count(AgentRunStatus.RUNNING.value),
            )
        )
        self._run_combo.blockSignals(True)
        self._run_combo.clear()
        selected_index = -1
        for index, run in enumerate(self._runs):
            created = self._format_time(
                getattr(run, "created_at", None))
            short_id = str(getattr(run, "id", ""))[:8]
            run_id = str(getattr(run, "id", ""))
            label = "{} · {} · {}".format(
                created or "时间未知",
                self._status_label(run),
                short_id or "无编号",
            )
            if run_id and run_id == self._active_run_id:
                label += " · 当前运行中"
            self._run_combo.addItem(label, run_id)
            if run_id == previous_id:
                selected_index = index
        if self._runs and selected_index < 0:
            selected_index = 0
        self._run_combo.setCurrentIndex(selected_index)
        self._run_combo.blockSignals(False)
        self._populate_tree()

    def _on_filter_changed(self, _index):
        self.refresh()

    def _on_run_selected(self, _index):
        self._populate_tree()

    @staticmethod
    def _group(tree, title):
        item = QTreeWidgetItem([title])
        font = item.font(0)
        font.setBold(True)
        item.setFont(0, font)
        item.setForeground(0, QBrush(QColor(_TEXT)))
        item.setBackground(0, QBrush(QColor(_SUBTLE)))
        item.setSizeHint(0, QSize(0, 36))
        item.setFirstColumnSpanned(True)
        item.setData(
            0, Qt.ItemDataRole.UserRole + 100, "group")
        tree.addTopLevelItem(item)
        item.setExpanded(True)
        return item

    @staticmethod
    def _detail(*values):
        return " · ".join(
            str(value) for value in values if str(value or ""))

    def _populate_tree(self):
        self._tree.clear()
        run = self._current_run()
        can_resume = bool(
            run is not None
            and self._status_value(run) in {
                AgentRunStatus.PAUSED.value,
                AgentRunStatus.INTERRUPTED.value,
            }
            and getattr(run, "checkpoint", None)
        )
        self._resume_button.setEnabled(can_resume)
        can_retry = bool(
            run is not None
            and self._status_value(run) in {
                AgentRunStatus.FAILED.value,
                AgentRunStatus.CANCELLED.value,
            }
            and getattr(run, "user_message_id", None) is not None
        )
        self._retry_button.setEnabled(can_retry)
        checkpoint = (
            getattr(run, "checkpoint", None)
            if run is not None else None
        )
        budget_paused = bool(
            isinstance(checkpoint, dict)
            and checkpoint.get("budget_pause_reason")
        )
        self._resume_button.setText(
            "继续并扩展预算" if budget_paused else "恢复任务")
        if run is None:
            empty = QTreeWidgetItem(["暂无任务记录"])
            font = empty.font(0)
            font.setItalic(True)
            empty.setFont(0, font)
            empty.setForeground(0, QBrush(QColor(_TEXT_MUTED)))
            empty.setSizeHint(0, QSize(0, 44))
            empty.setFirstColumnSpanned(True)
            self._tree.addTopLevelItem(empty)
            self._summary.setText("当前会话没有可显示的任务。")
            self._run_combo.setEnabled(bool(self._runs))
            return

        overview = self._group(self._tree, "任务概览")
        run_id = str(getattr(run, "id", ""))
        QTreeWidgetItem(overview, [
            self._format_time(getattr(run, "created_at", None)),
            "Run ID",
            self._status_label(run),
            run_id,
        ])
        error = str(getattr(run, "error", "") or "")
        if error:
            QTreeWidgetItem(overview, [
                self._format_time(getattr(run, "updated_at", None)),
                "说明",
                self._status_label(run),
                error,
            ])
        if checkpoint:
            steps = checkpoint.get("steps", 0) if isinstance(
                checkpoint, dict) else ""
            pending = len(checkpoint.get("pending_actions") or []) if (
                isinstance(checkpoint, dict)) else ""
            QTreeWidgetItem(overview, [
                "",
                "检查点",
                "可恢复",
                "已执行 {} 步，待执行 {} 个动作".format(
                    steps, pending),
            ])

        budget_group = self._group(self._tree, "运行预算")
        budget = (
            checkpoint.get("budget")
            if isinstance(checkpoint, dict) else None
        )
        if isinstance(budget, dict):
            QTreeWidgetItem(budget_group, [
                "",
                "工具动作",
                "{}/{}".format(
                    int(budget.get("action_usage") or 0),
                    int(budget.get("action_limit") or 0),
                ),
                "达到软阈值后可安全暂停并扩展。",
            ])
            QTreeWidgetItem(budget_group, [
                "",
                "运行时间",
                "{:.1f}/{:.1f} 秒".format(
                    float(budget.get("active_seconds") or 0.0),
                    float(budget.get("active_seconds_limit") or 0.0),
                ),
                "暂停期间不计入运行时间。",
            ])
            QTreeWidgetItem(budget_group, [
                "",
                "模型用量",
                "{}/{} tokens".format(
                    int(budget.get("token_usage") or 0),
                    int(budget.get("token_limit") or 0),
                ),
                "按每次请求上下文保守估算。",
            ])
            QTreeWidgetItem(budget_group, [
                "",
                "连续失败",
                "{}/{}".format(
                    int(budget.get("consecutive_failures") or 0),
                    int(
                        budget.get("consecutive_failure_limit")
                        or 0),
                ),
                "成功工具步骤会清零该计数。",
            ])
            reason = str(
                checkpoint.get("budget_pause_reason") or "")
            if reason:
                QTreeWidgetItem(budget_group, [
                    "", "暂停原因", "可恢复", reason,
                ])
        else:
            QTreeWidgetItem(budget_group, [
                "", "旧版检查点", "",
                "恢复时会按当前默认预算继续。",
            ])

        plan_group = self._group(self._tree, "任务计划")
        plan = getattr(run, "plan", None)
        if plan is not None:
            QTreeWidgetItem(plan_group, [
                self._format_time(getattr(plan, "updated_at", None)),
                "目标 · 第 {} 版".format(getattr(plan, "revision", 1)),
                "计划",
                str(getattr(plan, "objective", "") or ""),
            ])
            criteria = list(getattr(
                plan, "acceptance_criteria", ()) or ())
            for index, criterion in enumerate(criteria, start=1):
                QTreeWidgetItem(plan_group, [
                    "", "验收标准 {}".format(index), "", str(criterion),
                ])
            for index, plan_item in enumerate(
                    getattr(plan, "items", ()) or (), start=1):
                status = str(getattr(plan_item, "status", "") or "")
                QTreeWidgetItem(plan_group, [
                    "",
                    "{} · {}".format(
                        index,
                        getattr(plan_item, "title", "") or "步骤"),
                    _PLAN_ITEM_STATUS_LABELS.get(status, status),
                    self._detail(
                        "工具：{}".format(
                            getattr(plan_item, "tool", "") or "未指定"),
                        getattr(plan_item, "acceptance", ""),
                        getattr(plan_item, "detail", ""),
                    ),
                ])
        else:
            QTreeWidgetItem(plan_group, ["", "未建立显式计划", "", ""])

        verification_group = self._group(self._tree, "结果核验")
        verification = getattr(run, "verification", None)
        if verification is not None:
            verification_status = str(getattr(
                verification, "status", "") or "")
            QTreeWidgetItem(verification_group, [
                self._format_time(getattr(
                    verification, "created_at", None)),
                "宿主证据",
                _VERIFICATION_STATUS_LABELS.get(
                    verification_status, verification_status),
                str(getattr(verification, "summary", "") or ""),
            ])
            for evidence in getattr(verification, "evidence", ()) or ():
                QTreeWidgetItem(verification_group, [
                    "", "证据", "", str(evidence),
                ])
            for check in getattr(verification, "checks", ()) or ():
                check_item = QTreeWidgetItem(
                    verification_group, [
                    self._format_time(getattr(
                        check, "observed_at", None)),
                    "结构化证据 · {}".format(
                        getattr(check, "kind", "") or "unknown"),
                    str(getattr(check, "status", "") or ""),
                    str(getattr(check, "summary", "") or ""),
                ])
                details = getattr(check, "details", None)
                if (
                    getattr(check, "kind", "") == "completion_report"
                    and isinstance(details, dict)
                ):
                    for index, criterion in enumerate(
                            details.get("criteria") or (), start=1):
                        if not isinstance(criterion, dict):
                            continue
                        QTreeWidgetItem(check_item, [
                            "",
                            "验收 {} · {}".format(
                                index,
                                criterion.get("status") or "unknown",
                            ),
                            "证据步骤：{}".format(
                                "、".join(
                                    criterion.get("evidence_step_ids")
                                    or ()
                                ) or "无",
                            ),
                            str(criterion.get("summary") or ""),
                        ])
        else:
            QTreeWidgetItem(
                verification_group, ["", "尚未核验", "", ""])

        step_group = self._group(self._tree, "工具步骤")
        steps = list(self._store.agent_steps(run_id) or [])
        for step in steps:
            item = QTreeWidgetItem(step_group, [
                self._format_time(getattr(step, "created_at", None)),
                str(getattr(step, "name", "") or "工具"),
                self._status_value(step),
                self._detail(
                    getattr(step, "call_id", ""),
                    getattr(step, "message", ""),
                ),
            ])
            arguments = getattr(step, "arguments", None)
            if arguments:
                item.setToolTip(3, str(arguments))
        if not steps:
            QTreeWidgetItem(step_group, ["", "无步骤", "", ""])

        approval_group = self._group(self._tree, "审批记录")
        approvals = list(self._store.agent_approvals(run_id) or [])
        for approval in approvals:
            QTreeWidgetItem(approval_group, [
                self._format_time(getattr(
                    approval, "decided_at", None)
                    or getattr(approval, "created_at", None)),
                str(getattr(approval, "title", "") or "审批"),
                self._status_value(approval),
                self._detail(
                    getattr(approval, "step_id", ""),
                    getattr(approval, "details", ""),
                ),
            ])
        if not approvals:
            QTreeWidgetItem(approval_group, ["", "无审批", "", ""])

        artifact_group = self._group(self._tree, "产物")
        artifacts = list(self._store.agent_artifacts(run_id) or [])
        for artifact in artifacts:
            path = str(getattr(artifact, "path", "") or "")
            size = int(getattr(artifact, "size", 0) or 0)
            item = QTreeWidgetItem(artifact_group, [
                self._format_time(getattr(
                    artifact, "created_at", None)),
                str(getattr(artifact, "kind", "") or "文件"),
                str(getattr(artifact, "name", "") or ""),
                self._detail(
                    path, "{} 字节".format(size)),
            ])
            item.setToolTip(3, path)
        if not artifacts:
            QTreeWidgetItem(artifact_group, ["", "无产物", "", ""])

        event_group = self._group(self._tree, "事件")
        events = list(self._store.agent_events(
            run_id, limit=500) or [])
        for event in events:
            QTreeWidgetItem(event_group, [
                self._format_time(getattr(event, "created_at", None)),
                str(getattr(event, "kind", "") or "事件"),
                "",
                str(getattr(event, "message", "") or ""),
            ])
        if not events:
            QTreeWidgetItem(event_group, ["", "无事件", "", ""])

        self._run_combo.setEnabled(bool(self._runs))
        self._style_items()
        self._summary.setText(
            "{} · {} 个步骤 · {} 个事件".format(
                self._status_label(run), len(steps), len(events)))

    def _style_items(self):
        def visit(item):
            if item.data(
                    0, Qt.ItemDataRole.UserRole + 100) == "group":
                for column in (1, 2, 3):
                    item.setForeground(
                        column, QBrush(QColor(_TEXT)))
                for index in range(item.childCount()):
                    visit(item.child(index))
                return
            item.setForeground(0, QBrush(QColor(_TEXT_MUTED)))
            item.setForeground(
                1, QBrush(QColor(_TEXT_SECONDARY)))
            item.setForeground(3, QBrush(QColor(_TEXT)))
            status = item.text(2)
            color = _STATUS_COLORS.get(status, _TEXT_SECONDARY)
            item.setForeground(2, QBrush(QColor(color)))
            if status in _STATUS_COLORS:
                font = item.font(2)
                font.setBold(True)
                item.setFont(2, font)
            for index in range(item.childCount()):
                visit(item.child(index))

        for index in range(self._tree.topLevelItemCount()):
            visit(self._tree.topLevelItem(index))

    def _request_resume(self):
        run = self._current_run()
        if (
            run is None
            or not self._resume_button.isEnabled()
        ):
            return
        self.resume_requested.emit(str(getattr(run, "id", "")))
        self.accept()

    def _request_retry(self):
        run = self._current_run()
        if (
            run is None
            or not self._retry_button.isEnabled()
        ):
            return
        self.retry_requested.emit(str(getattr(run, "id", "")))
        self.accept()
