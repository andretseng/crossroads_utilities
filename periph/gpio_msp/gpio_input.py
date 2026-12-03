#!/usr/bin/env python3
"""gpio_input.py: MSP GPIO adapter of periph/detect.py (role "gpio", IP gpio_msp: DriverLib DL_GPIO_* on AM13E230x and MSPM0).

What a DShot question needs from the GPIO IP: how a pin becomes readable and how its level is read. Each pattern is the DriverLib call and the meaning of that call;
which pin it names and when it runs are not established here (gpio_pads.py names the pad, func_actions.py gives the call order).
Standard library only."""
from __future__ import annotations

import re

# (regex over a compiled code line, meaning): the first line that matches gives the fact
PIN_INPUT = [
    (re.compile(r"DL_GPIO_initDigitalInput\s*\(\s*\w*PINCM\w*\s*\)"), "the pin is switched to a plain digital input before it is read"),
    (re.compile(r"DL_GPIO_setInputEnableBit\s*\([^;]*DL_GPIO_INPUT_ENABLE\b"), "the input buffer of the pin is enabled with DL_GPIO_setInputEnableBit (the pin keeps its timer function)"),
]
LEVEL_READ = r"DL_GPIO_readPins"      # the call that gives the pin level, as regex text for a larger pattern


def pin_input(rows: list[dict]) -> dict | None:
    """{"line", "code", "meaning"} of the first compiled row that makes a pin an input (rows: {"line", "code"}), None when no row does."""
    for pattern, meaning in PIN_INPUT:
        row = next((r for r in rows if pattern.search(r.get("code") or "")), None)
        if row:
            return {"line": row["line"], "code": (row["code"] or "").strip(), "meaning": meaning}
    return None
