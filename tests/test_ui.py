"""Tests for the plain terminal UI helpers."""

import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

from pcaid.ui import Console


class MenuTests(unittest.TestCase):
    def setUp(self):
        self.console = Console(color=False)

    def menu(self, typed, options=("Yes", "No", "Not sure")):
        with mock.patch("builtins.input", side_effect=typed), redirect_stdout(io.StringIO()):
            return self.console.ask_menu("Question?", list(options))

    def test_number_picks_an_option(self):
        self.assertEqual(self.menu(["2"]), "No")

    def test_zero_then_typed_answer(self):
        self.assertEqual(self.menu(["0", "sometimes"]), "sometimes")

    def test_typed_answer_directly(self):
        self.assertEqual(self.menu(["only at night"]), "only at night")

    def test_empty_input_asks_again(self):
        self.assertEqual(self.menu(["", "", "3"]), "Not sure")

    def test_out_of_range_number_asks_again(self):
        self.assertEqual(self.menu(["9", "1"]), "Yes")

    def test_eof_returns_empty(self):
        with mock.patch("builtins.input", side_effect=EOFError), redirect_stdout(io.StringIO()):
            self.assertEqual(self.console.ask_menu("Q?", ["a", "b"]), "")


class ConfirmTests(unittest.TestCase):
    def confirm(self, answer):
        with mock.patch("builtins.input", return_value=answer), redirect_stdout(io.StringIO()):
            return Console(color=False).confirm("Do it?")

    def test_yes_variants(self):
        for answer in ("y", "Y", "yes", "YES"):
            self.assertTrue(self.confirm(answer))

    def test_everything_else_is_no(self):
        for answer in ("", "n", "no", "maybe"):
            self.assertFalse(self.confirm(answer))

    def test_eof_is_no(self):
        with mock.patch("builtins.input", side_effect=EOFError), redirect_stdout(io.StringIO()):
            self.assertFalse(Console(color=False).confirm("Do it?"))


class ColourTests(unittest.TestCase):
    def test_colour_can_be_switched_off(self):
        console = Console(color=False)
        self.assertEqual(console.red("x"), "x")
        self.assertEqual(console.bold("x"), "x")

    def test_colour_can_be_switched_on(self):
        console = Console(color=True)
        self.assertIn("\033[31m", console.red("x"))


if __name__ == "__main__":
    unittest.main()
