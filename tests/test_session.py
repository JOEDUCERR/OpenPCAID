"""
Tests for pcaid.session and pcaid.prompts, using the fake Ollama server:
history, context trimming and the tool loop.

Run from the project root:
    python -m unittest discover -s tests -v
"""
import json
import unittest

from pcaid.checks import ask_user
from pcaid.ollama_client import ChatStats, OllamaClient, OllamaError
from pcaid.permissions import PermissionManager, READ
from pcaid.prompts import build_system_prompt, with_original_problem
from pcaid.session import (ANSWER_SHORTENED_MARKER, DROPPED_SUMMARY_HEADER,
                           MessageTooLong, Notice, Session, SessionStats,
                           TOOL_SHORTENED_MARKER, ToolDone, ToolStart,
                           compact_tool_content, estimate_tokens, trim_turns)
from pcaid.toolbox import Tool, ToolContext, Toolbox
from fake_ollama import FakeOllama

MODEL = "qwen3.5:4b"


def turn_list(*texts):
    roles = ["user", "assistant"]
    return [{"role": roles[i % 2], "content": text} for i, text in enumerate(texts)]


def disk_toolbox(handler=None, asker=None, tier=READ, max_tool_calls=6):
    tool = Tool(
        name="check_disk_space",
        description="disk",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=handler or (lambda args, ctx: "42 GB free"),
        tier=tier,
        summary=lambda args: "disk space",
    )
    context = ToolContext(family="Linux", asker=asker)
    permissions = PermissionManager(confirmer=lambda text: True, allow_changes=True)
    return Toolbox([tool], context, permissions=permissions)


class PromptTests(unittest.TestCase):
    def test_tools_prompt_states_pc_facts_os_and_shell(self):
        prompt = build_system_prompt("CPU: Test 9000\n", "Ubuntu 24.04", "Linux")
        self.assertIn("CPU: Test 9000", prompt)
        self.assertIn("This PC runs Ubuntu 24.04", prompt)
        self.assertIn("a terminal (bash)", prompt)
        self.assertIn("never suggest tools or commands from other operating systems", prompt)
        self.assertIn("2 to 4 options", prompt)
        self.assertIn("no Markdown", prompt)
        self.assertIn("read-only checks", prompt)

    def test_plain_prompt_says_it_cannot_run_anything(self):
        prompt = build_system_prompt("x", "Ubuntu", "Linux", variant="plain")
        self.assertIn("cannot run anything yourself", prompt)

    def test_small_prompt_is_shorter(self):
        small = build_system_prompt("x", "Ubuntu", "Linux", variant="small")
        full = build_system_prompt("x", "Ubuntu", "Linux", variant="tools")
        self.assertLess(len(small), len(full))
        self.assertIn("2 to 4 options", small)

    def test_change_rules_follow_the_tier(self):
        read_only = build_system_prompt("x", "Ubuntu", "Linux", allow_changes=False)
        writable = build_system_prompt("x", "Ubuntu", "Linux", allow_changes=True)
        self.assertIn("cannot change this PC", read_only)
        self.assertIn("change tools", writable)

    def test_shell_follows_the_operating_system(self):
        self.assertIn("PowerShell", build_system_prompt("x", "Windows 11", "Windows"))
        self.assertIn("Terminal app (zsh)", build_system_prompt("x", "macOS 14.5", "Darwin"))

    def test_unknown_os_makes_the_model_ask_first(self):
        prompt = build_system_prompt("x", None, None)
        self.assertIn("could not be detected", prompt)
        self.assertNotIn("This PC runs", prompt)

    def test_problem_is_not_in_the_base_prompt(self):
        self.assertNotIn("no sound", build_system_prompt("x", "Ubuntu", "Linux"))

    def test_original_problem_note_is_safe_with_braces(self):
        prompt = with_original_problem("BASE", "  error {0} and {name} in log \n")
        self.assertTrue(prompt.startswith("BASE"))
        self.assertIn("error {0} and {name} in log", prompt)


class TrimTests(unittest.TestCase):
    def test_nothing_dropped_when_it_fits(self):
        history = turn_list("a" * 30, "b" * 30, "c" * 30)
        self.assertEqual(trim_turns(history, budget_tokens=1000), history)

    def test_oldest_turn_goes_first_and_newest_is_kept(self):
        history = turn_list("a" * 300, "b" * 300, "c" * 300, "d" * 300, "e" * 30)
        kept = trim_turns(history, budget_tokens=400)
        self.assertEqual(kept[-1]["content"], "e" * 30)
        self.assertEqual(kept[0]["role"], "user")
        self.assertLess(len(kept), len(history))
        self.assertEqual(kept, history[len(history) - len(kept):])

    def test_newest_message_survives_even_if_over_budget(self):
        kept = trim_turns(turn_list("a" * 30, "b" * 30, "c" * 3000), budget_tokens=100)
        self.assertEqual(kept, [{"role": "user", "content": "c" * 3000}])

    def test_a_turn_with_tool_messages_is_dropped_as_a_whole(self):
        history = [
            {"role": "user", "content": "old " + "x" * 200},
            {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "check_disk_space", "arguments": {}}}]},
            {"role": "tool", "tool_name": "check_disk_space", "content": "y" * 200},
            {"role": "assistant", "content": "old answer"},
            {"role": "user", "content": "new"},
        ]
        kept = trim_turns(history, budget_tokens=40)
        self.assertEqual(kept, [{"role": "user", "content": "new"}])


class SessionTests(unittest.TestCase):
    def start(self, num_ctx=8192, toolbox=None, **options):
        fake = FakeOllama(**options).start()
        self.addCleanup(fake.stop)
        client = OllamaClient(fake.url)
        session = Session(client, MODEL, build_system_prompt("OS: TestOS", "TestOS 1", "Linux"),
                          "PC is slow", num_ctx=num_ctx, toolbox=toolbox)
        return fake, session

    def test_conversation_is_remembered_and_system_prompt_comes_first(self):
        fake, session = self.start()
        list(session.ask("first question"))
        list(session.ask("second question"))
        self.assertEqual([m["role"] for m in session.history],
                         ["user", "assistant", "user", "assistant"])
        self.assertEqual(session.history[1]["content"], "Hello there")
        second_request = fake.chat_requests()[1]["messages"]
        self.assertEqual(second_request[0]["role"], "system")
        self.assertNotIn("PC is slow", second_request[0]["content"])
        self.assertEqual([m["content"] for m in second_request[1:]],
                         ["first question", "Hello there", "second question"])

    def test_stopping_early_removes_the_unanswered_question(self):
        _, session = self.start()
        stream = session.ask("a question I will abandon")
        next(stream)
        stream.close()
        self.assertEqual(session.history, [])

    def test_failed_request_removes_the_question(self):
        _, session = self.start()
        session.model = "ghost:1b"
        with self.assertRaises(OllamaError):
            list(session.ask("hello?"))
        self.assertEqual(session.history, [])

    def test_stream_ends_with_stats_and_keeps_the_exchange(self):
        _, session = self.start()
        events = list(session.ask("hi"))
        self.assertIsInstance(events[-1], SessionStats)
        self.assertEqual(len(session.history), 2)

    def test_message_too_big_for_the_context_is_refused(self):
        fake, session = self.start(num_ctx=2048)
        with self.assertRaises(MessageTooLong) as caught:
            session.ask("x" * 20000)
        self.assertGreater(caught.exception.needed, caught.exception.allowed)
        self.assertEqual(session.history, [])
        self.assertEqual(fake.chat_requests(), [])

    def test_old_messages_are_dropped_but_the_system_prompt_never_is(self):
        fake, session = self.start(num_ctx=1500)
        for number in range(8):
            list(session.ask(f"question {number} " + "detail " * 60))
        self.assertGreater(session.dropped_messages, 0)
        for request in fake.chat_requests():
            self.assertEqual(request["messages"][0]["role"], "system")
            self.assertIn("This PC runs TestOS 1", request["messages"][0]["content"])
        last = fake.chat_requests()[-1]["messages"]
        self.assertLessEqual(sum(estimate_tokens(m["content"]) for m in last),
                             int(1500 * 0.75))

    def test_problem_moves_into_the_system_prompt_once_it_is_trimmed_away(self):
        fake, session = self.start(num_ctx=1500)
        list(session.ask("PC is slow"))
        self.assertFalse(session.issue_in_prompt)
        for number in range(8):
            list(session.ask(f"question {number} " + "detail " * 60))
        self.assertTrue(session.issue_in_prompt)
        requests = fake.chat_requests()
        self.assertNotIn("ORIGINAL PROBLEM", requests[0]["messages"][0]["content"])
        last = requests[-1]["messages"]
        self.assertIn("ORIGINAL PROBLEM", last[0]["content"])
        self.assertIn("PC is slow", last[0]["content"])
        self.assertNotIn("PC is slow", [m["content"] for m in last[1:]])

    def test_reset_clears_history_and_keeps_the_problem_in_the_system_prompt(self):
        _, session = self.start()
        list(session.ask("hi"))
        session.reset()
        self.assertEqual(session.history, [])
        self.assertIn("PC is slow", session.system_prompt)
        self.assertIn("This PC runs TestOS 1", session.system_prompt)

    def test_history_budget_does_not_change_mid_conversation(self):
        _, session = self.start()
        before = session.history_budget
        session.reset()
        self.assertEqual(session.history_budget, before)

    def test_old_tool_outputs_and_answers_are_compacted_before_dropping(self):
        fake = FakeOllama().start()
        self.addCleanup(fake.stop)
        session = Session(OllamaClient(fake.url), MODEL, "BASE", "PC is slow",
                          num_ctx=1400)
        huge_result = json.dumps({
            "status": "success",
            "data": {
                "summary": "Disk 94% full",
                "filesystems": [{"path": "/var/log/" + "x" * 2400}],
            },
        })
        session.history = [
            {"role": "user", "content": "why is the disk full?"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "check_disk_space", "arguments": {}}}]},
            {"role": "tool", "tool_name": "check_disk_space",
             "content": huge_result},
            {"role": "assistant", "content": "A" * 1800},
            {"role": "user", "content": "what should I check next?"},
        ]
        session._fit()
        self.assertEqual(session.dropped_messages, 0)
        self.assertEqual(session._summaries, [])
        self.assertEqual(session.history[0]["content"], "why is the disk full?")
        self.assertEqual(session.history[-1]["content"], "what should I check next?")
        tool_message = session.history[2]
        self.assertIn("Disk 94% full", tool_message["content"])
        self.assertIn("status: success", tool_message["content"])
        self.assertLess(len(tool_message["content"]), 300)
        self.assertTrue(session.history[3]["content"].endswith(
            ANSWER_SHORTENED_MARKER))
        self.assertLess(session.estimated_tokens(),
                        int(1400 * 0.75))

    def test_dropped_turns_leave_a_bounded_summary_in_the_system_prompt(self):
        fake, session = self.start(num_ctx=1500)
        for number in range(10):
            list(session.ask(f"question {number} " + "detail " * 60))
        self.assertGreater(session.dropped_messages, 0)
        prompt = fake.chat_requests()[-1]["messages"][0]["content"]
        self.assertIn(DROPPED_SUMMARY_HEADER, prompt)
        self.assertIn("User: question", prompt)
        self.assertLessEqual(len(session._summaries), 10)
        self.assertLessEqual(
            sum(len(item) + 3 for item in session._summaries),
            session._summary_char_limit())
        self.assertLessEqual(session.estimated_tokens(),
                             int(1500 * 0.75))

    def test_structured_tool_summary_preserves_status_and_warnings(self):
        payload = json.dumps({
            "status": "unavailable",
            "warnings": ["First warning", "Second warning", "Third warning"],
            "errors": ["Tool missing"],
            "data": {"summary": "Printer status could not be read",
                     "raw": "x" * 4000},
        })
        compacted = compact_tool_content(payload)
        self.assertIn("Printer status could not be read", compacted)
        self.assertIn("status: unavailable", compacted)
        self.assertIn("First warning", compacted)
        self.assertIn("+1 more", compacted)
        self.assertIn("Tool missing", compacted)
        self.assertLess(len(compacted), 700)
        plain = compact_tool_content("y" * 2000)
        self.assertTrue(plain.endswith(TOOL_SHORTENED_MARKER))
        self.assertEqual(len(plain), 700)


class ToolLoopTests(unittest.TestCase):
    def test_tool_is_offered_run_and_the_result_sent_back(self):
        fake = FakeOllama(script=[
            {"tool_calls": [{"name": "check_disk_space", "arguments": {}}]},
            {"content": "You have 42 GB free."},
        ]).start()
        self.addCleanup(fake.stop)
        client = OllamaClient(fake.url)
        session = Session(client, MODEL, build_system_prompt("OS: TestOS", "TestOS 1", "Linux"),
                          "disk full", toolbox=disk_toolbox())
        events = list(session.ask("why is my disk full?"))

        starts = [e for e in events if isinstance(e, ToolStart)]
        dones = [e for e in events if isinstance(e, ToolDone)]
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0].display, "disk space")
        self.assertTrue(dones[0].ok)
        self.assertEqual(dones[0].output, "42 GB free")

        first = fake.chat_requests()[0]
        self.assertIn("tools", first)
        self.assertEqual(first["tools"][0]["function"]["name"], "check_disk_space")
        second = fake.chat_requests()[1]["messages"]
        self.assertEqual(second[-1]["role"], "tool")
        self.assertEqual(second[-1]["tool_name"], "check_disk_space")
        self.assertEqual(second[-1]["content"], "42 GB free")
        self.assertEqual(fake.invalid_tool_messages, [])
        self.assertIn("tool_calls", second[-2])
        self.assertEqual(session.history[-1]["content"], "You have 42 GB free.")
        stats = events[-1]
        self.assertIsInstance(stats, SessionStats)
        self.assertEqual(stats.tool_calls, 1)

    def test_tool_list_is_withheld_after_the_limit(self):
        fake = FakeOllama(script=[
            {"tool_calls": [{"name": "check_disk_space", "arguments": {}}]},
            {"content": "Done."},
        ]).start()
        self.addCleanup(fake.stop)
        client = OllamaClient(fake.url)
        session = Session(client, MODEL, "BASE", "disk", toolbox=disk_toolbox())
        session.max_tool_calls = 1
        list(session.ask("disk?"))
        self.assertIn("tools", fake.chat_requests()[0])
        self.assertNotIn("tools", fake.chat_requests()[1])

    def test_asking_for_a_tool_after_the_limit_stops_the_question(self):
        fake = FakeOllama(script=[
            {"tool_calls": [{"name": "check_disk_space", "arguments": {}}]},
            {"tool_calls": [{"name": "check_disk_space", "arguments": {}}]},
        ]).start()
        self.addCleanup(fake.stop)
        client = OllamaClient(fake.url)
        session = Session(client, MODEL, "BASE", "disk", toolbox=disk_toolbox())
        session.max_tool_calls = 1
        events = list(session.ask("disk?"))
        self.assertTrue(any(isinstance(e, Notice) for e in events))
        self.assertEqual(session.history, [])  # the whole turn was dropped

    def test_invalid_arguments_become_an_error_result_for_the_model(self):
        tool = Tool(
            name="check_recent_errors", description="errors",
            parameters={"type": "object", "properties": {
                "hours": {"type": "integer", "minimum": 1, "maximum": 72}},
                "required": ["hours"]},
            handler=lambda args, ctx: "should not run",
        )
        context = ToolContext(family="Linux")
        box = Toolbox([tool], context, permissions=PermissionManager(confirmer=lambda t: True))
        fake = FakeOllama(script=[
            {"tool_calls": [{"name": "check_recent_errors", "arguments": {"hours": 500}}]},
            {"content": "I could not check that."},
        ]).start()
        self.addCleanup(fake.stop)
        session = Session(OllamaClient(fake.url), MODEL, "BASE", "errors", toolbox=box)
        events = list(session.ask("errors?"))
        done = [e for e in events if isinstance(e, ToolDone)][0]
        self.assertFalse(done.ok)
        self.assertIn("at most 72", done.output)
        self.assertIn("Error:", fake.chat_requests()[1]["messages"][-1]["content"])

    def test_huge_tool_results_drop_the_question_instead_of_breaking_the_context(self):
        fake = FakeOllama(script=[
            {"tool_calls": [{"name": "check_disk_space", "arguments": {}}]},
        ]).start()
        self.addCleanup(fake.stop)
        client = OllamaClient(fake.url)
        big = disk_toolbox(handler=lambda args, ctx: "z" * 5000)
        big.max_output_chars = 10000
        session = Session(client, MODEL, "BASE", "disk", num_ctx=1200, toolbox=big)
        events = list(session.ask("disk?"))
        self.assertTrue(any(isinstance(e, Notice) and "too big" in e.text for e in events))
        self.assertEqual(session.history, [])

    def test_verbose_checks_in_one_turn_are_compacted_instead_of_dropping_it(self):
        fake = FakeOllama(script=[
            {"tool_calls": [{"name": "check_disk_space", "arguments": {}}]},
            {"tool_calls": [{"name": "check_disk_space", "arguments": {}}]},
            {"tool_calls": [{"name": "check_disk_space", "arguments": {}}]},
            {"content": "The disk is nearly full."},
        ]).start()
        self.addCleanup(fake.stop)

        def verbose(args, ctx):
            return json.dumps({
                "status": "success",
                "data": {
                    "summary": "Disk 91% full",
                    "details": [{"path": "/var/log/" + "x" * 1200}],
                },
            })

        box = disk_toolbox(handler=verbose)
        session = Session(OllamaClient(fake.url), MODEL, "BASE", "disk?",
                          num_ctx=1500, toolbox=box)
        events = list(session.ask("disk?"))
        self.assertFalse(any(isinstance(e, Notice) for e in events))
        self.assertEqual(session.history[-1]["content"], "The disk is nearly full.")
        tools = [m for m in session.history if m.get("role") == "tool"]
        self.assertEqual(len(tools), 3)
        self.assertIn("Disk 91% full", tools[0]["content"])
        self.assertLess(len(tools[0]["content"]), 300)
        self.assertLess(len(tools[1]["content"]), 300)
        # The freshest measurement stays complete for the model's next round.
        self.assertGreater(len(tools[2]["content"]), 1000)
        self.assertIn("/var/log/", tools[2]["content"])
        last_request = fake.chat_requests()[-1]["messages"]
        self.assertEqual(last_request[-1]["role"], "tool")
        self.assertEqual(last_request[-1]["content"], tools[2]["content"])
        earlier_tools = [m for m in last_request if m.get("role") == "tool"][:-1]
        self.assertEqual(len(earlier_tools), 2)
        for message in earlier_tools:
            self.assertIn("Disk 91% full", message["content"])
            self.assertNotIn("/var/log/", message["content"])

    def test_ask_user_reaches_the_model_as_a_tool_result(self):
        seen = []

        def asker(question, options):
            seen.append((question, options))
            return options[1]

        tool = Tool(
            name="ask_user", description="ask",
            parameters={"type": "object", "properties": {
                "question": {"type": "string"},
                "options": {"type": "array", "items": {"type": "string"},
                            "minItems": 2, "maxItems": 4}},
                "required": ["question", "options"]},
            handler=ask_user,
        )
        box = Toolbox([tool], ToolContext(family="Linux", asker=asker),
                      permissions=PermissionManager(confirmer=lambda t: True))
        fake = FakeOllama(script=[
            {"tool_calls": [{"name": "ask_user", "arguments": {
                "question": "Does it happen on Wi-Fi too?",
                "options": ["Yes", "No"]}}]},
            {"content": "Thanks."},
        ]).start()
        self.addCleanup(fake.stop)
        session = Session(OllamaClient(fake.url), MODEL, "BASE", "wifi", toolbox=box)
        list(session.ask("wifi?"))
        self.assertEqual(seen, [("Does it happen on Wi-Fi too?", ["Yes", "No"])])
        self.assertIn("The user answered: No", fake.chat_requests()[1]["messages"][-1]["content"])

    def test_no_toolbox_means_a_plain_request(self):
        fake = FakeOllama().start()
        self.addCleanup(fake.stop)
        session = Session(OllamaClient(fake.url), MODEL, "BASE", "slow")
        list(session.ask("slow"))
        self.assertNotIn("tools", fake.chat_requests()[0])


if __name__ == "__main__":
    unittest.main()
