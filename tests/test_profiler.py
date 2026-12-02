"""
Tests for the text summary in pcaid.profiler and the small parsing helpers.
The probes themselves are checked by running `python -m pcaid.profiler` on
real machines; these tests pin down the wording and the parsing rules.

Run from the project root:
    python -m unittest discover -s tests -v
"""
import unittest

from pcaid.profiler import (_linux_physical_cores, _parse_size_gb, _vendor,
                            summarize)


class SummaryTests(unittest.TestCase):
    def test_linux_version_is_not_repeated(self):
        profile = {"os": {"name": "Ubuntu 24.04.5 LTS", "version": "24.04",
                          "family": "Linux", "arch": "x86_64", "kernel": "6.8.0"}}
        first_line = summarize(profile).splitlines()[0]
        self.assertEqual(first_line, "OS: Ubuntu 24.04.5 LTS (Linux x86_64, kernel 6.8.0)")

    def test_windows_keeps_its_version_and_build(self):
        profile = {"os": {"name": "Microsoft Windows 11 Home", "version": "10.0.26200",
                          "family": "Windows", "arch": "AMD64", "build": "26200"}}
        first_line = summarize(profile).splitlines()[0]
        self.assertEqual(first_line,
                         "OS: Microsoft Windows 11 Home 10.0.26200 (Windows AMD64, build 26200)")

    def test_missing_data_shows_unknown_instead_of_crashing(self):
        text = summarize({})
        self.assertIn("unknown", text)
        self.assertIn("GPU: none detected", text)

    def test_failed_probes_are_listed(self):
        text = summarize({"probe_errors": {"gpus": "RuntimeError: boom"}})
        self.assertIn("Could not determine: gpus", text)

    def test_network_section_says_when_it_was_skipped(self):
        self.assertIn("not checked", summarize({}))

    def test_gpu_memory_is_described(self):
        profile = {"gpus": [
            {"name": "NVIDIA Test", "vendor": "NVIDIA", "vram_gb": 8.0, "unified_memory": False},
            {"name": "Apple M2", "vendor": "Apple", "vram_gb": None, "unified_memory": True},
        ]}
        text = summarize(profile)
        self.assertIn("NVIDIA Test (8.0 GB VRAM)", text)
        self.assertIn("Apple M2 (unified memory)", text)


class HelperTests(unittest.TestCase):
    def test_size_strings(self):
        self.assertEqual(_parse_size_gb("8 GB"), 8.0)
        self.assertEqual(_parse_size_gb("1536 MB"), 1.5)
        self.assertIsNone(_parse_size_gb("unknown"))

    def test_vendor_names(self):
        self.assertEqual(_vendor("NVIDIA GeForce RTX 4060"), "NVIDIA")
        self.assertEqual(_vendor("AMD Radeon RX 6600M"), "AMD")
        self.assertEqual(_vendor("Intel Iris Xe"), "Intel")
        self.assertEqual(_vendor("Apple M2"), "Apple")
        self.assertEqual(_vendor("Something else"), "Unknown")

    def test_physical_cores_multiply_sockets(self):
        cpuinfo = "physical id : 0\ncpu cores : 4\nphysical id : 1\ncpu cores : 4\n"
        self.assertEqual(_linux_physical_cores(cpuinfo), 8)
        self.assertIsNone(_linux_physical_cores("model name : ARM\n"))


if __name__ == "__main__":
    unittest.main()
