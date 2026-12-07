"""PyInstaller entry point for the command-line application."""
import sys

from pcaid.chat import main

if __name__ == "__main__":
    sys.exit(main())
