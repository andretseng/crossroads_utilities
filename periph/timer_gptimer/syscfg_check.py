#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""syscfg_check.py PROJECT --build B --source FILE --function FN --instance TIMx --clock HZ [--json] : ask SysConfig whether it computes the same timer setup as the compiler does (2026-11-25).

Moved from firmware/syscfg_timer_check.py (2026-12-03; the old command stays as a wrapper). The SysConfig Timer module path and the timerClkDiv text come from gptimer.SDK_PROFILE of the project's SDK
(MSPM0: /ti/driverlib/TIMER, timerClkDiv = N; AM13E230x: /drivers/timer, timerClkDiv = "DL_TIMER_CLOCK_DIVIDE_N").

The firmware sets some timers at run time (boot project: DL_Timer_initTimerMode ...), so SysConfig's generated code does not contain them. SysConfig's Timer module is still the vendor's own calculator
(`LOAD = timerPeriod * timerClockFreq - 1`, `timerClkFreq = timerClkSrc / (timerClkDiv * timerClkPrescale)`) and validator (16 / 32 bit counters, prescaler rules). So:
  1. gptimer.py gives, from the compiler, each setup of the function: clock divide, prescale, LOAD, the period in seconds  (a helper called from two places gives two setups)
  2. a copy of the project's .syscfg gets one extra Timer instance per setup with that clock divide, prescale and the period in time units (syscfg_run.py whatif; the project is not touched)
  3. SysConfig's generated LOAD_VALUE of that instance is compared with the compiler's LOAD; SysConfig's errors and warnings are printed (what it refuses is a finding)
  `agree` = the same LOAD for the same time; `differ` = look at the code and at the SysConfig formula again. MSPM0 DriverLib timers (the TIMER module); other families say so.
Every result is a ledger fact. Standard library only."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIRMWARE = HERE.parent.parent / "firmware"
ROOT = HERE.parent.parent
for p in (str(FIRMWARE), str(HERE), str(ROOT / "ledger"), str(ROOT / "periph")):
    sys.path.insert(0, p)
import detect  # noqa: E402
import gptimer  # noqa: E402
import ledger  # noqa: E402
import syscfg_graph  # noqa: E402
import syscfg_run  # noqa: E402


def assignments(var: str, name: str, sdk: str, divide: int, prescale: int, seconds: float) -> list[str]:
    """The SysConfig lines that add one Timer instance with this clock divide, prescale and period; the divide text follows the SDK."""
    return [f"const {name} = {var}.addInstance()", f'{name}.$name = "{name}"', f'{name}.timerClkSrc = "BUSCLK"',
            f"{name}.timerClkDiv = {gptimer.SDK_PROFILE[sdk]['clk_div_text'].format(n=divide)}", f"{name}.timerClkPrescale = {prescale + 1}", f'{name}.timerPeriod = "{seconds * 1e6:.6f}us"']


def main(argv=None, tool_path: str | None = None) -> int:
    p = argparse.ArgumentParser(prog="syscfg_timer_check.py")
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("--source", required=True)
    p.add_argument("--function", required=True); p.add_argument("--instance", required=True); p.add_argument("--clock", required=True, type=int)
    p.add_argument("--json", action="store_true")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    argv_rec = sys.argv[1:] if argv is None else list(argv)
    me = tool_path or str(Path(__file__).resolve())
    project = Path(a.project).expanduser().resolve()
    try:
        adapter = detect.adapter(project, "timer")
    except detect.Unsupported as e:
        print(f"syscfg_timer_check: {e}", file=sys.stderr); return 3
    found = detect.ips(project)
    sdk = gptimer.sdk_variant(found.get("device", "")) if adapter else "mspm0"          # no SysConfig timer IP found: the MSPM0 form this tool always used
    if not sdk:
        print(f"syscfg_timer_check: device {found.get('device')} is not an AM13, MSPM0 or MSPM33 device: no SysConfig Timer module form is known", file=sys.stderr); return 3
    model = gptimer.model(project, a.build, a.source, a.function, a.instance, a.clock)
    if model.get("unsupported"):
        print(f"syscfg_timer_check: not modelled by the compiler side: {model['unsupported']}", file=sys.stderr); return 3
    cfg = syscfg_graph.syscfg_file(project)
    if not cfg:
        print("syscfg_timer_check: no .syscfg in the project", file=sys.stderr); return 2
    text = cfg.read_text(errors="replace")
    module_path = gptimer.SDK_PROFILE[sdk]["syscfg_module"]
    mod = re.search(r'const\s+(\w+)\s*=\s*scripting\.addModule\("' + re.escape(module_path) + r'"', text)
    if not mod:
        print(f"syscfg_timer_check: the project's .syscfg has no {module_path} module ({sdk} SDK GPTIMER Timer module only)", file=sys.stderr); return 2
    var = mod.group(1)
    rows = []
    for i, v in enumerate(model["variants"], 1):
        name = f"XCHK{i}"
        seconds = v["period_seconds"]
        assigns = assignments(var, name, sdk, v["divide"], v["prescale"], seconds)
        mode = syscfg_run._project_mode(str(project), a.build)
        if mode.get("blocked"):
            print("syscfg_timer_check: " + "; ".join(mode["asks"]), file=sys.stderr); return 3
        res = syscfg_run.calculate(mode, "whatif", assigns)
        wi = res.get("whatif") or {}
        vals = ((wi.get("facts") or {}).get("values") or {})
        got = next((x for k, x in vals.items() if k.startswith(name) and k.endswith("LOAD_VALUE")), None)
        sc_load = int(re.sub(r"\D", "", str(got["value"]))) if got else None
        verdict = "agree" if sc_load == v["period_register"] else ("differ" if sc_load is not None else "not computed")
        rows.append({"call_site_line": v["call_site_line"], "compiler_load": v["period_register"], "syscfg_load": sc_load, "seconds": seconds, "divide": v["divide"], "prescale": v["prescale"],
                     "verdict": verdict, "errors": wi.get("errors") or [], "warnings": wi.get("warnings") or []})
    # v2r4 2026-11-26: a run with a wrong --clock recorded "differ" facts that then conflicted with the right run for ever. SysConfig knows the clock: its
    # LOAD for the same seconds gives it. A wrong argument or a result SysConfig could not compute records nothing.
    for r in rows:
        if r["verdict"] == "differ":
            hz = (r["syscfg_load"] + 1) * r["divide"] * (r["prescale"] + 1) / r["seconds"]
            if abs(hz - a.clock) > 0.005 * a.clock:
                print(f"syscfg_timer_check: --clock {a.clock} is not the timer source clock of this project: SysConfig's BUSCLK is about {hz:.0f} Hz. "
                      f"Nothing recorded. Run again with the clock from syscfg_run.py facts (probably --clock {float(f'{hz:.3g}'):.0f})", file=sys.stderr)
                return 4
    bad = [r for r in rows if r["verdict"] == "not computed"]
    if bad:
        print(f"syscfg_timer_check: SysConfig computed no LOAD for {len(bad)} setup(s); nothing recorded for them: {[r['errors'][:2] for r in bad]} "
              f"(check --clock {a.clock})", file=sys.stderr)
    rows = [r for r in rows if r["verdict"] != "not computed"]
    if not rows:
        return 4
    for r in rows:
        where = f" (call at line {r['call_site_line']})" if r["call_site_line"] else ""
        text_ = (f"{a.instance} in {a.function}(){where}: compiler LOAD {r['compiler_load']} for {r['seconds']:.9g} s (divide {r['divide']}, prescale {r['prescale']}); "
                 f"SysConfig's Timer module computes LOAD {r['syscfg_load']} for the same period and clock: {r['verdict']}" + (f"; SysConfig errors: {r['errors'][:2]}" if r["errors"] else ""))
        r["text"] = text_
        r["fact"] = ledger.record_fact("syscfg_timer_check", argv_rec, "derived", str(cfg), 1, 1, f"{a.instance} SysConfig cross-check at {a.clock} Hz{where}", r["verdict"], text=text_, name=f"{a.function}()", build=a.build, tool_path=me)
    if a.json:
        print(json.dumps(rows, indent=1, default=str)); return 0
    for r in rows:
        print(f"{('[' + r['fact'] + '] ') if r['fact'] else ''}{r['text']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
