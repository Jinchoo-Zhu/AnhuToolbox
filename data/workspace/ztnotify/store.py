"""sqlite 状态库：记录每个禅道条目的快照指纹与推送历史。

设计要点：
    1. 只存「关注字段的快照」，不存整条记录，避免状态库随时间无界膨胀；
    2. ``items.fingerprint`` 是 ``models.WATCHED_FIELDS`` 的哈希，比对即可判断变更；
    3. ``pushes`` 记录每次推送，用于避免同一事件重复推送（幂等）；
    4. ``meta`` 存 schema 版本与首次基线时间等元信息。

只读模式用于 ``dump`` 等只查询不写的场景，避免误建库文件。
"""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "1"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    key         TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    item_id     TEXT NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    snapshot    TEXT NOT NULL DEFAULT '{}',
    fingerprint TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_items_kind ON items(kind);

CREATE TABLE IF NOT EXISTS pushes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    event_key  TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT '',
    sent_at    TEXT NOT NULL DEFAULT (datetime('now')),
    message    TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_pushes_event ON pushes(event_key);

CREATE TABLE IF NOT EXISTS meta (
    name       TEXT PRIMARY KEY,
    value      TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


class StoreError(RuntimeError):
    """状态库读写失败。"""


class StateStore:
    """禅道条目的快照与推送记录。

    典型用法::

        with StateStore(path) as store:
            old = store.get_snapshot(item.key)
            store.save_item(item)
    """

    def __init__(self, path: str | Path, *, readonly: bool = False) -> None:
        self.path = Path(path)
        self.readonly = readonly
        self._conn: Optional[sqlite3.Connection] = None

    # ---- 生命周期 --------------------------------------------------------
    def connect(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn

        if self.readonly:
            if not self.path.is_file():
                raise StoreError(f"状态库不存在：{self.path}")
            # uri=True 才能用 mode=ro，确保不会误建/误写文件
            uri = f"file:{self.path.as_posix()}?mode=ro"
            try:
                conn = sqlite3.connect(uri, uri=True)
            except sqlite3.Error as exc:
                raise StoreError(f"以只读方式打开状态库失败：{exc}") from exc
        else:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(str(self.path))
            except (OSError, sqlite3.Error) as exc:
                raise StoreError(f"无法打开状态库 {self.path}：{exc}") from exc

        conn.row_factory = sqlite3.Row
        self._conn = conn

        if not self.readonly:
            self._init_schema()
        return conn

    def _init_schema(self) -> None:
        assert self._conn is not None
        try:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
        except sqlite3.Error as exc:
            raise StoreError(f"初始化状态库结构失败：{exc}") from exc
        self.set_meta("schema_version", SCHEMA_VERSION, overwrite=False)

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    def __enter__(self) -> "StateStore":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """一组写入原子提交；异常时回滚。"""
        conn = self.connect()
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        else:
            conn.commit()

    # ---- items -----------------------------------------------------------
    def get_item(self, key: str) -> Optional[Dict[str, Any]]:
        """返回 {"snapshot": dict, "fingerprint": str, ...}；不存在返回 None。"""
        conn = self.connect()
        row = conn.execute(
            "SELECT key, kind, item_id, title, snapshot, fingerprint, updated_at "
            "FROM items WHERE key = ?",
            (key,),
        ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["snapshot"] = _load_json(data.get("snapshot"))
        return data

    def get_snapshot(self, key: str) -> Optional[Dict[str, str]]:
        record = self.get_item(key)
        return None if record is None else record["snapshot"]

    def get_fingerprint(self, key: str) -> Optional[str]:
        conn = self.connect()
        row = conn.execute(
            "SELECT fingerprint FROM items WHERE key = ?", (key,)
        ).fetchone()
        return None if row is None else str(row["fingerprint"])

    def save_item(self, item: Any) -> None:
        """保存一条 ``models.Item`` 的当前快照。"""
        if self.readonly:
            raise StoreError("只读模式不能写入")
        snapshot = item.snapshot() if hasattr(item, "snapshot") else dict(item)
        self.upsert_item(
            key=item.key,
            kind=getattr(item, "kind", ""),
            item_id=str(getattr(item, "item_id", "")),
            title=getattr(item, "title", ""),
            snapshot=snapshot,
            fingerprint=getattr(item, "fingerprint", ""),
        )

    def upsert_item(
        self,
        *,
        key: str,
        kind: str,
        item_id: str,
        title: str,
        snapshot: Mapping[str, str],
        fingerprint: str,
    ) -> None:
        if self.readonly:
            raise StoreError("只读模式不能写入")
        conn = self.connect()
        conn.execute(
            "INSERT INTO items (key, kind, item_id, title, snapshot, fingerprint, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET "
            "  kind = excluded.kind,"
            "  item_id = excluded.item_id,"
            "  title = excluded.title,"
            "  snapshot = excluded.snapshot,"
            "  fingerprint = excluded.fingerprint,"
            "  updated_at = datetime('now')",
            (
                key,
                kind,
                item_id,
                title,
                json.dumps(dict(snapshot), ensure_ascii=False, sort_keys=True),
                fingerprint,
            ),
        )
        conn.commit()

    def count_items(self, kind: Optional[str] = None) -> int:
        conn = self.connect()
        if kind:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM items WHERE kind = ?", (kind,)
            ).fetchone()
        else:
            row = conn.execute("SELECT COUNT(*) AS n FROM items").fetchone()
        return int(row["n"]) if row else 0

    def list_items(self, kind: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
        conn = self.connect()
        sql = (
            "SELECT key, kind, item_id, title, fingerprint, updated_at FROM items"
        )
        params: List[Any] = []
        if kind:
            sql += " WHERE kind = ?"
            params.append(kind)
        sql += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, limit))
        return [dict(row) for row in conn.execute(sql, params).fetchall()]

    # ---- pushes ----------------------------------------------------------
    def was_pushed(self, event_key: str) -> bool:
        conn = self.connect()
        row = conn.execute(
            "SELECT 1 FROM pushes WHERE event_key = ? LIMIT 1", (event_key,)
        ).fetchone()
        return row is not None

    def record_push(self, event_key: str, kind: str = "", message: str = "") -> None:
        if self.readonly:
            raise StoreError("只读模式不能写入")
        conn = self.connect()
        conn.execute(
            "INSERT INTO pushes (event_key, kind, message) VALUES (?, ?, ?)",
            (event_key, kind, message[:500]),
        )
        conn.commit()

    def record_pushes(self, rows: List[Mapping[str, str]]) -> None:
        if self.readonly:
            raise StoreError("只读模式不能写入")
        if not rows:
            return
        conn = self.connect()
        conn.executemany(
            "INSERT INTO pushes (event_key, kind, message) VALUES (?, ?, ?)",
            [
                (
                    str(row.get("event_key", "")),
                    str(row.get("kind", "")),
                    str(row.get("message", ""))[:500],
                )
                for row in rows
                if row.get("event_key")
            ],
        )
        conn.commit()

    def count_pushes(self) -> int:
        conn = self.connect()
        row = conn.execute("SELECT COUNT(*) AS n FROM pushes").fetchone()
        return int(row["n"]) if row else 0

    # ---- meta ------------------------------------------------------------
    def get_meta(self, name: str, default: Optional[str] = None) -> Optional[str]:
        conn = self.connect()
        row = conn.execute("SELECT value FROM meta WHERE name = ?", (name,)).fetchone()
        return default if row is None else str(row["value"])

    def set_meta(self, name: str, value: str, *, overwrite: bool = True) -> None:
        if self.readonly:
            raise StoreError("只读模式不能写入")
        conn = self.connect()
        if overwrite:
            conn.execute(
                "INSERT INTO meta (name, value, updated_at) VALUES (?, ?, datetime('now')) "
                "ON CONFLICT(name) DO UPDATE SET "
                "  value = excluded.value, updated_at = datetime('now')",
                (name, str(value)),
            )
        else:
            conn.execute(
                "INSERT OR IGNORE INTO meta (name, value, updated_at) "
                "VALUES (?, ?, datetime('now'))",
                (name, str(value)),
            )
        conn.commit()


def _load_json(raw: Any) -> Dict[str, str]:
    if not raw:
        return {}
    try:
        data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except (TypeError, ValueError):
        logger.warning("状态库中的快照不是合法 JSON，按空快照处理")
        return {}
    if not isinstance(data, Mapping):
        return {}
    return {str(k): "" if v is None else str(v) for k, v in data.items()}


def open_store(path: str | Path, *, readonly: bool = False) -> StateStore:
    """便捷构造：返回已连接的 ``StateStore``（调用方负责 close）。"""
    store = StateStore(path, readonly=readonly)
    store.connect()
    return store
