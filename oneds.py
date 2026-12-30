#!/usr/bin/env python3
"""Root CLI entry point for OneDS."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys

_ROOT_DIR = Path(__file__).resolve().parent

if importlib.util.find_spec("ndspy") is None:
    _venv_python = (
        _ROOT_DIR / ".venv" / ("Scripts" if os.name == "nt" else "bin") / (
            "python.exe" if os.name == "nt" else "python"
        )
    )
    if _venv_python.exists() and Path(sys.executable).resolve() != _venv_python.resolve():
        os.execv(str(_venv_python), [str(_venv_python), __file__, *sys.argv[1:]])
    print(
        "Error: missing dependency 'ndspy'. Run 'uv sync' (or activate your virtual environment).",
        file=sys.stderr,
    )
    raise SystemExit(1)

_SRC_DIR = str(_ROOT_DIR / "src")
# Ensure src/oneds takes precedence over this top-level oneds.py script.
sys.path = [
    _SRC_DIR,
    *(p for p in sys.path if p != _SRC_DIR and Path(p or ".").resolve() != _ROOT_DIR),
]

from oneds.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
