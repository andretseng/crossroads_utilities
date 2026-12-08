#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""bit_order.py PROJECT --build B FILE FUNCTION VAR [--json] : is a serial byte sent / received LSB first or MSB first? Decided from the code (2026-11-25).

v2r27: the model wrote "MSB first" for a receiver that does `b >>= 1; if (p) b |= 0x80;` (the first bit in is shifted down seven times: it ends in bit 0 = LSB first).
From the compiler AST of FUNCTION, for the byte variable VAR:
  receive: `VAR >>= 1` with `VAR |= <top bit>`      -> LSB first (the first bit received ends in bit 0)
           `VAR <<= 1` with `VAR |= 1` (or `VAR = VAR << 1 | bit`) -> MSB first
  send   : a test `VAR & 1` with `VAR >>= 1`        -> LSB first (bit 0 goes out first)
           a test `VAR & <top bit>` with `VAR <<= 1` -> MSB first
Each statement found is a ledger fact (file:line); the verdict is one derived fact with their ids. If the shape is anything else the tool says
"not established" and the bit order has to be read from the code. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "ledger"))
import c_facts  # noqa: E402
import call_chain  # noqa: E402
import config_calls  # noqa: E402
import ledger  # noqa: E402
import project_facts  # noqa: E402


def refs_var(n, var):
    return any(x.get("kind") == "DeclRefExpr" and (x.get("referencedDecl") or {}).get("name") == var for x in call_chain.walk(n))


def literal(n):
    vals = [int(x["value"]) for x in call_chain.walk(n) if x.get("kind") == "IntegerLiteral" and str(x.get("value", "")).lstrip("-").isdigit()]
    return vals[0] if len(vals) == 1 else None


def single_bit(v):
    return v is not None and v > 0 and v & (v - 1) == 0


def analyse(fn, var, source):
    walker = c_facts._LineWalker(c_facts._make_offset_to_line(source))
    items = []
    for n in call_chain.walk(fn):
        k, op = n.get("kind"), n.get("opcode")
        if k not in ("BinaryOperator", "CompoundAssignOperator") or not op:
            continue
        inner = n.get("inner") or []
        if len(inner) != 2:
            continue
        lhs, rhs = inner
        line = c_facts._node_line(n, walker)
        text = (config_calls._source_text(n, source) or "").strip()
        if k == "CompoundAssignOperator" and refs_var(lhs, var):
            v = literal(rhs)
            if op == ">>=" and v == 1:
                items.append(("shift_right", line, text, None))
            elif op == "<<=" and v == 1:
                items.append(("shift_left", line, text, None))
            elif op == "|=" and single_bit(literal(rhs)):
                items.append(("or_bit", line, text, literal(rhs)))
        elif k == "BinaryOperator" and op == "&" and (refs_var(lhs, var) or refs_var(rhs, var)):
            m = literal(rhs) if refs_var(lhs, var) else literal(lhs)
            if single_bit(m):
                items.append(("test_bit", line, text, m))
        elif k == "BinaryOperator" and op == "=" and refs_var(lhs, var) and refs_var(rhs, var):
            if any(x.get("opcode") == ">>" for x in call_chain.walk(rhs)):
                items.append(("shift_right", line, text, None))
            if any(x.get("opcode") == "<<" for x in call_chain.walk(rhs)):
                items.append(("shift_left", line, text, None))
    return items


def verdict(items):
    kinds = {i[0] for i in items}
    ors = [i[3] for i in items if i[0] == "or_bit"]
    tests = [i[3] for i in items if i[0] == "test_bit"]
    if "shift_right" in kinds and "shift_left" not in kinds:
        if ors and max(ors) > 1:
            return "LSB first", "receive: the variable is shifted right and the new bit is OR-ed into the top bit, so the first bit received is shifted down to bit 0"
        if tests and 1 in tests:
            return "LSB first", "send: bit 0 is tested, then the variable is shifted right, so bit 0 goes out first"
    if "shift_left" in kinds and "shift_right" not in kinds:
        if ors and 1 in ors:
            return "MSB first", "receive: the variable is shifted left and the new bit is OR-ed into bit 0, so the first bit received ends in the top bit"
        if tests and max(tests) > 1:
            return "MSB first", "send: the top bit is tested, then the variable is shifted left, so the top bit goes out first"
    return None, "the shift and mask shape is not one of the four known ones: read the statements above"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="bit_order.py")
    p.add_argument("project")
    p.add_argument("--build", required=True)
    p.add_argument("file")
    p.add_argument("function")
    p.add_argument("var")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    argv_rec = sys.argv[1:] if argv is None else list(argv)
    me = str(Path(__file__).resolve())
    project = Path(a.project).expanduser().resolve()
    try:
        builddir, _ = c_facts.resolve_build(project_facts, project, a.build)
        compiler, flags = project_facts.compile_command(project, a.build, source=a.file)
        from linked_resources import resolve_in_project
        src_path = resolve_in_project(project, a.file)
        if src_path is None: raise FileNotFoundError(f"no linked or project source {a.file}")
        backend = c_facts._load_platforms().ast_compiler(compiler, flags)[2]
        ast = c_facts._parse_concatenated_json(c_facts.run_ast_dump(compiler, flags, str(src_path), a.function, builddir))
        defs = call_chain.defs_in(ast, a.function)
    except Exception as e:
        print(f"bit_order: {e}", file=sys.stderr)
        return 2
    if not defs:
        print(f"bit_order: function {a.function!r} not found in {a.file}", file=sys.stderr)
        return 2
    source = src_path.read_bytes().decode("utf-8", errors="replace")
    items = analyse(defs[0], a.var, source)
    ids = []
    for kind, line, text, mask in items:
        ids.append(ledger.record_fact("bit_order", argv_rec, "line", str(src_path), line or 1, line or 1, text, kind + (f" {mask:#x}" if mask else ""),
                                      text=f"{kind}: {text}", name=a.function + "()", build=a.build, tool_path=me))
    word, why = verdict(items)
    vid = None
    if word:
        vid = ledger.record_fact("bit_order", argv_rec, "derived", str(src_path), 1, 1, f"{a.function} {a.var} bit order", word,
                                 text=f"{word}: {why}; statements {', '.join(i for i in ids if i)}", name=a.function + "()", build=a.build, tool_path=me)
    if a.json:
        print(json.dumps({"backend": backend, "statements": [{"kind": k, "line": l, "text": t} for k, l, t, m in items], "bit_order": word, "why": why}, indent=2))
        return 0
    print(f"backend: {backend}")
    for (kind, line, text, mask), fid in zip(items, ids):
        print(f"{'[' + fid + '] ' if fid else ''}{a.file}:{line}: {text}   ({kind}{f' {mask:#x}' if mask else ''})")
    print(f"{'[' + vid + '] ' if vid else ''}{word + ' - ' if word else 'NOT ESTABLISHED - '}{why}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
