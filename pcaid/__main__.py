"""Allow `python -m pcaid ...` as the single-command entry point."""
import sys

from .chat import main

if __name__ == "__main__":
    sys.exit(main())
