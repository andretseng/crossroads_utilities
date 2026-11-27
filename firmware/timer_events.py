#!/usr/bin/env python3
"""timer_events.py PROJECT --build B --source FILE --function FN --instance TIMG4 [--clock EXPR] [--json]

What a TI GPTIMER does in one counter period, computed by a program from what the code writes (2026-11-24: models
kept reading a half-bit compare value as "a compare every half bit"). From the function's register writes
(config_calls): LOAD, CC_xx[i], CTRCTL. CTRCTL's fields (CM count mode, CZC zero control, REPEAT) are split by the
build's own macros and named by the register document's field description (register_index). Then, per period:
  up      : period LOAD+1 ticks; zero at tick 0, compare-up (CCU) at tick CC, load at tick LOAD
  down    : period LOAD+1 ticks; load at tick 0, compare-down (CCD) at tick LOAD-CC, zero at tick LOAD
  up/down : period 2*LOAD ticks; zero at 0, CCU at CC, load at LOAD, CCD at 2*LOAD-CC
Each event happens once per period. --clock EXPR (evaluated by c_eval at the function) turns ticks into microseconds.
Every result is a ledger fact. Standard library only.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "notes"))
sys.path.insert(0, str(HERE.parent / "ledger"))


def run_json(tool: str, *args) -> dict:
    env = {k: v for k, v in os.environ.items() if k != "LEDGER_DIR"}       # inputs are not facts of their own
    p = subprocess.run([sys.executable, str(HERE / tool), *map(str, args), "--json"], capture_output=True, text=True, timeout=900, env=env)
    return json.loads(p.stdout)


def field(defs: dict, reg_value: int, name: str) -> int | None:
    """A CTRCTL field value from the build's own mask/shift macros (*_CTRCTL_<name>_MASK / _OFS)."""
    mask_k = next((k for k in defs if k.endswith(f"_CTRCTL_{name}_MASK")), None)
    ofs_k = next((k for k in defs if k.endswith(f"_CTRCTL_{name}_OFS")), None)
    if not mask_k or not ofs_k:
        return None
    mask = int(re.search(r"0[xX]([0-9A-Fa-f]+)", defs[mask_k]).group(1), 16)
    ofs = int(re.search(r"(\d+)", defs[ofs_k]).group(1))
    return (reg_value & mask) >> ofs


def meaning(desc: str, value: int) -> str:
    """'2h = Counter counts up.' from a field description, for the field's value."""
    m = re.search(rf"(?<![0-9A-Fa-f]){value:X}h\s*=\s*(.+?)(?=\s+[0-9A-Fa-f]+h\s*=|$)", desc or "")
    return m.group(1).strip().rstrip(".") if m else ""


def epwm_events(period_reg: int, mode_value: int, compares: dict[str, int]) -> dict:
    """Build one EPWM time-base cycle from TBPRD/CTRMODE and compare values."""
    modes = {0: "up", 1: "down", 2: "up-down", 3: "frozen"}
    mode = modes.get(mode_value, "")
    period = 2 * period_reg if mode == "up-down" else period_reg + 1
    events = []
    if mode == "up":
        events = [("zero", 0)] + [(f"{k} up", v) for k, v in compares.items()] + [("period", period_reg)]
    elif mode == "down":
        events = [("period", 0)] + [(f"{k} down", period_reg - v) for k, v in compares.items()] + [("zero", period_reg)]
    elif mode == "up-down":
        events = [("zero", 0), ("period", period_reg)] + [(f"{k} up", v) for k, v in compares.items()] + \
                 [(f"{k} down", 2 * period_reg - v) for k, v in compares.items()]
    return {"mode": mode, "mode_value": mode_value, "tbprd": period_reg, "period_ticks": period,
            "events": [{"event": name, "tick": tick, "per_period": 1} for name, tick in events]}


def gptimer_model(**kwargs):
    return "gptimer"


def epwm_model(**kwargs):
    return "epwm"


MODELS = {"gptimer": gptimer_model, "epwm": epwm_model}


def clock_refusal(clock_hz: int, source: str, cpu_hz: int | None) -> str:
    """"" when --clock can be this timer's source clock, else why not. A guessed clock gave a wrong time as a fact (softuart v2r29 2026-11-27: --clock 10000000, the
    divided clock; the tool divides again). BUSCLK is MCLK or, in power domain 0, MCLK/2; with no CPUCLK_FREQ in the build nothing is checked."""
    if "MFCLK" in source:
        allowed, what = [4000000], "MFCLK is 4000000 Hz"
    elif "LFCLK" in source:
        allowed, what = [32768], "LFCLK is 32768 Hz"
    elif cpu_hz:
        allowed, what = [cpu_hz, cpu_hz // 2], f"BUSCLK is CPUCLK_FREQ {cpu_hz} Hz, or half of it for a power-domain-0 timer"
    else:
        return ""
    if clock_hz in allowed:
        return ""
    return (f"--clock {clock_hz} cannot be the source clock of this timer: {what}. Give the SOURCE clock before the divider and prescaler (the tool applies them itself). "
            "Nothing recorded.")


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in a
    a = [x for x in a if x != "--json"]
    opt = {k: a[a.index(k) + 1] for k in ("--build", "--source", "--function", "--instance", "--clock", "--model") if k in a}
    required = ("--build", "--source", "--function", "--instance", "--clock")
    missing = [key for key in required if key not in opt]
    if not a or missing:
        print("timer_events: missing project or " + ", ".join(missing), file=sys.stderr)
        return 2
    requested_model = opt.get("--model", "auto")
    if requested_model == "auto" and a:
        try:
            _calls = run_json("config_calls.py", Path(a[0]).expanduser().resolve(), "--build", opt.get("--build", ""), "--source", opt.get("--source", ""))
            if any(w.get("function") == opt.get("--function") and re.match(r"DL_Timer", str(w.get("callee") or w.get("target") or "")) for w in _calls.get("writes", [])):
                requested_model = "mspm0"                      # MSPM0 DriverLib timer calls: the MSPM0 model (2026-11-25)
        except Exception:
            pass
    if requested_model not in {"auto", *MODELS, "mspm0"}:
        print(f"unknown model: {requested_model}", file=sys.stderr)
        return 2
    project = Path(a[0]).expanduser().resolve()
    if requested_model == "mspm0":
        import mspm0_timer
        try:
            clock = int(opt["--clock"], 0) if re.fullmatch(r"(?:0x[0-9a-fA-F]+|\d+)", opt["--clock"]) else None
            if clock is None:
                clock = run_json("c_eval.py", project, "--build", opt["--build"], "--source", opt["--source"], opt["--clock"])["results"][0]["value"]
            out = mspm0_timer.model(project, opt["--build"], opt["--source"], opt["--function"], opt["--instance"], clock)
        except (OSError, ValueError, KeyError, IndexError, RuntimeError) as error:
            print(f"not modelled: {error}", file=sys.stderr); return 3
        if out.get("unsupported"):
            print(f"not modelled: {out['unsupported']}", file=sys.stderr); return 3
        try:
            cpu = run_json("c_eval.py", project, "--build", opt["--build"], "--source", opt["--source"], "CPUCLK_FREQ")["results"][0]["value"]
        except (OSError, ValueError, KeyError, IndexError, RuntimeError):
            cpu = None
        refused = clock_refusal(clock, out.get("clock_source", ""), cpu)
        if refused:
            print(f"timer_events: {refused}", file=sys.stderr); return 3
        sys.path.insert(0, str(HERE.parent / "ledger"))
        import ledger
        if as_json:
            print(json.dumps(out, indent=1)); return 0
        for v in out["variants"]:
            where = f" (call at line {v['call_site_line']})" if v["call_site_line"] else ""
            ids = []
            if ledger.folder() is not None:
                base = {"file": out["file"], "first": v["call_site_line"] or out["line"], "name": f"{opt['--function']}()", "build": opt["--build"]}
                rows = [{**base, "kind": "value", "subject": f"{out['instance']} period{where}", "value": v["period_ticks"],
                         "text": f"{out['instance']} period = {v['period_ticks']} ticks (LOAD {v['period_register']}, prescale {v['prescale']}, divide {v['divide']})"
                                 + (f" = {v['period_seconds']:.9g} s at {out['clock_hz']} Hz" if v["period_seconds"] else "") + where}]
                rows += [{**base, "kind": "value", "subject": f"{out['instance']} {e['event']}{where}", "value": e["tick"],
                          "text": f"{e['event']} once per period, at tick {e['tick']}{where}"} for e in v["events"]]
                ids = ledger.record_many("timer_events", a, str(Path(__file__).resolve()), rows)
            ids = ids or [None] * (1 + len(v["events"]))
            tag = lambda i: f"[{i}] " if i else ""
            print(f"{tag(ids[0])}{out['instance']} in {out['function']}(){where}: periodic-up; period {v['period_ticks']} ticks (LOAD {v['period_register']}); prescale {v['prescale']}, divide {v['divide']}"
                  + (f" = {v['period_seconds']:.9g} s at {out['clock_hz']} Hz" if v["period_seconds"] else "") + f"   [numbers by the build compiler, AST backend {out['backend']}]")
            for i, e in zip(ids[1:], v["events"]): print(f"{tag(i)}  {e['event']}: once per period at tick {e['tick']}")
        return 0
    writes = [w for w in run_json("config_calls.py", project, "--build", opt["--build"], opt["--source"])["writes"]
              if w["function"] == opt["--function"] and w["kind"] == "register" and w["target"].startswith(opt["--instance"] + "->")]
    last = {}
    for w in writes:                                                   # the value the function leaves in each register
        key = re.sub(r"\[.*?\]", f"[{w['index_value']}]" if w["index_value"] is not None else "", w["target"].split(".")[-1])
        if w["op"] == "=" and w["value_int"] is not None:
            last[key] = (w["value_int"], w["line"])
    load = last.get("LOAD"); ctrctl = last.get("CTRCTL")
    tbprd = next((v for k, v in last.items() if k == "TBPRD" or k.endswith("_TBPRD")), None)
    tbctl = next((v for k, v in last.items() if k == "TBCTL" or k.endswith("_TBCTL")), None)
    model = requested_model if requested_model != "auto" else ("gptimer" if load and ctrctl else "epwm" if tbprd and tbctl else "")
    if model not in MODELS:
        seen = sorted({w["target"].split(".")[-1] for w in writes})
        print(f"no model for this peripheral: {', '.join(seen)}", file=sys.stderr)
        return 3
    if model == "epwm":
        if not tbprd or not tbctl:
            print(f"no TBPRD / TBCTL write of {opt['--instance']} in {opt['--function']}()", file=sys.stderr)
            return 2
        # Field values come from the build's field macros and numeric CTRMODE meanings
        # are looked up in the indexed register description when available.
        import doc_lookup
        defs, incs = doc_lookup.macro_dump(project, opt["--build"], opt["--source"])
        regname = "TBCTL"
        mask_k = next((k for k in defs if k.endswith("_TBCTL_CTRMODE_M")), None)
        shift_k = next((k for k in defs if k.endswith("_TBCTL_CTRMODE_S")), None)
        if not shift_k:
            shift_k = next((k for k in defs if k.endswith("_TBCTL_CTRMODE_OFS")), None)
        if not mask_k or not shift_k:
            print("TBCTL.CTRMODE field macros missing", file=sys.stderr)
            return 2
        mask = int(re.search(r"0[xX]([0-9A-Fa-f]+)", defs[mask_k]).group(1), 16)
        shift = int(re.search(r"\d+", defs[shift_k]).group(0))
        mode_value = (tbctl[0] & mask) >> shift
        compares = {k: v[0] for k, v in last.items() if k in {"CMPA", "CMPB"}}
        result = epwm_events(tbprd[0], mode_value, compares)
        # Description lookup is intentionally optional: retain the numeric mode if no index exists.
        desc = ""
        docs = doc_lookup.index_docs(" ".join(i for i in incs if not i.startswith(str(project))))
        treg = next((r for _, _, regs in docs for r in regs if r.get("register") == "TBCTL" or r.get("base_name") == "TBCTL"), None)
        f = next((f for f in (treg or {}).get("fields", []) if f["name"] == "CTRMODE"), None)
        desc = f.get("description", "") if f else ""
        mode_text = meaning(desc, mode_value)
        out = {"instance": opt["--instance"], "function": opt["--function"], **result,
               "mode_text": mode_text or f"register index unavailable; numeric CTRMODE={mode_value}",
               "clock_hz": None, "period_us": None,
               "events": [{**e, "us": None} for e in result["events"]]}
        if as_json:
            print(json.dumps(out, indent=1))
        else:
            print(f"{out['instance']} in {out['function']}(): {out['mode_text']}; period {out['period_ticks']} ticks")
            for event in out["events"]: print(f"  {event['event']}: tick {event['tick']}")
        return 0
    ccs = {k: v for k, v in last.items() if re.fullmatch(r"CC_\d+\[\d+\]", k)}
    if not load or not ctrctl:
        print(f"no LOAD / CTRCTL write of {opt['--instance']} in {opt['--function']}()", file=sys.stderr)
        return 2
    import doc_lookup, register_index as RI
    defs, incs = doc_lookup.macro_dump(project, opt["--build"], opt["--source"])
    docs = doc_lookup.index_docs(" ".join(i for i in incs if not i.startswith(str(project))))
    reg = next((r for _, _, regs in docs for r in regs if r.get("base_name") == "CTRCTL" or r["register"] == "CTRCTL"), None)
    fdesc = {f["name"]: f["description"] for f in (reg or {}).get("fields", [])}
    cm, czc, repeat = (field(defs, ctrctl[0], n) for n in ("CM", "CZC", "REPEAT"))
    mode_text = meaning(fdesc.get("CM", ""), cm) if cm is not None else ""
    mode = "up/down" if re.search(r"up/down|up-down", mode_text, re.I) else "up" if re.search(r"\bup\b", mode_text, re.I) else "down" if re.search(r"down", mode_text, re.I) else ""
    L = load[0]
    period = 2 * L if mode == "up/down" else L + 1
    events = []
    if mode == "up":
        events = [("zero", 0)] + [(f"compare-up {k}", v[0]) for k, v in ccs.items()] + [("load", L)]
    elif mode == "down":
        events = [("load", 0)] + [(f"compare-down {k}", L - v[0]) for k, v in ccs.items()] + [("zero", L)]
    elif mode == "up/down":
        events = [("zero", 0)] + [(f"compare-up {k}", v[0]) for k, v in ccs.items()] + [("load", L)] + \
                 [(f"compare-down {k}", 2 * L - v[0]) for k, v in ccs.items()]
    hz = None
    if "--clock" in opt:
        r = run_json("c_eval.py", project, "--build", opt["--build"], "--at", f"{opt['--source']}:{load[1]}", opt["--clock"])
        hz = r["results"][0]["value"] if r.get("results") else None
    us = (lambda t: round(t * 1e6 / hz, 3)) if hz else (lambda t: None)
    out = {"instance": opt["--instance"], "function": opt["--function"], "mode": mode, "mode_text": mode_text, "cm": cm,
           "czc": czc, "czc_text": meaning(fdesc.get("CZC", ""), czc) if czc is not None else "",
           "repeat": repeat, "repeat_text": meaning(fdesc.get("REPEAT", ""), repeat) if repeat is not None else "",
           "load": L, "period_ticks": period, "clock_hz": hz, "period_us": us(period),
           "events": [{"event": e, "tick": t, "us": us(t), "per_period": 1} for e, t in events]}
    sys.path.insert(0, str(HERE.parent / "ledger"))
    import ledger
    if ledger.folder() is not None:
        src = str(project / opt["--source"])
        base = {"file": src, "first": ctrctl[1], "name": f"{opt['--function']}()", "build": opt["--build"]}
        rows = [{**base, "kind": "value", "subject": f"{opt['--instance']} count mode", "value": mode,
                 "text": f"{opt['--instance']} CTRCTL.CM = {cm}: {mode_text}; CZC = {czc}: {out['czc_text']}; REPEAT = {repeat}: {out['repeat_text']}"},
                {**base, "kind": "value", "subject": f"{opt['--instance']} period", "value": period,
                 "text": f"{opt['--instance']} period = {period} ticks" + (f" = {out['period_us']} us at {hz} Hz" if hz else "")}]
        rows += [{**base, "kind": "value", "subject": f"{opt['--instance']} {e['event']}", "value": e["tick"],
                  "text": f"{e['event']} once per period, at tick {e['tick']}" + (f" ({e['us']} us)" if hz else "")} for e in out["events"]]
        ids = ledger.record_many("timer_events", a, str(Path(__file__).resolve()), rows)
        out["facts"] = ids
    if as_json:
        print(json.dumps(out, indent=1))
    else:
        ids = out.get("facts") or [None] * (2 + len(out["events"]))
        tag = lambda i: f"[{i}] " if i else ""
        print(f"{tag(ids[0])}{out['instance']} in {out['function']}(): count mode {mode} (CTRCTL.CM = {cm}: {mode_text}); "
              f"zero control CZC = {czc}: {out['czc_text']}")
        print(f"{tag(ids[1])}period: {period} ticks" + (f" = {out['period_us']} us at {hz} Hz" if hz else ""))
        for i, e in zip(ids[2:], out["events"]):
            print(f"{tag(i)}  {e['event']}: once per period, at tick {e['tick']}" + (f" ({e['us']} us)" if hz else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
