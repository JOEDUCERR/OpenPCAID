"""pcaid - local, private PC troubleshooting with a small local AI model."""
import sys

__version__ = "0.6.0"

MIN_PYTHON = (3, 12)

# A clear message beats a traceback from an older interpreter. Nothing in the
# package should be imported before this check.
if sys.version_info < MIN_PYTHON:
    raise SystemExit(
        "pcaid requires Python 3.12 or newer (stable releases only). "
        f"This interpreter is {sys.version_info.major}.{sys.version_info.minor}. "
        "Install a current Python from https://python.org/downloads/."
    )
