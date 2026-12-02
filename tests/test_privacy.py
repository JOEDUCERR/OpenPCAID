"""Tests for privacy.sanitize and the session log."""

import getpass
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pcaid.logbook import LogBook
from pcaid.privacy import sanitize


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
        user = getpass.getuser()
        host = socket.gethostname()
        text = sanitize(f"user {user} on {host} ran it")
        if len(user) >= 3:
            self.assertNotIn(user, text)
        if len(host) >= 3:
            self.assertNotIn(host, text)

    def test_extra_private_values(self):
        self.assertNotIn("MySecretDevice", sanitize("device MySecretDevice", ["MySecretDevice"]))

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
