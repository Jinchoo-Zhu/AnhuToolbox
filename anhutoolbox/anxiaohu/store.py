# -*- coding: utf-8 -*-
"""安小护会话与消息的 SQLite 持久化。"""

from dataclasses import dataclass
import json
import os
import sqlite3
import time
import uuid


_PROJECTS_INITIALIZED_KEY = "projects_initialized"


@dataclass(frozen=True)
class ChatSession:
    id: str
    title: str
    created_at: float
    updated_at: float
    project_name: str = ""


@dataclass(frozen=True)
class ChatMessage:
    id: int
    session_id: str
    role: str
    content: str
    created_at: float
    request_content: object = None
    attachments: object = None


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
                project_name TEXT NOT NULL DEFAULT ''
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
            CREATE TABLE IF NOT EXISTS app_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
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
            cursor = self._db.execute(
                "DELETE FROM projects WHERE name = ?",
                (name,),
            )
        return cursor.rowcount > 0

    def create_session(self, title="新对话", project_name=""):
        project_name = self.ensure_project(project_name)
        now = time.time()
        session = ChatSession(
            id=uuid.uuid4().hex,
            title=str(title or "新对话").strip() or "新对话",
            created_at=now,
            updated_at=now,
            project_name=str(project_name or ""),
        )
        with self._db:
            self._db.execute(
                "UPDATE projects SET updated_at = ? WHERE name = ?",
                (now, project_name),
            )
            self._db.execute(
                "INSERT INTO sessions("
                "id, title, created_at, updated_at, project_name) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    session.id,
                    session.title,
                    session.created_at,
                    session.updated_at,
                    session.project_name,
                ),
            )
        return session

    def sessions(self, project_name=None):
        if project_name is None:
            rows = self._db.execute(
                "SELECT id, title, created_at, updated_at, project_name "
                "FROM sessions ORDER BY updated_at DESC, id DESC"
            ).fetchall()
        else:
            rows = self._db.execute(
                "SELECT id, title, created_at, updated_at, project_name "
                "FROM sessions WHERE project_name = ? "
                "ORDER BY updated_at DESC, id DESC",
                (str(project_name or ""),),
            ).fetchall()
        return [
            ChatSession(
                id=row["id"],
                title=row["title"],
                created_at=float(row["created_at"]),
                updated_at=float(row["updated_at"]),
                project_name=row["project_name"],
            )
            for row in rows
        ]

    def session(self, session_id):
        row = self._db.execute(
            "SELECT id, title, created_at, updated_at, project_name "
            "FROM sessions WHERE id = ?",
            (str(session_id or ""),),
        ).fetchone()
        if row is None:
            return None
        return ChatSession(
            id=row["id"],
            title=row["title"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            project_name=row["project_name"],
        )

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

    def clear(self):
        with self._db:
            self._db.execute("DELETE FROM sessions")

    def close(self):
        if self._db is not None:
            self._db.close()
            self._db = None
