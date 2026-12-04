"""
ui.py - the small terminal interface shared by the chat and menus.

This is deliberately plain input()/print(): it works in every terminal on
Windows, macOS and Linux, including remote sessions. Step 6 in PROJECT.md is
about making this nicer (live status, arrow-key menus); the rest of the
program does not depend on how it looks.

Colours are only used when stdout is a real terminal and NO_COLOR is unset.
"""
from __future__ import annotations

import os
import sys
from typing import Optional

RESET = "\033[0m"
DIM = "\033[2m"
BOLD = "\033[1m"
RED = "\033[31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
BLUE = "\033[34m"


class Console:
    def __init__(self, color: Optional[bool] = None):
        if color is None:
            color = bool(getattr(sys.stdout, "isatty", lambda: False)()) and "NO_COLOR" not in os.environ
        self.color = bool(color)
        # Windows consoles need this call before they understand ANSI codes.
        if self.color and os.name == "nt":
            try:
                os.system("")
            except Exception:
                pass

    def _paint(self, text: str, code: str) -> str:
        return f"{code}{text}{RESET}" if self.color else text

    def dim(self, text: str) -> str:
        return self._paint(text, DIM)

    def bold(self, text: str) -> str:
        return self._paint(text, BOLD)

    def red(self, text: str) -> str:
        return self._paint(text, RED)

    def green(self, text: str) -> str:
        return self._paint(text, GREEN)

    def yellow(self, text: str) -> str:
        return self._paint(text, YELLOW)

    def blue(self, text: str) -> str:
        return self._paint(text, BLUE)

    def print(self, text: str = "") -> None:
        print(text)

    def line(self, label: str, text: str = "") -> None:
        print(f"{self.bold(label)} {text}".rstrip())

    # -- interaction --------------------------------------------------------

    def ask_problem(self) -> str:
        try:
            return input("Describe the problem: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return ""

    def ask_menu(self, question: str, options: list) -> str:
        """Show a question with numbered options. Returns the chosen text.

        The user can also type a different answer (option 0). Empty input
        repeats the menu. Raises EOFError/KeyboardInterrupt to the caller.
        """
        print()
        print(self.bold(question))
        for index, option in enumerate(options, 1):
            print(f"  {index}) {option}")
        print("  0) None of these - type my own answer")
        while True:
            try:
                raw = input("Choice [1-%d, 0]: " % len(options)).strip()
            except EOFError:
                print()
                return ""
            if not raw:
                continue
            if raw.isdigit():
                number = int(raw)
                if 1 <= number <= len(options):
                    return str(options[number - 1])
                if number == 0:
                    typed = input("Your answer: ").strip()
                    if typed:
                        return typed
                continue
            # A typed answer is allowed even without choosing 0 first.
            return raw

    def confirm(self, preview: str) -> bool:
        print()
        print(self.yellow(preview))
        try:
            answer = input("Allow this change? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return False
        return answer in ("y", "yes")

    def confirm_simple(self, prompt: str) -> bool:
        try:
            answer = input(prompt).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return False
        return answer in ("y", "yes")

    def confirm_export(self) -> bool:
        """Consent for a support-bundle export. The preview already asked the question."""
        try:
            answer = input("").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return False
        return answer in ("y", "yes")
