"""PyInstaller entry point for the IT model-distribution tool."""
import sys

from pcaid.model_admin import main

if __name__ == "__main__":
    sys.exit(main())
