#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""fact_blocks.py — Render selected [F..] facts from $LEDGER_DIR/facts.jsonl as verbatim markdown blocks.

Usage:
  python3 fact_blocks.py F1 F39-F45 F221 [--ledger PATH] [--no-deps]
  python3 fact_blocks.py --summary [--max-bytes 24000] [--offset 0] [--ledger PATH]

Standard library only. Fails with exit code 2 if any requested F-id is missing.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

KIND_GROUPS = (
    ("derived", "Derived Relations, Hardware Context & Concurrency"),
    ("call", "Call Chains"),
    ("value", "Evaluated Constants & Sizes"),
    ("function", "Functions"),
    ("line", "Compiled Source Lines"),
)
DEFAULT_MAX_BYTES = 24000


# Printed (not written to the --out file) after the blocks when --out is used, i.e. at the step right before the final answer: the ids above belong
# to the file; an answer that shows them was seen in 4 of 9 runs on 2026-12-02 (agents.md says not to).
ANSWER_NOTE = ("\nNOTE for your final answer: the [F..] ids above stay in {out}. In the answer cite function names, `file:line`, code, math and tables; "
               "do not write fact ids (F25, F25-F31, [F25]) in the answer text.\n")


def expand_ids(tokens: list[str]) -> list[str]:
    """Expand tokens like ['F1', 'F3-F5'] into ['F1', 'F3', 'F4', 'F5'] preserving order."""
    out: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        m = re.fullmatch(r"F(\d+)-F?(\d+)", tok, re.I)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            step = 1 if a <= b else -1
            for n in range(a, b + step, step):
                fid = f"F{n}"
                if fid not in seen:
                    seen.add(fid)
                    out.append(fid)
            continue
        m = re.fullmatch(r"F(\d+)", tok, re.I)
        if m:
            fid = f"F{int(m.group(1))}"
            if fid not in seen:
                seen.add(fid)
                out.append(fid)
            continue
        raise ValueError(f"invalid fact ID or range: {tok!r}")
    return out


def load_facts(ledger_path: Path) -> dict[str, dict]:
    """Load facts.jsonl keyed by 'F<N>'."""
    facts: dict[str, dict] = {}
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if "id" in rec:
            facts[rec["id"]] = rec
    return facts


def _fn_stem(name: str) -> str:
    return re.sub(r"\(.*$", "", name or "").strip()


CORE_DERIVED_SUBJECTS = {"hardware context", "source relation"}


def close_dependencies(facts: dict[str, dict], ids: list[str]) -> tuple[list[str], list[str]]:
    """Include prerequisite 'derived' facts: core file-level context/relations/masking, or matching function name."""
    selected = [facts[fid] for fid in ids]
    files = {r.get("file") for r in selected if r.get("file")}
    fns = {_fn_stem(r.get("name", "")) for r in selected if r.get("name")} - {""}
    added: list[str] = []
    seen = set(ids)
    for fid, rec in facts.items():
        if fid in seen or rec.get("kind") != "derived":
            continue
        subj = str(rec.get("subject", ""))
        is_core = subj in CORE_DERIVED_SUBJECTS or subj.endswith("interrupt masking")
        fn_match = _fn_stem(rec.get("name", "")) in fns
        if fn_match or (is_core and rec.get("file") and rec["file"] in files):
            seen.add(fid)
            added.append(fid)
    return ids + added, added


def summary_ids(facts: dict[str, dict]) -> list[str]:
    """Return deduplicated summary fact IDs ordered by priority: derived -> call -> value."""
    order = ("derived", "call", "value")
    seen_keys: set[tuple] = set()
    out: list[str] = []
    for kind in order:
        for fid, rec in facts.items():
            if rec.get("kind") != kind:
                continue
            key = (kind, rec.get("file", ""), rec.get("first", 0), rec.get("text", ""), str(rec.get("value", "")))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            out.append(fid)
    return out


def format_fact(rec: dict) -> str:
    """Format one fact record as a verbatim citation line/block."""
    fid = rec["id"]
    path = Path(rec.get("file", "")).name if rec.get("file") else ""
    first = rec.get("first")
    last = rec.get("last")
    if path and first:
        loc = f"{path}:{first}-{last}" if last and last != first else f"{path}:{first}"
    else:
        loc = path or "(no file)"
    body = rec.get("text") or f"{rec.get('subject', '')} = {rec.get('value', '')}"
    if "\n" in body:
        indented = "\n".join(f"  {ln}" for ln in body.splitlines())
        return f"- **[{fid}]** `{loc}` ({rec.get('kind', '')}):\n{indented}"
    return f"- **[{fid}]** `{loc}`: {body}"


def render_blocks(facts: dict[str, dict], ids: list[str], max_bytes: int | None = None, offset: int = 0) -> str:
    """Render selected fact IDs grouped by kind, optionally bounded by max_bytes with offset pagination."""
    missing = [fid for fid in ids if fid not in facts]
    if missing:
        raise KeyError(f"fact ID(s) not found in ledger: {', '.join(missing)}")
    total = len(ids)
    sliced = ids[offset:]
    if max_bytes is not None:
        chosen, used = [], 0
        for fid in sliced:
            line = format_fact(facts[fid])
            cost = len(line.encode("utf-8")) + 1
            if chosen and used + cost > max_bytes:
                break
            chosen.append(facts[fid])
            used += cost
        truncated = offset + len(chosen) < total
    else:
        chosen = [facts[fid] for fid in sliced]
        truncated = False

    sections: list[str] = []
    known = {k for k, _ in KIND_GROUPS}
    for kind, title in KIND_GROUPS:
        items = [r for r in chosen if r.get("kind") == kind]
        if items:
            sections.append(f"### {title}\n" + "\n".join(format_fact(r) for r in items))
    other = [r for r in chosen if r.get("kind") not in known]
    if other:
        sections.append("### Other Facts\n" + "\n".join(format_fact(r) for r in other))
    if truncated:
        nxt = offset + len(chosen)
        sections.append(f"[TRUNCATED: showed {len(chosen)}/{total} facts (offset={offset}, <= {max_bytes} bytes); run `fact_blocks.py --summary --offset {nxt}` or pass specific F-ids]")
    return "\n\n".join(sections)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="fact_blocks.py")
    p.add_argument("ids", nargs="*", help="Fact IDs or ranges (e.g. F18 F39-F45)")
    p.add_argument("--ledger", help="Path to facts.jsonl (defaults to $LEDGER_DIR/facts.jsonl)")
    p.add_argument("--summary", action="store_true", help="Include deduplicated derived, call, and value facts")
    p.add_argument("--no-deps", action="store_true", help="Do not auto-include prerequisite derived facts for explicit IDs")
    p.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES, help=f"Byte cap for --summary (default: {DEFAULT_MAX_BYTES})")
    p.add_argument("--offset", type=int, default=0, help="Fact offset for --summary pagination")
    p.add_argument("--out", help="Optional output file path (e.g. /tmp/fact_blocks.md)")
    args = p.parse_args(argv)

    ledger_file = Path(args.ledger) if args.ledger else Path(os.environ.get("LEDGER_DIR", "")) / "facts.jsonl"
    if not str(ledger_file) or not ledger_file.is_file():
        print(f"ERROR: facts.jsonl not found at {ledger_file}", file=sys.stderr)
        return 2
    facts = load_facts(ledger_file)
    try:
        ids = expand_ids(args.ids) if args.ids else []
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    added: list[str] = []
    if ids and not args.no_deps:
        ids, added = close_dependencies(facts, ids)
    if args.summary:
        for fid in summary_ids(facts):
            if fid not in ids:
                ids.append(fid)
    if not ids:
        print("usage: fact_blocks.py F1 [F2-F5 ...] [--summary]", file=sys.stderr)
        return 2
    try:
        out = render_blocks(facts, ids, max_bytes=(args.max_bytes if args.summary else None), offset=(args.offset if args.summary else 0))
    except KeyError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    header = f"(auto-included {len(added)} prerequisite derived fact(s): {', '.join(added)})\n" if added else ""
    rendered = header + out + "\n"
    if args.out:
        Path(args.out).write_text(rendered, encoding="utf-8")
    sys.stdout.write(rendered)
    if args.out:
        sys.stdout.write(ANSWER_NOTE.format(out=args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
