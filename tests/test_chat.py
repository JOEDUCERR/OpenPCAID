"""
End-to-end tests for pcaid.chat: the whole program against the fake Ollama
server, with typed input simulated. The profiler is replaced by a canned
profile so the tests are fast and do not depend on the PC running them.

Run from the project root:
    python -m unittest discover -s tests -v
"""
import io
import platform
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from pcaid import chat
from fake_ollama import FakeOllama

# A PC like the first real Windows test machine: the selector chooses 4B.
# The family follows the machine running the tests, so the real checks that
# the chat calls use this operating system's implementation.
LAPTOP_PROFILE = {
    "os": {"name": "Test OS", "version": "1", "family": platform.system(),
           "arch": platform.machine()},
    "cpu": {"model": "Test CPU", "physical_cores": 8, "logical_cores": 16},
    "memory": {"total_gb": 15.3, "available_gb": 7.4},
    "gpus": [],
    "disk": {"temp_dir": {"free_gb": 53.0}},
}


class ChatTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log_dir = str(Path(self.tmp.name) / "logs")
        self.state_dir = str(Path(self.tmp.name) / "state")

    def start(self, **options):
        fake = FakeOllama(**options).start()
        self.addCleanup(fake.stop)
        return fake

    def run_chat(self, fake, args, typed_lines, profile=None):
        output = io.StringIO()
        with mock.patch("pcaid.chat.collect_profile", return_value=profile or LAPTOP_PROFILE), \
                mock.patch("builtins.input", side_effect=typed_lines), \
                redirect_stdout(output):
            code = chat.main(args + ["--ollama-url", fake.url,
                                     "--log-dir", self.log_dir,
                                     "--state-dir", self.state_dir])
        return code, output.getvalue()


class SetupTests(ChatTestCase):
    def test_full_session_with_selector_choosing_the_model(self):
        fake = self.start()
        code, text = self.run_chat(fake, ["my", "PC", "is", "slow"], ["why?", "/exit"])
        self.assertEqual(code, 0)
        self.assertIn("Qwen3.5 4B (qwen3.5:4b)", text)
        self.assertIn("Hello there", text)
        self.assertIn("tokens/s", text)
        requests = fake.chat_requests()
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]["messages"][1]["content"], "my PC is slow")
        self.assertNotIn("my PC is slow", requests[0]["messages"][0]["content"])
        self.assertIn("Loading qwen3.5:4b into memory", text)
        self.assertIn("Model ready", text)
        self.assertEqual(len(fake.preload_requests()), 1)
        self.assertEqual(requests[0]["options"]["num_ctx"], 8192)
        self.assertIs(requests[0]["think"], False)
        self.assertEqual(fake.unload_requests(), [])
        self.assertEqual(fake.delete_requests(), [])
        self.assertTrue(Path(self.log_dir).exists())

    def test_the_pc_profile_reaches_the_model_as_system_context(self):
        fake = self.start()
        self.run_chat(fake, ["slow"], ["/exit"])
        system = fake.chat_requests()[0]["messages"][0]["content"]
        self.assertIn("7.4 GB available", system)
        self.assertIn("This PC runs Test OS", system)
        self.assertIn("test os", system.lower())

    def test_a_failed_model_load_is_reported_and_stops_the_program(self):
        fake = self.start(preload_error="not enough memory to load model")
        code, text = self.run_chat(fake, ["slow"], [])
        self.assertEqual(code, 1)
        self.assertIn("could not load the model", text)
        self.assertIn("not enough memory", text)
        self.assertIn("ran out of memory", text)
        self.assertIn("Try a smaller model", text)
        self.assertNotIn("GPU or driver fault", text)
        logs = list(Path(self.log_dir).glob("session-*.log"))
        self.assertTrue(logs)
        self.assertIn("model_unavailable",
                      logs[0].read_text(encoding="utf-8"))

    def test_runtime_out_of_memory_mid_turn_explains_and_keeps_the_chat(self):
        fake = self.start(script=[
            {"content_chunks": ["Partial answer"],
             "error": "CUDA error\nCUDA error: out of memory"},
            {"content": "Recovered answer."},
        ])
        code, text = self.run_chat(fake, ["my", "PC", "is", "slow"],
                                   ["next question", "/exit"])
        self.assertEqual(code, 0)
        self.assertIn("CUDA error: out of memory", text)
        self.assertIn("ran out of memory", text)
        self.assertIn("unfinished question was discarded", text)
        self.assertIn("Try a smaller model", text)
        self.assertIn("Recovered answer.", text)
        self.assertNotIn("GPU or driver fault", text)
        requests = fake.chat_requests()
        self.assertEqual(len(requests), 2)
        # The failed turn was rolled back, not sent again as history.
        second_history = requests[1]["messages"]
        self.assertNotIn("my PC is slow", [m.get("content") for m in second_history])
        self.assertNotIn("Partial answer", [m.get("content") for m in second_history])
        logs = list(Path(self.log_dir).glob("session-*.log"))
        self.assertTrue(logs)
        log_text = logs[0].read_text(encoding="utf-8")
        self.assertIn("chat_error", log_text)
        self.assertIn("out of memory", log_text)

    def test_a_cuda_load_failure_gets_a_gpu_fault_hint(self):
        fake = self.start(preload_error=(
            "cudaMalloc failed: CUDA-capable device(s) is/are busy or unavailable"))
        code, text = self.run_chat(fake, ["slow"], [])
        self.assertEqual(code, 1)
        self.assertIn("could not load the model", text)
        self.assertIn("GPU or driver fault", text)
        self.assertIn("journalctl -k", text)
        self.assertIn("CUDA_VISIBLE_DEVICES=0", text)

    def test_keep_loaded_is_the_default(self):
        fake = self.start()
        self.run_chat(fake, ["--keep-loaded", "slow"], ["/exit"])
        self.assertEqual(fake.unload_requests(), [])

    def test_unload_flag_frees_memory_on_exit(self):
        fake = self.start()
        self.run_chat(fake, ["--unload", "slow"], ["/exit"])
        self.assertEqual(len(fake.unload_requests()), 1)

    def test_model_flag_skips_the_selector(self):
        fake = self.start(models=("tinyllama:latest",))
        code, text = self.run_chat(fake, ["--model", "tinyllama", "slow"], ["/exit"])
        self.assertEqual(code, 0)
        self.assertIn("chosen with --model", text)

    def test_model_flag_is_preflighted_against_memory(self):
        fake = self.start()
        code, text = self.run_chat(fake, ["--model", "qwen3.5:9b", "slow"], [])
        self.assertEqual(code, 1)
        self.assertIn("cannot run on this PC", text)
        self.assertEqual(fake.chat_requests(), [])

    def test_missing_model_is_downloaded_and_cached(self):
        fake = self.start(models=())
        code, text = self.run_chat(fake, ["slow"], ["/exit"])
        self.assertEqual(code, 0)
        self.assertEqual(fake.pull_requests()[0]["model"], "qwen3.5:4b")
        self.assertIn("Downloading qwen3.5:4b", text)
        self.assertIn("kept for next time", text)
        self.assertIn("qwen3.5:4b", fake.models)
        self.assertEqual(fake.delete_requests(), [])

    def test_keep_leaves_a_downloaded_model_on_disk(self):
        fake = self.start(models=())
        self.run_chat(fake, ["--keep", "slow"], ["/exit"])
        self.assertTrue("qwen3.5:4b" in fake.models)
        self.assertEqual(fake.delete_requests(), [])

    def test_no_download_flag_explains_instead(self):
        fake = self.start(models=())
        code, text = self.run_chat(fake, ["--no-download", "slow"], [])
        self.assertEqual(code, 1)
        self.assertIn("downloads are disabled", text)
        self.assertEqual(fake.pull_requests(), [])

    def test_problem_is_asked_for_when_not_given(self):
        fake = self.start()
        code, _ = self.run_chat(fake, [], ["printer will not print", "/exit"])
        self.assertEqual(code, 0)
        self.assertEqual(fake.chat_requests()[0]["messages"][1]["content"],
                         "printer will not print")

    def test_commands_do_not_reach_the_model(self):
        fake = self.start()
        _, text = self.run_chat(fake, ["slow"],
                                ["/help", "/info", "/tools", "/reset", "/nonsense", "/exit"])
        self.assertEqual(len(fake.chat_requests()), 1)
        self.assertIn("Commands:", text)
        self.assertIn("Context running:", text)
        self.assertIn("8192", text)
        self.assertIn("check_disk_space", text)
        self.assertIn("Unknown command /nonsense", text)

    def test_too_long_paste_is_refused_politely(self):
        fake = self.start()
        _, text = self.run_chat(fake, ["slow"], ["x" * 50000, "/exit"])
        self.assertIn("too long for the model's memory", text)
        self.assertEqual(len(fake.chat_requests()), 1)

    def test_ollama_not_running_is_reported_not_crashed(self):
        fake = self.start()
        url = fake.url
        fake.stop()
        output = io.StringIO()
        with mock.patch("pcaid.chat.collect_profile", return_value=LAPTOP_PROFILE), \
                redirect_stdout(output):
            code = chat.main(["slow", "--ollama-url", url,
                              "--log-dir", self.log_dir, "--state-dir", self.state_dir])
        self.assertEqual(code, 1)
        self.assertIn("Is Ollama running", output.getvalue())
        self.assertIn("https://ollama.com", output.getvalue())

    def test_no_model_fits_means_a_clear_message(self):
        weak = dict(LAPTOP_PROFILE, memory={"total_gb": 2.0, "available_gb": 1.0})
        fake = self.start()
        output = io.StringIO()
        with mock.patch("pcaid.chat.collect_profile", return_value=weak), redirect_stdout(output):
            code = chat.main(["slow", "--ollama-url", fake.url,
                              "--log-dir", self.log_dir, "--state-dir", self.state_dir])
        self.assertEqual(code, 1)
        self.assertIn("cannot run any of the local models", output.getvalue())
        self.assertIn("--light", output.getvalue())

    def test_no_stats_hides_the_line(self):
        fake = self.start()
        _, text = self.run_chat(fake, ["--no-stats", "slow"], ["/exit"])
        self.assertNotIn("tokens/s", text)


class ToolChatTests(ChatTestCase):
    def test_a_check_runs_and_its_output_reaches_the_model(self):
        fake = self.start(script=[
            {"tool_calls": [{"name": "check_disk_space", "arguments": {}}]},
            {"content": "Your disk is nearly full."},
        ])
        code, text = self.run_chat(fake, ["disk", "full"], ["/exit"])
        self.assertEqual(code, 0)
        self.assertIn("[checking: disk space]", text)
        self.assertIn("[done in", text)
        self.assertIn("Your disk is nearly full.", text)
        tool_message = fake.chat_requests()[1]["messages"][-1]
        self.assertEqual(tool_message["role"], "tool")
        self.assertIn("Mount point", tool_message["content"])

    def test_show_tool_output_prints_the_raw_result(self):
        fake = self.start(script=[
            {"tool_calls": [{"name": "check_uptime_and_reboot", "arguments": {}}]},
            {"content": "It has been up a while."},
        ])
        _, text = self.run_chat(fake, ["--show-tool-output", "slow"], ["/exit"])
        self.assertIn("Time since restart", text)

    def test_ask_user_menu_is_shown_and_the_answer_is_returned(self):
        fake = self.start(script=[
            {"tool_calls": [{"name": "ask_user", "arguments": {
                "question": "Does the problem happen on Wi-Fi too?",
                "options": ["Yes", "No", "Not sure"]}}]},
            {"content": "Thanks, that narrows it down."},
        ])
        code, text = self.run_chat(fake, ["wifi"], ["2", "/exit"])
        self.assertEqual(code, 0)
        self.assertIn("Does the problem happen on Wi-Fi too?", text)
        self.assertIn("1) Yes", text)
        self.assertIn("The user answered: No",
                      fake.chat_requests()[1]["messages"][-1]["content"])

    def test_a_change_needs_approval_and_is_then_run(self):
        fake = self.start(script=[
            {"tool_calls": [{"name": "flush_dns_cache", "arguments": {}}]},
            {"content": "The cache was cleared."},
        ])
        code, text = self.run_chat(fake, ["--allow-changes", "web", "pages", "fail"],
                                   ["y", "/exit"])
        self.assertEqual(code, 0)
        self.assertIn("The assistant wants to change this PC", text)
        self.assertIn("Undo:", text)
        self.assertIn("[checking: clearing the DNS cache]", text)
        self.assertIn("The cache was cleared.", text)

    def test_a_declined_change_is_reported_to_the_model(self):
        fake = self.start(script=[
            {"tool_calls": [{"name": "flush_dns_cache", "arguments": {}}]},
            {"content": "I did not change anything."},
        ])
        code, text = self.run_chat(fake, ["--allow-changes", "web"], ["n", "/exit"])
        self.assertEqual(code, 0)
        self.assertIn("the change was not approved", text)
        result = fake.chat_requests()[1]["messages"][-1]
        self.assertIn("did not approve", result["content"])

    def test_read_only_is_the_default(self):
        fake = self.start(script=[{"content": "I can only look."}])
        _, text = self.run_chat(fake, ["disk"], ["/exit"])
        self.assertIn("read-only", text)
        names = [tool["function"]["name"] for tool in fake.chat_requests()[0]["tools"]]
        self.assertIn("check_disk_space", names)
        self.assertNotIn("flush_dns_cache", names)
        self.assertIn("cannot change this PC",
                      fake.chat_requests()[0]["messages"][0]["content"])

    def test_no_changes_wins_even_with_allow_changes(self):
        fake = self.start(script=[{"content": "I can only look."}])
        _, text = self.run_chat(fake, ["--no-changes", "--allow-changes", "disk"],
                                ["/exit"])
        self.assertIn("read-only", text)
        names = [tool["function"]["name"] for tool in fake.chat_requests()[0]["tools"]]
        self.assertNotIn("flush_dns_cache", names)

    def test_no_tools_gives_the_plain_prompt(self):
        fake = self.start(script=[{"content": "Run this command."}])
        _, text = self.run_chat(fake, ["--no-tools", "slow"], ["/exit"])
        self.assertIn("Tool access is off", text)
        self.assertNotIn("tools", fake.chat_requests()[0])
        self.assertIn("cannot run anything yourself",
                      fake.chat_requests()[0]["messages"][0]["content"])

    def test_a_model_without_tools_falls_back_to_plain_chat(self):
        fake = self.start(capabilities=("completion",), script=[{"content": "Advice."}])
        _, text = self.run_chat(fake, ["slow"], ["/exit"])
        self.assertIn("does not report tool support", text)
        self.assertNotIn("tools", fake.chat_requests()[0])


class GpuHintTests(unittest.TestCase):
    def test_cuda_and_xid_failures_are_recognised(self):
        self.assertIn("GPU or driver fault", chat._gpu_fault_hint("cudaMalloc failed"))
        self.assertIn("GPU or driver fault", chat._gpu_fault_hint("NVRM: Xid 8"))

    def test_ordinary_failures_are_left_alone(self):
        self.assertEqual(chat._gpu_fault_hint("not enough memory to load model"), "")
        self.assertEqual(chat._gpu_fault_hint("CUDA error: out of memory"), "")
        self.assertEqual(chat._gpu_fault_hint(""), "")


if __name__ == "__main__":
    unittest.main()
