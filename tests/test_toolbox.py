"""
Tests for pcaid.toolbox: argument validation, output caps, error containment
and the permission gate. No real PC access is involved.

Run from the project root:
    python -m unittest discover -s tests -v
"""
import unittest
from unittest import mock

from pcaid.permissions import (APPROVAL_REQUIRED, BLOCKED, PRIVILEGED, READ,
                               READ_ONLY, WRITE, ChangePreview,
                               PermissionManager)
from pcaid.toolbox import (MAX_OUTPUT_CHARS, Tool, ToolArgumentError, ToolContext,
                           Toolbox, describe_call, validate_arguments)


def make_tool(name="probe", tier=READ_ONLY, handler=None, parameters=None, preview=None):
    return Tool(
        name=name,
        description="test tool",
        parameters=parameters or {"type": "object", "properties": {},
                                  "additionalProperties": False},
        handler=handler or (lambda args, ctx: "ok"),
        tier=tier,
        preview=preview,
    )


class ValidationTests(unittest.TestCase):
    def test_required_argument(self):
        tool = make_tool(parameters={
            "type": "object",
            "properties": {"hours": {"type": "integer"}},
            "required": ["hours"],
        })
        with self.assertRaisesRegex(ToolArgumentError, "needs the argument 'hours'"):
            validate_arguments(tool, {})

    def test_unknown_argument_is_rejected(self):
        tool = make_tool()
        with self.assertRaisesRegex(ToolArgumentError, "no argument named 'oops'"):
            validate_arguments(tool, {"oops": 1})

    def test_integer_coercion_and_range(self):
        tool = make_tool(parameters={
            "type": "object",
            "properties": {"hours": {"type": "integer", "minimum": 1, "maximum": 72}},
        })
        self.assertEqual(validate_arguments(tool, {"hours": "24"}), {"hours": 24})
        with self.assertRaisesRegex(ToolArgumentError, "at most 72"):
            validate_arguments(tool, {"hours": 99})
        with self.assertRaisesRegex(ToolArgumentError, "whole number"):
            validate_arguments(tool, {"hours": 1.5})

    def test_enum(self):
        tool = make_tool(parameters={
            "type": "object",
            "properties": {"mode": {"type": "string", "enum": ["a", "b"]}},
        })
        self.assertEqual(validate_arguments(tool, {"mode": "a"}), {"mode": "a"})
        with self.assertRaisesRegex(ToolArgumentError, "must be one of"):
            validate_arguments(tool, {"mode": "c"})

    def test_string_lengths(self):
        tool = make_tool(parameters={
            "type": "object",
            "properties": {"text": {"type": "string", "minLength": 2, "maxLength": 5}},
        })
        with self.assertRaisesRegex(ToolArgumentError, "too short"):
            validate_arguments(tool, {"text": "a"})
        with self.assertRaisesRegex(ToolArgumentError, "too long"):
            validate_arguments(tool, {"text": "abcdef"})

    def test_array_size_and_items(self):
        schema = {
            "type": "object",
            "properties": {
                "options": {"type": "array", "items": {"type": "string"},
                            "minItems": 2, "maxItems": 4},
            },
        }
        tool = make_tool(parameters=schema)
        self.assertEqual(validate_arguments(tool, {"options": ["a", "b"]}),
                         {"options": ["a", "b"]})
        with self.assertRaisesRegex(ToolArgumentError, "at least 2"):
            validate_arguments(tool, {"options": ["a"]})
        with self.assertRaisesRegex(ToolArgumentError, "must be text"):
            validate_arguments(tool, {"options": ["a", 2]})

    def test_boolean_strings(self):
        tool = make_tool(parameters={
            "type": "object",
            "properties": {"flag": {"type": "boolean"}},
        })
        self.assertIs(validate_arguments(tool, {"flag": "true"})["flag"], True)
        with self.assertRaisesRegex(ToolArgumentError, "true or false"):
            validate_arguments(tool, {"flag": "maybe"})

    def test_non_object_arguments(self):
        with self.assertRaisesRegex(ToolArgumentError, "must be an object"):
            validate_arguments(make_tool(), ["not", "a", "dict"])


class RunTests(unittest.TestCase):
    def make_box(self, tools=None, confirmer=None, allow_changes=True, log=None):
        context = ToolContext(family="Linux", allow_changes=allow_changes)
        permissions = PermissionManager(confirmer=confirmer, allow_changes=allow_changes)
        return Toolbox(tools or [make_tool()], context, permissions=permissions, log=log)

    def test_tool_defaults_to_read_only(self):
        self.assertEqual(make_tool().tier, READ_ONLY)
        self.assertFalse(ToolContext(family="Linux").allow_changes)
        self.assertFalse(PermissionManager().allow_changes)

    def test_unknown_tool_is_an_error_result(self):
        result = self.make_box().run("ghost", {})
        self.assertFalse(result.ok)
        self.assertIn("no tool named", result.content)

    def test_exception_becomes_an_error_result(self):
        def boom(args, ctx):
            raise RuntimeError("boom")
        result = self.make_box([make_tool(handler=boom)]).run("probe", {})
        self.assertFalse(result.ok)
        self.assertIn("RuntimeError: boom", result.content)

    def test_output_is_capped(self):
        result = self.make_box([make_tool(handler=lambda a, c: "x" * 5000)]).run("probe", {})
        self.assertLessEqual(len(result.content), MAX_OUTPUT_CHARS + 80)
        self.assertIn("output cut off", result.content)

    def test_structured_output_keeps_its_shape_and_is_sanitized(self):
        handler = lambda a, c: {"paths": ["/home/alice/report.txt", "ok"],
                                "token": "api_key=sk-123"}
        result = self.make_box([make_tool(handler=handler)]).run("probe", {})
        self.assertTrue(result.ok)
        self.assertIn('"paths"', result.content)
        self.assertIn("ok", result.content)
        self.assertNotIn("alice", result.content)
        self.assertNotIn("sk-123", result.content)

    def test_invalid_arguments_do_not_run_the_handler(self):
        called = []
        tool = make_tool(handler=lambda a, c: called.append(True),
                         parameters={"type": "object",
                                     "properties": {"hours": {"type": "integer"}},
                                     "required": ["hours"]})
        result = self.make_box([tool]).run("probe", {"hours": "many"})
        self.assertFalse(result.ok)
        self.assertEqual(called, [])

    def test_read_tool_runs_without_asking(self):
        asked = []
        box = self.make_box(confirmer=lambda text: asked.append(text) or True)
        result = box.run("probe", {})
        self.assertTrue(result.ok)
        self.assertEqual(asked, [])

    def test_approval_tool_needs_a_yes(self):
        asked = []
        preview = lambda args: ChangePreview(action="do the thing", undo="nothing")
        box = self.make_box([make_tool(tier=APPROVAL_REQUIRED, preview=preview)],
                            confirmer=lambda text: asked.append(text) or True)
        result = box.run("probe", {})
        self.assertTrue(result.ok)
        self.assertIn("do the thing", asked[0])
        self.assertIn("Undo: nothing", asked[0])

    def test_approval_tool_can_be_declined(self):
        preview = lambda args: ChangePreview(action="do the thing")
        box = self.make_box([make_tool(tier=APPROVAL_REQUIRED, preview=preview)],
                            confirmer=lambda text: False)
        result = box.run("probe", {})
        self.assertFalse(result.ok)
        self.assertTrue(result.declined)
        self.assertIn("did not approve", result.content)

    def test_changes_disabled_means_no_approval_tool(self):
        box = self.make_box([make_tool(tier=APPROVAL_REQUIRED)], allow_changes=False)
        result = box.run("probe", {})
        self.assertFalse(result.ok)
        self.assertIn("--allow-changes", result.content)

    def test_privileged_tool_is_refused_without_asking(self):
        asked = []
        box = self.make_box([make_tool(tier=PRIVILEGED)],
                            confirmer=lambda text: asked.append(text) or True)
        result = box.run("probe", {})
        self.assertFalse(result.ok)
        self.assertIn("administrator/root", result.content)
        self.assertEqual(asked, [])

    def test_blocked_tool_never_runs(self):
        called = []
        box = self.make_box([make_tool(tier=BLOCKED, handler=lambda a, c: called.append(1))])
        result = box.run("probe", {})
        self.assertFalse(result.ok)
        self.assertIn("blocked", result.content)
        self.assertEqual(called, [])

    def test_specs_hide_hidden_tools(self):
        hidden = make_tool("secret")
        hidden.hidden = True
        box = self.make_box([make_tool("visible"), hidden])
        self.assertEqual([s["function"]["name"] for s in box.specs()], ["visible"])
        self.assertEqual(box.names(), ["visible"])

    def test_describe_call_uses_summary(self):
        tool = make_tool()
        tool.summary = lambda args: f"checking {args.get('hours', 24)} hours"
        self.assertEqual(describe_call(tool, {"hours": 6}), "checking 6 hours")

    def test_logging_receives_start_and_done(self):
        events = []

        class Log:
            def event(self, kind, **fields):
                events.append((kind, fields))

        box = self.make_box(log=Log())
        box.run("probe", {})
        kinds = [kind for kind, _ in events]
        self.assertIn("tool_start", kinds)
        self.assertIn("tool_done", kinds)


if __name__ == "__main__":
    unittest.main()
