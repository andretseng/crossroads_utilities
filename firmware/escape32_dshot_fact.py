#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""escape32_dshot_fact.py PROJECT --build B [--source FILE] [--clock-expr EXPR] [--json] [--runtime-writes] : wrapper of dshot/escape32.py (moved 2026-12-03; same arguments, same lines, new lines after them).
Standard library only."""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "dshot"))
import escape32  # noqa: E402


def main(argv=None) -> int:
    return escape32.main(argv, tool_path=str(Path(__file__).resolve()))


if __name__ == "__main__":
    raise SystemExit(main())
