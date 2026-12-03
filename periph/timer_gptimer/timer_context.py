#!/usr/bin/env python3
"""timer_context.py: GPTIMER adapter of periph/detect.py (role "timer", IP timer_gptimer: AM13E230x TIMG and MSPM0 TIMG/TIMA, one IP).

timer_stage(project, build, source) gives what a DShot question needs from the timer IP, from the SysConfig device and the build's own macros:
  sdk_variant         am13 | mspm0 | mspm33, from the SysConfig device name
  bus_clock           the BUSCLK macro of that SDK (gptimer.SDK_PROFILE) and its value from the build compiler
  event_routes        every DL_Timer*_enableEvent(instance, route, mask) of the source, with the route named as the physical register (GEN_EVENT0 / GEN_EVENT1)
  dma_triggers        every DL_DMA_TRIGGER_SOURCE_<TIM>_GEN_EVENT<n> of the source (AM13: the timer event feeds the DMA directly)
  not_established     what this stage does not give (clock divide and prescale of the instance, capture edge, event-fabric channels): timer_events.py and config_calls.py
compare_clock() tests a firmware clock number against the bus clock. runtime_writes() lists every DL_Timer* setter call outside the generated init.
Standard library only."""
from __future__ import annotations

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIRMWARE = HERE.parent.parent / "firmware"
for p in (str(HERE), str(HERE.parent), str(FIRMWARE)):
    if p not in sys.path:
        sys.path.insert(0, p)
import gptimer  # noqa: E402

# the DL_Timer calls that change timer state (interrupt masks and clears are not listed, a DMA / ADC event enable is)
SETTER_API = re.compile(r"^DL_Timer[AG]?_(?:set|init|config|enable|disable|start|stop|reset|override)(?!Interrupt|Clock$)\w*$|^HAL_setTIMERPrescaler$|^HAL_setDSHOTTIMER")

TIMER_COUNT_WRITE = r"\bDL_Timer\w*_setTimerCount\s*\(.*CLK_CNT\("        # a timer counter preload from a CLK_CNT(...) value, as regex text for a larger search (DShot reply delay)
ENABLE_EVENT = re.compile(r"\b(DL_Timer[AG]?_enableEvent)\s*\(\s*(\w+)\s*,\s*(\w+)\s*,\s*([^;]*?)\)\s*;", re.S)
DMA_TRIGGER = re.compile(r"\bDL_DMA_TRIGGER_SOURCE_(TIM[GA]\d+)_\d+_GEN_EVENT(\d)\b")


def event_register(route: str) -> str:
    """The physical event register of a DriverLib route name. AM13: DL_TIMER_GEN_EVENT0/1 and DL_TIMERG_GEN_EVENT0/1 name GEN_EVENT0/1.
    MSPM0: DL_TIMER_EVENT_ROUTE_1 is GEN_EVENT0 and DL_TIMER_EVENT_ROUTE_2 is GEN_EVENT1 (the route number is one above the register number). '' for any other name."""
    m = re.fullmatch(r"DL_TIMER[AG]?_GEN_EVENT([01])", route)
    if m:
        return f"GEN_EVENT{m.group(1)}"
    m = re.fullmatch(r"DL_TIMER[AG]?_EVENT_ROUTE_([12])", route)
    return f"GEN_EVENT{int(m.group(1)) - 1}" if m else ""


def code_without_comments(text: str) -> str:
    return re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S))


def event_routes(text: str) -> list[dict]:
    code = code_without_comments(text)
    return [{"instance": m.group(2), "route": m.group(3), "register": event_register(m.group(3)), "mask": " ".join(m.group(4).split()),
             "line": code.count("\n", 0, m.start()) + 1} for m in ENABLE_EVENT.finditer(code)]


def dma_triggers(text: str) -> list[dict]:
    code = code_without_comments(text)
    return [{"instance": m.group(1), "register": f"GEN_EVENT{m.group(2)}", "line": code.count("\n", 0, m.start()) + 1} for m in DMA_TRIGGER.finditer(code)]


def timer_stage(project: Path, build: str, source: Path) -> dict:
    import detect
    project = Path(project)
    found = detect.ips(project)
    device = found.get("device", "unknown")
    sdk = gptimer.sdk_variant(device)
    out = {"ip": "timer_gptimer", "device": device, "sdk_variant": sdk, "source": str(source), "bus_clock": None, "event_routes": [], "dma_triggers": [],
           "not_established": ["clock divide and prescale of the timer instance (timer_events.py)", "capture edge and zero-on-edge setting (config_calls.py)",
                               "event-fabric publisher and subscriber channels (MSPM0 FPUB and FSUB)"]}
    if not sdk:
        out["unsupported"] = f"device {device} is not an AM13, MSPM0 or MSPM33 device: the GPTIMER clock macros of its SDK are not known"
        return out
    macro = gptimer.SDK_PROFILE[sdk]["bus_macro"]
    header = project / build / "syscfg" / gptimer.SDK_PROFILE[sdk]["generated_header"]          # the generated SysConfig header holds the clock macros; a source may not include it
    value = gptimer.evaluate(project, build, str(source), [macro]).get(macro)
    if value is None and header.is_file():
        value = gptimer.evaluate(project, build, str(source), [macro], include=str(header)).get(macro)
    out["bus_clock"] = {"macro": macro, "hz": value}
    text = Path(source).read_text(errors="replace")
    out["event_routes"] = event_routes(text)
    out["dma_triggers"] = dma_triggers(text)
    return out


def compare_clock(stage: dict, firmware_expr: str, firmware_hz: int) -> dict:
    """Firmware clock macro against the timer's BUSCLK: status equal | differ | not established, and a sentence that starts with the status."""
    bus = stage.get("bus_clock") or {}
    if not bus.get("hz"):
        why = stage.get("unsupported") or f"the compiler gave no value for {bus.get('macro', 'the BUSCLK macro')}"
        return {"status": "not established", "text": f"timer clock check not established: {why}"}
    status = "equal" if bus["hz"] == firmware_hz else "differ"
    return {"status": status, "text": f"firmware clock {firmware_expr} = {firmware_hz} Hz is {status} to the timer BUSCLK {bus['macro']} = {bus['hz']} Hz "
                                      f"(GPTIMER, {stage['sdk_variant']} SDK; the clock divide and prescale of the instance are not read here)"}


def runtime_writes(project: Path, build: str) -> list[str]:
    import compare_context
    return compare_context.application_lines(Path(project), build, SETTER_API, "GPTIMER")
