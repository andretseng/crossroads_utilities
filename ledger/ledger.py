#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""ledger.py: the facts the tools recorded in $LEDGER_DIR, and an offline check of an answer against them. Standard library only.

  ledger.py show                  the facts, by function or subject
  ledger.py cite F12              the stable citation of a fact (file: name, no line number)
  ledger.py check-answer FILE     every cited id exists and every number is a value of a fact
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "firmware"))
import value_check
import wording  # noqa: E402  (wordings treated as wrong, defined once)

FACTS, SNAP = "facts.jsonl", "snapshot.json"
KINDS = {"line", "value", "branch", "function", "link", "config", "doc", "absent", "call", "derived", "write", "trace"}


def not_open(d: Path) -> str:
    return (f"no ledger is open at {d} (the folder does not exist). The session already set LEDGER_DIR: run the command again without setting LEDGER_DIR yourself. "
            "Nothing recorded.")


def folder() -> Path | None:
    d = os.environ.get("LEDGER_DIR")
    return Path(d) if d else None


def _sha(path: str) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""
RUNS = "runs.jsonl"
_RUNS: dict[tuple, str] = {}                       # (ledger, tool, version, argv, cwd) -> run id, per process


def _read_raw(d: Path, name: str) -> list[dict]:
    p = d / name
    if not p.is_file():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _read(d: Path, name: str) -> list[dict]:
    """Records of a list. Facts are stored thin (a run record holds tool, version, argv, cwd, time once; the snapshot holds
    each file's sha256 once) and are given back full here, so every reader sees {tool, version, argv, cwd, time, cite{file,
    first, last, sha256}, kind, subject, value, text, name, build, ...}. Facts written before 2026-11-24 are already full."""
    rows = _read_raw(d, name)
    if name != FACTS:
        return rows
    runs = {r["id"]: r for r in _read_raw(d, RUNS)}
    snap = json.loads((d / SNAP).read_text()) if (d / SNAP).is_file() else {}
    out = []
    for f in rows:
        if "run" not in f:
            out.append(f)
            continue
        r = runs.get(f["run"], {})
        full = {"id": f["id"], "tool": r.get("tool", ""), "version": r.get("version", ""), "argv": r.get("argv", []),
                "cwd": r.get("cwd", ""), "time": r.get("time", ""), "kind": f["kind"],
                "cite": {"file": f.get("file", ""), "first": f.get("first", 0), "last": f.get("last", f.get("first", 0)),
                         "sha256": snap.get(f.get("file", ""), "")},
                "name": f.get("name", ""), "subject": f["subject"], "value": f["value"], "text": f.get("text", f.get("text_is_value") and f["value"] or ""),
                "build": f.get("build", "")}
        full.update({k: v for k, v in f.items() if k not in ("id", "run", "kind", "file", "first", "last", "name", "subject",
                                                              "value", "text", "build", "text_is_value")})
        out.append(full)
    return out


def _append(d: Path, name: str, prefix: str, record: dict) -> str:
    """Append one record under a lock; the id is the next number of its list."""
    d.mkdir(parents=True, exist_ok=True)
    with open(d / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        n = len(_read_raw(d, name)) + 1
        record = {"id": f"{prefix}{n}", **record}
        with open(d / name, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record["id"]


def tool_version(tool_path: str) -> str:
    return _sha(tool_path)[:8]


def record_fact(tool: str, argv: list[str], kind: str, file: str, first: int, last: int, subject: str, value,
                text: str = "", name: str = "", build: str = "", tool_path: str = "", extra: dict | None = None) -> str | None:
    """Write one fact (tools only). Returns its id, or None when no ledger is open. Thin on disk (see _read)."""
    d = folder()
    if d is None:
        return None
    if kind not in KINDS:
        raise ValueError(f"unknown fact kind {kind!r}")
    if not d.is_dir():
        raise SystemExit(not_open(d))
    path = str(Path(file).resolve()) if file else ""
    version = tool_version(tool_path) if tool_path else ""
    key = (str(d), tool, version, tuple(argv), os.getcwd())
    if key not in _RUNS:
        _RUNS[key] = _append(d, RUNS, "R", {"tool": tool, "version": version, "argv": list(argv), "cwd": os.getcwd(),
                                            "time": time.strftime("%Y-%m-%dT%H:%M:%S")})
    rec = {"run": _RUNS[key], "kind": kind, "subject": subject, "value": value}
    if path:
        rec.update({"file": path, "first": first})
        if last != first:
            rec["last"] = last
    if text and text != value and text != subject:
        rec["text"] = text
    elif text and text == value:
        rec["text_is_value"] = True
    if name:
        rec["name"] = name
    if build:
        rec["build"] = build
    if extra:
        rec.update(extra)
    fid = _append(d, FACTS, "F", rec)
    if path:
        with open(d / ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            snap = json.loads((d / SNAP).read_text()) if (d / SNAP).is_file() else {}
            snap.setdefault(path, _sha(path))
            (d / SNAP).write_text(json.dumps(snap, indent=1))
    return fid


def record_many(tool: str, argv: list[str], tool_path: str, rows: list[dict]) -> list[str | None]:
    """Write several facts of one tool run; each row has kind, file, first, last, subject, value and optional text,
    name, build, extra. Returns the ids (None when no ledger is open)."""
    if folder() is None:
        return [None] * len(rows)
    return [record_fact(tool, argv, r["kind"], r.get("file", ""), r.get("first", 0), r.get("last", r.get("first", 0)),
                        r["subject"], r["value"], text=r.get("text", ""), name=r.get("name", ""), build=r.get("build", ""),
                        tool_path=tool_path, extra=r.get("extra")) for r in rows]
UNIT = re.compile(r"\s*(k|M|G|m|u|µ|n)(?:Hz|s)\b")
SCALE = {"k": 1e3, "M": 1e6, "G": 1e9, "m": 1e-3, "u": 1e-6, "µ": 1e-6, "n": 1e-9}


def numbers_in(prose: str):
    """(raw, value, scaled values) for each number; a number written with a unit prefix (32 MHz, 26 us) also matches the
    value in base units (32000000), because a tool gives base units (v2r2 2026-11-24)."""
    out = []
    for m in value_check.NUM.finditer(prose):
        v = value_check.value(m.group(1))
        alts = {v}
        u = UNIT.match(prose, m.end())
        if u:
            alts.add(v * SCALE[u.group(1)])           # only the prefix's own factor: 32 MHz = 32e6, 32 kHz = 32e3
        out.append((m.group(1), v, alts))
    return out


def same_any(alts, pool) -> bool:
    return any(value_check.same(a, pool) or (isinstance(a, float) and a.is_integer() and int(a) in pool) for a in alts)


def _fact_numbers(f: dict) -> set:
    out = set()
    v = f.get("value")
    if isinstance(v, bool):
        pass
    elif isinstance(v, (int, float)):
        out.add(v)
    for s in (str(v) if not isinstance(v, (int, float)) else "", f.get("text", ""), f.get("subject", "")):
        out.update(x for _, x in value_check.numbers(s or ""))
    return out
GROUP = re.compile(r"\b([A-Za-z_]\w*)=(\d+)(?:\.\.(\d+))? \(\d+ values?\)")      # frame_table subject / state_trace summary: "n=1..8 (8 values)"
COUNTED = r"(?:\.\.|…|～|~|至|到)"


def range_problems(text: str, cited: list[dict]) -> list[str]:
    """A range of counter values CALLED the data passes, in an answer that rests on counted facts, must be exactly one of their groups
    (softuart v2r51 2026-11-27: "n 1..9 = data passes" while the cited frame table said n=1..8 and then n=9). Other ranges (the whole span) are not judged."""
    groups: dict[str, set] = {}
    for f in cited:
        if f.get("tool") in ("frame_table", "state_trace"):
            for m in GROUP.finditer(f"{f.get('subject', '')} {f.get('value', '')}"):
                groups.setdefault(m.group(1), set()).add((int(m.group(2)), int(m.group(3) or m.group(2))))
    have = set().union(*groups.values()) if groups else set()
    if not have:
        return []
    for m in re.finditer(rf"(?<![\d.])(\d{{1,2}})\s*{COUNTED}\s*(\d{{1,2}})(?![\d.])", text):
        before, after = re.split(r"[;；。()（）,，]", text[:m.start()])[-1][-24:], re.split(r"[;；。()（）,，]", text[m.end():])[0][:24]
        if re.search(r"\bbits?\b", before + after, re.I) and not re.search(r"pass|次|\bn\b", before + after, re.I):
            continue                                          # "data bits 0..7": positions in the byte, not counter values
        if re.search(r"data|資料", before + " " + after, re.I) and (int(m.group(1)), int(m.group(2))) not in have:
            table = "; ".join(f"{v}=" + f", {v}=".join(f"{a}" + (f"..{b}" if b != a else "") for a, b in sorted(g)) for v, g in groups.items())
            return [f"'{m.group(0)}' is called the data range but is no group of the counted facts you cite. They are: {table}. Write the data group as the fact gives it, and the others separately"]
    return []
SIZE = re.compile(r"(?<![\w.])(\d+)\s*[- ]?\s*(?:bytes?\b|位元組|個位元組)", re.I)


def size_problems(text: str, facts: list[dict]) -> list[str]:
    """'<n> bytes' where the facts show n as the ELEMENT count of an array of larger elements, and no fact gives n bytes (DShot v2r51 2026-11-27:
    'uint16_t buf[23]' became '23 bytes'). Byte counts of a protocol or a copy are left alone."""
    out, seen = [], " \n ".join(f"{f.get('subject', '')} {f.get('value', '')} {f.get('text', '')}" for f in facts)
    for m in SIZE.finditer(text):
        n = m.group(1)
        wide = re.search(rf"(?<![\w.]){n} elements of (?!1 )\d+ bytes|\b(?:u?int(?:16|32|64)_t|short|long|float|double)\b[^;()]*?\b\w+\[{n}\]", seen)
        if wide and not re.search(rf"(?<![\w.])(?:= )?{n}\s*[- ]?\s*(?:bytes?\b(?! each)|位元組)(?! \(sizeof)|= {n} bytes", seen):
            out.append(f"'{m.group(0)}': in the facts {n} is the number of elements of an array of wider elements ('{wide.group(0)[:70]}'), not a size in bytes. Say {n} elements; "
                       "the size in bytes is on the fact line firmware_facts.py prints for the declaration")
    return out


def cited_names(facts: list[dict], cited: set[str]) -> set[str]:
    """Names the cited compiled lines use, and one step back: for `da = obj->pwm->value[0]` cited through `x = da * i`, also pwm."""
    rows = [f for f in facts if f.get("tool") == "firmware_facts" and f.get("kind") == "line"]
    names: set[str] = set()
    for f in rows:
        if f["id"] not in cited:
            continue
        here = set(re.findall(r"[A-Za-z_]\w*", str(f.get("value", ""))))
        names |= here
        for g in rows:
            m = re.search(r"\b([A-Za-z_]\w*)\s*=(?!=)(.+)", str(g.get("value", "")))
            if m and m.group(1) in here and g["cite"]["file"] == f["cite"]["file"] and 0 <= f["cite"]["first"] - g["cite"]["first"] <= 40:
                names |= set(re.findall(r"(?:->|\.)\s*([A-Za-z_]\w*)", m.group(2)))
    return names


def address_calls(facts: list[dict], cited: set[str]) -> dict[str, dict]:
    """{callee: line fact} for calls that hand over an address (&x) and either stand on a cited line or write a name the cited lines use:
    the value is decided inside the callee. (v2r54: refused on the call line, the model dropped that line from --basis and kept its words.)"""
    used = cited_names(facts, cited)
    lines = {(f["cite"]["file"], f["cite"]["first"]): str(f.get("value", "")) for f in facts if f.get("tool") == "firmware_facts" and f.get("kind") == "line"}
    found: dict[str, dict] = {}
    for f in facts:
        if f.get("tool") != "firmware_facts" or f.get("kind") != "line":
            continue
        path, row = f["cite"]["file"], f["cite"]["first"]
        while row > 0 and (path, row - 1) in lines and lines[(path, row - 1)].count("(") > lines[(path, row - 1)].count(")"):
            row -= 1                                          # a cited continuation line: start where the call starts
        text = lines.get((path, row), "")
        while text.count("(") > text.count(")") and (path, row + 1) in lines:
            row += 1
            text += " " + lines[(path, row)]
        for m in re.finditer(r"\b([A-Za-z_]\w*)\s*\(", text):
            if m.group(1) in ("if", "while", "for", "switch", "return", "sizeof") or re.fullmatch(r"(?:mem|str)\w+|v?s?n?printf|sscanf|__\w+", m.group(1)):
                # keywords, and C library calls: what they write is their documented behaviour, there is no body to read (memset v2r56)
                continue
            depth, arg, args = 1, "", []
            for ch in text[m.end():]:
                depth += {"(": 1, ")": -1}.get(ch, 0)
                if not depth:
                    break
                if ch == "," and depth == 1:
                    args.append(arg); arg = ""
                else:
                    arg += ch
            given = [a for a in args + [arg] if re.match(r"\s*(?:\([^()]*\)\s*)*&(?!&)", a)]
            # the thing handed over: the last name of &obj->pwm->value[0] is pwm
            handed = {re.findall(r"[A-Za-z_]\w*", re.sub(r"\[[^\]]*\]|(?:->|\.)value\b", "", a))[-1] for a in given if re.search(r"&\s*[A-Za-z_]", a)}
            if given and (f["id"] in cited or handed & used):
                found.setdefault(m.group(1), f)
    return found


def stable(f: dict) -> str:
    """The citation an answer or note uses (spec §7): file: name, never a line number."""
    if f["kind"] == "doc" and f.get("page"):
        return f"{f.get('source', '')} p.{f['page']}: {f['name']}"            # a register document: doc, printed page, register.field
    base = os.path.basename(f["cite"]["file"]) if f["cite"]["file"] else f["tool"]
    return f"{base}: {f['name']}" if f.get("name") else f"{base} (position may change)"


def _fact_line(f: dict) -> str:
    c = f["cite"]
    where = f"{os.path.basename(c['file'])}:{c['first']}" + (f"-{c['last']}" if c["last"] != c["first"] else "") if c["file"] else f["tool"]
    v = f["value"] if f["value"] not in ("", None) else f.get("text", "")
    return f"{f['id']} [{f['kind']}] {where} {f['subject']} = {v}".rstrip()


def cmd_show(d: Path) -> int:
    """The facts of the ledger, by function or subject."""
    facts = _read(d, FACTS)
    groups: dict[str, list[dict]] = {}
    for f in facts:
        groups.setdefault(f.get("name") or f.get("subject") or "(other)", []).append(f)
    print(f"# Ledger {d}\n\n## Facts ({len(facts)}), by function or subject")
    for g, fs in groups.items():
        print(f"- {g} ({len(fs)}): {', '.join(f['id'] for f in fs)}")
        for f in fs[:6]:
            print(f"    {_fact_line(f)}")
        if len(fs) > 6:
            print(f"    ... {len(fs) - 6} more")
    return 0


def cmd_cite(d: Path, fid: str) -> int:
    f = next((x for x in _read(d, FACTS) if x["id"] == fid), None)
    if not f:
        print(f"no fact {fid}")
        return 1
    print(stable(f))
    return 0


def cmd_check_answer(d: Path, answer_path: str) -> int:
    """An answer may use only the ledger: every cited id exists, every number is a value of a fact."""
    facts = {f["id"]: f for f in _read(d, FACTS)}
    text = Path(answer_path).read_text(encoding="utf-8", errors="replace")
    findings = []
    if not text.strip():
        findings.append("EMPTY answer file")
    findings += [f"UNKNOWN ID {i}" for i in sorted(set(re.findall(r"\b(F\d+)\b", text))) if i not in facts]
    pool = set().union(*(_fact_numbers(f) for f in facts.values())) if facts else set()
    # a line citation `main.c:125/126` or `io.c:122-156` names lines of a file the ledger has facts about: those numbers are places, not values
    lengths = {}
    for f in facts.values():
        fp = f["cite"]["file"]
        if fp and os.path.basename(fp) not in lengths:
            try:
                lengths[os.path.basename(fp)] = sum(1 for _ in open(fp, errors="replace"))
            except OSError:
                pass
    for m in re.finditer(r"\b([\w.-]+\.(?:c|h|cc|cpp|hpp|syscfg|cmd|s|asm|mk|map)):(\d+)((?:[-/–,]\d+)*)", text.replace("`", "")):
        if m.group(1) in lengths:
            nums = [int(m.group(2))] + [int(x) for x in re.findall(r"\d+", m.group(3))]
            pool.update(v for v in nums if 1 <= v <= lengths[m.group(1)])
    for n, prose in value_check.prose(text):
        prose = re.sub(r"\[F\d+\]|\bF\d+\b", " ", prose)       # the ids themselves are not values
        for raw, v, alts in numbers_in(prose):
            if not same_any(alts, pool):
                findings.append(f"NUMBER line {n}: {raw} is in no fact")
    if any("once per period" in str(f.get("text", "")) for f in facts.values()):
        for n, line in enumerate(text.splitlines(), 1):
            m = wording.HALF_BIT_ANSWER.search(line)
            if m and not re.search(r"\bnot\b|\bnever\b", line[max(0, m.start() - 40):m.start()], re.I):
                findings.append(f"WORDING line {n}: '{m.group(0)}' reads as a rate, but the timer facts say the event fires once per period. Write the event, 'once per period' and its tick number")
    counted = [f for f in facts.values() if f["tool"] in ("frame_table", "state_trace")]
    for n, line in enumerate(text.splitlines(), 1):
        for problem in range_problems(line, counted):
            findings.append(f"COUNT line {n}: {problem}")
        for problem in size_problems(line, list(facts.values())):
            findings.append(f"UNIT line {n}: {problem}")
    for x in findings:
        print(x)
    print(f"ANSWERCHECK findings={len(findings)}")
    return 1 if findings else 0


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="ledger.py", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show")
    sub.add_parser("cite").add_argument("fact")
    sub.add_parser("check-answer").add_argument("answer")
    args = ap.parse_args(argv)
    d = folder()
    if d is None:
        print("no ledger: set LEDGER_DIR to the run's ledger folder", file=sys.stderr)
        return 2
    if not d.is_dir():
        print(not_open(d), file=sys.stderr)
        return 2
    if args.cmd == "show":
        return cmd_show(d)
    if args.cmd == "check-answer":
        return cmd_check_answer(d, args.answer)
    return cmd_cite(d, args.fact)


if __name__ == "__main__":
    raise SystemExit(main())
