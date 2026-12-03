"""Tests for privacy.sanitize and the session log."""

import getpass
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pcaid.logbook import LogBook
from pcaid.privacy import sanitize, sanitize_structured


class SanitizeTests(unittest.TestCase):
    def test_home_directory_is_removed(self):
        self.assertNotIn("/home/", sanitize("file is in /home/someone/Downloads/x.log"))

    def test_ipv4_and_mac_are_removed(self):
        text = sanitize("server 192.168.1.20 mac 00:1A:2B:3C:4D:5E")
        self.assertNotIn("192.168.1.20", text)
        self.assertNotIn("00:1A:2B:3C:4D:5E", text)
        self.assertIn("[address]", text)
        self.assertIn("[mac]", text)

    def test_versions_are_not_mistaken_for_ip_addresses(self):
        self.assertIn("10.0.26200", sanitize("Windows 10.0.26200"))

    def test_user_and_host_names_are_removed(self):
        with mock.patch("pcaid.privacy.getpass.getuser", return_value="alice-user"), \
                mock.patch("pcaid.privacy.socket.gethostname", return_value="alice-laptop"), \
                mock.patch("pcaid.privacy.socket.getfqdn", return_value="alice-laptop.lan"):
            text = sanitize("user alice-user on alice-laptop ran it")
        self.assertNotIn("alice-user", text)
        self.assertNotIn("alice-laptop", text)

    def test_common_os_names_are_not_treated_as_host_names(self):
        with mock.patch("pcaid.privacy.socket.gethostname", return_value="ubuntu"), \
                mock.patch("pcaid.privacy.socket.getfqdn", return_value="ubuntu"):
            text = sanitize("Ubuntu 24.04.4 LTS is running")
        self.assertIn("Ubuntu 24.04.4 LTS", text)

    def test_version_numbers_after_a_version_word_are_kept(self):
        self.assertIn("Python 3.12.3.1", sanitize("Python 3.12.3.1 was used"))
        self.assertIn("1.2.3.4", sanitize("build 1.2.3.4"))

    def test_root_home_paths_are_removed(self):
        text = sanitize("config is /root/.config/app and /var/root/Library/x")
        self.assertNotIn("/root/.config", text)
        self.assertNotIn("/var/root", text)

    def test_extra_private_values(self):
        self.assertNotIn("MySecretDevice", sanitize("device MySecretDevice", ["MySecretDevice"]))

    def test_windows_and_unc_paths_are_removed(self):
        text = sanitize(r"open C:\Users\Alice\Desktop\report.txt and \\office\share\team")
        self.assertNotIn("Alice", text)
        self.assertNotIn("report.txt", text)
        self.assertNotIn("office", text)
        self.assertIn("[home]", text)
        self.assertIn("[unc]", text)

    def test_ipv6_and_email_are_removed(self):
        text = sanitize("host fe80::1 and 2001:db8:0:0:0:0:2:1 mail bob@example.com")
        self.assertNotIn("fe80::1", text)
        self.assertNotIn("2001:db8", text)
        self.assertNotIn("bob@example.com", text)
        self.assertIn("[address]", text)
        self.assertIn("[email]", text)

    def test_clock_times_are_not_mistaken_for_ipv6(self):
        self.assertIn("12:30:45", sanitize("the log line was 12:30:45"))

    def test_secrets_are_removed_but_the_key_name_stays(self):
        text = sanitize("api_key=sk-abc123 password: hunter2 Authorization: Bearer abc.def")
        self.assertNotIn("sk-abc123", text)
        self.assertNotIn("hunter2", text)
        self.assertNotIn("abc.def", text)
        self.assertIn("api_key=[secret]", text)

    def test_structured_diagnostics_keep_their_shape(self):
        value = {"tool": "check", "paths": ["/home/alice/x", "ok"],
                 "token": "api_key=abc"}
        cleaned = sanitize_structured(value)
        self.assertIsInstance(cleaned, dict)
        self.assertEqual(len(cleaned["paths"]), 2)
        self.assertNotIn("alice", cleaned["paths"][0])

    def test_empty_text(self):
        self.assertEqual(sanitize(""), "")


class LogBookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = LogBook(self.tmp.name)
        self.addCleanup(self.log.close)

    def test_files_are_created_and_written(self):
        self.assertTrue(self.log.enabled)
        self.log.event("tool_start", tool="check_disk_space", arguments={"path": "/home/x"})
        self.log.close()
        text = Path(self.log.path).read_text(encoding="utf-8")
        self.assertIn("tool_start", text)
        self.assertIn("check_disk_space", text)
        self.assertNotIn("/home/x", text)  # sanitized
        self.assertIn("tool_start", Path(self.log.json_path).read_text(encoding="utf-8"))

    def test_log_files_are_private_and_content_is_not_written_in_full(self):
        self.log.event("question", prompt="secret prompt " * 100,
                       output="raw tool output " * 100)
        self.log.close()
        text = Path(self.log.path).read_text(encoding="utf-8")
        self.assertIn("chars omitted", text)
        self.assertNotIn("secret prompt", text)
        self.assertNotIn("raw tool output", text)
        if hasattr(os, "stat"):
            mode = Path(self.log.path).stat().st_mode & 0o777
            self.assertEqual(mode & 0o077, 0)

    def test_old_logs_are_removed_but_other_files_are_kept(self):
        old = Path(self.tmp.name) / "session-20000101-000000-1.log"
        old_json = Path(self.tmp.name) / "session-20000101-000000-1.jsonl"
        keep = Path(self.tmp.name) / "notes.txt"
        old.write_text("old", encoding="utf-8")
        old_json.write_text("{}", encoding="utf-8")
        keep.write_text("keep", encoding="utf-8")
        os.utime(old, (0, 0))
        os.utime(old_json, (0, 0))
        log = LogBook(self.tmp.name, retention_days=1)
        log.close()
        self.assertFalse(old.exists())
        self.assertFalse(old_json.exists())
        self.assertTrue(keep.exists())

    def test_disabled_log_does_nothing(self):
        log = LogBook(self.tmp.name, enabled=False)
        log.event("x", y=1)
        self.assertFalse(log.enabled)
        self.assertIsNone(log.path)
        log.close()

    def test_unwritable_folder_disables_quietly(self):
        log = LogBook("/proc/definitely-not-writable", enabled=True)
        self.assertFalse(log.enabled)
        log.event("x")
        log.close()

    def test_failure_on_the_second_file_closes_the_first(self):
        opened = []
        real_open = open

        def flaky_open(*args, **kwargs):
            handle = real_open(*args, **kwargs)
            opened.append(handle)
            if len(opened) == 2:
                handle.close()
                raise OSError("disk full")
            return handle

        with mock.patch("builtins.open", side_effect=flaky_open):
            log = LogBook(self.tmp.name)
        self.assertFalse(log.enabled)
        self.assertEqual(len(opened), 2)
        self.assertTrue(all(handle.closed for handle in opened))


if __name__ == "__main__":
    unittest.main()
