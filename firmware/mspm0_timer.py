#!/usr/bin/env python3
"""mspm0_timer.py : moved to periph/timer_gptimer/gptimer.py (2026-12-03); this re-export keeps `import mspm0_timer` working for callers outside the repo. Standard library only."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "periph" / "timer_gptimer"))
from gptimer import *  # noqa: E402,F401,F403
from gptimer import model, evaluate, call_sites, configured_in, split_args, struct_fields  # noqa: E402,F401
