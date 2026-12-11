# -*- coding: utf-8 -*-
"""Windows Remote Desktop launch profile tests."""

from types import SimpleNamespace
import os
import tempfile
import unittest

from anhutoolbox.remote.rdp import (
    RemoteDesktopLauncher,
    RemoteDesktopLaunchError,
    build_rdp_profile,
)
from anhutoolbox.remote.secrets import (
    unprotect_windows_credential_password,
)


class RemoteDesktopTests(unittest.TestCase):
    def _host(self, **overrides):
        values = {
            "hostname": "rdp.example.com",
            "port": 3389,
            "username": r"OFFICE\administrator",
            "connection_type": "rdp",
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_profile_omits_the_default_port_and_requests_credentials(self):
        profile = build_rdp_profile(self._host())
        self.assertIn("full address:s:rdp.example.com\r\n", profile)
        self.assertNotIn("rdp.example.com:3389", profile)
        self.assertIn(r"username:s:OFFICE\administrator", profile)
        self.assertIn("prompt for credentials:i:1", profile)
        self.assertNotIn("password 51:", profile)

    def test_profile_embeds_a_dpapi_password_and_disables_the_prompt(self):
        profile = build_rdp_profile(
            self._host(), password="rdp-secret")
        self.assertIn("prompt for credentials:i:0", profile)
        self.assertIn("password 51:b:", profile)
        self.assertNotIn("rdp-secret", profile)
        encoded = next(
            line.split("password 51:b:", 1)[1]
            for line in profile.splitlines()
            if line.startswith("password 51:b:")
        )
        self.assertEqual(
            unprotect_windows_credential_password(bytes.fromhex(encoded)),
            "rdp-secret",
        )

    def test_ipv6_profile_wraps_the_address(self):
        profile = build_rdp_profile(
            self._host(hostname="2001:db8::8", port=3390))
        self.assertIn("full address:s:[2001:db8::8]:3390", profile)

    def test_profile_rejects_non_rdp_hosts_and_line_breaks(self):
        with self.assertRaisesRegex(
                RemoteDesktopLaunchError, "不是 Windows"):
            build_rdp_profile(self._host(connection_type="ssh"))
        with self.assertRaisesRegex(RemoteDesktopLaunchError, "换行"):
            build_rdp_profile(self._host(username="user\r\ncommand"))

    def test_launcher_writes_a_temporary_utf16_profile_and_starts_mstsc(self):
        calls = []
        with tempfile.TemporaryDirectory() as temp_dir:
            program = os.path.join(temp_dir, "mstsc.exe")
            with open(program, "wb") as stream:
                stream.write(b"fake")
            launcher = RemoteDesktopLauncher(
                program=program,
                process_launcher=lambda path, args: calls.append(
                    (path, tuple(args))) or True,
                temporary_root=os.path.join(temp_dir, "profiles"),
                cleanup_delay_ms=600_000,
            )
            profile_path = launcher.launch(self._host())
            self.assertTrue(os.path.isfile(profile_path))
            self.assertEqual(calls, [(program, (profile_path,))])
            with open(profile_path, "rb") as stream:
                raw = stream.read()
            self.assertTrue(raw.startswith(b"\xff\xfe"))
            self.assertIn(
                "rdp.example.com\r\n".encode("utf-16-le"), raw)

    def test_launcher_fails_closed_when_mstsc_is_missing(self):
        launcher = RemoteDesktopLauncher(
            program=os.path.join(
                tempfile.gettempdir(), "missing-anhu-mstsc.exe"),
            process_launcher=lambda _path, _args: True,
        )
        with self.assertRaisesRegex(
                RemoteDesktopLaunchError, "mstsc.exe"):
            launcher.launch(self._host())

    def test_writer_cleans_up_the_profile_when_startup_fails(self):
        calls = []
        with tempfile.TemporaryDirectory() as temp_dir:
            program = os.path.join(temp_dir, "mstsc.exe")
            with open(program, "wb") as stream:
                stream.write(b"fake")

            def failed_launch(path, args):
                calls.append((path, args))
                return False

            launcher = RemoteDesktopLauncher(
                program=program,
                process_launcher=failed_launch,
                temporary_root=os.path.join(temp_dir, "profiles"),
            )
            with self.assertRaisesRegex(
                    RemoteDesktopLaunchError, "启动失败"):
                launcher.launch(self._host())
            self.assertTrue(calls)
            self.assertFalse(os.path.exists(calls[0][1][0]))


if __name__ == "__main__":
    unittest.main()
