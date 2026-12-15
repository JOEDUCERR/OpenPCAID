"""
Tests for pcaid.ollama_client, run against the fake Ollama server.

Run from the project root:
    python -m unittest discover -s tests -v
"""
import json
import os
import socket
import threading
import unittest
from unittest import mock

from pcaid.ollama_client import (ChatChunk, ChatStats, OllamaClient, OllamaError,
                                 ToolCall, _capability_list, _tool_calls_from,
                                 is_out_of_memory, out_of_memory_hint,
                                 parse_version, version_at_least)
from fake_ollama import FakeOllama

MESSAGES = [{"role": "user", "content": "hi"}]


def read_all(stream):
    return list(stream)


class ClientTests(unittest.TestCase):
    def start(self, **options):
        fake = FakeOllama(**options).start()
        self.addCleanup(fake.stop)
        return fake, OllamaClient(fake.url)

    # -- simple calls --
    def test_version(self):
        _, client = self.start(version="0.0.test")
        self.assertEqual(client.version(), "0.0.test")

    def test_version_is_parsed_and_compared(self):
        self.assertEqual(parse_version("0.40.19"), (0, 40, 19))
        self.assertEqual(parse_version("0.6"), (0, 6, 0))
        self.assertIsNone(parse_version("unknown"))
        self.assertTrue(version_at_least("0.6.4", (0, 6, 4)))
        self.assertFalse(version_at_least("0.6.3", (0, 6, 4)))

    def test_current_ollama_compatibility(self):
        _, client = self.start()
        compat = client.check_compatibility()
        self.assertTrue(compat.supports_capabilities)
        self.assertTrue(compat.supports_context_length)
        self.assertTrue(compat.can_use_tools)
        self.assertEqual(compat.warnings, [])

    def test_old_ollama_disables_tools_with_a_clear_warning(self):
        _, client = self.start(version="0.5.0")
        compat = client.check_compatibility()
        self.assertFalse(compat.supports_capabilities)
        self.assertFalse(compat.can_use_tools)
        self.assertTrue(any("0.6.4" in warning for warning in compat.warnings))

    def test_show_is_cached_for_the_session(self):
        fake, client = self.start()
        client.supports_tools("qwen3.5:4b")
        client.supports_tools("qwen3.5:4b")
        shows = [body for method, path, body in fake.requests if path == "/api/show"]
        self.assertEqual(len(shows), 1)

    def test_has_model_handles_latest_suffix(self):
        _, client = self.start(models=("qwen3.5:4b", "tinyllama:latest"))
        self.assertTrue(client.has_model("qwen3.5:4b"))
        self.assertTrue(client.has_model("tinyllama"))
        self.assertFalse(client.has_model("qwen3.5:9b"))

    def test_running_context(self):
        _, client = self.start(loaded_context=4096)
        self.assertEqual(client.running_context("qwen3.5:4b"), 4096)
        self.assertIsNone(client.running_context("other:model"))

    def test_unload_sends_keep_alive_zero(self):
        fake, client = self.start()
        client.unload("qwen3.5:4b")
        self.assertEqual(fake.unload_requests(), [{"model": "qwen3.5:4b", "keep_alive": 0}])

    def test_preload_sends_a_chat_request_with_no_messages(self):
        fake, client = self.start()
        client.preload("qwen3.5:4b", num_ctx=6000, keep_alive="10m")
        self.assertEqual(fake.preload_requests(), [{
            "model": "qwen3.5:4b", "messages": [], "stream": False,
            "options": {"num_ctx": 6000}, "keep_alive": "10m"}])
        self.assertEqual(fake.chat_requests(), [])

    def test_preload_reports_loading_errors(self):
        _, client = self.start(preload_error="not enough memory to load model")
        with self.assertRaisesRegex(OllamaError, "not enough memory"):
            client.preload("qwen3.5:4b", num_ctx=8192)

    # -- thinking and tools support --
    def test_thinking_toggle_supported(self):
        _, client = self.start()
        self.assertTrue(client.supports_thinking_toggle("qwen3.5:4b"))

    def test_no_thinking_capability_means_no_toggle(self):
        _, client = self.start(capabilities=("completion", "tools"))
        self.assertFalse(client.supports_thinking_toggle("qwen3.5:4b"))

    def test_thinking_levels_only_means_no_toggle(self):
        _, client = self.start(thinking_meta={"values": ["low", "high"], "default": "low"})
        self.assertFalse(client.supports_thinking_toggle("qwen3.5:4b"))

    def test_tools_capability_is_read_from_show(self):
        _, client = self.start(capabilities=("completion", "thinking", "tools"))
        self.assertTrue(client.supports_tools("qwen3.5:4b"))

    def test_model_without_tools_capability(self):
        _, client = self.start(capabilities=("completion",))
        self.assertFalse(client.supports_tools("qwen3.5:4b"))

    # -- chat streaming --
    def test_chat_stream_yields_text_then_stats(self):
        _, client = self.start()
        events = read_all(client.chat_stream("qwen3.5:4b", MESSAGES, num_ctx=8192))
        self.assertEqual([e.text for e in events if isinstance(e, ChatChunk)],
                         ["Hello", " there"])
        stats = events[-1]
        self.assertIsInstance(stats, ChatStats)
        self.assertEqual(stats.output_tokens, 40)
        self.assertAlmostEqual(stats.tokens_per_second, 20.0)
        self.assertAlmostEqual(stats.load_seconds, 1.0)

    def test_chat_request_always_sets_context_size(self):
        fake, client = self.start()
        read_all(client.chat_stream("qwen3.5:4b", MESSAGES, num_ctx=6000, keep_alive="10m"))
        body = fake.chat_requests()[0]
        self.assertEqual(body["options"], {"num_ctx": 6000})
        self.assertEqual(body["keep_alive"], "10m")
        self.assertTrue(body["stream"])

    def test_think_is_only_sent_when_set(self):
        fake, client = self.start()
        read_all(client.chat_stream("qwen3.5:4b", MESSAGES, num_ctx=1000))
        read_all(client.chat_stream("qwen3.5:4b", MESSAGES, num_ctx=1000, think=False))
        first, second = fake.chat_requests()
        self.assertNotIn("think", first)
        self.assertIs(second["think"], False)

    def test_thinking_text_is_labelled(self):
        _, client = self.start(thinking_chunks=("hmm",))
        chunks = [e for e in read_all(client.chat_stream("qwen3.5:4b", MESSAGES, 1000))
                  if isinstance(e, ChatChunk)]
        self.assertEqual([(c.kind, c.text) for c in chunks],
                         [("thinking", "hmm"), ("content", "Hello"), ("content", " there")])

    def test_text_arrives_before_the_reply_is_finished(self):
        release = threading.Event()
        self.addCleanup(release.set)
        _, client = self.start(hold_before_done=release)
        stream = client.chat_stream("qwen3.5:4b", MESSAGES, 1000)
        first = next(stream)
        self.assertEqual(first.text, "Hello")
        release.set()
        stream.close()

    # -- tool calls --
    def test_tools_are_sent_only_when_given(self):
        fake, client = self.start()
        tools = [{"type": "function", "function": {"name": "x", "parameters": {}}}]
        read_all(client.chat_stream("qwen3.5:4b", MESSAGES, 1000, tools=tools))
        read_all(client.chat_stream("qwen3.5:4b", MESSAGES, 1000))
        self.assertEqual(fake.chat_requests()[0]["tools"], tools)
        self.assertNotIn("tools", fake.chat_requests()[1])

    def test_tool_calls_are_yielded_as_objects(self):
        fake = FakeOllama(script=[{"tool_calls": [
            {"name": "check_disk_space", "arguments": {}}]}]).start()
        self.addCleanup(fake.stop)
        client = OllamaClient(fake.url)
        events = read_all(client.chat_stream("qwen3.5:4b", MESSAGES, 1000))
        calls = [e for e in events if isinstance(e, ToolCall)]
        self.assertEqual(calls[0].name, "check_disk_space")
        self.assertEqual(calls[0].arguments, {})
        self.assertIsInstance(events[-1], ChatStats)

    def test_string_arguments_are_parsed(self):
        fake = FakeOllama(script=[{"tool_calls": [
            {"name": "check_recent_errors", "arguments": "{\"hours\": 6}"}]}]).start()
        self.addCleanup(fake.stop)
        client = OllamaClient(fake.url)
        calls = [e for e in client.chat_stream("qwen3.5:4b", MESSAGES, 1000)
                 if isinstance(e, ToolCall)]
        self.assertEqual(calls[0].arguments, {"hours": 6})

    # -- download and delete --
    def test_pull_streams_progress_and_adds_the_model(self):
        fake, client = self.start(models=())
        seen = []
        client.pull("qwen3.5:4b", on_progress=seen.append)
        self.assertEqual([event["status"] for event in seen],
                         ["pulling manifest", "downloading", "success"])
        self.assertTrue(client.has_model("qwen3.5:4b"))
        self.assertEqual(fake.pull_requests()[0]["model"], "qwen3.5:4b")

    def test_pull_error_is_reported(self):
        _, client = self.start(models=(), pull_error="no space left")
        with self.assertRaisesRegex(OllamaError, "no space left"):
            client.pull("qwen3.5:4b")

    def test_client_has_no_delete_api(self):
        # Ollama's model store is shared with the user and other clients.
        # pcaid must never offer a way to delete from it.
        _, client = self.start()
        self.assertFalse(hasattr(client, "delete"))

    # -- errors --
    def test_unknown_model_gives_ollamas_message(self):
        _, client = self.start()
        with self.assertRaisesRegex(OllamaError, "not found"):
            read_all(client.chat_stream("ghost:1b", MESSAGES, 1000))

    def test_error_in_the_middle_of_a_stream(self):
        _, client = self.start(error_after_first_chunk="model runner crashed")
        with self.assertRaisesRegex(OllamaError, "model runner crashed"):
            read_all(client.chat_stream("qwen3.5:4b", MESSAGES, 1000))

    def test_out_of_memory_is_distinct_from_a_gpu_fault(self):
        self.assertTrue(is_out_of_memory("CUDA error\nCUDA error: out of memory"))
        self.assertTrue(is_out_of_memory("not enough memory to load model"))
        self.assertFalse(is_out_of_memory(
            "cudaMalloc failed: CUDA-capable device(s) is/are busy or unavailable"))
        self.assertIn("Try a smaller model",
                      out_of_memory_hint("CUDA error: out of memory"))
        self.assertEqual(out_of_memory_hint("model runner crashed"), "")

    def test_server_not_running(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        client = OllamaClient(f"http://127.0.0.1:{port}")
        with self.assertRaisesRegex(OllamaError, "Is Ollama running"):
            client.version()

    # -- malformed replies --
    def test_capabilities_must_be_a_list_of_strings(self):
        self.assertEqual(_capability_list({"capabilities": "tools"}), [])
        self.assertEqual(_capability_list({"capabilities": ["tools", 3, "vision"]}),
                         ["tools", "vision"])
        self.assertEqual(_capability_list({}), [])

    def test_tool_calls_tolerate_malformed_shapes(self):
        self.assertEqual(
            _tool_calls_from({"tool_calls": {"function": {
                "name": "probe", "arguments": '{"days": 7}'}}}),
            [ToolCall("probe", {"days": 7})],
        )
        self.assertEqual(_tool_calls_from({"tool_calls": "not a list"}), [])
        self.assertEqual(_tool_calls_from({"tool_calls": [{"function": {}}]}), [])
        self.assertEqual(_tool_calls_from({"tool_calls": [None, 4]}), [])

    def test_model_details_finds_a_tag(self):
        fake, client = self.start()
        details = client.model_details("qwen3.5:4b")
        self.assertIsNotNone(details)
        self.assertEqual(details.get("name"), "qwen3.5:4b")
        self.assertIsNone(client.model_details("ghost:1b"))

    # -- privacy guards --
    def test_refuses_addresses_that_are_not_this_pc(self):
        with self.assertRaises(OllamaError):
            OllamaClient("http://example.com:11434")
        with self.assertRaises(OllamaError):
            OllamaClient("127.0.0.1:11434")
        OllamaClient("http://example.com:11434", allow_remote=True)

    def test_system_proxy_settings_are_ignored(self):
        fake, _ = self.start()
        dead_proxy = {"HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9"}
        with mock.patch.dict(os.environ, dead_proxy):
            client = OllamaClient(fake.url)
            self.assertEqual(client.version(), "0.40.19")


if __name__ == "__main__":
    unittest.main()
