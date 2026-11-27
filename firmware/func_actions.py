#!/usr/bin/env python3
"""func_actions.py PROJECT --build B FILE FUNCTION [FUNCTION ...] : what each function DOES, in order: every call, register write and return with
the place it sits in (before / in / after the loop, and under which conditions), the macros as THIS BUILD expands them. Each line is a ledger fact.
Use it for any statement about order or about which timer / pin an action touches: "stops X, then ..., after the loop stops Y"
(softuart 2026-11-27: single-line facts gave no order; answers said the timer stopped before the loop was stopped after it).
Structure from the compiler's AST (code this build does not compile is not in it); names from firmware_facts.py's compiled lines.
Not followed: calls into other functions (list them too). Standard library only."""
from __future__ import annotations

import argparse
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
import platforms  # noqa: E402
import project_facts  # noqa: E402
from linked_resources import resolve_in_project  # noqa: E402

# a peripheral instance in the expanded line: what the macro in the source stands for in this build
PERIPHERAL = re.compile(r"\b(?:TIM[AG]?\d+|TIMx|GPIO[A-Z]|IOMUX_PINCM\d+|UART\d+|ADC\d+|SPI\d+|I2C\d+|MCPWM\d+|ECAP\d+|CMPSS\d+|EPWM\d+|DMA)\b")
LOOPS = {"ForStmt": "for", "WhileStmt": "while", "DoStmt": "do-while"}


def short(text: str, cap: int = 90) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= cap else text[:cap] + " …"


def actions(fn: dict, text: str, line_of, locals_too: bool = False) -> list[dict]:
    """[{line, path: [str], what: 'call'|'write'|'return'|'break'|'continue', source}] in source order. path: the enclosing loops and branches."""
    data = text.encode("utf-8", errors="surrogateescape")
    rows: list[dict] = []

    def src(node) -> str:
        a, b = c_facts._node_offset(node)
        return "" if a is None or b is None else data[a:b].decode("utf-8", "replace")

    guards: list[tuple[int, bool]] = []                     # the ifs around the node being walked: (line, then-branch?)

    def add(node, what, path, source=None):
        a, _ = c_facts._node_offset(node)
        full = source if source is not None else src(node)
        rows.append({"line": line_of(a) if a is not None else 0, "path": list(path), "what": what, "source": short(full), "full": short(full, 400), "guards": list(guards)})

    def walk(node, path):
        if not isinstance(node, dict):
            return
        kind, inner = node.get("kind"), node.get("inner") or []
        if kind == "IfStmt" and len(inner) >= 2:
            cond = short(src(inner[0]), 48)
            walk_expr(inner[0], path + [f"condition of if ({cond})"])
            a, _ = c_facts._node_offset(node)
            at = line_of(a) if a is not None else 0
            guards.append((at, True)); walk(inner[1], path + [f"if ({cond})"]); guards.pop()
            if len(inner) > 2:
                guards.append((at, False)); walk(inner[2], path + [f"else of if ({cond})"]); guards.pop()
            return
        if kind in LOOPS:
            n = sum(1 for p in path if p.startswith("loop")) + 1
            a, _ = c_facts._node_offset(node)
            label = f"loop{'' if n == 1 else ' ' + str(n)} at line {line_of(a)}"
            for child in inner:
                walk(child, path + [label])
            return
        if kind in ("ReturnStmt", "BreakStmt", "ContinueStmt"):
            word = {"ReturnStmt": "return", "BreakStmt": "break", "ContinueStmt": "continue"}[kind]
            for child in inner:
                walk_expr(child, path)
            add(node, word, path, src(node) or word)
            return
        if kind in ("CompoundStmt", "LabelStmt", "CaseStmt", "DefaultStmt", "SwitchStmt", "AttributedStmt"):
            for child in inner:
                walk(child, path)
            return
        walk_expr(node, path)

    def walk_expr(node, path):
        if not isinstance(node, dict):
            return
        kind, inner = node.get("kind"), node.get("inner") or []
        if locals_too and kind == "VarDecl" and inner:           # "int p = -1;" inside the loop: the value a pass starts from
            for child in inner:
                walk_expr(child, path)
            m = re.search(r"([A-Za-z_]\w*)\s*=\s*(.+)$", " ".join(src(node).split()))
            if m:
                add(node, "set", path, f"{m.group(1)} = {m.group(2)}")
            return
        if kind == "CallExpr":
            for child in inner[1:]:
                walk_expr(child, path)
            add(node, "call", path)
            return
        if kind in ("BinaryOperator", "CompoundAssignOperator") and str(node.get("opcode", "")).endswith("=") \
                and node.get("opcode") not in ("==", "!=", "<=", ">=") and inner and re.search(r"->|\[|\*", src(inner[0])):
            for child in inner[1:]:
                walk_expr(child, path)
            add(node, "write", path)
            return
        if locals_too and kind in ("BinaryOperator", "CompoundAssignOperator") and str(node.get("opcode", "")).endswith("=") \
                and node.get("opcode") not in ("==", "!=", "<=", ">="):       # a state machine's own variables (frame_table.py)
            for child in inner[1:]:
                walk_expr(child, path)
            add(node, "set", path)
            return
        for child in inner:
            walk_expr(child, path)

    body = next((c for c in fn.get("inner", []) or [] if c.get("kind") == "CompoundStmt"), None)
    if body is None:
        return []
    top = body.get("inner", []) or []
    first_loop = next((i for i, c in enumerate(top) if c.get("kind") in LOOPS), None)
    for i, child in enumerate(top):
        where = [] if first_loop is None or child.get("kind") in LOOPS else ["before the loop" if i < first_loop else "after the loop"]
        walk(child, where)
    return rows


def expansions(project: str, build: str, path: str, first: int, last: int) -> dict[int, str]:
    """{line: the compiled line after macro expansion} from firmware_facts.py, run without a ledger."""
    env = {k: v for k, v in os.environ.items() if k != "LEDGER_DIR"}
    r = subprocess.run([sys.executable, str(HERE / "firmware_facts.py"), project, "--build", build, f"{path}:{first}-{last}"],
                       capture_output=True, text=True, timeout=600, env=env)
    out = {}
    for row in r.stdout.splitlines():
        m = re.match(r"(?:\[F\d+\] )?(\d+)\s+(?:yes|\?)\s\s(.*)$", row)
        if m and "  => " in m.group(2):
            out.setdefault(int(m.group(1)), m.group(2).split("  => ")[1].strip())
    return out


def loop_counters(rows: list[dict]) -> list[str]:
    """Variables a branch inside a loop steps with ++ or -- ('if (!n++)'): which values reach which branch has to be counted, not guessed."""
    found = []
    for r in rows:
        if not any(p.startswith("loop") for p in r["path"]):
            continue
        for p in r["path"]:
            if p.startswith(("if (", "else of if (")):
                found += [a or b for a, b in re.findall(r"(?:\+\+|--)\s*([A-Za-z_]\w*)\b|\b([A-Za-z_]\w*)\s*(?:\+\+|--)", p)]
    return sorted(dict.fromkeys(found), key=lambda v: -found.count(v))[:1]        # the one most ifs step: counting costs compiler runs


def counted(project: str, build: str, path: str, function: str, var: str) -> str:
    """state_trace.py's counted summary line (it records its own facts); "" when it cannot trace this loop."""
    r = subprocess.run([sys.executable, str(HERE / "state_trace.py"), project, "--build", build, path, function, var, "--values", "0..11"],
                       capture_output=True, text=True, timeout=600)
    return next((l for l in reversed(r.stdout.splitlines()) if "Branches decided by" in l), "")


def named_on(row: dict, compiled: dict[int, str]) -> list[str]:
    return [n for n in dict.fromkeys(PERIPHERAL.findall(compiled.get(row["line"], ""))) if n not in row["source"]]


def describe(row: dict, compiled: dict[int, str]) -> str:
    where = " > ".join(row["path"]) or "function body"
    named = named_on(row, compiled)
    what = row["source"] if len(row["source"]) <= 70 else row["source"][:70] + " …"
    return f"{where}: {what}" + (f"  [on {', '.join(named)}]" if named else "")


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="func_actions.py")
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("file"); p.add_argument("functions", nargs="+")
    args = p.parse_args(a)
    project = Path(args.project).expanduser().resolve()
    source = re.sub(r":\d+(?:-\d+)?$", "", args.file)
    tu = resolve_in_project(project, source)
    if tu is None:
        print(f"func_actions: no source {source} in {project}", file=sys.stderr); return 3
    builddir, _ = c_facts.resolve_build(project_facts, project, args.build)
    compiler, flags = project_facts.compile_command(project, args.build, source=str(tu))
    ast_compiler, ast_flags, _ = platforms.ast_compiler(compiler, flags)
    text = Path(tu).read_bytes().decode("utf-8", errors="surrogateescape")     # the AST counts bytes: line endings stay as they are
    line_of = c_facts._make_offset_to_line(text)
    import ledger
    status = 0
    for name in args.functions:
        ast = c_facts._parse_concatenated_json(c_facts.run_ast_dump(ast_compiler, ast_flags, str(tu), name, builddir))
        defs = [d for d in call_chain.defs_in(ast, name) if any(c.get("kind") == "CompoundStmt" for c in d.get("inner", []) or [])]
        if not defs:
            print(f"func_actions: function {name} is not defined in {tu} as this build compiles it", file=sys.stderr); status = 3; continue
        rows = actions(defs[0], text, line_of)
        print(f"## {name}() : actions in source order ({Path(tu).name}, build {args.build})")
        if not rows:
            print("no calls, register writes or returns"); continue
        compiled = expansions(str(project), args.build, str(tu), min(r["line"] for r in rows), max(r["line"] for r in rows) + 8)
        for i, r in enumerate(rows, 1):
            sentence = describe(r, compiled)
            fid = ledger.record_fact("func_actions", a, "call", str(tu), r["line"], r["line"], f"{name}() step {i}", sentence,
                                     text=sentence, name=f"{name}()", build=args.build, tool_path=str(Path(__file__).resolve()),
                                     extra={"step": i, "func": name, "place": r["path"], "action": r["full"], "on": named_on(r, compiled)})
            print(f"{'[' + fid + '] ' if fid else ''}{i}. line {r['line']}  {sentence}")
        for var in loop_counters(rows):
            line = counted(str(project), args.build, str(tu), name, var)
            if line:                                          # softuart 2026-11-27: "bits 1..9", "11th event" while the count was never asked for
                print(f"{name}(): {line}")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
