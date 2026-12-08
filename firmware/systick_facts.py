#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""systick_facts.py PROJECT --build B [--clock-hz HZ] [--json] : the Arm Cortex-M SysTick timeout of a build, from the code (2026-11-25).

v2r19/v2r26: models read DL_SYSTICK_init(16000000) as a frequency (1.0 s) when it is a number of ticks, and no tool said which clock SysTick counts.
Steps, each a ledger fact:
  1. the SysConfig-generated SYSCFG_DL_SYSTICK_init() and the inline driverlib function it calls (call_chain, compiler AST, header bodies included):
     period in ticks, `SysTick->LOAD = period - 1`, `SysTick->CTRL = ...CLKSOURCE_Msk` (CLKSOURCE=1: the processor clock counts);
  2. the clock: --clock-hz, else MCLK_FREQ_HZ already in the ledger (syscfg_run); the vault chip note for the CPU module says what drives SysTick (a note derived
     from the TRM: it is shown as such);
  3. timeout = period / clock, one derived fact with the ids of its inputs.
It does not decide what the timeout means in the code (who reloads VAL, who reads COUNTFLAG): firmware_facts / state_trace show that.
Cortex-M only: other cores fail loudly. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "ledger"))
import call_chain  # noqa: E402
import c_facts  # noqa: E402
import project_facts  # noqa: E402
import ledger  # noqa: E402

NOTES = Path.home() / "llm-wiki" / "專業領域"


def find_init_file(project: Path, build: str):
    """The file that defines SYSCFG_DL_SYSTICK_init (a locator: the AST, not this search, supplies the facts)."""
    from linked_resources import linked_resources
    linked = [Path(x["real_path"]) for x in linked_resources(project) if x["exists"] and x["real_path"].lower().endswith(".c")]
    for pat in (f"{build}/syscfg/*.c", "**/syscfg/*.c", "src/*.c"):
        for f in sorted(set(project.glob(pat)) | set(linked)):
            try:
                if re.search(r"\bSYSCFG_DL_SYSTICK_init\s*\(\s*void\s*\)\s*\{?", f.read_text(errors="replace")) and "SYSCFG_DL_SYSTICK_init" in f.read_text(errors="replace"):
                    try: return f.relative_to(project).as_posix()
                    except ValueError: return str(f.resolve())
            except OSError:
                continue
    return None


def chip_note_line(header: str):
    """(file, line, text) of the CPU-module chip note line that says what drives SysTick, for the chip named in the SDK path."""
    low = header.lower()
    if "mspm0" in low:
        candidates = [NOTES / "MSPM0G", NOTES / "MSPM0"]
        for d in candidates:
            for note in sorted(d.glob("CPU*.md")) if d.is_dir() else []:
                for n,row in enumerate(note.read_text(encoding="utf-8",errors="replace").splitlines(),1):
                    if "SysTick" in row and re.search(r"時鐘源|clock source",row,re.I): return str(note),n,row.strip()
    if not NOTES.is_dir():
        return None
    for d in sorted(NOTES.iterdir()):
        key = d.name.lower().rstrip("x")[:5]
        if not d.is_dir() or key not in low:
            continue
        for note in sorted(d.glob("CPU*.md")):
            for n, row in enumerate(note.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if "SysTick" in row and re.search(r"時鐘源|clock source", row, re.I):
                    return str(note), n, row.strip()
    return None


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="systick_facts.py")
    p.add_argument("project")
    p.add_argument("--build", required=True)
    p.add_argument("--clock-hz", type=float)
    p.add_argument("--json", action="store_true")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    project = Path(a.project).expanduser().resolve()
    me = str(Path(__file__).resolve())
    argv_rec = sys.argv[1:] if argv is None else list(argv)
    f = find_init_file(project, a.build)
    if not f:
        print("systick_facts: no SYSCFG_DL_SYSTICK_init in this build's generated code (Cortex-M SysConfig projects only); read the SysTick->LOAD writes with firmware_facts.py", file=sys.stderr)
        return 2
    try:
        rows, writes = call_chain.trace(project, a.build, f, "SYSCFG_DL_SYSTICK_init", 3, None)
    except Exception as e:
        print(f"systick_facts: {e}", file=sys.stderr)
        return 2
    init = next((r for r in rows if re.search(r"SYSTICK_init", r["callee"], re.I) and r["callee"] != "SYSCFG_DL_SYSTICK_init"), None)
    period = next((v for v in (init or {}).get("argument_values", []) if isinstance(v, int)), None)
    load_w = next((w for w in writes if w["target"].endswith("LOAD")), None)
    ctrl_w = next((w for w in writes if w["target"].endswith("CTRL") and "CLKSOURCE" in str(w["value"])), None)
    if period is None or not load_w:
        print(f"systick_facts: could not read the period or the LOAD write from {f} (call: {init and init['call']})", file=sys.stderr)
        return 2
    clock, clock_id = a.clock_hz, None
    if ledger.folder():                                      # the project's own clock fact wins over a clock given by hand (a guess is not evidence)
        for r in ledger._read(ledger.folder(), ledger.FACTS):
            if r.get("subject") == "MCLK_FREQ_HZ":
                if clock is not None and clock != float(r["value"]):
                    print(f"systick_facts: --clock-hz {clock:g} differs from MCLK_FREQ_HZ {float(r['value']):g} in the ledger; using the ledger value", file=sys.stderr)
                clock, clock_id = float(r["value"]), r.get("id")
                break
    if clock is not None:                                    # record the clock actually used, so a replay gives the same facts
        argv_rec = [x for i, x in enumerate(argv_rec) if x != "--clock-hz" and (i == 0 or argv_rec[i - 1] != "--clock-hz")] + ["--clock-hz", str(clock)]
    ids = {}
    ids["call"] = ledger.record_fact("systick_facts", argv_rec, "call", str(project / init["file"]), init["line"] or 1, init["line"] or 1,
                                     "SysTick period (ticks)", period, text=init["call"], name=init["callee"] + "()", build=a.build, tool_path=me)
    wfile = str(project / load_w["file"]) if not Path(load_w["file"]).is_absolute() else load_w["file"]
    ids["load"] = ledger.record_fact("systick_facts", argv_rec, "call", wfile, load_w["line"] or 1, load_w["line"] or 1,
                                     "SysTick->LOAD write", f"{load_w['target']} {load_w['op']} {load_w['value']}", text=f"{load_w['target']} {load_w['op']} {load_w['value']}",
                                     name=load_w["function"] + "()", build=a.build, tool_path=me)
    cpu_clock = bool(ctrl_w)
    if ctrl_w:
        cfile = str(project / ctrl_w["file"]) if not Path(ctrl_w["file"]).is_absolute() else ctrl_w["file"]
        ids["ctrl"] = ledger.record_fact("systick_facts", argv_rec, "call", cfile, ctrl_w["line"] or 1, ctrl_w["line"] or 1,
                                         "SysTick->CTRL CLKSOURCE", f"{ctrl_w['target']} {ctrl_w['op']} {ctrl_w['value']}", text=f"{ctrl_w['target']} {ctrl_w['op']} {ctrl_w['value']}",
                                         name=ctrl_w["function"] + "()", build=a.build, tool_path=me)
    note = chip_note_line(str(load_w["file"]))
    if note:
        ids["doc"] = ledger.record_fact("systick_facts", argv_rec, "doc", note[0], note[1], note[1], "SysTick clock source (chip note, derived from the TRM)", note[2],
                                        text=note[2], name="SysTick clock source", tool_path=me)
    out = {"project_file": f, "period_ticks": period, "reload": f"{load_w['target']} {load_w['op']} {load_w['value']}",
           "clksource_set": cpu_clock, "clock_hz": clock, "chip_note": note and f"{note[0]}:{note[1]}: {note[2]}", "facts": {k: v for k, v in ids.items() if v}}
    if clock:
        secs = period / clock
        out["timeout_seconds"] = secs
        ids["derived"] = ledger.record_fact("systick_facts", argv_rec, "derived", str(project / init["file"]), init["line"] or 1, init["line"] or 1,
                                            "SysTick timeout", f"{period} / {clock} = {secs} s",
                                            text=f"inputs: ticks={period} ({ids['call']}); clock_hz={clock} ({clock_id or 'given'}); CLKSOURCE set={cpu_clock} ({ids.get('ctrl')}); note {ids.get('doc')}",
                                            name="SysTick timeout", build=a.build, tool_path=me)
        out["facts"]["derived"] = ids["derived"]
    backend = next((r.get("backend") for r in rows if r.get("backend")), "clang")
    if a.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    tag = lambda k: f"[{ids[k]}] " if ids.get(k) else ""
    print(f"backend: {backend}")
    print(f"{tag('call')}{init['call']} @ {init['file']}:{init['line']}: the period is {period} ticks (a count, not a frequency)")
    print(f"{tag('load')}{load_w['target']} {load_w['op']} {load_w['value']} @ {load_w['file']}:{load_w['line']}: the counter reloads from period-1 and counts down to 0")
    if ctrl_w:
        print(f"{tag('ctrl')}{ctrl_w['target']} {ctrl_w['op']} {ctrl_w['value']} @ {ctrl_w['file']}:{ctrl_w['line']}: CLKSOURCE set = SysTick counts the processor clock")
    else:
        print("no CTRL write with CLKSOURCE found in the init chain: the SysTick clock source is NOT established here")
    if note:
        print(f"{tag('doc')}chip note (derived from the TRM, confirm in the TRM): {note[0]}:{note[1]}: {note[2]}")
    if clock:
        print(f"{tag('derived')}timeout = {period} / {clock:g} Hz = {period / clock:g} s ({clock_id or 'clock given with --clock-hz'}); this is the SysTick period, "
              "not yet what the code does with it (who clears VAL, who reads COUNTFLAG)")
    else:
        print("clock unknown: run syscfg_run.py (MCLK_FREQ_HZ) in this ledger and run this again, or give --clock-hz; no seconds without it")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
