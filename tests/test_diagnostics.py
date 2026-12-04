"""Tests for the Phase 2 diagnostic registry, parsers and collectors."""
import os
import platform
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pcaid import diagnostics
from pcaid.diagnostics import (DiagnosticError, PermissionDiagnostic, UnsupportedDiagnostic,
                               collect_battery_power, collect_cpu_performance,
                               collect_network_layers, collect_printer_status,
                               collect_storage_health, collect_system_services,
                               collect_thermal_status, make_result, parse_df_kb,
                               parse_df_inodes, parse_ip_brief_addr, parse_lpstat_printers,
                               parse_mounts_linux, parse_proc_stat, parse_ps_pcpu,
                               parse_resolv_conf, parse_systemctl_failed, parse_thermal_zone)
from pcaid.toolbox import Tool, ToolContext, Toolbox
from pcaid.permissions import PermissionManager


class ParserTests(unittest.TestCase):
    def test_proc_stat_and_delta(self):
        before = parse_proc_stat("cpu0 100 0 100 800 0 0 0 0\ncpu1 50 0 50 900 0 0 0 0\n")
        after = parse_proc_stat("cpu0 120 0 100 880 0 0 0 0\ncpu1 100 0 50 950 0 0 0 0\n")
        self.assertEqual([core["name"] for core in before["cores"]], ["cpu0", "cpu1"])
        overall, per_core = diagnostics._cpu_delta(before, after)
        self.assertIsNotNone(overall)
        self.assertEqual(len(per_core), 2)

    def test_ps_pcpu_and_grouping(self):
        entries = parse_ps_pcpu(" 12.5 firefox\n 3.0 /usr/bin/firefox\n 1.0 bash\n")
        grouped = diagnostics.group_cpu_processes(entries)
        self.assertEqual(grouped[0]["name"], "firefox")
        self.assertAlmostEqual(grouped[0]["percent"], 15.5)

    def test_df_kb_and_inodes(self):
        rows = parse_df_kb("Filesystem 1024-blocks Used Available Capacity Mounted on\n"
                           "/dev/sda2 1000 600 400 60% /\n")
        self.assertEqual(rows[0]["total_bytes"], 1024 * 1000)
        self.assertEqual(rows[0]["use_percent"], 60.0)
        inodes = parse_df_inodes("Filesystem Inodes IUsed IFree IUse% Mounted on\n"
                                 "/dev/sda2 100 60 40 60% /\n")
        self.assertEqual(inodes["/"]["inodes_use_percent"], 60.0)

    def test_mounts_linux(self):
        rows = parse_mounts_linux("/dev/sda2 / ext4 rw,relatime 0 0\n"
                                  "/dev/sdb1 /mnt ext4 ro 0 0\n")
        self.assertFalse(rows[0]["read_only"])
        self.assertTrue(rows[1]["read_only"])

    def test_ip_brief(self):
        rows = parse_ip_brief_addr("eth0 UP 10.0.0.5/24 fe80::1/64\nlo UNKNOWN 127.0.0.1/8\n")
        self.assertEqual(rows[0]["name"], "eth0")
        self.assertEqual(rows[0]["ipv4"], ["10.0.0.5"])
        self.assertEqual(rows[0]["ipv6"], ["fe80::1"])

    def test_resolv_conf(self):
        self.assertEqual(parse_resolv_conf("nameserver 8.8.8.8\nnameserver not-an-ip\n"),
                         ["8.8.8.8"])

    def test_systemctl_failed(self):
        self.assertEqual(parse_systemctl_failed(
            "cups.service loaded failed failed CUPS\nssh.service loaded active running SSH\n"),
            ["cups.service"])

    def test_thermal_zone(self):
        self.assertEqual(parse_thermal_zone("45000"), 45.0)
        self.assertEqual(parse_thermal_zone("45.5"), 45.5)
        self.assertIsNone(parse_thermal_zone("nonsense"))

    def test_lpstat_printers(self):
        rows = parse_lpstat_printers("printer Office is idle. enabled since today\n")
        self.assertEqual(rows[0]["name"], "Office")
        self.assertIn("idle", rows[0]["status"])


class CollectorTests(unittest.TestCase):
    def test_unsupported_cpu_platform(self):
        with self.assertRaises(UnsupportedDiagnostic):
            collect_cpu_performance("Plan9")

    def test_missing_lpstat_is_unavailable(self):
        with mock.patch("pcaid.diagnostics._command_available", return_value=False):
            with self.assertRaises(DiagnosticError):
                collect_printer_status("Linux")

    def test_battery_absent_is_not_applicable_and_health_is_not_invented(self):
        with mock.patch("pcaid.diagnostics.glob.glob", return_value=[]), \
                mock.patch("pcaid.diagnostics._linux_power_source", return_value="ac"):
            data = collect_battery_power("Linux")
        self.assertFalse(data["present"])
        self.assertEqual(data["status"], diagnostics.NOT_APPLICABLE)
        self.assertEqual(data["batteries"], [])

    def test_battery_health_uses_capacity(self):
        root = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        values = {"type": "Battery", "capacity": "80", "status": "Discharging",
                  "energy_full": "40000000", "energy_full_design": "50000000",
                  "cycle_count": "200"}
        with mock.patch("pcaid.diagnostics.glob.glob",
                        return_value=[os.path.join(root, "BAT0", "type")]), \
                mock.patch("pcaid.diagnostics._read_text",
                           side_effect=lambda path: values.get(os.path.basename(path))):
            data = collect_battery_power("Linux")
        self.assertTrue(data["present"])
        self.assertEqual(data["batteries"][0]["health_percent"], 80.0)
        self.assertEqual(data["batteries"][0]["cycle_count"], 200)

    def test_disconnected_network_does_not_probe(self):
        with mock.patch("pcaid.diagnostics._network_adapters",
                        return_value=({"adapters": [], "default_route": None,
                                       "dns_servers": []}, [])), \
                mock.patch("pcaid.diagnostics._ping_gateway") as ping, \
                mock.patch("pcaid.diagnostics._wifi_status", return_value={}), \
                mock.patch("pcaid.diagnostics._system_proxy", return_value={}):
            data = collect_network_layers("Linux")
        self.assertEqual(data["assessment"], "ADAPTER_DISCONNECTED")
        ping.assert_not_called()
        self.assertFalse(data["restricted_network_suspected"])

    def test_proxy_restriction_is_distinguished_from_no_internet(self):
        adapters = [{"name": "eth0", "state": "UP", "ipv4": ["10.0.0.5"], "ipv6": []}]
        info = {"adapters": adapters,
                "default_route": {"gateway": "10.0.0.1", "interface": "eth0"},
                "dns_servers": ["10.0.0.1"]}
        with mock.patch("pcaid.diagnostics._network_adapters", return_value=(info, [])), \
                mock.patch("pcaid.diagnostics._ping_gateway", return_value=True), \
                mock.patch("pcaid.diagnostics._wifi_status", return_value={}), \
                mock.patch("pcaid.diagnostics._system_proxy",
                           return_value={"configured": True}), \
                mock.patch("socket.getaddrinfo", return_value=[]), \
                mock.patch("socket.create_connection", side_effect=OSError("blocked")):
            data = collect_network_layers("Linux")
        self.assertEqual(data["assessment"], "PROXY_RESTRICTION")
        self.assertTrue(data["proxy_restriction_suspected"])
        self.assertFalse(data["restricted_network_suspected"])

    def test_storage_reports_missing_smart_honestly(self):
        rows = [{"device": "/dev/sda2", "mount": "/", "use_percent": 50.0,
                 "total_bytes": 100, "used_bytes": 50, "available_bytes": 50}]
        with mock.patch("pcaid.diagnostics._filesystems", return_value=(rows, [])), \
                mock.patch("pcaid.diagnostics._command_available", return_value=False), \
                mock.patch("pcaid.diagnostics._storage_errors",
                           return_value={"status": diagnostics.UNAVAILABLE}):
            data = collect_storage_health("Linux")
        self.assertEqual(data["disk_health"]["status"], diagnostics.UNAVAILABLE)
        self.assertTrue(data["warnings"])

    def test_thermal_without_sensors_is_unavailable(self):
        with mock.patch("pcaid.diagnostics._thermal_linux",
                        return_value={"temperatures_c": [], "fans_rpm": [],
                                      "throttling": {"supported": False,
                                                     "current": None}}):
            data = collect_thermal_status("Linux")
        self.assertEqual(data["status"], diagnostics.UNAVAILABLE)
        self.assertIsNone(data["throttling"]["current"])

    def test_services_parse_failed_units(self):
        with mock.patch("pcaid.diagnostics._command_available", return_value=True), \
                mock.patch("pcaid.diagnostics.checks._run",
                           side_effect=[(True, "cups.service loaded failed failed CUPS", ""),
                                        (True, "active", ""), (True, "inactive", ""),
                                        (True, "active", ""), (True, "inactive", ""),
                                        (True, "active", "")]):
            data = collect_system_services("Linux")
        self.assertEqual(data["failed_units"], ["cups.service"])
        self.assertEqual(data["assessment"], "FAILED_UNITS_PRESENT")


class RegistryTests(unittest.TestCase):
    def test_every_registered_tool_has_metadata(self):
        tools = diagnostics.build_diagnostic_tools("Linux", mode="technician")
        self.assertGreaterEqual(len(tools), 13)
        for tool in tools:
            self.assertTrue(tool.name)
            self.assertTrue(tool.category)
            self.assertTrue(tool.supported_os)
            self.assertIn(tool.tier, ("read_only",))
            self.assertIsInstance(tool.parameters, dict)
        metadata = diagnostics.registry_metadata(tools)
        for item in metadata:
            for key in ("name", "category", "supported_os", "permission", "timeout_seconds",
                        "output_limit", "privacy", "availability", "failure_behavior",
                        "detail_level"):
                self.assertIn(key, item)

    def test_employee_mode_hides_detailed_tools(self):
        names = [tool.name for tool in diagnostics.build_diagnostic_tools("Linux", "employee")]
        self.assertNotIn("check_storage_health", names)
        self.assertNotIn("check_network_layers", names)
        self.assertIn("check_cpu_performance", names)
        self.assertIn("check_battery_power", names)

    def test_structured_handler_keeps_status_and_evidence(self):
        tool = diagnostics.build_diagnostic_tools("Linux", "technician")
        cpu = next(item for item in tool if item.name == "check_cpu_performance")
        with mock.patch.object(diagnostics, "collect_cpu_performance",
                               return_value={"overall_percent": 91.0,
                                             "top_processes": [], "status": "success"}):
            result = Toolbox([cpu], ToolContext(family="Linux"),
                             permissions=PermissionManager()).run("check_cpu_performance", {})
        self.assertTrue(result.ok)
        self.assertEqual(result.evidence["tool"], "check_cpu_performance")
        self.assertEqual(result.evidence["data"]["overall_percent"], 91.0)
        self.assertIn("CPU overall: 91.0%", result.evidence["data"]["summary"])

    def test_per_tool_output_limit_is_enforced(self):
        tool = Tool(name="probe", description="p", parameters={},
                    handler=lambda args, ctx: "x" * 200, output_limit=50)
        result = Toolbox([tool], ToolContext(family="Linux"),
                         permissions=PermissionManager()).run("probe", {})
        self.assertLessEqual(len(result.content), 130)
        self.assertIn("output cut off", result.content)

    def test_structured_evidence_is_sanitized(self):
        tool = Tool(name="probe", description="p", parameters={},
                    handler=lambda args, ctx: {"path": "/home/alice/secret.txt",
                                               "token": "api_key=sk-123"})
        result = Toolbox([tool], ToolContext(family="Linux"),
                         permissions=PermissionManager()).run("probe", {})
        self.assertNotIn("alice", str(result.evidence))
        self.assertNotIn("sk-123", str(result.evidence))


if __name__ == "__main__":
    unittest.main()
