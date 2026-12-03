#!/usr/bin/env python3
"""ccp_events.py: when a GPTIMER (AM13E230x / MSPM0) event happens in an up-counting period, and when a CCP output action reaches the pin (2026-12-03).

Timer IP knowledge only (no firmware names, no protocol rules). Source: TRM SPRUJF2A
  p.2224 up counting: "A Load event is generated when TIMx counts to TIMx.LOAD. A Zero event is generated when TIMx counts from TIMx.LOAD to the zero value."
  p.2325 CCACT_01: LACT "CCP Output Action on Load", ZACT on Zero, CUACT on compare up, CDACT on compare down
  p.2323 CCCTL_01: ZCOND "Zero Condition" (2h = falling edge of CCP), CCOND capture condition; CTRCTL.CZC selects which CCCTL's ZCOND zeroes the counter (p.2316)
Why (soft UART run 2026-12-03, session 2026-12-03T14-04-15): the model wrote "the last stop bit is held a full bit" and "a mid-byte edge does not re-time the counter":
each part was in some tool output, the composition was the model's and it was wrong. These functions give the composition.
Up-counting only; any other count mode returns None. Standard library only."""
from __future__ import annotations

import re

# tick of each event inside one up-counting period of LOAD + 1 ticks (tick 0 = the Zero event, just after LOAD)
def event_tick(event: str, load: int, cc: int | None = None) -> int | None:
    if event == "zero":
        return 0
    if event == "load":
        return load
    if event == "compare-up":
        return cc
    return None


def poll_event(code: str) -> str | None:
    """The timer event a polled status test names (direct RIS bit or DriverLib interrupt name)."""
    if re.search(r"RIS_Z_MASK|INTERRUPT_ZERO_EVENT", code):
        return "zero"
    if re.search(r"RIS_L_MASK|INTERRUPT_LOAD_EVENT", code):
        return "load"
    if re.search(r"RIS_CCU\d|CC\d_UP_EVENT|\bIO_CCU\b", code):
        return "compare-up"
    return None


def action_event(code: str) -> str | None:
    """When a write changes the pin: a CCACT output action acts at its event; a GPIO set / clear acts at once ("immediate")."""
    m = re.search(r"CCACT_01\[[^]]*\]\s*=.*?\b\w*_(LACT|ZACT|CUACT|CDACT)_", code)
    if m:
        return {"LACT": "load", "ZACT": "zero", "CUACT": "compare-up", "CDACT": "compare-down"}[m.group(1)]
    if re.search(r"DL_GPIO_(?:set|clear|toggle)Pins\s*\(", code):
        return "immediate"
    return None


def level_hold_ticks(poll: str, action: str, load: int, cc: int | None = None) -> dict | None:
    """Software polls `poll`, then writes a level that reaches the pin at `action`. Returns {"delay": ticks from the poll to the pin change,
    "last_hold": ticks the LAST written level is driven before the next poll event (when the loop then stops driving)}; None when not up-count computable."""
    period = load + 1
    tp = event_tick(poll, load, cc)
    ta = tp if action == "immediate" else event_tick(action, load, cc)
    if tp is None or ta is None:
        return None
    delay = (ta - tp) % period
    return {"delay": delay, "last_hold": period - delay if delay else period, "period": period}


def zero_condition(code: str) -> str | None:
    """Edge that zeroes the counter by a CCCTL write: 'falling' | 'rising' | 'either' | 'none' (a CCCTL write without ZCOND clears it); None if not a CCCTL write."""
    if not re.search(r"CCCTL_01\[[^]]*\]\s*=[^=]", code) and "DL_Timer_setCaptureCompareCtl" not in code:
        return None
    if "|=" in code and "ZCOND" not in code:
        return None                                        # an OR that does not touch ZCOND keeps it
    m = re.search(r"ZCOND_CC_TRIG_(FALL|RISE|EDGE)", code)
    return {"FALL": "falling", "RISE": "rising", "EDGE": "either"}[m.group(1)] if m else "none"
