#!/usr/bin/env python3
"""gpio_input.py: MSP GPIO adapter of periph/detect.py (role "gpio", IP gpio_ti-cortex-m: DriverLib DL_GPIO_* on AM13E230x and MSPM0).

What a DShot question needs from the GPIO IP: how a pin becomes readable and how its level is read. Each pattern is the DriverLib call and the meaning of that call;
which pin it names and when it runs are not established here (gpio_pads.py names the pad, func_actions.py gives the call order).
Standard library only."""
from __future__ import annotations

import math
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


# What each IOMUX init call leaves in the pin's pull-resistor bits (PIPU / PIPD). Each call writes the whole PINCM register (`=`), so a pull set earlier is gone
# unless the call sets it again. Source: dl_gpio.h of both SDKs, read 2026-12-03 (AM13E230x am13e230x_sdk_26_01_00_03 :316 :372 :427 :446; MSPM0 mspm0_sdk_2_11_00_07 :1910 :2007 :2085 :2108).
PULL_CALLS = [
    (re.compile(r"DL_GPIO_initDigitalOutput\s*\("), "none", "DL_GPIO_initDigitalOutput writes PINCM = PC_CONNECTED | function 1: the pull-up and the input buffer are cleared"),
    (re.compile(r"DL_GPIO_initPeripheralInputFunction\s*\("), "none", "DL_GPIO_initPeripheralInputFunction writes PINCM = function | PC_CONNECTED | INENA: no pull resistor"),
    (re.compile(r"DL_GPIO_initDigitalInput\s*\(\s*\w*PINCM"), "none", "DL_GPIO_initDigitalInput writes PINCM without a pull resistor"),
    (re.compile(r"DL_GPIO_init(?:DigitalInput|PeripheralInputFunction)Features\s*\([^;]*DL_GPIO_RESISTOR_PULL_UP"), "up", "the Features init call sets the pull-up (DL_GPIO_RESISTOR_PULL_UP)"),
    (re.compile(r"DL_GPIO_init(?:DigitalInput|PeripheralInputFunction)Features\s*\([^;]*DL_GPIO_RESISTOR_PULL_DOWN"), "down", "the Features init call sets the pull-down (DL_GPIO_RESISTOR_PULL_DOWN)"),
    (re.compile(r"DL_GPIO_init(?:DigitalInput|PeripheralInputFunction)Features\s*\([^;]*DL_GPIO_RESISTOR_NONE"), "none", "the Features init call sets no pull resistor (DL_GPIO_RESISTOR_NONE)"),
    (re.compile(r"PINCM\s*\[[^]]*\]\s*=[^=][^;]*PIPU_ENABLE"), "up", "a direct PINCM write sets PIPU (pull-up)"),
]


def pull_writes(rows: list[dict]) -> list[dict]:
    """Every compiled row (rows: {"line", "code", optional "file"}) that sets the pull state of a pin: {"line", "code", "pull" up|down|none, "meaning"}, in row order.
    Which pin each row names is not decided here (the caller matches the PINCM argument)."""
    out = []
    for r in rows:
        code = r.get("code") or ""
        for pattern, pull, meaning in PULL_CALLS:
            if pattern.search(code):
                out.append({**{k: r[k] for k in ("line", "file") if k in r}, "code": code.strip(), "pull": pull, "meaning": meaning})
                break
    return out


# Pad names. AM13E230x: hw_pinmap.h names the PINCM index by pad (IOMUX_PINCM_PA26 = 26) and the GPIO number of a pad (IOMUX_PA26_GPIO26).
# MSPM0: the device header names the pad of a PINCM index (IOMUX_PINCM3_PF_GPIOA_DIO28); a GPIOA mask bit k is PAk.
def pad_headers(project, build: str, source: str, device: str, sdk: str) -> dict:
    """{"pincm": {PINCM name: pad}, "gpio": {global GPIO number: pad}} from the vendor header found on the build's include path; {} when none is found."""
    import sys as _s
    from pathlib import Path as _P
    fw = str(_P(__file__).resolve().parents[2] / "firmware")
    if fw not in _s.path:
        _s.path.append(fw)
    import project_facts
    _, flags = project_facts.compile_command(_P(project), build, source=source)
    incs = [f[2:] for f in flags if f.startswith("-I")]
    out = {"pincm": {}, "gpio": {}, "header": None}
    if sdk == "am13":
        hdr = next((_P(d) / "hw_pinmap.h" for d in incs if (_P(d) / "hw_pinmap.h").is_file()), None)
        if hdr:
            t = hdr.read_text(errors="replace")
            out["pincm"] = {f"IOMUX_PINCM_P{l}{n}": f"P{l}{n}" for l, n in re.findall(r"\bIOMUX_PINCM_P([A-Z])(\d+)\s*=", t)}
            out["gpio"] = {int(g): f"P{l}{n}" for l, n, g in re.findall(r"#define\s+IOMUX_P([A-Z])(\d+)_GPIO(\d+)\b", t)}
            out["header"] = str(hdr)
    elif sdk in ("mspm0", "mspm33"):
        name = device.lower() + ".h"
        hdr = next((p for d in incs for p in _P(d).glob(f"ti/devices/msp/*/{name}")), None)
        if hdr:
            t = hdr.read_text(errors="replace")
            out["pincm"] = {f"IOMUX_PINCM{c}": f"P{l}{n}" for c, l, n in re.findall(r"#define\s+IOMUX_PINCM(\d+)_PF_GPIO([A-Z])_DIO(\d+)\b", t)}
            out["header"] = str(hdr)
    return out


def _mask_bit(text: str) -> int | None:
    t = re.sub(r"\(\s*u?int\d+_t\s*\)", "", text)
    t = re.sub(r"(?<=[0-9a-fA-F])[uUlL]+\b", "", t)
    if not re.fullmatch(r"[\s()0-9a-fA-FxX<>|&+*-]*", t):
        return None
    try:
        v = int(eval(t, {"__builtins__": {}}))        # digits and shift operators only (checked above)
    except Exception:
        return None
    return int(math.log2(v)) if v > 0 and v & (v - 1) == 0 else None


def pad_of_read(port: str, mask_text: str, sdk: str, headers: dict | None = None) -> str | None:
    """The pad of DL_GPIO_readPins(port, mask) with the macros already expanded: MSPM0 GPIOA bit k = PAk; AM13 GPIO0 bit k = the pad whose GPIO number is k
    (GPIO1 and up: not established, the header gives no instance base)."""
    bit = _mask_bit(mask_text)
    if bit is None:
        return None
    if sdk in ("mspm0", "mspm33"):
        m = re.fullmatch(r"GPIO([A-Z])", port)
        return f"P{m.group(1)}{bit}" if m else None
    if sdk == "am13" and port == "GPIO0":
        return f"PA{bit}" if headers is None else headers.get("gpio", {}).get(bit)
    return None


def pad_of_pincm(name: str, headers: dict) -> str | None:
    return (headers or {}).get("pincm", {}).get(name)
