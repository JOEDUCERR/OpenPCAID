"""
Tests for pcaid.checks using canned command output. The real checks are run
on Linux by test_a_check_runs_for_real below; Windows and macOS parsers are
pinned down here so a wrong column cannot slip through unnoticed.

Run from the project root:
    python -m unittest discover -s tests -v
"""
import io
import platform
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pcaid import checks
from pcaid.toolbox import ToolContext


DF_OUTPUT = """Filesystem      Size  Used Avail Use% Mounted on
/dev/sda2       234G  180G   42G  82% /
/dev/sda1       511M  6.1M  505M   2% /boot/efi
tmpfs           3.9G   12M  3.9G   1% /run
"""

PS_OUTPUT = """ 120000 firefox
  80000 chrome
  40000 firefox
  30000 python3
"""

TASKLIST_OUTPUT = '''"chrome.exe","1234","Console","1","250,000 K"
"explorer.exe","2345","Console","1","80,000 K"
'''


class CommandSafetyTests(unittest.TestCase):
    def test_shell_true_is_refused(self):
        ok, out, err = checks._run(["echo", "hi"], shell=True)
        self.assertFalse(ok)
        self.assertIn("without a shell", err)

    def test_run_never_uses_a_shell_and_closes_stdin(self):
        completed = mock.Mock(returncode=0, stdout="ok", stderr="")
        with mock.patch("pcaid.checks.subprocess.run", return_value=completed) as run:
            self.assertEqual(checks._run(["echo", "hi"]), (True, "ok", ""))
        kwargs = run.call_args.kwargs
        self.assertFalse(kwargs["shell"])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertTrue(kwargs["close_fds"])


class ParserTests(unittest.TestCase):
    def test_df(self):
        rows = checks.parse_df(DF_OUTPUT)
        self.assertEqual(rows[0], ("/", "234G", "180G", "42G", "82%"))
        self.assertEqual(len(rows), 3)

    def test_ps_rss(self):
        entries = checks.parse_ps_rss(PS_OUTPUT)
        self.assertEqual(entries[0], ("firefox", 120000))
        self.assertEqual(len(entries), 4)

    def test_tasklist_csv(self):
        entries = checks.parse_tasklist_csv(TASKLIST_OUTPUT)
        self.assertEqual(entries[0], ("chrome.exe", 250000))
        self.assertEqual(len(entries), 2)

    def test_programs_are_grouped_and_ranked(self):
        ranked = checks.group_programs(checks.parse_ps_rss(PS_OUTPUT))
        self.assertEqual(ranked[0], ("firefox", 160000))
        self.assertEqual(ranked[1], ("chrome", 80000))

    def test_meminfo(self):
        values = checks.parse_meminfo("MemTotal:       16384000 kB\nMemAvailable:    8192000 kB\n")
        self.assertEqual(values["MemTotal"], 16384000)
        self.assertEqual(values["MemAvailable"], 8192000)

    def test_duration(self):
        self.assertEqual(checks.format_duration(0), "0 minutes")
        self.assertEqual(checks.format_duration(3661), "1 hour, 1 minute")
        self.assertEqual(checks.format_duration(90061), "1 day, 1 hour, 1 minute")


class DiskTests(unittest.TestCase):
    def test_linux_disk_output(self):
        with mock.patch("pcaid.checks._run", return_value=(True, DF_OUTPUT, "")):
            text = checks.check_disk_space("Linux")
        self.assertIn("Mount point | Size", text)
        self.assertIn("/ | 234G | 180G | 42G | 82%", text)

    def test_df_failure_is_explained(self):
        with mock.patch("pcaid.checks._run", return_value=(False, "", "df: not found")):
            text = checks.check_disk_space("Darwin")
        self.assertIn("Could not read disk space", text)


class MemoryTests(unittest.TestCase):
    def test_linux_memory(self):
        with mock.patch("pcaid.checks._read", side_effect=lambda path: {
                "/proc/meminfo": "MemTotal: 16384000 kB\nMemAvailable: 8192000 kB\n",
                "/proc/loadavg": "0.42 0.55 0.61 1/100 123\n",
        }.get(path)), \
                mock.patch("pcaid.checks._run", return_value=(True, PS_OUTPUT, "")):
            text = checks.check_memory_and_programs("Linux")
        self.assertIn("RAM: 15.6 GB total, 7.8 GB available", text)
        self.assertIn("load average", text)
        self.assertIn("1. firefox", text)

    def test_unreadable_memory_is_not_a_crash(self):
        with mock.patch("pcaid.checks._read", return_value=None), \
                mock.patch("pcaid.checks._run", return_value=(False, "", "no ps")):
            text = checks.check_memory_and_programs("Linux")
        self.assertIn("could not be read", text)
        self.assertIn("not available", text)


class StartupTests(unittest.TestCase):
    def test_desktop_names(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "one.desktop").write_text("[Desktop Entry]\nName=Backup Tool\n",
                                                   encoding="utf-8")
            Path(folder, "two.desktop").write_text("[Desktop Entry]\nExec=x\n",
                                                   encoding="utf-8")
            names = checks._desktop_names(Path(folder))
        self.assertEqual(names, ["Backup Tool", "two"])

    def test_linux_startup_uses_both_folders(self):
        with mock.patch("pcaid.checks._desktop_names",
                        side_effect=[["System App"], ["User App"]]):
            text = checks.check_startup_programs("Linux")
        self.assertIn("System App", text)
        self.assertIn("User App", text)


class ErrorLogTests(unittest.TestCase):
    def test_hours_are_clamped(self):
        with mock.patch("pcaid.checks._run", return_value=(True, "", "")) as run:
            checks.check_recent_errors("Linux", hours=500)
        command = run.call_args[0][0]
        self.assertIn("-72h", command)

    def test_linux_error_lines(self):
        output = "\n".join(f"line {number}" for number in range(40))
        with mock.patch("pcaid.checks._run", return_value=(True, output, "")):
            text = checks.check_recent_errors("Linux", hours=6)
        self.assertIn("line 39", text)
        self.assertNotIn("line 0\n", text)
        self.assertIn("last 6 hours", text)

    def test_permission_problem_is_explained(self):
        with mock.patch("pcaid.checks._run",
                        return_value=(False, "", "No journal files were found.")):
            text = checks.check_recent_errors("Linux", hours=24)
        self.assertIn("Could not read the system journal", text)
        self.assertIn("may be hidden", text)

    def test_macos_looks_back_at_most_six_hours(self):
        with mock.patch("pcaid.checks._run", return_value=(True, "error line", "")) as run:
            checks.check_recent_errors("Darwin", hours=48)
        self.assertIn("6h", run.call_args[0][0])

    def test_windows_uses_the_event_log(self):
        with mock.patch("pcaid.checks._run",
                        return_value=(True, "2026-01-01 10:00 [Driver] failed", "")) as run:
            text = checks.check_recent_errors("Windows", hours=12)
        self.assertIn("Get-WinEvent", run.call_args[0][0][-1])
        self.assertIn("Driver", text)


class NetworkTests(unittest.TestCase):
    def test_all_good(self):
        class Connection:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with mock.patch("pcaid.checks.socket.create_connection", return_value=Connection()), \
                mock.patch("pcaid.checks.socket.getaddrinfo", return_value=[1]), \
                mock.patch("pcaid.checks.proxy_configured", return_value=False):
            text = checks.check_network(timeout=0.1)
        self.assertIn("Connect by numeric address", text)
        self.assertIn("Internet works", text)
        self.assertIn("Proxy configured", text)

    def test_dns_only_problem(self):
        import socket as real_socket

        class Connection:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with mock.patch("pcaid.checks.socket.create_connection", return_value=Connection()), \
                mock.patch("pcaid.checks.socket.getaddrinfo",
                           side_effect=real_socket.gaierror("no dns")), \
                mock.patch("pcaid.checks.proxy_configured", return_value=False):
            text = checks.check_network(timeout=0.1)
        self.assertIn("DNS does not", text)


class UptimeTests(unittest.TestCase):
    def test_linux_uptime(self):
        with mock.patch("pcaid.checks._read",
                        side_effect=lambda path: "90061.5 100.0\n"
                        if path == "/proc/uptime" else None), \
                mock.patch("pcaid.checks.os.path.exists", return_value=False):
            text = checks.check_uptime_and_reboot("Linux")
        self.assertIn("1 day, 1 hour, 1 minute", text)
        self.assertIn("Restart pending: no", text)

    def test_linux_reboot_marker(self):
        with mock.patch("pcaid.checks._read", return_value="100.0 1.0"), \
                mock.patch("pcaid.checks.os.path.exists", return_value=True):
            text = checks.check_uptime_and_reboot("Linux")
        self.assertIn("Restart pending: yes", text)

    def test_macos_boottime(self):
        with mock.patch("pcaid.checks._run",
                        return_value=(True, "{ sec = 1000000000, usec = 0 }", "")):
            with mock.patch("time.time", return_value=1000003600):
                text = checks.check_uptime_and_reboot("Darwin")
        self.assertIn("1 hour, 0 minutes", text)
        self.assertIn("unknown", text)


class AskUserTests(unittest.TestCase):
    def test_answer_is_returned_to_the_model(self):
        context = ToolContext(family="Linux", asker=lambda question, options: options[1])
        text = checks.ask_user({"question": "Which?", "options": ["one", "two"]}, context)
        self.assertIn("two", text)

    def test_no_asker_is_an_error(self):
        context = ToolContext(family="Linux", asker=None)
        with self.assertRaisesRegex(RuntimeError, "no interactive user"):
            checks.ask_user({"question": "Which?", "options": ["one", "two"]}, context)


class ToolListTests(unittest.TestCase):
    def test_read_tools_have_names_and_specs(self):
        tools = checks.build_read_tools("Linux")
        names = [tool.name for tool in tools]
        self.assertEqual(names, [
            "check_disk_space", "check_memory_and_programs", "check_startup_programs",
            "check_recent_errors", "check_network", "check_uptime_and_reboot", "ask_user",
        ])
        ask = next(tool for tool in tools if tool.name == "ask_user")
        self.assertEqual(ask.parameters["properties"]["options"]["minItems"], 2)
        self.assertEqual(ask.parameters["properties"]["options"]["maxItems"], 4)

    def test_a_check_runs_for_real_on_this_machine(self):
        # Not canned: this exercises the real command on whatever OS runs the tests.
        if platform.system() not in ("Linux", "Darwin"):
            self.skipTest("Windows has its own API path; covered on the Windows test machine")
        text = checks.check_disk_space(platform.system())
        self.assertTrue(text)
        self.assertNotIn("Traceback", text)


if __name__ == "__main__":
    unittest.main()
