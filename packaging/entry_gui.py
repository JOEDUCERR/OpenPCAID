"""PyInstaller entry point for the optional desktop application."""
import sys

from pcaid.gui import main

if __name__ == "__main__":
    sys.exit(main())
