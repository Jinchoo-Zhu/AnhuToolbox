# -*- coding: utf-8 -*-
"""远程主机、凭据和已知主机密钥的持久化。"""

from dataclasses import dataclass
import ipaddress
import os
import re
import sqlite3
import threading
import time
import uuid

from .secrets import (
    RemoteSecretError,
    protect_secret,
    unprotect_secret,
)


_SCHEMA_VERSION = 3
_CONNECTION_TYPES = {"ssh", "rdp"}
_AUTH_TYPES = {"password", "private_key", "agent"}
_HOST_KEY_TRUST_STRICT = "strict"
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


class RemoteStoreError(RuntimeError):
    """远程主机存储操作失败。"""


class RemoteHostNotFound(RemoteStoreError):
    """请求的主机不存在。"""


class HostKeyChangedError(RemoteStoreError):
    """服务器返回了与已固定记录不同的主机密钥。"""

    def __init__(self, hostname, port, algorithm, expected, actual):
        super().__init__("服务器主机密钥已变化，已拒绝连接。")
        self.hostname = hostname
        self.port = port
        self.algorithm = algorithm
        self.expected = expected
        self.actual = actual


@dataclass(frozen=True)
class RemoteHostInput:
    name: str
    hostname: str
    username: str
    port: int = 22
    group_name: str = "默认分组"
    auth_type: str = "password"
    password: str | None = None
    private_key_path: str = ""
    private_key: str | None = None
    passphrase: str | None = None
    favorite: bool = False
    note: str = ""
    connection_type: str = "ssh"


@dataclass(frozen=True)
class RemoteHost:
    id: str
    name: str
    group_name: str
    hostname: str
    port: int
    username: str
    auth_type: str
    private_key_path: str
    favorite: bool
    note: str
    host_key_policy: str
    has_password: bool
    has_private_key: bool
    has_passphrase: bool
    created_at: float
    updated_at: float
    connection_type: str = "ssh"


@dataclass(frozen=True)
class RemoteCredentials:
    auth_type: str
    password: str = ""
    private_key_path: str = ""
    private_key: str = ""
    passphrase: str = ""


@dataclass(frozen=True)
class TrustedHostKey:
    hostname: str
    port: int
    algorithm: str
    public_key: str
    fingerprint: str
    first_seen_at: float
    last_seen_at: float


def default_remote_store_path(data_dir):
    return os.path.join(
        os.path.abspath(os.fspath(data_dir)), "remote", "hosts.db")


def _text(value, label, *, max_length, required=True):
    text = str(value or "").strip()
    if required and not text:
        raise RemoteStoreError("{}不能为空。".format(label))
    if len(text) > max_length:
        raise RemoteStoreError(
            "{}不能超过 {} 个字符。".format(label, max_length))
    if _CONTROL_CHARACTERS.search(text):
        raise RemoteStoreError("{}包含非法控制字符。".format(label))
    return text


def _normalize_hostname(value):
    text = _text(value, "主机地址", max_length=253)
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1].strip()
    if not text:
        raise RemoteStoreError("主机地址不能为空。")
    try:
        return str(ipaddress.ip_address(text))
    except ValueError as exc:
        if "://" in text or "/" in text:
            raise RemoteStoreError(
                "主机地址只填写域名或 IP，不要包含协议或路径。") from exc
        if any(part == "" for part in text.split(".")):
            raise RemoteStoreError("主机地址格式无效。") from exc
        return text.lower()


def _normalize_port(value):
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise RemoteStoreError("端口必须是 1 到 65535 之间的整数。") from exc
    if not 1 <= port <= 65535:
        raise RemoteStoreError("端口必须是 1 到 65535 之间的整数。")
    return port


def _normalize_auth_type(value):
    auth_type = str(value or "").strip().lower()
    if auth_type not in _AUTH_TYPES:
        raise RemoteStoreError("认证方式必须是密码、私钥或 SSH Agent。")
    return auth_type


def _normalize_connection_type(value):
    connection_type = str(value or "").strip().lower()
    if connection_type not in _CONNECTION_TYPES:
        raise RemoteStoreError("连接类型必须是 SSH 或 Windows 远程桌面。")
    return connection_type


def _normalize_group_name(value):
    return _text(value, "分组名称", max_length=80)


def _protect_optional(protector, value):
    if value is None or value == "":
        return ""
    try:
        return protector.protect(str(value))
    except RemoteSecretError:
        raise
    except Exception as exc:
        raise RemoteStoreError("主机凭据加密失败。") from exc


def _unprotect_optional(protector, value):
    if not value:
        return ""
    try:
        return protector.unprotect(str(value))
    except RemoteSecretError as exc:
        raise RemoteStoreError(str(exc)) from exc
    except Exception as exc:
        raise RemoteStoreError("主机凭据解密失败。") from exc


def _host_from_row(row):
    return RemoteHost(
        id=row["id"],
        name=row["name"],
        group_name=row["group_name"],
        hostname=row["hostname"],
        port=int(row["port"]),
        username=row["username"],
        auth_type=row["auth_type"],
        private_key_path=row["private_key_path"],
        favorite=bool(row["favorite"]),
        note=row["note"],
        host_key_policy=row["host_key_policy"],
        has_password=bool(row["password_secret"]),
        has_private_key=bool(row["private_key_secret"]),
        has_passphrase=bool(row["passphrase_secret"]),
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
        connection_type=row["connection_type"],
    )


def _trusted_key_from_row(row):
    return TrustedHostKey(
        hostname=row["hostname"],
        port=int(row["port"]),
        algorithm=row["algorithm"],
        public_key=row["public_key"],
        fingerprint=row["fingerprint"],
        first_seen_at=float(row["first_seen_at"]),
        last_seen_at=float(row["last_seen_at"]),
    )


class RemoteHostStore:
    """线程安全的主机存储；凭据在写库前使用 DPAPI 加密。"""

    def __init__(self, path, *, secret_protector=None):
        self.path = os.path.abspath(os.fspath(path))
        self._protector = secret_protector or _DpapiProtector()
        self._lock = threading.RLock()
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._db = sqlite3.connect(
            self.path, timeout=5.0, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute("PRAGMA secure_delete=ON")
        with self._lock, self._db:
            self._initialize_schema()

    def _initialize_schema(self):
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS remote_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        row = self._db.execute(
            "SELECT value FROM remote_meta WHERE key='schema_version'"
        ).fetchone()
        if row is not None and int(row["value"]) > _SCHEMA_VERSION:
            raise RemoteStoreError(
                "远程主机数据库由更高版本的 AnhuToolbox 创建，已拒绝读取。")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS remote_hosts (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                group_name TEXT NOT NULL,
                hostname TEXT NOT NULL,
                port INTEGER NOT NULL CHECK(port BETWEEN 1 AND 65535),
                username TEXT NOT NULL,
                auth_type TEXT NOT NULL
                    CHECK(auth_type IN ('password', 'private_key', 'agent')),
                password_secret TEXT NOT NULL DEFAULT '',
                private_key_path TEXT NOT NULL DEFAULT '',
                private_key_secret TEXT NOT NULL DEFAULT '',
                passphrase_secret TEXT NOT NULL DEFAULT '',
                favorite INTEGER NOT NULL DEFAULT 0,
                note TEXT NOT NULL DEFAULT '',
                host_key_policy TEXT NOT NULL DEFAULT 'strict',
                connection_type TEXT NOT NULL DEFAULT 'ssh'
                    CHECK(connection_type IN ('ssh', 'rdp')),
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        columns = {
            item["name"]
            for item in self._db.execute(
                "PRAGMA table_info(remote_hosts)").fetchall()
        }
        if "connection_type" not in columns:
            self._db.execute(
                """
                ALTER TABLE remote_hosts
                ADD COLUMN connection_type TEXT NOT NULL DEFAULT 'ssh'
                    CHECK(connection_type IN ('ssh', 'rdp'))
                """
            )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS remote_groups (
                name TEXT PRIMARY KEY COLLATE NOCASE,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        seeded_at = time.time()
        self._db.execute(
            """
            INSERT OR IGNORE INTO remote_groups(name, created_at, updated_at)
            SELECT DISTINCT TRIM(group_name), ?, ?
            FROM remote_hosts
            WHERE TRIM(group_name) <> ''
            """,
            (seeded_at, seeded_at),
        )
        self._db.execute(
            """
            INSERT INTO remote_meta(key, value)
            VALUES('schema_version', ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """,
            (str(_SCHEMA_VERSION),),
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_remote_hosts_group "
            "ON remote_hosts(group_name, name)"
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_remote_hosts_favorite "
            "ON remote_hosts(favorite, name)"
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS remote_known_hosts (
                hostname TEXT NOT NULL COLLATE NOCASE,
                port INTEGER NOT NULL CHECK(port BETWEEN 1 AND 65535),
                algorithm TEXT NOT NULL,
                public_key TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                first_seen_at REAL NOT NULL,
                last_seen_at REAL NOT NULL,
                PRIMARY KEY(hostname, port, algorithm)
            )
            """
        )

    def close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()

    def list_hosts(self, *, group_name=None, search=""):
        sql = "SELECT * FROM remote_hosts"
        clauses = []
        params = []
        if group_name is not None:
            clauses.append("group_name=?")
            params.append(_text(
                group_name, "分组名称", max_length=80, required=False))
        query = str(search or "").strip()
        if query:
            clauses.append(
                "(name LIKE ? ESCAPE '\\' OR hostname LIKE ? ESCAPE '\\' "
                "OR username LIKE ? ESCAPE '\\')")
            escaped = (
                query.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_"))
            needle = "%{}%".format(escaped)
            params.extend([needle, needle, needle])
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY favorite DESC, group_name COLLATE NOCASE, name COLLATE NOCASE"
        with self._lock:
            return [
                _host_from_row(row)
                for row in self._db.execute(sql, params).fetchall()
            ]

    def list_group_names(self):
        with self._lock:
            rows = self._db.execute(
                """
                SELECT name FROM remote_groups
                ORDER BY
                    CASE WHEN name='默认分组' THEN 0 ELSE 1 END,
                    name COLLATE NOCASE
                """
            ).fetchall()
        return [str(row["name"]) for row in rows]

    def create_group(self, name):
        normalized = _normalize_group_name(name)
        now = time.time()
        try:
            with self._lock, self._db:
                self._db.execute(
                    """
                    INSERT INTO remote_groups(name, created_at, updated_at)
                    VALUES(?, ?, ?)
                    """,
                    (normalized, now, now),
                )
        except sqlite3.IntegrityError as exc:
            raise RemoteStoreError("分组名称已存在。") from exc
        return normalized

    def rename_group(self, old_name, new_name):
        old_normalized = _normalize_group_name(old_name)
        new_normalized = _normalize_group_name(new_name)
        with self._lock, self._db:
            existing = self._db.execute(
                "SELECT name FROM remote_groups WHERE name=? COLLATE NOCASE",
                (old_normalized,),
            ).fetchone()
            if existing is None:
                raise RemoteStoreError("分组不存在。")
            canonical_old = str(existing["name"])
            collision = self._db.execute(
                "SELECT name FROM remote_groups WHERE name=? COLLATE NOCASE",
                (new_normalized,),
            ).fetchone()
            if collision is not None and str(collision["name"]) != canonical_old:
                raise RemoteStoreError("分组名称已存在。")
            now = time.time()
            self._db.execute(
                """
                UPDATE remote_groups
                SET name=?, updated_at=?
                WHERE name=? COLLATE NOCASE
                """,
                (new_normalized, now, canonical_old),
            )
            self._db.execute(
                """
                UPDATE remote_hosts
                SET group_name=?, updated_at=?
                WHERE group_name=? COLLATE NOCASE
                """,
                (new_normalized, now, canonical_old),
            )
        return new_normalized

    def delete_group(self, name):
        normalized = _normalize_group_name(name)
        with self._lock, self._db:
            existing = self._db.execute(
                "SELECT name FROM remote_groups WHERE name=? COLLATE NOCASE",
                (normalized,),
            ).fetchone()
            if existing is None:
                raise RemoteStoreError("分组不存在。")
            canonical = str(existing["name"])
            hosts = self._db.execute(
                """
                SELECT hostname, port, connection_type
                FROM remote_hosts
                WHERE group_name=? COLLATE NOCASE
                """,
                (canonical,),
            ).fetchall()
            self._db.execute(
                "DELETE FROM remote_hosts WHERE group_name=? COLLATE NOCASE",
                (canonical,),
            )
            self._db.execute(
                "DELETE FROM remote_groups WHERE name=? COLLATE NOCASE",
                (canonical,),
            )
            endpoints = {
                (str(host["hostname"]), int(host["port"]))
                for host in hosts
                if host["connection_type"] == "ssh"
            }
            for hostname, port in endpoints:
                self._delete_orphaned_host_keys(hostname, port)
        return len(hosts)

    def _ensure_group(self, name):
        normalized = _normalize_group_name(name)
        existing = self._db.execute(
            "SELECT name FROM remote_groups WHERE name=? COLLATE NOCASE",
            (normalized,),
        ).fetchone()
        if existing is not None:
            return str(existing["name"])
        now = time.time()
        self._db.execute(
            """
            INSERT INTO remote_groups(name, created_at, updated_at)
            VALUES(?, ?, ?)
            """,
            (normalized, now, now),
        )
        return normalized

    def _delete_orphaned_host_keys(self, hostname, port):
        other = self._db.execute(
            """
            SELECT 1 FROM remote_hosts
            WHERE hostname=? COLLATE NOCASE AND port=?
                AND connection_type='ssh'
            LIMIT 1
            """,
            (hostname, port),
        ).fetchone()
        if other is None:
            self._db.execute(
                """
                DELETE FROM remote_known_hosts
                WHERE hostname=? COLLATE NOCASE AND port=?
                """,
                (hostname, port),
            )

    def get_host(self, host_id):
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM remote_hosts WHERE id=?",
                (str(host_id or ""),),
            ).fetchone()
        if row is None:
            raise RemoteHostNotFound("远程主机不存在。")
        return _host_from_row(row)

    def create_host(self, host_input):
        prepared = self._prepare_input(host_input, existing=None)
        host_id = uuid.uuid4().hex
        now = time.time()
        try:
            with self._lock, self._db:
                prepared["group_name"] = self._ensure_group(
                    prepared["group_name"])
                values = (
                    host_id,
                    prepared["name"],
                    prepared["group_name"],
                    prepared["hostname"],
                    prepared["port"],
                    prepared["username"],
                    prepared["auth_type"],
                    prepared["password_secret"],
                    prepared["private_key_path"],
                    prepared["private_key_secret"],
                    prepared["passphrase_secret"],
                    1 if prepared["favorite"] else 0,
                    prepared["note"],
                    _HOST_KEY_TRUST_STRICT,
                    now,
                    now,
                )
                self._db.execute(
                    """
                    INSERT INTO remote_hosts(
                        id, name, group_name, hostname, port, username,
                        auth_type, password_secret, private_key_path,
                        private_key_secret, passphrase_secret, favorite,
                        note, host_key_policy, connection_type,
                        created_at, updated_at
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    values[:-3] + (
                        _HOST_KEY_TRUST_STRICT,
                        prepared["connection_type"],
                        now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise RemoteStoreError("主机名称已存在。") from exc
        return self.get_host(host_id)

    def update_host(self, host_id, host_input):
        existing = self._raw_host(host_id)
        prepared = self._prepare_input(host_input, existing=existing)
        try:
            with self._lock, self._db:
                prepared["group_name"] = self._ensure_group(
                    prepared["group_name"])
                cursor = self._db.execute(
                    """
                    UPDATE remote_hosts SET
                        name=?, group_name=?, hostname=?, port=?, username=?,
                        auth_type=?, password_secret=?, private_key_path=?,
                        private_key_secret=?, passphrase_secret=?, favorite=?,
                        note=?, connection_type=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        prepared["name"],
                        prepared["group_name"],
                        prepared["hostname"],
                        prepared["port"],
                        prepared["username"],
                        prepared["auth_type"],
                        prepared["password_secret"],
                        prepared["private_key_path"],
                        prepared["private_key_secret"],
                        prepared["passphrase_secret"],
                        1 if prepared["favorite"] else 0,
                        prepared["note"],
                        prepared["connection_type"],
                        time.time(),
                        existing["id"],
                    ),
                )
                if cursor.rowcount != 1:
                    raise RemoteHostNotFound("远程主机不存在。")
        except sqlite3.IntegrityError as exc:
            raise RemoteStoreError("主机名称已存在。") from exc
        return self.get_host(existing["id"])

    def delete_host(self, host_id):
        with self._lock, self._db:
            existing = self._db.execute(
                """
                SELECT hostname, port, connection_type
                FROM remote_hosts WHERE id=?
                """,
                (str(host_id or ""),),
            ).fetchone()
            if existing is None:
                raise RemoteHostNotFound("远程主机不存在。")
            cursor = self._db.execute(
                "DELETE FROM remote_hosts WHERE id=?",
                (str(host_id or ""),),
            )
            if cursor.rowcount != 1:
                raise RemoteHostNotFound("远程主机不存在。")
            if existing["connection_type"] == "ssh":
                self._delete_orphaned_host_keys(
                    existing["hostname"], existing["port"])
        return True

    def credentials(self, host_id):
        row = self._raw_host(host_id)
        if row["connection_type"] == "rdp":
            return RemoteCredentials(
                auth_type="password",
                password=_unprotect_optional(
                    self._protector, row["password_secret"]),
            )
        auth_type = row["auth_type"]
        if auth_type == "password":
            return RemoteCredentials(
                auth_type=auth_type,
                password=_unprotect_optional(
                    self._protector, row["password_secret"]),
            )
        if auth_type == "private_key":
            return RemoteCredentials(
                auth_type=auth_type,
                private_key_path=row["private_key_path"],
                private_key=_unprotect_optional(
                    self._protector, row["private_key_secret"]),
                passphrase=_unprotect_optional(
                    self._protector, row["passphrase_secret"]),
            )
        return RemoteCredentials(auth_type="agent")

    def trust_host_key(
            self, hostname, port, algorithm, public_key, fingerprint):
        endpoint = _normalize_hostname(hostname)
        normalized_port = _normalize_port(port)
        algorithm = _text(algorithm, "主机密钥算法", max_length=80)
        public_key = _text(public_key, "主机公钥", max_length=65536)
        fingerprint = _text(
            fingerprint, "主机密钥指纹", max_length=256)
        if not fingerprint.upper().startswith("SHA256:"):
            raise RemoteStoreError("主机密钥指纹必须是 SHA256 格式。")
        now = time.time()
        with self._lock, self._db:
            existing = self._db.execute(
                """
                SELECT * FROM remote_known_hosts
                WHERE hostname=? AND port=? AND algorithm=?
                """,
                (endpoint, normalized_port, algorithm),
            ).fetchone()
            if existing is not None:
                if existing["fingerprint"] != fingerprint:
                    raise HostKeyChangedError(
                        endpoint,
                        normalized_port,
                        algorithm,
                        existing["fingerprint"],
                        fingerprint,
                    )
                self._db.execute(
                    """
                    UPDATE remote_known_hosts
                    SET public_key=?, last_seen_at=?
                    WHERE hostname=? AND port=? AND algorithm=?
                    """,
                    (
                        public_key,
                        now,
                        endpoint,
                        normalized_port,
                        algorithm,
                    ),
                )
            else:
                self._db.execute(
                    """
                    INSERT INTO remote_known_hosts(
                        hostname, port, algorithm, public_key, fingerprint,
                        first_seen_at, last_seen_at
                    ) VALUES(?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        endpoint,
                        normalized_port,
                        algorithm,
                        public_key,
                        fingerprint,
                        now,
                        now,
                    ),
                )
        return self.get_host_key(endpoint, normalized_port, algorithm)

    def get_host_key(self, hostname, port, algorithm):
        endpoint = _normalize_hostname(hostname)
        with self._lock:
            row = self._db.execute(
                """
                SELECT * FROM remote_known_hosts
                WHERE hostname=? AND port=? AND algorithm=?
                """,
                (
                    endpoint,
                    _normalize_port(port),
                    _text(algorithm, "主机密钥算法", max_length=80),
                ),
            ).fetchone()
        return None if row is None else _trusted_key_from_row(row)

    def list_host_keys(self, hostname, port):
        endpoint = _normalize_hostname(hostname)
        with self._lock:
            rows = self._db.execute(
                """
                SELECT * FROM remote_known_hosts
                WHERE hostname=? AND port=?
                ORDER BY algorithm COLLATE NOCASE
                """,
                (endpoint, _normalize_port(port)),
            ).fetchall()
        return [_trusted_key_from_row(row) for row in rows]

    def delete_host_key(self, hostname, port, algorithm):
        endpoint = _normalize_hostname(hostname)
        with self._lock, self._db:
            cursor = self._db.execute(
                """
                DELETE FROM remote_known_hosts
                WHERE hostname=? AND port=? AND algorithm=?
                """,
                (
                    endpoint,
                    _normalize_port(port),
                    _text(algorithm, "主机密钥算法", max_length=80),
                ),
            )
        return cursor.rowcount == 1

    def forget_host_key(self, hostname, port):
        endpoint = _normalize_hostname(hostname)
        with self._lock, self._db:
            cursor = self._db.execute(
                "DELETE FROM remote_known_hosts WHERE hostname=? AND port=?",
                (endpoint, _normalize_port(port)),
            )
        return cursor.rowcount

    def _raw_host(self, host_id):
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM remote_hosts WHERE id=?",
                (str(host_id or ""),),
            ).fetchone()
        if row is None:
            raise RemoteHostNotFound("远程主机不存在。")
        return row

    def _prepare_input(self, host_input, *, existing):
        if not isinstance(host_input, RemoteHostInput):
            raise RemoteStoreError("远程主机参数格式无效。")
        name = _text(host_input.name, "主机名称", max_length=80)
        group_name = _text(
            host_input.group_name, "分组名称", max_length=80)
        hostname = _normalize_hostname(host_input.hostname)
        port = _normalize_port(host_input.port)
        username = _text(host_input.username, "用户名", max_length=128)
        connection_type = _normalize_connection_type(
            getattr(host_input, "connection_type", "ssh"))
        auth_type = _normalize_auth_type(host_input.auth_type)
        private_key_path = str(host_input.private_key_path or "").strip()
        if len(private_key_path) > 1024:
            raise RemoteStoreError("私钥文件路径不能超过 1024 个字符。")
        if _CONTROL_CHARACTERS.search(private_key_path):
            raise RemoteStoreError("私钥文件路径包含非法控制字符。")
        note = str(host_input.note or "")
        if len(note) > 2000:
            raise RemoteStoreError("备注不能超过 2000 个字符。")
        if _CONTROL_CHARACTERS.search(note):
            raise RemoteStoreError("备注包含非法控制字符。")

        password_secret = ""
        private_key_secret = ""
        passphrase_secret = ""
        if existing is not None:
            password_secret = existing["password_secret"]
            private_key_secret = existing["private_key_secret"]
            passphrase_secret = existing["passphrase_secret"]

        if host_input.password is not None:
            password_secret = _protect_optional(
                self._protector, host_input.password)
        if host_input.private_key is not None:
            private_key_secret = _protect_optional(
                self._protector, host_input.private_key)
        if host_input.passphrase is not None:
            passphrase_secret = _protect_optional(
                self._protector, host_input.passphrase)

        if connection_type == "rdp":
            auth_type = "password"
            private_key_path = ""
            private_key_secret = ""
            passphrase_secret = ""
        elif auth_type == "password":
            private_key_path = ""
            private_key_secret = ""
            passphrase_secret = ""
        elif auth_type == "private_key":
            password_secret = ""
        else:
            private_key_path = ""
            password_secret = ""
            private_key_secret = ""
            passphrase_secret = ""

        if (
                connection_type == "ssh"
                and auth_type == "password"
                and not password_secret):
            raise RemoteStoreError("密码认证必须填写密码。")
        if connection_type == "ssh" and auth_type == "private_key":
            if not private_key_path and not private_key_secret:
                raise RemoteStoreError("私钥认证必须选择私钥文件或粘贴私钥内容。")

        return {
            "name": name,
            "group_name": group_name,
            "hostname": hostname,
            "port": port,
            "username": username,
            "auth_type": auth_type,
            "password_secret": password_secret,
            "private_key_path": private_key_path,
            "private_key_secret": private_key_secret,
            "passphrase_secret": passphrase_secret,
            "favorite": bool(host_input.favorite),
            "note": note,
            "connection_type": connection_type,
        }


class _DpapiProtector:
    @staticmethod
    def protect(value):
        return protect_secret(value)

    @staticmethod
    def unprotect(value):
        return unprotect_secret(value)
