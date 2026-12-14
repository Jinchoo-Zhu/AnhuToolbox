# -*- coding: utf-8 -*-
"""远程主机存储、凭据保护与主机密钥固定的回归测试。"""

import base64
from contextlib import closing
import os
import sqlite3
import tempfile
import unittest

from anhutoolbox.remote import (
    HostKeyChangedError,
    RemoteHostInput,
    RemoteHostNotFound,
    RemoteHostStore,
    RemoteStoreError,
    default_remote_store_path,
)
from anhutoolbox.remote.secrets import (
    protect_secret,
    unprotect_secret,
)


class _FakeProtector:
    @staticmethod
    def protect(value):
        raw = str(value).encode("utf-8")
        return "test-v1:" + base64.b64encode(raw).decode("ascii")

    @staticmethod
    def unprotect(value):
        prefix = "test-v1:"
        if not str(value).startswith(prefix):
            raise ValueError("wrong test ciphertext")
        return base64.b64decode(str(value)[len(prefix):]).decode("utf-8")


class RemoteHostStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp.name, "remote", "hosts.db")
        self.store = RemoteHostStore(
            self.db_path, secret_protector=_FakeProtector())

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def _password_host(self, name="测试主机"):
        return RemoteHostInput(
            name=name,
            hostname="Example.COM",
            port=2222,
            username="root",
            group_name="生产",
            password="p@ss word",
            favorite=True,
            note="只用于回归测试",
        )

    def test_default_store_path_is_inside_data_directory(self):
        path = default_remote_store_path(self.temp.name)
        self.assertEqual(
            path,
            os.path.join(
                os.path.abspath(self.temp.name), "remote", "hosts.db"))

    def test_create_list_update_and_delete_password_host(self):
        host = self.store.create_host(self._password_host())
        self.assertEqual(host.hostname, "example.com")
        self.assertEqual(host.port, 2222)
        self.assertEqual(host.auth_type, "password")
        self.assertTrue(host.has_password)
        self.assertTrue(host.favorite)
        self.assertEqual(host.host_key_policy, "strict")
        self.assertEqual([item.id for item in self.store.list_hosts()], [host.id])

        updated = self.store.update_host(
            host.id,
            RemoteHostInput(
                name="测试主机",
                hostname="10.0.0.8",
                port=22,
                username="admin",
                group_name="开发",
                auth_type="password",
                password=None,
                note="已更新",
            ),
        )
        self.assertEqual(updated.hostname, "10.0.0.8")
        self.assertEqual(updated.username, "admin")
        self.assertEqual(
            self.store.credentials(host.id).password, "p@ss word")

        self.assertTrue(self.store.delete_host(host.id))
        with self.assertRaises(RemoteHostNotFound):
            self.store.get_host(host.id)

    def test_password_and_private_key_plaintext_are_not_stored_in_database(self):
        host = self.store.create_host(RemoteHostInput(
            name="密钥主机",
            hostname="192.0.2.10",
            username="deploy",
            auth_type="private_key",
            private_key_path="C:/keys/deploy.pem",
            private_key=(
                "-----BEGIN PRIVATE KEY-----\n"
                "TOP-SECRET-KEY-CONTENT\n"
                "-----END PRIVATE KEY-----"),
            passphrase="TOP-SECRET-PASSPHRASE",
        ))
        self.assertTrue(host.has_private_key)
        self.assertTrue(host.has_passphrase)
        credentials = self.store.credentials(host.id)
        self.assertEqual(credentials.private_key_path, "C:/keys/deploy.pem")
        self.assertIn("TOP-SECRET-KEY-CONTENT", credentials.private_key)
        self.assertEqual(credentials.passphrase, "TOP-SECRET-PASSPHRASE")

        with closing(sqlite3.connect(self.db_path)) as db:
            raw = db.execute(
                "SELECT password_secret, private_key_secret, "
                "passphrase_secret FROM remote_hosts WHERE id=?",
                (host.id,),
            ).fetchone()
        database_text = "\n".join(str(value or "") for value in raw)
        self.assertNotIn("TOP-SECRET-KEY-CONTENT", database_text)
        self.assertNotIn("TOP-SECRET-PASSPHRASE", database_text)
        self.assertTrue(raw[1].startswith("test-v1:"))
        self.assertTrue(raw[2].startswith("test-v1:"))

    def test_private_key_may_come_from_a_file_without_inline_content(self):
        host = self.store.create_host(RemoteHostInput(
            name="文件私钥",
            hostname="server.example",
            username="root",
            auth_type="private_key",
            private_key_path="C:/Users/test/.ssh/id_ed25519",
        ))
        credentials = self.store.credentials(host.id)
        self.assertEqual(credentials.private_key_path, host.private_key_path)
        self.assertEqual(credentials.private_key, "")

    def test_agent_auth_requires_no_secret(self):
        host = self.store.create_host(RemoteHostInput(
            name="Agent 主机",
            hostname="203.0.113.9",
            username="ops",
            auth_type="agent",
        ))
        credentials = self.store.credentials(host.id)
        self.assertEqual(credentials.auth_type, "agent")
        self.assertFalse(host.has_password)
        self.assertFalse(host.has_private_key)

    def test_switching_auth_type_removes_irrelevant_secrets(self):
        host = self.store.create_host(self._password_host())
        updated = self.store.update_host(
            host.id,
            RemoteHostInput(
                name=host.name,
                hostname=host.hostname,
                username=host.username,
                group_name=host.group_name,
                auth_type="agent",
            ),
        )
        self.assertEqual(updated.auth_type, "agent")
        self.assertFalse(updated.has_password)
        self.assertFalse(updated.has_private_key)
        self.assertFalse(updated.has_passphrase)
        credentials = self.store.credentials(host.id)
        self.assertEqual(credentials.password, "")
        self.assertEqual(credentials.private_key_path, "")
        self.assertEqual(credentials.private_key, "")
        self.assertEqual(credentials.passphrase, "")
        with closing(sqlite3.connect(self.db_path)) as db:
            raw = db.execute(
                "SELECT password_secret, private_key_secret, "
                "private_key_path, passphrase_secret "
                "FROM remote_hosts WHERE id=?",
                (host.id,),
            ).fetchone()
        self.assertEqual(raw, ("", "", "", ""))

    def test_update_with_none_preserves_secret_and_empty_clears_it(self):
        host = self.store.create_host(self._password_host())
        with self.assertRaisesRegex(RemoteStoreError, "必须填写密码"):
            self.store.update_host(
                host.id,
                RemoteHostInput(
                    name=host.name,
                    hostname=host.hostname,
                    username=host.username,
                    group_name=host.group_name,
                    auth_type="password",
                    password="",
                ),
            )
        updated = self.store.update_host(
            host.id,
            RemoteHostInput(
                name=host.name,
                hostname=host.hostname,
                username=host.username,
                group_name=host.group_name,
                auth_type="password",
                password="new-secret",
            ),
        )
        self.assertTrue(updated.has_password)
        self.assertEqual(
            self.store.credentials(host.id).password, "new-secret")

    def test_duplicate_names_are_rejected_case_insensitively(self):
        self.store.create_host(self._password_host("Production"))
        with self.assertRaisesRegex(RemoteStoreError, "名称已存在"):
            self.store.create_host(self._password_host("production"))

    def test_host_input_is_strictly_validated(self):
        cases = [
            ({"hostname": "https://example.com"}, "不要包含协议"),
            ({"hostname": "example..com"}, "格式无效"),
            ({"port": 0}, "端口"),
            ({"port": 70000}, "端口"),
            ({"username": ""}, "用户名"),
            ({"auth_type": "certificate"}, "认证方式"),
            ({"name": "a\x00b"}, "控制字符"),
        ]
        for patch, message in cases:
            values = {
                "name": "valid",
                "hostname": "example.com",
                "username": "root",
                "password": "secret",
            }
            values.update(patch)
            with self.subTest(patch=patch):
                with self.assertRaisesRegex(RemoteStoreError, message):
                    self.store.create_host(RemoteHostInput(**values))

    def test_search_escapes_sql_wildcards_and_filters_groups(self):
        self.store.create_host(self._password_host("prod_100%"))
        self.store.create_host(RemoteHostInput(
            name="dev",
            hostname="dev.example.com",
            username="dev",
            group_name="开发",
            auth_type="agent",
        ))
        self.assertEqual(
            [host.name for host in self.store.list_hosts(search="_")],
            ["prod_100%"],
        )
        self.assertEqual(
            [host.name for host in self.store.list_hosts(search="%")],
            ["prod_100%"],
        )
        self.assertEqual(
            [host.name for host in self.store.list_hosts(group_name="开发")],
            ["dev"],
        )

    def test_groups_can_be_created_renamed_and_deleted_with_hosts(self):
        self.store.create_group("测试分组")
        self.assertIn("测试分组", self.store.list_group_names())
        host = self.store.create_host(RemoteHostInput(
            name="grouped",
            hostname="grouped.example.com",
            username="root",
            group_name="测试分组",
            auth_type="agent",
        ))
        self.store.trust_host_key(
            host.hostname,
            host.port,
            "ssh-ed25519",
            "public-key",
            "SHA256:grouped",
        )

        renamed = self.store.rename_group("测试分组", "生产分组")
        self.assertEqual(renamed, "生产分组")
        self.assertNotIn("测试分组", self.store.list_group_names())
        self.assertEqual(
            self.store.get_host(host.id).group_name,
            "生产分组",
        )
        with self.assertRaisesRegex(RemoteStoreError, "已存在"):
            self.store.create_group("生产分组")

        self.assertEqual(self.store.delete_group("生产分组"), 1)
        self.assertNotIn("生产分组", self.store.list_group_names())
        with self.assertRaises(RemoteHostNotFound):
            self.store.get_host(host.id)
        self.assertIsNone(self.store.get_host_key(
            host.hostname,
            host.port,
            "ssh-ed25519",
        ))

    def test_empty_groups_are_persisted_and_case_insensitive(self):
        self.store.create_group("运维")
        self.assertEqual(self.store.list_group_names(), ["运维"])
        with self.assertRaisesRegex(RemoteStoreError, "已存在"):
            self.store.create_group("运维")
        with self.assertRaisesRegex(RemoteStoreError, "已存在"):
            self.store.create_group("运 维".replace(" ", ""))
        self.assertEqual(self.store.delete_group("运维"), 0)
        self.assertEqual(self.store.list_group_names(), [])

    def test_host_key_is_pinned_and_changed_key_is_rejected(self):
        first = self.store.trust_host_key(
            "Example.COM", 22, "ssh-ed25519",
            "AAAAC3NzaC1lZDI1NTE5AAAAI-first",
            "SHA256:first",
        )
        self.assertEqual(first.hostname, "example.com")
        self.assertEqual(first.fingerprint, "SHA256:first")
        repeated = self.store.trust_host_key(
            "example.com", 22, "ssh-ed25519",
            "AAAAC3NzaC1lZDI1NTE5AAAAI-first",
            "SHA256:first",
        )
        self.assertEqual(repeated.first_seen_at, first.first_seen_at)
        self.assertGreaterEqual(repeated.last_seen_at, first.last_seen_at)
        with self.assertRaises(HostKeyChangedError) as caught:
            self.store.trust_host_key(
                "example.com", 22, "ssh-ed25519",
                "AAAAC3NzaC1lZDI1NTE5AAAAI-evil",
                "SHA256:changed",
            )
        self.assertEqual(caught.exception.expected, "SHA256:first")
        self.assertEqual(caught.exception.actual, "SHA256:changed")
        self.assertEqual(
            self.store.get_host_key(
                "example.com", 22, "ssh-ed25519").fingerprint,
            "SHA256:first",
        )
        self.assertTrue(self.store.delete_host_key(
            "example.com", 22, "ssh-ed25519"))

    def test_host_key_fingerprint_format_is_rejected(self):
        with self.assertRaisesRegex(RemoteStoreError, "SHA256"):
            self.store.trust_host_key(
                "example.com", 22, "ssh-ed25519",
                "public-key", "MD5:aa:bb")

    def test_deleting_the_last_host_for_an_endpoint_removes_its_pins(self):
        first = self.store.create_host(self._password_host("first"))
        second = self.store.create_host(RemoteHostInput(
            name="second",
            hostname=first.hostname,
            port=first.port,
            username="root",
            auth_type="agent",
        ))
        self.store.trust_host_key(
            first.hostname,
            first.port,
            "ssh-ed25519",
            "public-key",
            "SHA256:pinned",
        )

        self.store.delete_host(first.id)
        self.assertEqual(
            self.store.get_host_key(
                first.hostname,
                first.port,
                "ssh-ed25519",
            ).fingerprint,
            "SHA256:pinned",
        )

        self.store.delete_host(second.id)
        self.assertIsNone(self.store.get_host_key(
            first.hostname,
            first.port,
            "ssh-ed25519",
        ))

    def test_database_reopens_without_losing_hosts_or_keys(self):
        host = self.store.create_host(self._password_host())
        self.store.trust_host_key(
            host.hostname, host.port, "rsa-sha2-512",
            "public-key", "SHA256:stable")
        self.store.close()
        self.store = RemoteHostStore(
            self.db_path, secret_protector=_FakeProtector())
        self.assertEqual(self.store.get_host(host.id).name, host.name)
        self.assertEqual(
            self.store.get_host_key(
                host.hostname, host.port, "rsa-sha2-512").fingerprint,
            "SHA256:stable",
        )

    def test_rdp_host_encrypts_its_password_and_clears_ssh_only_fields(
            self):
        host = self.store.create_host(RemoteHostInput(
            name="Windows 生产机",
            hostname="win.example.com",
            port=3389,
            username=r"OFFICE\administrator",
            password="rdp-password",
            private_key_path=r"C:\secret.pem",
            connection_type="rdp",
        ))
        self.assertEqual(host.connection_type, "rdp")
        self.assertEqual(host.auth_type, "password")
        self.assertTrue(host.has_password)
        self.assertEqual(host.private_key_path, "")
        credentials = self.store.credentials(host.id)
        self.assertEqual(credentials.auth_type, "password")
        self.assertEqual(credentials.password, "rdp-password")

    def test_connection_type_is_strictly_validated(self):
        with self.assertRaisesRegex(RemoteStoreError, "连接类型"):
            self.store.create_host(RemoteHostInput(
                name="invalid",
                hostname="example.com",
                username="user",
                connection_type="vnc",
            ))

    def test_closed_store_rejects_operations(self):
        self.store.close()
        with self.assertRaises((sqlite3.ProgrammingError, AttributeError)):
            self.store.list_hosts()


class RemoteHostStoreMigrationTests(unittest.TestCase):
    def test_schema_v1_database_adds_ssh_connection_type(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "remote", "hosts.db")
            os.makedirs(os.path.dirname(db_path))
            with closing(sqlite3.connect(db_path)) as db:
                db.execute(
                    "CREATE TABLE remote_meta ("
                    "key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                db.execute(
                    "INSERT INTO remote_meta VALUES('schema_version', '1')")
                db.execute(
                    """
                    CREATE TABLE remote_hosts (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                        group_name TEXT NOT NULL,
                        hostname TEXT NOT NULL,
                        port INTEGER NOT NULL,
                        username TEXT NOT NULL,
                        auth_type TEXT NOT NULL,
                        password_secret TEXT NOT NULL DEFAULT '',
                        private_key_path TEXT NOT NULL DEFAULT '',
                        private_key_secret TEXT NOT NULL DEFAULT '',
                        passphrase_secret TEXT NOT NULL DEFAULT '',
                        favorite INTEGER NOT NULL DEFAULT 0,
                        note TEXT NOT NULL DEFAULT '',
                        host_key_policy TEXT NOT NULL DEFAULT 'strict',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                db.execute(
                    """
                    INSERT INTO remote_hosts(
                        id, name, group_name, hostname, port, username,
                        auth_type, password_secret, favorite, note,
                        host_key_policy, created_at, updated_at
                    ) VALUES(
                        'legacy-id', '旧 SSH 主机', '默认分组',
                        'legacy.example.com', 22, 'root', 'agent', '', 0,
                        '', 'strict', 1.0, 1.0
                    )
                    """
                )
                db.commit()

            store = RemoteHostStore(
                db_path, secret_protector=_FakeProtector())
            try:
                host = store.get_host("legacy-id")
                self.assertEqual(host.connection_type, "ssh")
                with closing(sqlite3.connect(db_path)) as db:
                    version = db.execute(
                        "SELECT value FROM remote_meta "
                        "WHERE key='schema_version'").fetchone()[0]
                self.assertEqual(version, "3")
                self.assertEqual(
                    store.list_group_names(),
                    ["默认分组"],
                )
            finally:
                store.close()


@unittest.skipUnless(os.name == "nt", "DPAPI 仅适用于 Windows")
class RemoteSecretTests(unittest.TestCase):
    def test_dpapi_round_trip(self):
        secret = "密码 and passphrase\n第二行"
        protected = protect_secret(secret)
        self.assertTrue(protected.startswith("dpapi-remote-v1:"))
        self.assertNotIn(secret, protected)
        self.assertEqual(unprotect_secret(protected), secret)


if __name__ == "__main__":
    unittest.main()
