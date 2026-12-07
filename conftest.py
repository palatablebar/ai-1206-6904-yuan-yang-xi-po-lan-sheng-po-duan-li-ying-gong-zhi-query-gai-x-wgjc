"""Pytest bootstrap: make the src-layout package importable without an editable install.

The project is documented to run with ``PYTHONPATH=src`` (see README.md and the
Dockerfile). This conftest keeps bare ``pytest`` invocations working from the
repository root as well.
"""

import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
