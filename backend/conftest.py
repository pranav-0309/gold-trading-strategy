"""Root conftest.py — ensures the `src/` package is on sys.path.

Pytest discovers test files via `testpaths = ["tests"]` (see pyproject.toml).
The `mrg` package lives in `src/`, so without help, pytest cannot import it.
This file is loaded before any test module is imported, so it can modify
sys.path in time.
"""
from __future__ import annotations

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
