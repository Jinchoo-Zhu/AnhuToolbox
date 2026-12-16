# -*- coding: utf-8 -*-
"""安小护 Agent 任务时间线。"""

from datetime import datetime

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from ..ui.ui_tokens import (
    COLOR_BORDER,
    COLOR_PRIMARY,
    COLOR_SURFACE,
    COLOR_SURFACE_SUBTLE,
    COLOR_TEXT_MUTED,
    COLOR_TEXT,
    COLOR_TEXT_SECONDARY,
    RADIUS_SMALL,
)
from .agent_models import (
    AgentPlanItemStatus, AgentRunStatus,
    AgentVerificationStatus,
)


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

    def __init__(self, store, session_id, parent=None):
        super().__init__(parent)
        self._store = store
        self._session_id = str(session_id or "")
        self._runs = []
        self.setWindowTitle("安小护任务记录")
        self.resize(920, 640)
        self.setMinimumSize(720, 480)
        self.setStyleSheet(self._style_sheet())
        self._build_ui()
        self.refresh()

    @staticmethod
    def _style_sheet():
        return """
            QDialog {{
                background: {surface};
                color: {text};
            }}
            QLabel#agentTimelineHint {{
                color: {muted};
            }}
            QComboBox {{
                min-height: 32px;
                padding: 0 10px;
                border: 1px solid {border};
                border-radius: {radius}px;
                background: {surface};
            }}
            QTreeWidget {{
                border: 1px solid {border};
                border-radius: {radius}px;
                background: {surface};
                alternate-background-color: {subtle};
                outline: none;
            }}
            QTreeWidget::item {{
                min-height: 28px;
            }}
            QPushButton {{
                min-height: 32px;
                padding: 0 14px;
                border: 1px solid {border};
                border-radius: {radius}px;
                background: {surface};
                color: {secondary};
            }}
            QPushButton:hover {{
                color: {primary};
                border-color: {primary};
            }}
            QPushButton#agentTimelineResume {{
                color: #FFFFFF;
                border-color: {primary};
                background: {primary};
            }}
            QPushButton:disabled {{
                color: {muted};
                background: {subtle};
            }}
        """.format(
            surface=COLOR_SURFACE,
            subtle=COLOR_SURFACE_SUBTLE,
            border=COLOR_BORDER,
            text=COLOR_TEXT,
            secondary=COLOR_TEXT_SECONDARY,
            muted=COLOR_TEXT_MUTED,
            primary=COLOR_PRIMARY,
            radius=RADIUS_SMALL,
        )

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        title = QLabel("任务记录")
        title.setStyleSheet(
            "font-size: 18px; font-weight: 600;")
        layout.addWidget(title)
        hint = QLabel(
            "任务步骤、审批、产物和事件保存在本机数据库中。")
        hint.setObjectName("agentTimelineHint")
        layout.addWidget(hint)

        selector = QHBoxLayout()
        selector.setSpacing(8)
        selector.addWidget(QLabel("任务"))
        self._run_combo = QComboBox()
        self._run_combo.setMinimumWidth(360)
        self._run_combo.currentIndexChanged.connect(
            self._on_run_selected)
        selector.addWidget(self._run_combo, 1)
        self._refresh_button = QPushButton("刷新")
        self._refresh_button.clicked.connect(self.refresh)
        selector.addWidget(self._refresh_button)
        layout.addLayout(selector)

        self._tree = QTreeWidget()
        self._tree.setColumnCount(4)
        self._tree.setHeaderLabels(
            ["时间", "类型", "状态", "详情"])
        self._tree.setAlternatingRowColors(True)
        self._tree.setRootIsDecorated(True)
        self._tree.setUniformRowHeights(True)
        self._tree.header().setStretchLastSection(True)
        self._tree.setColumnWidth(0, 150)
        self._tree.setColumnWidth(1, 150)
        self._tree.setColumnWidth(2, 100)
        layout.addWidget(self._tree, 1)

        actions = QHBoxLayout()
        self._summary = QLabel("")
        self._summary.setObjectName("agentTimelineHint")
        actions.addWidget(self._summary, 1)
        self._resume_button = QPushButton("恢复任务")
        self._resume_button.setObjectName("agentTimelineResume")
        self._resume_button.clicked.connect(self._request_resume)
        actions.addWidget(self._resume_button)
        close_button = QPushButton("关闭")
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

    def refresh(self):
        previous = self._current_run()
        previous_id = (
            str(getattr(previous, "id", "")) if previous else "")
        self._runs = list(self._store.agent_runs(
            self._session_id, limit=100) or [])
        self._run_combo.blockSignals(True)
        self._run_combo.clear()
        selected_index = -1
        for index, run in enumerate(self._runs):
            created = self._format_time(
                getattr(run, "created_at", None))
            short_id = str(getattr(run, "id", ""))[:8]
            self._run_combo.addItem(
                "{} · {} · {}".format(
                    created or "时间未知",
                    self._status_label(run),
                    short_id or "无编号",
                ),
                str(getattr(run, "id", "")),
            )
            if str(getattr(run, "id", "")) == previous_id:
                selected_index = index
        if self._runs and selected_index < 0:
            selected_index = 0
        self._run_combo.setCurrentIndex(selected_index)
        self._run_combo.blockSignals(False)
        self._populate_tree()

    def _on_run_selected(self, _index):
        self._populate_tree()

    @staticmethod
    def _group(tree, title):
        item = QTreeWidgetItem([title])
        font = item.font(0)
        font.setBold(True)
        item.setFont(0, font)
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
            self._tree.addTopLevelItem(empty)
            self._summary.setText("当前会话没有可显示的任务。")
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

        self._summary.setText(
            "{} · {} 个步骤 · {} 个事件".format(
                self._status_label(run), len(steps), len(events)))

    def _request_resume(self):
        run = self._current_run()
        if (
            run is None
            or not self._resume_button.isEnabled()
        ):
            return
        self.resume_requested.emit(str(getattr(run, "id", "")))
        self.accept()
