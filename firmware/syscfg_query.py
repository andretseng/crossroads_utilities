#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""syscfg_query.py PROJECT --build B [--whatif 'ASSIGN' ...] <command> ... : ask SysConfig itself for the values it computes, for any module of any MCU it supports (2026-11-25).

A .syscfg file is a JavaScript program that SysConfig runs; the project's instances are objects whose properties include the computed, read-only ones (a PWM's frequency, a timer's clock, a UART's
baud error, the clock-tree frequencies). The tool copies the project's .syscfg (the project is not touched), optionally applies --whatif assignments, appends `console.log` lines for what you ask, runs
SysConfig headless with the project's own command and reads the lines back. So SysConfig is the calculator and the validator for every peripheral it has a module for (AM13 MCPWM / ECAP / CMPSS / UART,
MSPM0 TIMER / PWM / UART / ADC, C2000 and AM26x EPWM ...): no per-chip arithmetic of our own.
Commands:
  get EXPR [EXPR ...]     the value of each JavaScript expression, e.g.   get mcpwm1.timeBase.pwmFreq mcpwm1.timeBase.tbClkFreq
  props EXPR              every property of an instance or a sub-configuration with its current value (computed ones included), e.g.   props mcpwm1.timeBase
  modules                 the modules SysConfig loaded for this project (what it can compute)
  instances [MODULE]      the instance names SysConfig has (all modules, or one), e.g.   instances /drivers/mcpwm
The variable names (mcpwm1, TIMER1, ...) are the ones of the project's .syscfg (`syscfg_graph.py ... settings NODE` shows them). SysConfig's errors and warnings are printed too.
Every value is a ledger fact. Standard library only.
Run-time writes (2026-12-04): a SysConfig value is the value the generated init writes. For the properties the project's PWM adapter lists
(utilities/periph/<ip>, RUNTIME_PROPS: e.g. MCPWM time-base period, prescaler, counter mode) the tool also prints the writes the compiled
code makes to the same register at run time (overwrite_trace.py), the constant each writes when the compiler can evaluate it, and what
SysConfig computes with that constant (--whatif). Properties not in that list are printed with a line saying run-time writes were not checked."""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "ledger"))
import ledger  # noqa: E402
import syscfg_run  # noqa: E402

TAG = "SYSCFGQ"


def snippet(command: str, names: list[str]) -> list[str]:
    out = []
    if command == "get":
        for i, e in enumerate(names):
            out.append(f'try {{ console.log("{TAG}\\t" + {json.dumps(e)} + "\\t" + JSON.stringify(({e}))); }} catch (e) {{ console.log("{TAG}\\t" + {json.dumps(e)} + "\\tERROR " + e); }}')
    elif command == "props":
        e = names[0]
        out.append(
            "(function dump(o, path, depth) { for (const k of Object.keys(o)) { if (k[0] === '$') continue; let v; try { v = o[k]; } catch (x) { v = 'ERROR ' + x; } "
            "if (v && typeof v === 'object' && !Array.isArray(v) && depth < 2) { dump(v, path + '.' + k, depth + 1); } "
            f"else {{ console.log('{TAG}\\t' + path + '.' + k + '\\t' + JSON.stringify(v)); }} }} }})({e}, {json.dumps(e)}, 0);")
    elif command == "modules":
        out.append(f"for (const k of Object.keys(system.modules)) {{ console.log('{TAG}\\t' + k + '\\t'); }}")
    elif command == "instances" and not names:
        out.append(f"for (const k of Object.keys(system.modules)) {{ for (const i of (system.modules[k].$instances || [])) {{ console.log('{TAG}\\t' + k + '\\t' + i.$name); }} }}")
    elif command == "instances":
        out.append(f"try {{ for (const i of system.modules[{json.dumps(names[0])}].$instances) {{ console.log('{TAG}\\t' + {json.dumps(names[0])} + '\\t' + i.$name); }} }} catch (e) {{ console.log('{TAG}\\t' + {json.dumps(names[0])} + '\\tERROR ' + e); }}")
    return out


def ask(mode: dict, lines: list[str]):
    """Run SysConfig on a /tmp copy with these extra lines; ([(expr, value)], run)."""
    ws = Path(tempfile.mkdtemp(prefix="syscfg_query.", dir="/tmp"))
    tokens, cwd = syscfg_run._whatif_scripts(mode, ws / "copy", lines)
    out_dir = ws / "out"
    tokens = syscfg_run._replace_output(tokens, out_dir)
    run = syscfg_run.run_command(tokens, cwd, out_dir)
    rows = []
    for l in run["output"].splitlines():
        if l.startswith(TAG + "\t"):
            _, k, *rest = l.split("\t")
            rows.append((k, "\t".join(rest)))
    return rows, run


def runtime_notes(project: Path, build: str, mode: dict, whatif: list[str], rows: list) -> dict:
    """{expr: [lines]} for every printed property the PWM adapter lists in RUNTIME_PROPS, plus {"": [scope line]}."""
    sys.path.insert(0, str(HERE.parent / "periph"))
    try:
        import detect
        adp = detect.adapter(project, "pwm")
    except Exception as e:                                   # Unsupported IP or no SysConfig: say so, claim nothing
        return {"": [f"run-time writes not checked: {e}"]}
    table = getattr(adp, "RUNTIME_PROPS", []) if adp else []
    out, checked = {}, []
    import overwrite_trace
    cache, recomputed = {}, {}
    for k, v in rows:
        spec = next((t for t in table if re.search(t["prop"], k)), None)
        if not spec:
            continue
        checked.append(k)
        if spec["writes"] not in cache:
            buf = __import__("io").StringIO()
            from contextlib import redirect_stdout
            with redirect_stdout(buf):
                overwrite_trace.main([str(project), "--build", build, spec["writes"], "--json"])
            try:
                cache[spec["writes"]] = json.loads(buf.getvalue())["setters"]
            except (ValueError, KeyError):
                cache[spec["writes"]] = None
        setters = cache[spec["writes"]]
        if setters is None:
            out[k] = [f"  run time: not established (overwrite_trace.py gave no result for {spec['what']})"]; continue
        gen = str(project / build)
        mine = [s for s in setters if re.match(spec["writes"], s["name"], re.I)]
        calls = [s for s in mine if s["kind"] == "call" and not s["file"].startswith(gen)]
        if not calls:
            out[k] = [f"  run time: no compiled call writes the {spec['what']} after the generated init (scope: explicit calls in the compiled C files of build {build})"]; continue
        where = sorted({f"{s['function']}() {Path(s['file']).name}:{s['line']}" for s in calls})
        lines = [f"  run time: {k} is the value of the generated init only. The compiled code writes the {spec['what']} again at run time: "
                 + ", ".join(where) + " (which MCPWM instance each handle is, is not established here)"]
        if spec["value_fields"]:
            vals = [s for s in mine if s["kind"] in ("init", "assign") and not s["file"].startswith(gen)
                    and re.match(spec["value_fields"], s["name"], re.I) and isinstance(s.get("value"), (int, float))]
            for s in vals:
                val = int(s["value"]) if float(s["value"]).is_integer() else s["value"]
                src = f"{s.get('container') or s['function']}, {Path(s['file']).name}:{s['line']}"
                line = f"  constant written: {s['name']} = {val} ({src})"
                if spec["whatif"] and isinstance(val, int):
                    inst = k.split(".")[0]
                    key = (inst, spec["whatif"], val)
                    if key not in recomputed:
                        recomputed[key] = ask(mode, list(whatif) + [f"{inst}.{spec['whatif']} = {val};"] + snippet("get", [f"{inst}.{r}" for r in spec["recompute"]]))[0]
                    rec = recomputed[key]
                    if rec:
                        line += f"; SysConfig with {inst}.{spec['whatif']} = {val}: " + ", ".join(f"{e} = {x}" for e, x in rec)
                lines.append(line)
            if not vals:
                lines.append("  constant written: not established (the value is not a compile-time constant of this build)")
        out[k] = lines
    names = "; ".join(t["what"] for t in table) or "none"
    out[""] = [f"(run-time writes checked only for: {names}. Any other value above is the generated-init value; to check one: overwrite_trace.py PROJECT --build B NAME_REGEX)"]
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="syscfg_query.py")
    p.add_argument("project"); p.add_argument("--build", required=True)
    p.add_argument("--whatif", action="append", default=[], help="a .syscfg assignment applied to the copy before asking")
    p.add_argument("--json", action="store_true"); p.add_argument("command", choices=("get", "props", "modules", "instances")); p.add_argument("names", nargs="*")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    argv_rec = sys.argv[1:] if argv is None else list(argv)
    me = str(Path(__file__).resolve())
    if a.command in ("get", "props") and not a.names:
        print("syscfg_query: " + a.command + " needs a name or expression", file=sys.stderr); return 2
    project = Path(a.project).expanduser().resolve()
    mode = syscfg_run._project_mode(str(project), a.build)
    if mode.get("blocked"):
        print("syscfg_query: " + "; ".join(mode["asks"]), file=sys.stderr); return 3
    rows, run = ask(mode, list(a.whatif) + snippet(a.command, a.names))
    cfg = Path(mode["scripts"][0]).resolve()
    notes = [x for x in (run.get("errors") or [])] + [x for x in (run.get("warnings") or [])]
    facts = []
    for k, v in rows:
        fid = ledger.record_fact("syscfg_query", argv_rec, "config", str(cfg), 0, 0, k, v, text=f"{k} = {v} (computed by SysConfig from {cfg.name})", name="SysConfig script query", build=a.build, tool_path=me)
        facts.append(fid)
    if a.json:
        print(json.dumps({"values": [{"expr": k, "value": v} for k, v in rows], "errors": run.get("errors"), "warnings": run.get("warnings"), "exit_code": run["exit_code"]}, indent=1)); return 0
    notes_rt = runtime_notes(project, a.build, mode, a.whatif, rows) if a.command in ("get", "props") and rows else {}
    for (k, v), fid in zip(rows, facts):
        print(f"{('[' + fid + '] ') if fid else ''}{k} = {v}")
        for line in notes_rt.get(k, []):
            print(line)
    for line in notes_rt.get("", []):
        print(line)
    import sys as _sys
    from pathlib import Path as _P
    _sys.path.insert(0, str(_P(__file__).resolve().parent.parent / "foc"))
    import deadtime_voltage_error
    if any(deadtime_voltage_error.applies(k) for k, _ in rows):
        print(deadtime_voltage_error.SENTENCE)
    for n in notes:
        print("SysConfig: " + str(n))
    if not rows:
        print("SysConfig printed nothing for this query (exit code %s): check the names with `modules` / `instances` / syscfg_graph.py settings" % run["exit_code"])
    if run["exit_code"] != 0 or not rows or any(v.startswith("ERROR") for _, v in rows):
        import syscfg_graph                                  # a wrong name is answered with the names that exist
        known = syscfg_graph.instances(cfg.read_text(errors="replace").splitlines())
        print("Names for this project, variable ($name, block): " + "; ".join(f"{v} ({n}{', ' + b if b else ''})" for v, n, b in known))
    return 0 if run["exit_code"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
