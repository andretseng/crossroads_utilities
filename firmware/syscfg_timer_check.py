#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""syscfg_timer_check.py PROJECT --build B --source FILE --function FN --instance TIMx --clock HZ [--json] : wrapper of periph/timer_gptimer/syscfg_check.py (moved 2026-12-03; same arguments, same output).
Standard library only."""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "periph" / "timer_gptimer"))
import syscfg_check  # noqa: E402


def main(argv=None) -> int:
    return syscfg_check.main(argv, tool_path=str(Path(__file__).resolve()))


if __name__ == "__main__":
    raise SystemExit(main())
