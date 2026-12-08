#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""value_check.py ANSWER [LOG_DIR] [--json] -- where each number of an answer came from (P9). No model.

The model never counts this itself (2026-11-24: Pi reported file counts as value counts). Every number in
the answer's prose is compared, by value (0x10 == 16), with the facts the tools logged for this run
(facts_log.py: $FACTS_LOG_DIR, else /tmp/facts_log/current):
  from_tool     the value is in a tool's result (code, expanded text, computed values);
  from_comment  the value is only in a source comment the tool listed as a claim;
  other         in no tool output: typed or computed by the model, or read elsewhere.
Not counted: file:line citations, "line(s) N-M", heading and list numbers, the tool's own line numbers,
and the expressions the model typed into a tool.
Last line: `VALUES from_tool=<n> from_comment=<n> other=<n>`.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import facts_log  # noqa: E402

NUM = re.compile(r"(?<![\w.])(0[xX][0-9A-Fa-f]+|\d+\.\d+|\d+)[uUlLfF]{0,3}(?![\w])")
# keys whose values are positions or the model's own input, not facts
SKIP = {"line", "first_line", "last_line", "else_if_line", "parent_if_line", "if_line", "in_condition_of",
        "cite", "project", "compiler", "command", "why", "note", "error", "expr", "argv", "via", "file",
        "level", "family", "unit", "path"}
CITE = re.compile(r"[\w./-]+\.(?:c|cc|cpp|h|hpp|s|S|asm|cmd|map|txt|md|json|syscfg|mk|py)"
                  r"(?::\d+(?:\s*[-–]\s*\d+)?(?:\s*,\s*\d+(?:\s*[-–]\s*\d+)?)*)?")
LINES = re.compile(r"\blines?\s+\d+(?:\s*[-–]\s*\d+)?(?:\s*(?:,|and)\s*\d+(?:\s*[-–]\s*\d+)?)*", re.I)


def value(text: str):
    t = text.lower()
    return int(t, 16) if t.startswith("0x") else (float(t) if "." in t else int(t))


def numbers(text: str):
    return [(m.group(1), value(m.group(1))) for m in NUM.finditer(text)]


def walk(node, key, facts, claims):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "comment":
                claims.update(v for _, v in numbers(v or ""))
            elif k not in SKIP and not (k in ("then", "else") and isinstance(v, list)):
                walk(v, k, facts, claims)
    elif isinstance(node, list):
        for v in node:
            walk(v, key, facts, claims)
    elif isinstance(node, bool) or node is None:
        return
    elif isinstance(node, (int, float)):
        facts.add(node)
    elif isinstance(node, str):
        facts.update(v for _, v in numbers(node))


def logged(log_dir: Path):
    facts, claims, runs = set(), set(), 0
    for f in sorted(log_dir.glob("*.json")):
        try:
            walk(json.loads(f.read_text())["data"], None, facts, claims)
            runs += 1
        except (OSError, ValueError, KeyError):
            continue
    return facts, claims - facts, runs


def prose(answer: str):
    """(line number, text) of the answer with citations, line references and list/heading numbers removed."""
    out = []
    for n, line in enumerate(answer.splitlines(), 1):
        if line.startswith("VALUES"):
            continue
        line = re.sub(r"^\s*(#+\s*)?\d+[.)]\s", " ", line)
        line = LINES.sub(" ", CITE.sub(" ", line))
        line = re.sub(r"§\s*\d+(?:\.\d+)*|\b\d+\s*–\s*\d+\b", " ", line)   # section refs; an en-dash range is a line range
        out.append((n, line))
    return out


def same(a, pool):
    return a in pool or (isinstance(a, float) and any(abs(a - b) <= 1e-9 * max(1, abs(b)) for b in pool))


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    if not args:
        print(__doc__.splitlines()[0], file=sys.stderr)
        return 2
    answer = Path(args[0]).read_text(encoding="utf-8", errors="replace")
    log_dir = Path(args[1]) if len(args) > 1 else facts_log.folder()
    facts, claims, runs = logged(log_dir)
    rows = []
    for n, text in prose(answer):
        for raw, v in numbers(text):
            kind = "from_tool" if same(v, facts) else "from_comment" if same(v, claims) else "other"
            rows.append({"line": n, "number": raw, "kind": kind, "context": text.strip()[:120]})
    count = {k: sum(r["kind"] == k for r in rows) for k in ("from_tool", "from_comment", "other")}
    if as_json:
        print(json.dumps({"log_dir": str(log_dir), "tool_runs": runs, "count": count, "numbers": rows}, indent=1))
        return 0
    print(f"tool runs logged: {runs} ({log_dir})")
    for r in rows:
        if r["kind"] != "from_tool":
            print(f"{r['kind']:12} answer line {r['line']}: {r['number']}   | {r['context']}")
    print(f"VALUES from_tool={count['from_tool']} from_comment={count['from_comment']} other={count['other']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
