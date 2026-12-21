# -*- coding: utf-8 -*-
"""安小护会话与消息的 SQLite 持久化。"""

from dataclasses import dataclass
import json
import os
import sqlite3
import time
import uuid

from .agent_models import (
    AgentApprovalStatus,
    AgentApprovalRecord,
    AgentArtifactRecord,
    AgentEventRecord,
    AgentRunRecord,
    AgentRunStatus,
    AgentStepRecord,
    AgentStepStatus,
    sanitize_agent_payload,
)
from .agent_policy import (
    AUTONOMY_STANDARD,
    INTERACTION_MODE_AGENT,
    PERMISSION_SCOPE_WORKSPACE,
    normalize_autonomy,
    normalize_interaction_mode,
    normalize_permission_scope,
)
from .agent_memory import (
    MAX_MEMORY_SUGGESTIONS,
    MAX_MEMORY_SUGGESTION_REASON_CHARS,
    MEMORY_SCOPE_GLOBAL,
    MEMORY_SCOPE_PROJECT,
    looks_sensitive_memory,
    normalize_memory_content,
    normalize_memory_scope,
    normalize_memory_tags,
)
from .agent_planning import (
    plan_from_dict, plan_to_dict,
    verification_from_dict, verification_to_dict,
)


_PROJECTS_INITIALIZED_KEY = "projects_initialized"
_UNSET = object()


def _normalize_project_folder(value):
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return os.path.normpath(
            os.path.abspath(os.path.expanduser(text)))
    except (OSError, ValueError):
        return text


def _session_from_row(row):
    return ChatSession(
        id=row["id"],
        title=row["title"],
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
        project_name=row["project_name"] or "",
        project_folder=row["project_folder"] or "",
        permission_scope=normalize_permission_scope(
            row["permission_scope"]),
        interaction_mode=normalize_interaction_mode(
            row["interaction_mode"]),
        autonomy=normalize_autonomy(row["autonomy"]),
    )


@dataclass(frozen=True)
class ChatSession:
    id: str
    title: str
    created_at: float
    updated_at: float
    project_name: str = ""
    project_folder: str = ""
    permission_scope: str = PERMISSION_SCOPE_WORKSPACE
    interaction_mode: str = INTERACTION_MODE_AGENT
    autonomy: str = AUTONOMY_STANDARD


@dataclass(frozen=True)
class ChatMessage:
    id: int
    session_id: str
    role: str
    content: str
    created_at: float
    request_content: object = None
    attachments: object = None


@dataclass(frozen=True)
class UserMemory:
    id: str
    scope: str
    project_name: str
    content: str
    tags: tuple
    source: str
    created_at: float
    updated_at: float


@dataclass(frozen=True)
class MemorySuggestion:
    id: str
    scope: str
    project_name: str
    content: str
    tags: tuple
    reason: str
    source: str
    created_at: float


def _memory_suggestion_from_row(row):
    raw_tags = row["tags"] or "[]"
    try:
        decoded = json.loads(raw_tags)
        tags = tuple(
            str(item) for item in decoded
            if isinstance(item, str) and item.strip()
        ) if isinstance(decoded, list) else ()
    except (TypeError, ValueError):
        tags = ()
    return MemorySuggestion(
        id=str(row["id"]),
        scope=str(row["scope"] or MEMORY_SCOPE_GLOBAL),
        project_name=str(row["project_name"] or ""),
        content=str(row["content"] or ""),
        tags=tags,
        reason=str(row["reason"] or ""),
        source=str(row["source"] or "agent_tool"),
        created_at=float(row["created_at"] or 0.0),
    )


def _memory_from_row(row):
    raw_tags = row["tags"] or "[]"
    try:
        decoded = json.loads(raw_tags)
        tags = tuple(
            str(item) for item in decoded
            if isinstance(item, str) and item.strip()
        ) if isinstance(decoded, list) else ()
    except (TypeError, ValueError):
        tags = ()
    return UserMemory(
        id=str(row["id"]),
        scope=str(row["scope"] or MEMORY_SCOPE_GLOBAL),
        project_name=str(row["project_name"] or ""),
        content=str(row["content"] or ""),
        tags=tags,
        source=str(row["source"] or "user"),
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
    )


class AIChatStore:
    """只在 GUI 线程使用的轻量会话存储。"""

    def __init__(self, path):
        self.path = os.path.abspath(path)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._db = sqlite3.connect(self.path)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                project_name TEXT NOT NULL DEFAULT '',
                project_folder TEXT NOT NULL DEFAULT '',
                permission_scope TEXT NOT NULL DEFAULT 'workspace',
                interaction_mode TEXT NOT NULL DEFAULT 'agent',
                autonomy TEXT NOT NULL DEFAULT 'standard'
            )
            """
        )
        columns = {
            row["name"]
            for row in self._db.execute(
                "PRAGMA table_info(sessions)").fetchall()
        }
        if "project_name" not in columns:
            self._db.execute(
                "ALTER TABLE sessions ADD COLUMN "
                "project_name TEXT NOT NULL DEFAULT ''")
        if "project_folder" not in columns:
            self._db.execute(
                "ALTER TABLE sessions ADD COLUMN "
                "project_folder TEXT NOT NULL DEFAULT ''")
        if "permission_scope" not in columns:
            self._db.execute(
                "ALTER TABLE sessions ADD COLUMN "
                "permission_scope TEXT NOT NULL DEFAULT 'workspace'")
        if "interaction_mode" not in columns:
            self._db.execute(
                "ALTER TABLE sessions ADD COLUMN "
                "interaction_mode TEXT NOT NULL DEFAULT 'agent'")
        if "autonomy" not in columns:
            self._db.execute(
                "ALTER TABLE sessions ADD COLUMN "
                "autonomy TEXT NOT NULL DEFAULT 'standard'")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS projects (
                name TEXT PRIMARY KEY,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                request_content TEXT NOT NULL DEFAULT '',
                attachments TEXT NOT NULL DEFAULT '[]',
                created_at REAL NOT NULL,
                FOREIGN KEY(session_id) REFERENCES sessions(id)
                    ON DELETE CASCADE
            )
            """
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_ai_messages_session "
            "ON messages(session_id, id)"
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_runs (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                user_message_id INTEGER,
                status TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                finished_at REAL,
                error TEXT NOT NULL DEFAULT '',
                checkpoint TEXT,
                plan TEXT,
                verification TEXT,
                FOREIGN KEY(session_id) REFERENCES sessions(id)
                    ON DELETE CASCADE,
                FOREIGN KEY(user_message_id) REFERENCES messages(id)
                    ON DELETE SET NULL
            )
            """
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_runs_session "
            "ON agent_runs(session_id, updated_at DESC)"
        )
        run_columns = {
            row["name"]
            for row in self._db.execute(
                "PRAGMA table_info(agent_runs)").fetchall()
        }
        if "plan" not in run_columns:
            self._db.execute(
                "ALTER TABLE agent_runs ADD COLUMN plan TEXT")
        if "verification" not in run_columns:
            self._db.execute(
                "ALTER TABLE agent_runs ADD COLUMN verification TEXT")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_steps (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                call_id TEXT NOT NULL,
                name TEXT NOT NULL,
                arguments TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL,
                message TEXT NOT NULL DEFAULT '',
                observation TEXT,
                FOREIGN KEY(run_id) REFERENCES agent_runs(id)
                    ON DELETE CASCADE
            )
            """
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_steps_run "
            "ON agent_steps(run_id, created_at, id)"
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_approvals (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                step_id TEXT,
                title TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                created_at REAL NOT NULL,
                decided_at REAL,
                details TEXT,
                FOREIGN KEY(run_id) REFERENCES agent_runs(id)
                    ON DELETE CASCADE,
                FOREIGN KEY(step_id) REFERENCES agent_steps(id)
                    ON DELETE CASCADE
            )
            """
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_approvals_run "
            "ON agent_approvals(run_id, created_at, id)"
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_artifacts (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                step_id TEXT,
                kind TEXT NOT NULL,
                name TEXT NOT NULL,
                path TEXT NOT NULL,
                mime TEXT NOT NULL DEFAULT '',
                size INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                metadata TEXT,
                FOREIGN KEY(run_id) REFERENCES agent_runs(id)
                    ON DELETE CASCADE,
                FOREIGN KEY(step_id) REFERENCES agent_steps(id)
                    ON DELETE CASCADE
            )
            """
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_artifacts_run "
            "ON agent_artifacts(run_id, created_at, id)"
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                step_id TEXT,
                kind TEXT NOT NULL,
                message TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                payload TEXT,
                FOREIGN KEY(run_id) REFERENCES agent_runs(id)
                    ON DELETE CASCADE,
                FOREIGN KEY(step_id) REFERENCES agent_steps(id)
                    ON DELETE CASCADE
            )
            """
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_events_run "
            "ON agent_events(run_id, created_at, id)"
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS app_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_memories (
                id TEXT PRIMARY KEY,
                scope TEXT NOT NULL DEFAULT 'global',
                project_name TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                tags TEXT NOT NULL DEFAULT '[]',
                source TEXT NOT NULL DEFAULT 'user',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_user_memories_scope "
            "ON user_memories(scope, project_name, updated_at DESC)"
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS memory_suggestions (
                id TEXT PRIMARY KEY,
                scope TEXT NOT NULL DEFAULT 'global',
                project_name TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                tags TEXT NOT NULL DEFAULT '[]',
                reason TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'agent_tool',
                created_at REAL NOT NULL
            )
            """
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_memory_suggestions_scope "
            "ON memory_suggestions(scope, project_name, created_at DESC)"
        )
        message_columns = {
            row["name"]
            for row in self._db.execute(
                "PRAGMA table_info(messages)").fetchall()
        }
        if "request_content" not in message_columns:
            self._db.execute(
                "ALTER TABLE messages ADD COLUMN "
                "request_content TEXT NOT NULL DEFAULT ''")
        if "attachments" not in message_columns:
            self._db.execute(
                "ALTER TABLE messages ADD COLUMN "
                "attachments TEXT NOT NULL DEFAULT '[]'")
        self._db.execute(
            "INSERT OR IGNORE INTO projects(name, created_at, updated_at) "
            "SELECT DISTINCT project_name, ?, ? FROM sessions "
            "WHERE project_name <> ''",
            (time.time(), time.time()),
        )
        self._db.commit()

    @staticmethod
    def _json_dump(value):
        if value is None:
            return None
        return json.dumps(
            sanitize_agent_payload(value),
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @staticmethod
    def _json_load(value, fallback=None):
        if not value:
            return fallback
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return fallback

    @staticmethod
    def _status_value(status):
        if isinstance(status, (
                AgentRunStatus,
                AgentStepStatus,
                AgentApprovalStatus)):
            return status.value
        return str(status or "")

    @staticmethod
    def _agent_run_from_row(row):
        return AgentRunRecord(
            id=row["id"],
            session_id=row["session_id"],
            user_message_id=row["user_message_id"],
            status=row["status"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            finished_at=(
                float(row["finished_at"])
                if row["finished_at"] is not None else None
            ),
            error=row["error"],
            checkpoint=AIChatStore._json_load(
                row["checkpoint"], None),
            plan=plan_from_dict(AIChatStore._json_load(
                row["plan"], None)),
            verification=verification_from_dict(
                AIChatStore._json_load(
                    row["verification"], None)),
        )

    @staticmethod
    def _agent_step_from_row(row):
        return AgentStepRecord(
            id=row["id"],
            run_id=row["run_id"],
            call_id=row["call_id"],
            name=row["name"],
            arguments=AIChatStore._json_load(
                row["arguments"], {}),
            status=row["status"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            started_at=(
                float(row["started_at"])
                if row["started_at"] is not None else None
            ),
            finished_at=(
                float(row["finished_at"])
                if row["finished_at"] is not None else None
            ),
            message=row["message"],
            observation=AIChatStore._json_load(
                row["observation"], None),
        )

    def _meta_value(self, key):
        row = self._db.execute(
            "SELECT value FROM app_meta WHERE key = ?",
            (str(key or ""),),
        ).fetchone()
        return str(row["value"]) if row is not None else ""

    def _set_meta_value(self, key, value):
        with self._db:
            self._db.execute(
                "INSERT INTO app_meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(key or ""), str(value or "")),
            )

    def projects(self):
        rows = self._db.execute(
            "SELECT name FROM projects "
            "ORDER BY updated_at DESC, name COLLATE NOCASE"
        ).fetchall()
        return [row["name"] for row in rows]

    def bootstrap_project(self, default_name):
        """返回启动项目；仅在首次使用时自动创建默认项目。"""
        projects = self.projects()
        if projects:
            self._set_meta_value(_PROJECTS_INITIALIZED_KEY, "1")
            return projects[0]
        if self._meta_value(_PROJECTS_INITIALIZED_KEY) == "1":
            return ""
        project_name = self.create_project(default_name)
        if project_name:
            # 仅在首次初始化项目时把旧版未归属会话迁入默认项目；
            # 之后用户明确选择的“默认工作区”(project_name='') 不再被覆盖。
            self.assign_unassigned_project(project_name)
            self._set_meta_value(_PROJECTS_INITIALIZED_KEY, "1")
        return project_name

    def create_project(self, name):
        name = str(name or "").strip()
        if not name:
            return ""
        base = name
        index = 2
        while self._db.execute(
                "SELECT 1 FROM projects WHERE name = ?",
                (name,)).fetchone() is not None:
            name = "{} ({})".format(base, index)
            index += 1
        now = time.time()
        with self._db:
            self._db.execute(
                "INSERT INTO projects(name, created_at, updated_at) "
                "VALUES (?, ?, ?)",
                (name, now, now),
            )
        return name

    def ensure_project(self, name):
        name = str(name or "").strip()
        if not name:
            return ""
        row = self._db.execute(
            "SELECT name FROM projects WHERE name = ?",
            (name,),
        ).fetchone()
        if row is not None:
            return row["name"]
        return self.create_project(name)

    def rename_project(self, old_name, new_name):
        old_name = str(old_name or "").strip()
        new_name = str(new_name or "").strip()
        if not old_name or not new_name or old_name == new_name:
            return old_name
        if self._db.execute(
                "SELECT 1 FROM projects WHERE name = ?",
                (old_name,)).fetchone() is None:
            return old_name
        if self._db.execute(
                "SELECT 1 FROM projects WHERE name = ?",
                (new_name,)).fetchone() is not None:
            return old_name
        with self._db:
            self._db.execute(
                "UPDATE projects SET name = ?, updated_at = ? "
                "WHERE name = ?",
                (new_name, time.time(), old_name),
            )
            self._db.execute(
                "UPDATE sessions SET project_name = ? "
                "WHERE project_name = ?",
                (new_name, old_name),
            )
            self._db.execute(
                "UPDATE user_memories SET project_name = ?, "
                "updated_at = ? WHERE scope = ? AND project_name = ?",
                (new_name, time.time(), MEMORY_SCOPE_PROJECT, old_name),
            )
            self._db.execute(
                "UPDATE memory_suggestions SET project_name = ? "
                "WHERE scope = ? AND project_name = ?",
                (new_name, MEMORY_SCOPE_PROJECT, old_name),
            )
        return new_name

    def delete_project(self, name):
        name = str(name or "").strip()
        if not name:
            return False
        with self._db:
            self._db.execute(
                "DELETE FROM sessions WHERE project_name = ?",
                (name,),
            )
            self._db.execute(
                "DELETE FROM user_memories "
                "WHERE scope = ? AND project_name = ?",
                (MEMORY_SCOPE_PROJECT, name),
            )
            self._db.execute(
                "DELETE FROM memory_suggestions "
                "WHERE scope = ? AND project_name = ?",
                (MEMORY_SCOPE_PROJECT, name),
            )
            cursor = self._db.execute(
                "DELETE FROM projects WHERE name = ?",
                (name,),
            )
        return cursor.rowcount > 0

    def create_session(
            self, title="新对话", project_name="", project_folder="",
            permission_scope=PERMISSION_SCOPE_WORKSPACE,
            interaction_mode=INTERACTION_MODE_AGENT,
            autonomy=AUTONOMY_STANDARD):
        project_name = self.ensure_project(project_name)
        now = time.time()
        session = ChatSession(
            id=uuid.uuid4().hex,
            title=str(title or "新对话").strip() or "新对话",
            created_at=now,
            updated_at=now,
            project_name=str(project_name or ""),
            project_folder=_normalize_project_folder(project_folder),
            permission_scope=normalize_permission_scope(permission_scope),
            interaction_mode=normalize_interaction_mode(interaction_mode),
            autonomy=normalize_autonomy(autonomy),
        )
        with self._db:
            self._db.execute(
                "UPDATE projects SET updated_at = ? WHERE name = ?",
                (now, project_name),
            )
            self._db.execute(
                "INSERT INTO sessions("
                "id, title, created_at, updated_at, project_name, "
                "project_folder, permission_scope, interaction_mode, "
                "autonomy) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session.id,
                    session.title,
                    session.created_at,
                    session.updated_at,
                    session.project_name,
                    session.project_folder,
                    session.permission_scope,
                    session.interaction_mode,
                    session.autonomy,
                ),
            )
        return session

    def sessions(self, project_name=None):
        if project_name is None:
            rows = self._db.execute(
                "SELECT id, title, created_at, updated_at, project_name, "
                "project_folder, permission_scope, interaction_mode, "
                "autonomy "
                "FROM sessions ORDER BY updated_at DESC, id DESC"
            ).fetchall()
        else:
            rows = self._db.execute(
                "SELECT id, title, created_at, updated_at, project_name, "
                "project_folder, permission_scope, interaction_mode, "
                "autonomy "
                "FROM sessions WHERE project_name = ? "
                "ORDER BY updated_at DESC, id DESC",
                (str(project_name or ""),),
            ).fetchall()
        return [_session_from_row(row) for row in rows]

    def session(self, session_id):
        row = self._db.execute(
            "SELECT id, title, created_at, updated_at, project_name, "
            "project_folder, permission_scope, interaction_mode, "
            "autonomy "
            "FROM sessions WHERE id = ?",
            (str(session_id or ""),),
        ).fetchone()
        if row is None:
            return None
        return _session_from_row(row)

    def update_session_settings(
            self, session_id, *, project_name=_UNSET,
            project_folder=_UNSET,
            permission_scope=_UNSET, interaction_mode=_UNSET,
            autonomy=_UNSET):
        current = self.session(session_id)
        if current is None:
            return None
        next_project = current.project_name
        if project_name is not _UNSET:
            next_project = self.ensure_project(project_name)
        next_folder = current.project_folder
        if project_folder is not _UNSET:
            next_folder = _normalize_project_folder(project_folder)
        next_scope = current.permission_scope
        if permission_scope is not _UNSET:
            next_scope = normalize_permission_scope(permission_scope)
        next_mode = current.interaction_mode
        if interaction_mode is not _UNSET:
            next_mode = normalize_interaction_mode(interaction_mode)
        next_autonomy = current.autonomy
        if autonomy is not _UNSET:
            next_autonomy = normalize_autonomy(autonomy)
        now = time.time()
        with self._db:
            self._db.execute(
                "UPDATE sessions SET project_name = ?, project_folder = ?, "
                "permission_scope = ?, interaction_mode = ?, "
                "autonomy = ?, updated_at = ? "
                "WHERE id = ?",
                (
                    next_project, next_folder, next_scope, next_mode,
                    next_autonomy, now, current.id,
                ),
            )
            if next_project:
                self._db.execute(
                    "UPDATE projects SET updated_at = ? WHERE name = ?",
                    (now, next_project),
                )
        return self.session(current.id)

    def assign_unassigned_project(self, project_name):
        project_name = str(project_name or "")
        if not project_name:
            return
        with self._db:
            self._db.execute(
                "INSERT OR IGNORE INTO projects("
                "name, created_at, updated_at) VALUES (?, ?, ?)",
                (project_name, time.time(), time.time()),
            )
            self._db.execute(
                "UPDATE sessions SET project_name = ? "
                "WHERE project_name = ''",
                (project_name,),
            )

    def rename_session(self, session_id, title):
        title = str(title or "").strip()
        if not title:
            return False
        with self._db:
            cursor = self._db.execute(
                "UPDATE sessions SET title = ?, updated_at = ? "
                "WHERE id = ?",
                (title, time.time(), str(session_id or "")),
            )
        return cursor.rowcount > 0

    def delete_session(self, session_id):
        with self._db:
            cursor = self._db.execute(
                "DELETE FROM sessions WHERE id = ?",
                (str(session_id or ""),),
            )
        return cursor.rowcount > 0

    def add_message(self, session_id, role, content,
                    request_content=None, attachments=None):
        role = str(role or "")
        if role not in ("user", "assistant"):
            raise ValueError("unsupported message role")
        content = str(content or "")
        if not content:
            raise ValueError("message content is empty")
        request_json = (
            json.dumps(request_content, ensure_ascii=False)
            if request_content is not None else "")
        attachment_list = (
            list(attachments)
            if isinstance(attachments, (list, tuple)) else [])
        attachment_json = json.dumps(attachment_list, ensure_ascii=False)
        now = time.time()
        with self._db:
            cursor = self._db.execute(
                "INSERT INTO messages("
                "session_id, role, content, request_content, attachments, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    str(session_id or ""), role, content, request_json,
                    attachment_json, now,
                ),
            )
            self._db.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (now, str(session_id or "")),
            )
            self._db.execute(
                "UPDATE projects SET updated_at = ? WHERE name = "
                "(SELECT project_name FROM sessions WHERE id = ?)",
                (now, str(session_id or "")),
            )
        return ChatMessage(
            id=int(cursor.lastrowid),
            session_id=str(session_id or ""),
            role=role,
            content=content,
            created_at=now,
            request_content=request_content,
            attachments=attachment_list,
        )

    def messages(self, session_id, limit=200):
        limit = max(1, min(1000, int(limit)))
        rows = self._db.execute(
            """
            SELECT id, session_id, role, content, request_content,
                   attachments, created_at
            FROM (
                SELECT id, session_id, role, content, request_content,
                       attachments, created_at
                FROM messages
                WHERE session_id = ?
                ORDER BY id DESC
                LIMIT ?
            )
            ORDER BY id ASC
            """,
            (str(session_id or ""), limit),
        ).fetchall()
        messages = []
        for row in rows:
            request_content = None
            if row["request_content"]:
                try:
                    request_content = json.loads(row["request_content"])
                except (TypeError, ValueError):
                    request_content = None
            attachments = []
            if row["attachments"]:
                try:
                    decoded = json.loads(row["attachments"])
                    if isinstance(decoded, list):
                        attachments = decoded
                except (TypeError, ValueError):
                    attachments = []
            messages.append(ChatMessage(
                id=int(row["id"]),
                session_id=row["session_id"],
                role=row["role"],
                content=row["content"],
                created_at=float(row["created_at"]),
                request_content=request_content,
                attachments=attachments,
            ))
        return messages

    def message(self, message_id):
        """按 ID 读取消息，供独立的完成复核使用。"""

        try:
            normalized_id = int(message_id)
        except (TypeError, ValueError, OverflowError):
            return None
        row = self._db.execute(
            """
            SELECT id, session_id, role, content, request_content,
                   attachments, created_at
            FROM messages
            WHERE id = ?
            """,
            (normalized_id,),
        ).fetchone()
        if row is None:
            return None
        request_content = None
        if row["request_content"]:
            try:
                request_content = json.loads(row["request_content"])
            except (TypeError, ValueError):
                request_content = None
        attachments = []
        if row["attachments"]:
            try:
                decoded = json.loads(row["attachments"])
                if isinstance(decoded, list):
                    attachments = decoded
            except (TypeError, ValueError):
                attachments = []
        return ChatMessage(
            id=int(row["id"]),
            session_id=row["session_id"],
            role=row["role"],
            content=row["content"],
            created_at=float(row["created_at"]),
            request_content=request_content,
            attachments=attachments,
        )

    def set_message_request_content(self, message_id, request_content):
        """在后台读取完成后补写用户消息的模型请求内容。"""
        request_json = (
            json.dumps(request_content, ensure_ascii=False)
            if request_content is not None else "")
        with self._db:
            cursor = self._db.execute(
                "UPDATE messages SET request_content = ? WHERE id = ?",
                (request_json, int(message_id)),
            )
        return cursor.rowcount > 0

    def create_agent_run(
            self, session_id, user_message_id=None, checkpoint=None):
        now = time.time()
        run_id = uuid.uuid4().hex
        with self._db:
            self._db.execute(
                """
                INSERT INTO agent_runs(
                    id, session_id, user_message_id, status,
                    created_at, updated_at, checkpoint)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    str(session_id or ""),
                    int(user_message_id)
                    if user_message_id is not None else None,
                    AgentRunStatus.RUNNING.value,
                    now,
                    now,
                    self._json_dump(checkpoint),
                ),
            )
        return AgentRunRecord(
            id=run_id,
            session_id=str(session_id or ""),
            user_message_id=(
                int(user_message_id)
                if user_message_id is not None else None),
            status=AgentRunStatus.RUNNING.value,
            created_at=now,
            updated_at=now,
            checkpoint=checkpoint,
            plan=None,
            verification=None,
        )

    def agent_run(self, run_id):
        row = self._db.execute(
            "SELECT * FROM agent_runs WHERE id = ?",
            (str(run_id or ""),),
        ).fetchone()
        return self._agent_run_from_row(row) if row is not None else None

    def agent_runs(self, session_id, limit=50):
        limit = max(1, min(1000, int(limit)))
        rows = self._db.execute(
            """
            SELECT * FROM agent_runs
            WHERE session_id = ?
            ORDER BY updated_at DESC, created_at DESC, id DESC
            LIMIT ?
            """,
            (str(session_id or ""), limit),
        ).fetchall()
        return [self._agent_run_from_row(row) for row in rows]

    def latest_resumable_agent_run(self, session_id):
        row = self._db.execute(
            """
            SELECT * FROM agent_runs
            WHERE session_id = ? AND status IN (?, ?)
              AND checkpoint IS NOT NULL
            ORDER BY updated_at DESC, created_at DESC, id DESC
            LIMIT 1
            """,
            (
                str(session_id or ""),
                AgentRunStatus.PAUSED.value,
                AgentRunStatus.INTERRUPTED.value,
            ),
        ).fetchone()
        return self._agent_run_from_row(row) if row is not None else None

    def update_agent_run_status(
            self, run_id, status, error="", checkpoint=_UNSET):
        status = self._status_value(status)
        now = time.time()
        finished_at = (
            now if status in {
                AgentRunStatus.COMPLETED.value,
                AgentRunStatus.FAILED.value,
                AgentRunStatus.CANCELLED.value,
            } else None
        )
        fields = [
            "status = ?", "updated_at = ?", "finished_at = ?",
            "error = ?",
        ]
        values = [status, now, finished_at, str(error or "")]
        if checkpoint is not _UNSET:
            fields.append("checkpoint = ?")
            values.append(self._json_dump(checkpoint))
        elif status in {
                AgentRunStatus.COMPLETED.value,
                AgentRunStatus.FAILED.value,
                AgentRunStatus.CANCELLED.value}:
            fields.append("checkpoint = NULL")
        values.append(str(run_id or ""))
        with self._db:
            cursor = self._db.execute(
                "UPDATE agent_runs SET {} WHERE id = ?".format(
                    ", ".join(fields)),
                values,
            )
        return cursor.rowcount > 0

    def set_agent_run_checkpoint(self, run_id, checkpoint):
        with self._db:
            cursor = self._db.execute(
                """
                UPDATE agent_runs
                SET checkpoint = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    self._json_dump(checkpoint),
                    time.time(),
                    str(run_id or ""),
                ),
            )
        return cursor.rowcount > 0

    def set_agent_run_plan(self, run_id, plan):
        with self._db:
            cursor = self._db.execute(
                """
                UPDATE agent_runs
                SET plan = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    self._json_dump(plan_to_dict(plan)),
                    time.time(),
                    str(run_id or ""),
                ),
            )
        return cursor.rowcount > 0

    def set_agent_run_verification(self, run_id, verification):
        with self._db:
            cursor = self._db.execute(
                """
                UPDATE agent_runs
                SET verification = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    self._json_dump(
                        verification_to_dict(verification)),
                    time.time(),
                    str(run_id or ""),
                ),
            )
        return cursor.rowcount > 0

    def start_agent_step(
            self, run_id, call_id, name, arguments,
            status=AgentStepStatus.RUNNING.value):
        now = time.time()
        step_id = uuid.uuid4().hex
        status = self._status_value(status)
        with self._db:
            self._db.execute(
                """
                INSERT INTO agent_steps(
                    id, run_id, call_id, name, arguments, status,
                    created_at, updated_at, started_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    step_id,
                    str(run_id or ""),
                    str(call_id or ""),
                    str(name or ""),
                    self._json_dump(dict(arguments or {})),
                    status,
                    now,
                    now,
                    now,
                ),
            )
            self._db.execute(
                "UPDATE agent_runs SET updated_at = ? WHERE id = ?",
                (now, str(run_id or "")),
            )
        return AgentStepRecord(
            id=step_id,
            run_id=str(run_id or ""),
            call_id=str(call_id or ""),
            name=str(name or ""),
            arguments=dict(arguments or {}),
            status=status,
            created_at=now,
            updated_at=now,
            started_at=now,
        )

    def finish_agent_step(
            self, step_id, status, message="", observation=None):
        now = time.time()
        status = self._status_value(status)
        with self._db:
            row = self._db.execute(
                "SELECT run_id FROM agent_steps WHERE id = ?",
                (str(step_id or ""),),
            ).fetchone()
            cursor = self._db.execute(
                """
                UPDATE agent_steps
                SET status = ?, message = ?, observation = ?,
                    updated_at = ?, finished_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    str(message or ""),
                    self._json_dump(observation),
                    now,
                    now,
                    str(step_id or ""),
                ),
            )
            if row is not None:
                self._db.execute(
                    "UPDATE agent_runs SET updated_at = ? WHERE id = ?",
                    (now, row["run_id"]),
                )
        return cursor.rowcount > 0

    def agent_steps(self, run_id):
        rows = self._db.execute(
            """
            SELECT * FROM agent_steps
            WHERE run_id = ?
            ORDER BY created_at ASC, id ASC
            """,
            (str(run_id or ""),),
        ).fetchall()
        return [self._agent_step_from_row(row) for row in rows]

    def record_agent_approval(
            self, run_id, step_id, title, status, details=None):
        now = time.time()
        approval_id = uuid.uuid4().hex
        status = self._status_value(status)
        with self._db:
            self._db.execute(
                """
                INSERT INTO agent_approvals(
                    id, run_id, step_id, title, status,
                    created_at, decided_at, details)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    approval_id,
                    str(run_id or ""),
                    str(step_id) if step_id else None,
                    str(title or ""),
                    status,
                    now,
                    (
                        now
                        if status != AgentApprovalStatus.PENDING.value
                        else None
                    ),
                    self._json_dump(details),
                ),
            )
            self._db.execute(
                "UPDATE agent_runs SET updated_at = ? WHERE id = ?",
                (now, str(run_id or "")),
            )
        return AgentApprovalRecord(
            id=approval_id,
            run_id=str(run_id or ""),
            step_id=str(step_id) if step_id else None,
            title=str(title or ""),
            status=status,
            created_at=now,
            decided_at=(
                now
                if status != AgentApprovalStatus.PENDING.value
                else None
            ),
            details=details,
        )

    def agent_approvals(self, run_id):
        rows = self._db.execute(
            """
            SELECT * FROM agent_approvals
            WHERE run_id = ?
            ORDER BY created_at ASC, id ASC
            """,
            (str(run_id or ""),),
        ).fetchall()
        return [
            AgentApprovalRecord(
                id=row["id"],
                run_id=row["run_id"],
                step_id=row["step_id"],
                title=row["title"],
                status=row["status"],
                created_at=float(row["created_at"]),
                decided_at=(
                    float(row["decided_at"])
                    if row["decided_at"] is not None else None
                ),
                details=self._json_load(row["details"], None),
            )
            for row in rows
        ]

    def record_agent_artifact(
            self, run_id, step_id, kind, name, path,
            mime="", size=0, metadata=None):
        now = time.time()
        artifact_id = uuid.uuid4().hex
        size = max(0, int(size or 0))
        with self._db:
            self._db.execute(
                """
                INSERT INTO agent_artifacts(
                    id, run_id, step_id, kind, name, path,
                    mime, size, created_at, metadata)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    artifact_id,
                    str(run_id or ""),
                    str(step_id) if step_id else None,
                    str(kind or ""),
                    str(name or ""),
                    str(path or ""),
                    str(mime or ""),
                    size,
                    now,
                    self._json_dump(metadata),
                ),
            )
            self._db.execute(
                "UPDATE agent_runs SET updated_at = ? WHERE id = ?",
                (now, str(run_id or "")),
            )
        return AgentArtifactRecord(
            id=artifact_id,
            run_id=str(run_id or ""),
            step_id=str(step_id) if step_id else None,
            kind=str(kind or ""),
            name=str(name or ""),
            path=str(path or ""),
            mime=str(mime or ""),
            size=size,
            created_at=now,
            metadata=metadata,
        )

    def agent_artifacts(self, run_id):
        rows = self._db.execute(
            """
            SELECT * FROM agent_artifacts
            WHERE run_id = ?
            ORDER BY created_at ASC, id ASC
            """,
            (str(run_id or ""),),
        ).fetchall()
        return [
            AgentArtifactRecord(
                id=row["id"],
                run_id=row["run_id"],
                step_id=row["step_id"],
                kind=row["kind"],
                name=row["name"],
                path=row["path"],
                mime=row["mime"],
                size=int(row["size"]),
                created_at=float(row["created_at"]),
                metadata=self._json_load(row["metadata"], None),
            )
            for row in rows
        ]

    def add_agent_event(
            self, run_id, kind, message="", payload=None, step_id=None):
        now = time.time()
        with self._db:
            cursor = self._db.execute(
                """
                INSERT INTO agent_events(
                    run_id, step_id, kind, message, created_at, payload)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    str(run_id or ""),
                    str(step_id) if step_id else None,
                    str(kind or ""),
                    str(message or ""),
                    now,
                    self._json_dump(payload),
                ),
            )
            self._db.execute(
                "UPDATE agent_runs SET updated_at = ? WHERE id = ?",
                (now, str(run_id or "")),
            )
        return AgentEventRecord(
            id=int(cursor.lastrowid),
            run_id=str(run_id or ""),
            step_id=str(step_id) if step_id else None,
            kind=str(kind or ""),
            message=str(message or ""),
            created_at=now,
            payload=payload,
        )

    def agent_events(self, run_id, limit=500):
        limit = max(1, min(5000, int(limit)))
        rows = self._db.execute(
            """
            SELECT * FROM (
                SELECT * FROM agent_events
                WHERE run_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT ?
            )
            ORDER BY created_at ASC, id ASC
            """,
            (str(run_id or ""), limit),
        ).fetchall()
        return [
            AgentEventRecord(
                id=row["id"],
                run_id=row["run_id"],
                step_id=row["step_id"],
                kind=row["kind"],
                message=row["message"],
                created_at=float(row["created_at"]),
                payload=self._json_load(row["payload"], None),
            )
            for row in rows
        ]

    def interrupt_running_agent_runs(self):
        now = time.time()
        with self._db:
            active_steps = self._db.execute(
                """
                SELECT steps.id, steps.run_id
                FROM agent_steps AS steps
                JOIN agent_runs AS runs ON runs.id = steps.run_id
                WHERE runs.status = ?
                  AND steps.status IN (?, ?)
                """,
                (
                    AgentRunStatus.RUNNING.value,
                    AgentStepStatus.RUNNING.value,
                    AgentStepStatus.WAITING_APPROVAL.value,
                ),
            ).fetchall()
            if active_steps:
                interrupted_message = (
                    "上次工具执行未正常结束，恢复时不会自动重放。")
                observation = self._json_dump({"interrupted": True})
                self._db.executemany(
                    """
                    UPDATE agent_steps
                    SET status = ?, message = ?, observation = ?,
                        updated_at = ?, finished_at = ?
                    WHERE id = ?
                    """,
                    [
                        (
                            AgentStepStatus.INTERRUPTED.value,
                            interrupted_message,
                            observation,
                            now,
                            now,
                            row["id"],
                        )
                        for row in active_steps
                    ],
                )
                self._db.executemany(
                    """
                    INSERT INTO agent_events(
                        run_id, step_id, kind, message,
                        created_at, payload)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            row["run_id"],
                            row["id"],
                            "step_interrupted",
                            interrupted_message,
                            now,
                            observation,
                        )
                        for row in active_steps
                    ],
                )
            cursor = self._db.execute(
                """
                UPDATE agent_runs
                SET status = ?, updated_at = ?, finished_at = NULL,
                    error = CASE
                        WHEN error = '' THEN ?
                        ELSE error
                    END
                WHERE status = ?
                """,
                (
                    AgentRunStatus.INTERRUPTED.value,
                    now,
                    "上次运行未正常结束，可在检查点恢复。",
                    AgentRunStatus.RUNNING.value,
                ),
            )
        return cursor.rowcount

    def all_memories(self):
        rows = self._db.execute(
            "SELECT * FROM user_memories "
            "ORDER BY updated_at DESC, created_at DESC, id"
        ).fetchall()
        return [_memory_from_row(row) for row in rows]

    def memories_for_project(self, project_name=""):
        project_name = str(project_name or "").strip()
        if not project_name:
            rows = self._db.execute(
                "SELECT * FROM user_memories WHERE scope = ? "
                "ORDER BY updated_at DESC, created_at DESC, id",
                (MEMORY_SCOPE_GLOBAL,),
            ).fetchall()
        else:
            rows = self._db.execute(
                "SELECT * FROM user_memories "
                "WHERE scope = ? OR "
                "(scope = ? AND project_name = ?) "
                "ORDER BY updated_at DESC, created_at DESC, id",
                (
                    MEMORY_SCOPE_GLOBAL,
                    MEMORY_SCOPE_PROJECT,
                    project_name,
                ),
            ).fetchall()
        return [_memory_from_row(row) for row in rows]

    def memory(self, memory_id):
        row = self._db.execute(
            "SELECT * FROM user_memories WHERE id = ?",
            (str(memory_id or ""),),
        ).fetchone()
        return _memory_from_row(row) if row is not None else None

    def add_memory(
            self, content, *, scope=MEMORY_SCOPE_GLOBAL,
            project_name="", tags=(), source="user"):
        scope = normalize_memory_scope(scope)
        content = normalize_memory_content(content)
        tag_tuple = normalize_memory_tags(tags)
        project_name = str(project_name or "").strip()
        if scope == MEMORY_SCOPE_PROJECT:
            if not project_name:
                raise ValueError("项目记忆必须指定所属项目。")
        else:
            project_name = ""
        now = time.time()
        tags_json = json.dumps(
            list(tag_tuple), ensure_ascii=False)
        existing = self._db.execute(
            "SELECT * FROM user_memories "
            "WHERE scope = ? AND project_name = ? AND content = ? "
            "LIMIT 1",
            (scope, project_name, content),
        ).fetchone()
        with self._db:
            if existing is not None:
                memory_id = str(existing["id"])
                if tag_tuple:
                    final_tags = tag_tuple
                else:
                    try:
                        decoded = json.loads(existing["tags"] or "[]")
                    except (TypeError, ValueError):
                        decoded = []
                    final_tags = tuple(
                        str(item) for item in decoded
                        if isinstance(item, str) and item.strip()
                    ) if isinstance(decoded, list) else ()
                self._db.execute(
                    "UPDATE user_memories SET tags = ?, source = ?, "
                    "updated_at = ? WHERE id = ?",
                    (
                        json.dumps(
                            list(final_tags), ensure_ascii=False),
                        str(source or "user"),
                        now,
                        memory_id,
                    ),
                )
            else:
                memory_id = uuid.uuid4().hex
                self._db.execute(
                    "INSERT INTO user_memories("
                    "id, scope, project_name, content, tags, source, "
                    "created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        memory_id,
                        scope,
                        project_name,
                        content,
                        tags_json,
                        str(source or "user"),
                        now,
                        now,
                    ),
                )
        return self.memory(memory_id)

    def update_memory(self, memory_id, *, content=None, tags=None):
        current = self.memory(memory_id)
        if current is None:
            return None
        next_content = (
            current.content if content is None
            else normalize_memory_content(content)
        )
        next_tags = (
            current.tags if tags is None
            else normalize_memory_tags(tags)
        )
        now = time.time()
        with self._db:
            self._db.execute(
                "UPDATE user_memories SET content = ?, tags = ?, "
                "updated_at = ? WHERE id = ?",
                (
                    next_content,
                    json.dumps(list(next_tags), ensure_ascii=False),
                    now,
                    current.id,
                ),
            )
        return self.memory(current.id)

    def delete_memory(self, memory_id):
        with self._db:
            cursor = self._db.execute(
                "DELETE FROM user_memories WHERE id = ?",
                (str(memory_id or ""),),
            )
        return cursor.rowcount > 0

    def delete_memories(self, memory_ids):
        ids = [str(item or "") for item in (memory_ids or ()) if item]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self._db:
            cursor = self._db.execute(
                "DELETE FROM user_memories WHERE id IN ({})".format(
                    placeholders),
                ids,
            )
        return cursor.rowcount

    def all_memory_suggestions(self):
        rows = self._db.execute(
            "SELECT * FROM memory_suggestions "
            "ORDER BY created_at DESC, id"
        ).fetchall()
        return [_memory_suggestion_from_row(row) for row in rows]

    def memory_suggestions_for_project(self, project_name=""):
        project_name = str(project_name or "").strip()
        if not project_name:
            rows = self._db.execute(
                "SELECT * FROM memory_suggestions WHERE scope = ? "
                "ORDER BY created_at DESC, id",
                (MEMORY_SCOPE_GLOBAL,),
            ).fetchall()
        else:
            rows = self._db.execute(
                "SELECT * FROM memory_suggestions "
                "WHERE scope = ? OR "
                "(scope = ? AND project_name = ?) "
                "ORDER BY created_at DESC, id",
                (
                    MEMORY_SCOPE_GLOBAL,
                    MEMORY_SCOPE_PROJECT,
                    project_name,
                ),
            ).fetchall()
        return [_memory_suggestion_from_row(row) for row in rows]

    def memory_suggestion(self, suggestion_id):
        row = self._db.execute(
            "SELECT * FROM memory_suggestions WHERE id = ?",
            (str(suggestion_id or ""),),
        ).fetchone()
        return _memory_suggestion_from_row(row) if row is not None else None

    def add_memory_suggestion(
            self, content, *, scope=MEMORY_SCOPE_GLOBAL,
            project_name="", tags=(), reason="", source="agent_tool"):
        scope = normalize_memory_scope(scope)
        content = normalize_memory_content(content)
        if looks_sensitive_memory(content):
            raise ValueError(
                "记忆建议可能包含密钥、密码或令牌等敏感信息，已拒绝。")
        tag_tuple = normalize_memory_tags(tags)
        project_name = str(project_name or "").strip()
        if scope == MEMORY_SCOPE_PROJECT:
            if not project_name:
                raise ValueError("项目记忆建议必须指定所属项目。")
        else:
            project_name = ""
        reason = str(reason or "").replace("\x00", "").strip()
        if len(reason) > MAX_MEMORY_SUGGESTION_REASON_CHARS:
            raise ValueError(
                "记忆建议理由不能超过 {} 个字符。".format(
                    MAX_MEMORY_SUGGESTION_REASON_CHARS))
        now = time.time()
        existing = self._db.execute(
            "SELECT * FROM memory_suggestions "
            "WHERE scope = ? AND project_name = ? AND content = ? "
            "LIMIT 1",
            (scope, project_name, content),
        ).fetchone()
        if existing is not None:
            suggestion_id = str(existing["id"])
            final_tags = (
                tag_tuple if tag_tuple else tuple(
                    item for item in _memory_suggestion_from_row(
                        existing).tags)
            )
            with self._db:
                self._db.execute(
                    "UPDATE memory_suggestions SET tags = ?, reason = ?, "
                    "source = ?, created_at = ? WHERE id = ?",
                    (
                        json.dumps(
                            list(final_tags), ensure_ascii=False),
                        reason,
                        str(source or "agent_tool"),
                        now,
                        suggestion_id,
                    ),
                )
            return self.memory_suggestion(suggestion_id)
        saved = self._db.execute(
            "SELECT 1 FROM user_memories "
            "WHERE scope = ? AND project_name = ? AND content = ? "
            "LIMIT 1",
            (scope, project_name, content),
        ).fetchone()
        if saved is not None:
            raise ValueError("该内容已经保存在长期记忆中。")
        pending_count = self._db.execute(
            "SELECT COUNT(*) AS count FROM memory_suggestions"
        ).fetchone()["count"]
        if int(pending_count) >= MAX_MEMORY_SUGGESTIONS:
            raise ValueError(
                "待审核的记忆建议已达上限（{} 条）。".format(
                    MAX_MEMORY_SUGGESTIONS))
        suggestion_id = uuid.uuid4().hex
        with self._db:
            self._db.execute(
                "INSERT INTO memory_suggestions("
                "id, scope, project_name, content, tags, reason, source, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    suggestion_id,
                    scope,
                    project_name,
                    content,
                    json.dumps(list(tag_tuple), ensure_ascii=False),
                    reason,
                    str(source or "agent_tool"),
                    now,
                ),
            )
        return self.memory_suggestion(suggestion_id)

    def accept_memory_suggestion(self, suggestion_id):
        suggestion = self.memory_suggestion(suggestion_id)
        if suggestion is None:
            return None
        try:
            record = self.add_memory(
                suggestion.content,
                scope=suggestion.scope,
                project_name=suggestion.project_name,
                tags=suggestion.tags,
                source="suggestion",
            )
        except ValueError:
            return None
        self.delete_memory_suggestion(suggestion.id)
        return record

    def delete_memory_suggestion(self, suggestion_id):
        with self._db:
            cursor = self._db.execute(
                "DELETE FROM memory_suggestions WHERE id = ?",
                (str(suggestion_id or ""),),
            )
        return cursor.rowcount > 0

    def clear(self):
        with self._db:
            self._db.execute("DELETE FROM sessions")

    def close(self):
        if self._db is not None:
            self._db.close()
            self._db = None
