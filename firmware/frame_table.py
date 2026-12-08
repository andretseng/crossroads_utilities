#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""frame_table.py PROJECT --build B FILE FUNCTION [--var N] [--values 0..11] : for a loop that a counter drives (software UART, bit-banged I2C/SPI, one-wire,
any step sequence): what each value of the counter actually does in one pass. One entry per run of values that behave the same:
  how many values, which ifs on the counter are true or false, the calls / register writes / returns reached, and what the counter becomes.
It joins func_actions.py (the actions and the ifs around them, from the compiler's AST) with state_trace.py (the counter ifs evaluated by the build compiler).
It names nothing 'start', 'data' or 'stop': read that from the actions. A condition on anything else (a flag, a pin) is shown with the action, not decided.
Hardware peripherals (UART/SPI/I2C modules) are not this tool: their settings come from SysConfig and the register documents. Standard library only."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "ledger"))
import c_facts  # noqa: E402
import call_chain  # noqa: E402
import func_actions  # noqa: E402
import platforms  # noqa: E402
import project_facts  # noqa: E402
from linked_resources import resolve_in_project  # noqa: E402

DECIDED = re.compile(r"guard .*\(line (\d+) (TRUE|FALSE)")
BECOMES = re.compile(r"line \d+ \w+ becomes -?\d+|\b\w+ ends at [\d or-]+$|(?<=, )\w+ -?\d+->-?\d+")


def reached(rows: list[dict], d: dict[int, bool], counter_ifs: set[int]) -> list[dict]:
    """The loop's rows a pass with these counter decisions can reach: its counter ifs agree, and no earlier jump of the same block is certain.
    A jump is certain when it sits under a counter if that holds and nothing but counter ifs after that one ('if (n < 10) {...; continue; }')."""
    inloop = [r for r in rows if any(p.startswith("loop") for p in r["path"])]
    agree = [r for r in inloop if all(d.get(line) == branch for line, branch in r["guards"] if line in counter_ifs)]
    cuts = []                                              # (line, the guards of the block the jump leaves)
    for r in agree:
        if r["what"] not in ("continue", "break", "return"):
            continue
        first = next((k for k, g in enumerate(r["guards"]) if g[0] in counter_ifs), None)
        if first is not None and all(g[0] in counter_ifs for g in r["guards"][first:]):
            cuts.append((r["line"], r["guards"][:first]))
    return [r for r in agree if not any(r["line"] > line and r["guards"][:len(outer)] == outer for line, outer in cuts)]


def table(rows: list[dict], traces: dict[int, str]) -> tuple[list[dict], list[dict]]:
    """([{first, last, taken, steps, changes}] over the start values, the rows every value reaches). A group's steps are what only some values reach; pure."""
    decided = {v: {int(m.group(1)): m.group(2) == "TRUE" for m in map(DECIDED.match, t.split("; ")) if m} for v, t in traces.items()}
    counter_ifs = {line for d in decided.values() for line in d}
    can = {v: reached(rows, decided[v], counter_ifs) for v in traces}
    always = [r for r in can[min(can)] if all(r in can[v] for v in can)] if can else []
    out: list[dict] = []
    for v in sorted(traces):
        steps = [r for r in can[v] if r not in always]
        changes = list(dict.fromkeys(x for e in traces[v].split("; ") for x in BECOMES.findall(e)))
        taken = sorted(decided[v].items())
        key = (taken, [(r["line"], r["source"]) for r in steps])
        if out and out[-1]["key"] == key and v == out[-1]["last"] + 1:
            out[-1]["last"] = v; out[-1]["changes"].append((v, changes))
        else:
            out.append({"key": key, "first": v, "last": v, "taken": taken, "steps": steps, "changes": [(v, changes)]})
    return out, always


def line_of_step(r: dict, compiled: dict[int, str], var: str) -> str:
    # the ifs on the counter are what the group is; only the other conditions are still open
    other = [p for p in r["path"] if p.startswith(("if (", "else of if (")) and not re.search(rf"\b{var}\b", p)]
    named = func_actions.named_on(r, compiled)
    return (f"line {r['line']} {r['source']}" + (f" on {', '.join(named)}" if named else "") + (f"   [under: {' > '.join(other)}]" if other else ""))


def short_action(r: dict, compiled: dict[int, str], var: str) -> str:
    """One action as the program writes it into a claim: the code and only the conditions the counter does not decide (no line numbers, no outer event tests)."""
    own = [p for p in r["path"] if p.startswith(("if (", "else of if (")) and not re.search(rf"\b{var}\b", p)]
    inner = own[-1] if own and not any(w in own[-1] for w in ("RIS", "Interrupt")) else ""
    named = func_actions.named_on(r, compiled)
    text = r["source"] + (f" on {', '.join(named)}" if named else "")
    return text + (f" ({inner})" if inner else "")


PICK = re.compile(r"^(?P<to>.+?[^=!<>])=\s*(?P<var>[A-Za-z_]\w*)\s*\?\s*(?P<yes>[^?]+?)\s*:\s*(?P<no>[^?:]+)$")
SET = re.compile(r"^(?P<var>[A-Za-z_]\w*)\s*=\s*(?P<value>-?\d+)\s*;?$")


def resolved_writes(rows: list[dict], counter: str) -> list[str]:
    """What a 'X = p ? A : B' of a pass really writes, from the constant values the pass gives p (softuart AM13 2026-11-27: p = -1, p = 0 when the bit is 1,
    LOW : HIGH - the model substituted it backwards). rows: everything this pass can reach. Only plain integer assignments are followed; anything else stays as code."""
    out = []
    for w in sorted((r for r in rows if r["what"] == "write"), key=lambda r: r["line"]):
        m = PICK.match(w.get("full") or w["source"])
        if not m:
            continue
        name = m.group("var")
        sets = sorted((r for r in rows if r["what"] == "set" and r["line"] < w["line"] and re.match(rf"{name}\s*[-+*/|&^]?=", r["source"])), key=lambda r: r["line"])
        base, cases = None, []
        for r in sets:
            got = SET.match(r["source"])
            if not got:
                base, cases = None, []
                break
            own = [p for p in r["path"] if p.startswith(("if (", "else of if (")) and not re.search(rf"\b{counter}\b", p)]
            own = [p for p in own if not any(p in q["path"] for q in [w])]
            if own:
                cases.append((own[-1], int(got.group("value"))))
            else:
                base, cases = int(got.group("value")), []
        if base is None:
            continue
        pick = lambda v: m.group("yes") if v != 0 else m.group("no")
        to = m.group("to").strip()
        for cond, v in cases:
            out.append(f"{to} = {pick(v).strip()}   [{cond}: {name} = {v}]")
        out.append(f"{to} = {pick(base).strip()}   [{'otherwise' if cases else 'on this pass'}: {name} = {base}]")
    return out


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="frame_table.py")
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("file"); p.add_argument("function")
    p.add_argument("--var"); p.add_argument("--values", default="0..10")
    args = p.parse_args(a)
    project = Path(args.project).expanduser().resolve()
    tu = resolve_in_project(project, re.sub(r":\d+(?:-\d+)?$", "", args.file))
    if tu is None:
        print(f"frame_table: no source {args.file} in {project}", file=sys.stderr); return 3
    builddir, _ = c_facts.resolve_build(project_facts, project, args.build)
    compiler, flags = project_facts.compile_command(project, args.build, source=str(tu))
    ast_compiler, ast_flags, _ = platforms.ast_compiler(compiler, flags)
    text = Path(tu).read_bytes().decode("utf-8", errors="surrogateescape")
    ast = c_facts._parse_concatenated_json(c_facts.run_ast_dump(ast_compiler, ast_flags, str(tu), args.function, builddir))
    defs = [d for d in call_chain.defs_in(ast, args.function) if any(c.get("kind") == "CompoundStmt" for c in d.get("inner", []) or [])]
    if not defs:
        print(f"frame_table: function {args.function} is not defined in {tu} as this build compiles it", file=sys.stderr); return 3
    rows = func_actions.actions(defs[0], text, c_facts._make_offset_to_line(text), locals_too=True)
    found = [args.var] if args.var else func_actions.loop_counters(rows)
    if not found:
        print(f"frame_table: not supported: no loop in {args.function}() steps a counter with ++ or -- in an if. Name it with --var, or use func_actions.py.", file=sys.stderr); return 3
    env = {k: v for k, v in os.environ.items() if k != "LEDGER_DIR"}
    import ledger
    compiled = func_actions.expansions(str(project), args.build, str(tu), min(r["line"] for r in rows), max(r["line"] for r in rows) + 8)
    status = 0
    if not args.var:                                       # the counter the loop turns on: the one most ifs name
        found = sorted(found, key=lambda v: -sum(bool(re.search(rf"\b{v}\b", p)) for r in rows for p in r["path"]))[:1]
    for var in found:
        run = subprocess.run([sys.executable, str(HERE / "state_trace.py"), str(project), "--build", args.build, str(tu), args.function, var, "--values", args.values, "--json"],
                             capture_output=True, text=True, timeout=900, env=env)
        try:
            traces = {int(x["value"]): x["trace"] for x in json.loads(run.stdout)}
        except (ValueError, KeyError):
            print(f"frame_table: not supported: state_trace.py cannot follow {var} in {args.function}(): {run.stderr.strip()[-300:]}", file=sys.stderr); status = 3; continue
        if not any(DECIDED.match(e) for t in traces.values() for e in t.split("; ")):
            print(f"frame_table: not supported: no if of the loop is decided by {var} alone", file=sys.stderr); status = 3; continue
        print(f"## {args.function}() loop driven by {var} ({Path(tu).name}, build {args.build}); value of {var} at the START of a pass")
        groups, rest = table(rows, traces)
        blocks = [(f"{var}={g['first']}" + (f"..{g['last']}" if g["last"] != g["first"] else "") + f" ({g['last'] - g['first'] + 1} value{'s' if g['last'] != g['first'] else ''})", g) for g in groups]
        for head, g in blocks:
            conditions = ", ".join(f"line {line} {'true' if v else 'false'}" for line, v in g["taken"])
            changes = g["changes"][0][1] + ([f"... (at {g['last']}: " + "; ".join(g["changes"][-1][1]) + ")"] if g["last"] != g["first"] else [])
            writes = resolved_writes(g["steps"] + rest, var)
            body = [line_of_step(r, compiled, var) for r in g["steps"]] + [f"writes: {x}" for x in writes] or ["nothing beyond what every value does"]
            sentence = f"{head}; ifs on {var}: {conditions}; counter: {'; '.join(changes) or 'unchanged'}; does: " + " | ".join(body)
            fid = ledger.record_fact("frame_table", a, "trace", str(tu), g["steps"][0]["line"] if g["steps"] else rows[0]["line"], g["steps"][-1]["line"] if g["steps"] else rows[0]["line"],
                                     f"{args.function}:{var} {head}", sentence, text=sentence, name=f"{args.function}()", build=args.build, tool_path=str(Path(__file__).resolve()),
                                     extra={"func": args.function, "var": var, "step": g["first"], "head": head, "does": [short_action(r, compiled, var) for r in g["steps"]] + [f"writes: {x}" for x in writes]})
            print(f"{'[' + fid + '] ' if fid else ''}{head}  (ifs on {var}: {conditions}; counter: {'; '.join(changes) or 'unchanged'})")
            for b in body:
                print("     " + b)
        if rest:
            sentence = f"on every value of {var} (each action under its own condition): " + " | ".join(line_of_step(r, compiled, var) for r in rest)
            fid = ledger.record_fact("frame_table", a, "trace", str(tu), rest[0]["line"], rest[-1]["line"], f"{args.function}:{var} any pass", sentence, text=sentence,
                                     name=f"{args.function}()", build=args.build, tool_path=str(Path(__file__).resolve()))
            print(f"{'[' + fid + '] ' if fid else ''}On every value of {var} (each action's own condition in [under: ...]):")
            for r in rest:
                print("     " + line_of_step(r, compiled, var))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
