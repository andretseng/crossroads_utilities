#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""func_actions.py PROJECT --build B FILE FUNCTION [FUNCTION ...] : what each function DOES, in order: every call, register write and return with
the place it sits in (before / in / after the loop, and under which conditions), the macros as THIS BUILD expands them. Each line is a ledger fact.
Use it for any statement about order or about which timer / pin an action touches: "stops X, then ..., after the loop stops Y"
(softuart 2026-11-27: single-line facts gave no order; answers said the timer stopped before the loop was stopped after it).
Structure from the compiler's AST (code this build does not compile is not in it); names from firmware_facts.py's compiled lines.
Then the values it writes out with locals replaced by their expressions (func_formulas.py). A header function: give the header or an including .c.
Not followed: calls into other functions (list them too). Standard library only."""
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
import bit_notes  # noqa: E402
import call_chain  # noqa: E402
import func_formulas  # noqa: E402
from c_unparse import Unparser  # noqa: E402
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
        if func_formulas.written_by_macro(node):                 # a slice would be the macro's name only
            return Unparser(data).text(node)[0] if node.get("kind") not in ("ReturnStmt", "BreakStmt", "ContinueStmt") else ""
        a, b = c_facts._node_offset(node)
        if a is None or b is None:
            return ""
        end = (node.get("range") or {}).get("end") or {}
        if "expansionLoc" in end and re.search(rb"[A-Za-z_]\w*$", data[a:b]):     # ends in a function-like macro: take its brackets
            m = re.compile(rb"\s*\(").match(data, b)
            depth, i = (1, m.end()) if m else (0, b)
            while depth and i < len(data):
                depth += {40: 1, 41: -1}.get(data[i], 0)
                i += 1
            b = i
        return data[a:b].decode("utf-8", "replace")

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


def compile_setup(project: Path, build: str, file: str):
    """(translation unit, build folder, AST compiler, flags) for a source or for a header (read through a source that includes it)."""
    source = re.sub(r":\d+(?:-\d+)?$", "", file)
    tu = resolve_in_project(project, source)
    if tu is None:
        raise LookupError(f"no source {source} in {project}")
    builddir, _ = c_facts.resolve_build(project_facts, project, build)
    if Path(tu).suffix.lower() in (".h", ".hpp"):
        import firmware_facts
        users = firmware_facts.includers(project, {"name": str(builddir)}, Path(tu).resolve())
        if not users:
            raise LookupError(f"no source of build {build} includes {tu}")
        tu = users[0]
    compiler, flags = project_facts.compile_command(project, build, source=str(tu))
    try:
        ast_compiler, ast_flags, _ = platforms.ast_compiler(compiler, flags)
    except (KeyError, RuntimeError) as exc:
        raise LookupError(f"{exc}: this tool cannot read this build; read the lines with firmware_facts.py") from None
    return tu, builddir, ast_compiler, ast_flags


def type_sizes(project: Path, build: str, file: str) -> dict:
    """Widths of the integer types for this build ({} when they cannot be asked: then nothing that needs a width is said)."""
    try:
        _, builddir, compiler, flags = compile_setup(project, build, file)
        return bit_notes.sizes(compiler, flags, builddir)
    except (LookupError, OSError, subprocess.SubprocessError, c_facts.EvalError):
        return {}


def definition(project: Path, build: str, file: str, name: str):
    """(AST node, file that defines the function, its text) as this build compiles it. A header's function is read from the header
    (offsets in the AST count the defining file: reading them in the .c printed comment rules as its actions, SVGEN_runCom 2026-11-27)."""
    tu, builddir, ast_compiler, ast_flags = compile_setup(project, build, file)
    ast = c_facts._parse_concatenated_json(c_facts.run_ast_dump(ast_compiler, ast_flags, str(tu), name, builddir))
    defs = [d for d in call_chain.defs_in(ast, name) if any(c.get("kind") == "CompoundStmt" for c in d.get("inner", []) or [])]
    if not defs:
        raise LookupError(f"function {name} is not defined in {tu} as this build compiles it")
    loc = defs[0].get("loc") or {}
    loc = loc.get("expansionLoc") or loc
    seen = [loc["file"]] if loc.get("file") else [str(tu)] + re.findall(r'"file": "([^"]+)"', json.dumps(ast))
    found = {}
    for candidate in seen:
        path = Path(candidate) if Path(candidate).is_absolute() else builddir / candidate
        if path.is_file():
            raw = path.read_bytes()
            at = loc.get("offset", -1)
            if raw[at:at + len(name)] == name.encode():
                found[str(path.resolve())] = raw.decode("utf-8", errors="surrogateescape")     # the AST counts bytes: line endings stay as they are
    if len(found) != 1:
        raise LookupError(f"cannot tell which file defines {name} ({len(found)} candidates): nothing is reported rather than lines of the wrong file")
    defined_in, text = next(iter(found.items()))
    return defs[0], defined_in, text


def expansions(project: str, build: str, path: str, first: int, last: int) -> dict[int, str]:
    """{line: the compiled line after macro expansion} from firmware_facts.py, run without a ledger."""
    env = {k: v for k, v in os.environ.items() if k != "LEDGER_DIR"}
    r = subprocess.run([sys.executable, str(HERE / "firmware_facts.py"), project, "--build", build, f"{path}:{first}-{last}"],
                       capture_output=True, text=True, timeout=600, env=env)
    out, line = {}, None
    for row in r.stdout.splitlines():
        m = re.match(r"(?:\[F\d+\] )?(\d+)\s+(?:yes|\?)\s\s", row)
        if m:
            line = int(m.group(1))
        elif line is not None and row.startswith("      expanded: "):
            out.setdefault(line, row[len("      expanded: "):].strip())
        elif not row.startswith("      "):
            line = None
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
    import ledger
    status = 0
    for name in args.functions:
        try:
            fn, defined_in, text = definition(project, args.build, args.file, name)
        except LookupError as exc:
            print(f"func_actions: {exc}", file=sys.stderr); status = 3; continue
        rows = actions(fn, text, c_facts._make_offset_to_line(text))
        print(f"## {name}() : actions in source order ({Path(defined_in).name}, build {args.build})")
        if not rows:
            print("no calls, register writes or returns")
            func_formulas.report(str(project), args.build, a, defined_in, name, fn, text, depth=0)   # called functions: func_formulas.py; continue
        compiled = expansions(str(project), args.build, defined_in, min(r["line"] for r in rows), max(r["line"] for r in rows) + 8)
        for i, r in enumerate(rows, 1):
            sentence = describe(r, compiled)
            fid = ledger.record_fact("func_actions", a, "call", defined_in, r["line"], r["line"], f"{name}() step {i}", sentence,
                                     text=sentence, name=f"{name}()", build=args.build, tool_path=str(Path(__file__).resolve()),
                                     extra={"step": i, "func": name, "place": r["path"], "action": r["full"], "on": named_on(r, compiled)})
            print(f"{'[' + fid + '] ' if fid else ''}{i}. line {r['line']}  {sentence}")
        for var in loop_counters(rows):
            line = counted(str(project), args.build, defined_in, name, var)
            if line:                                          # softuart 2026-11-27: "bits 1..9", "11th event" while the count was never asked for
                print(f"{name}(): {line}")
        func_formulas.report(str(project), args.build, a, defined_in, name, fn, text, depth=0)   # called functions: func_formulas.py
    return status


if __name__ == "__main__":
    raise SystemExit(main())
