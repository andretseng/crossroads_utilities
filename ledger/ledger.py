#!/usr/bin/env python3
"""ledger.py -- the ledger of a run: facts written only by tools, claims written by the model (spec_ledger.md).

Library (for tools only):   record_fact(tool, argv, kind, file, first, last, subject, value, ...) -> "F12" | None
CLI (for the model and the pipeline):
  ledger.py claim --text "..." --basis F4,F9 [--inference] [--part A2] [--replaces C3]
  ledger.py show [--part A2]
  ledger.py verify [--replay N]
  ledger.py cite F12
The ledger folder is $LEDGER_DIR; without it record_fact does nothing (tools still work alone) and the CLI stops.
Standard library only.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import random
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "firmware"))
import value_check
import wording  # noqa: E402  (numbers by value, citations removed: one rule for the answer and the claims)

KINDS = {"line", "value", "branch", "function", "link", "config", "doc", "absent", "call", "derived", "write", "trace"}
FACTS, CLAIMS, SNAP, EVENTS = "facts.jsonl", "claims.jsonl", "snapshot.json", "events.log"


# ---------- storage ----------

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


def update_claim(d: Path, claim_id: str, changes: dict) -> bool:
    """Update one claim record in place; false when the claim does not exist."""
    with open(d / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = _read_raw(d, CLAIMS)
        changed = False
        for row in rows:
            if row.get("id") == claim_id:
                row.update(changes)
                changed = True
        if not changed:
            return False
        (d / CLAIMS).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return True


def _event(d: Path, text: str) -> None:
    with open(d / EVENTS, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {text}\n")


def tool_version(tool_path: str) -> str:
    return _sha(tool_path)[:8]


REMIND_EVERY = 30


def _remind_claims(d: Path) -> None:
    """A fact tool prints a line when REMIND_EVERY facts passed with no new claim (v2r9 2026-11-24: 138 tool calls, 6 claims). It replaces a
    harness budget rule: the tool says what to do, nothing is blocked. The counter file is reset by an accepted claim."""
    f = d / ".since_claim"
    try:
        n = int(f.read_text() or 0) + 1
    except (OSError, ValueError):
        n = 1
    try:
        f.write_text(str(n))
    except OSError:
        return
    if n % REMIND_EVERY == 0:
        print(f"NOTE: {n} facts since your last claim (optional: ledger.py claim --text \"...\" --basis F.., or write /tmp/answer.md and run ledger.py check-answer).", file=sys.stderr)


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
    _remind_claims(d)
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


# ---------- claims ----------

IDENT = re.compile(r"\b[A-Za-z_]\w*\(\)|\b\w+->\w+(?:\.\w+)*|\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b")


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


def replaces_ids(c: dict) -> list[str]:
    r = c.get("replaces") or ""
    return [x.strip() for x in r.split(",") if x.strip()] if isinstance(r, str) else [x.strip() for x in r if isinstance(x, str) and x.strip()]


def live_claims(d: Path) -> list[dict]:
    claims = _read(d, CLAIMS)
    replaced = {rid for c in claims for rid in replaces_ids(c)}
    return [c for c in claims if c["id"] not in replaced]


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


def _fact_words(f: dict) -> str:
    return " ".join(str(f.get(k, "")) for k in ("subject", "value", "text", "name"))


def register_names(facts: dict) -> dict | None:
    """The build's register and field names (doc_lookup.known_names), from the build of the first firmware_facts fact.
    None when the ledger has no firmware fact yet (then rule 5 cannot know the names and is not applied)."""
    for f in [x for x in facts.values() if x["tool"] == "firmware_facts"]:
        names = _names_of(f)
        if names is not None:
            return names
    return None


def _names_of(f: dict) -> dict | None:
    a = f["argv"]
    try:
        project, build = Path(a[0]), a[a.index("--build") + 1]
    except (ValueError, IndexError):
        return None
    source = next((c.split(":")[0] for c in a[1:] if re.search(r"\.(c|cc|cpp):\d", c)), "")
    if not source:
        return None
    sys.path.insert(0, str(HERE.parent / "notes"))
    import doc_lookup
    try:
        return doc_lookup.known_names(project, build, source)
    except (KeyError, OSError, RuntimeError, ValueError):
        return None


def hardware_names(text: str, names: dict) -> list[str]:
    """Register / field identifiers of the build named in the text (spec §4.2 rule 5 trigger: exact identifiers only)."""
    fields, regs, short = set(names["fields"]), set(names["registers"]), set(names["short"])
    instances = {r.split("_")[0] for r in regs}                       # GPTIMER, GPIO ...: the module prefix, not a register
    out = []
    for m in re.finditer(r"\b[A-Z][A-Z0-9_]*(?:\.[A-Z][A-Z0-9_]*)?\b", text):
        tok = m.group(0)
        head = tok.split(".")[0]
        if tok in instances or (re.fullmatch(r"[A-Z]+\d+(?:_\d+)?", tok) and tok not in short and tok not in regs):
            continue          # a peripheral instance (TIMG4, EPWM0, UART1, GPIO0): letters + digits that the build does not know as a register
        if "." in tok or tok in short or tok in regs or tok in fields or any(tok.startswith(f + "_") for f in fields if f.startswith(tok[:4])):
            if "." in tok and head not in short and head not in regs:
                continue
            out.append(tok)
    return sorted(set(out))


def names_in(text: str) -> set[str]:
    """Code identifiers in a claim text; a compiler flag `-DIO_TIMER` names IO_TIMER (v2r4 2026-11-24: it was read as `DIO_TIMER`)."""
    text = re.sub(r"(?<![A-Za-z0-9_])-D(?=[A-Za-z_])", " ", text)
    return {m.group(0) for m in IDENT.finditer(text)}


REF = re.compile(r"\{(F\d+)(?:\.(value|subject|name|at))?\}")


def expand_refs(text: str, facts: dict) -> tuple[str, list[str], list[str]]:
    """Claims by reference (spec §10): `{F530.subject}` is replaced by what fact F530 says, so a value is not typed by hand.
    Returns the resolved text, the fact ids used (they become basis), and the problems."""
    ids: list[str] = []
    problems: list[str] = []

    def one(m):
        fid, part = m.group(1), m.group(2) or "value"
        f = facts.get(fid)
        if not f:
            problems.append(f"{{{fid}}} is not a fact of this ledger (facts are F1..F{len(facts)})")
            return m.group(0)
        if fid not in ids:
            ids.append(fid)
        if part == "at":
            c = f["cite"]
            return f"{os.path.basename(c['file'])}:{c['first']}" if c["file"] else f["tool"]
        if part == "name":
            return str(f.get("name") or f["subject"])
        if part == "subject":
            return str(f["subject"])
        v = f["value"] if f["value"] not in ("", None) else f.get("text", "")
        return str(v)
    return REF.sub(one, text), ids, problems


GROUP = re.compile(r"\b([A-Za-z_]\w*)=(\d+)(?:\.\.(\d+))? \(\d+ values?\)")      # frame_table subject / state_trace summary: "n=1..8 (8 values)"
COUNTED = r"(?:\.\.|…|～|~|至|到)"


def range_problems(text: str, cited: list[dict]) -> list[str]:
    """A range of counter values CALLED the data passes, in a claim that rests on counted facts, must be exactly one of their groups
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


def check_claim(text: str, basis: list[str], inference: bool, facts: dict, claims: dict, replaces: str | None) -> list[str]:
    """The entry checks of spec §4.2 rules 1-5. Returns the problems, each with its fix."""
    problems = []
    if not facts:
        return ["the ledger has no facts yet: facts come from tools, not from reading. Run one first, for example: "
                "python3 /home/andre/utilities/firmware/firmware_facts.py PROJECT --build B FILE:FIRST-LAST (what the code does, as this build compiles it); "
                "python3 /home/andre/utilities/notes/doc_lookup.py PROJECT --build B --source FILE '@&REGISTER' (what a register does); "
                "c_eval.py (a value), timer_events.py (timer events per period), syscfg_run.py (clocks, pins). Each prints fact ids like [F12]; "
                "then write the claim with --basis F12. The skills code-facts and hardware-facts list the commands."]
    same = re.fullmatch(r"\s*(.{3,}?)\s*(?:=|is)\s*\1\s*\.?", text)
    if same:                                                 # DShot v2r16: "{F60.subject}" on both sides gave "reply delay = reply delay", and it was accepted
        problems.append(f"the claim says nothing: '{same.group(1)}' on both sides. Write what it is, by reference {{F<id>.value}} (not .subject) or in words")
    place = re.search(r"\b(?:tick|count|value|period|LOAD|compare|CC\d?)\s*(?:=|at|of|is)?\s+([\w./-]+\.(?:c|h|s|S|cpp):\d+)", text, re.I)
    if place:                                                # v2r19: "{F.at}" gives file:line; the model wrote "at tick io.c:34" for tick 1041
        problems.append(f"'{place.group(0)}': {place.group(1)} is a place in a file, not a number ({{F<id>.at}} gives the file and line). Write the number from the fact that has it ({{F<id>.value}}, or run timer_events.py for ticks)")
    if wording.NOT_PER_BYTE.search(text) and wording.DOES_PER_BYTE.search(wording.NOT_PER_BYTE.sub(" ", text)):
        problems.append(f"the claim contradicts itself: it says '{wording.NOT_PER_BYTE.search(text).group(0)}' and also that this happens per byte. Look at which branch of the "
                        "loop holds the write (firmware_facts.py on the receive function), then say ONE of the two")
    problems += range_problems(text, [facts[b] for b in basis if b in facts])
    if not inference:
        problems += size_problems(text, [facts[b] for b in basis if b in facts])
    unknown = [b for b in basis if b not in facts]
    if unknown:
        problems.append(f"basis {', '.join(unknown)} is not a fact of this ledger (facts are F1..F{len(facts)}): cite the id a tool printed")
    if not basis and not inference:
        problems.append("a claim needs --basis F.. (the facts it rests on), or --inference when it is your own reasoning beyond the facts")
    if replaces:
        bad_replaces = [r for r in replaces.split(",") if r.strip() not in claims]
        if bad_replaces:
            problems.append(f"--replaces {','.join(bad_replaces)}: no such claim")
    if unknown:
        return problems
    used = [facts[b] for b in basis]
    pool = set().union(*(_fact_numbers(f) for f in used)) if used else set()

    def holders(test) -> str:
        """Guide before refusing: the ids of facts of this ledger that hold what is missing."""
        ids = [fid for fid, f in facts.items() if test(f)][:4]
        return (f"add {', '.join(ids)} to --basis, or write the value by reference: {{{ids[0]}.value}} / {{{ids[0]}.subject}}"
                if ids else "no fact has it yet: run the tool that gives it")
    # 0 and 1 are everywhere, and a small number in an inference ("the three legs", "1 pu") is not a measured value. Asking for "a fact that holds 1" made the model cite unrelated
    # torque lines and write them into the answer as a cross check (Idc_A v2r55 2026-11-27)
    for _, prose in value_check.prose(text):
        for raw, v, alts in numbers_in(prose):
            small = isinstance(v, (int, float)) and abs(v) <= 16
            if raw.strip() not in ("0", "1") and not (inference and small) and not same_any(alts, pool):
                problems.append(f"the number {raw} is in none of {', '.join(basis) or 'the basis'}: "
                                + ("cite the fact that really says it, or leave the number out" if small else holders(lambda f, v=v: value_check.same(v, _fact_numbers(f))))
                                + " (c_eval --at for arithmetic)")
    words = " ".join(_fact_words(f) for f in used)
    missing = sorted({n for n in names_in(text) if re.sub(r"\(\)$", "", n) not in words})
    if missing:
        for name in missing:
            bare = re.sub(r"\(\)$", "", name)
            problems.append(f"the name {name} is in none of the basis facts: " + holders(lambda f, b=bare: b in _fact_words(f))
                            + "")
    # a pad named in the claim (PA27) must be named by a basis fact. v2r13 2026-11-24: Ornith claimed PA27 on facts that never say it (one of them,
    # the SysConfig fact, said PA26) and the number 27 passed by value against an unrelated 0x1B. Applies to inferences too.
    for pad in sorted(set(re.findall(r"\bP[A-D]\d{1,2}\b", text))):
        if not re.search(rf"\b{pad}\b", words):
            other = sorted({q for f in used for q in re.findall(r"\bP[A-D]\d{1,2}\b", _fact_words(f))})
            who = [f["id"] for f in used if re.search(r"\bP[A-D]\d{1,2}\b", _fact_words(f))][:3]
            problems.append(f"the pad {pad} is named by none of {', '.join(basis) or 'the basis'}"
                            + (f"; those facts name {', '.join(other)} ({', '.join(who)}): the pad comes from them, not from the first #ifdef branch of a header; write it by reference: {{{who[0]}.subject}}"
                               if other else ": syscfg_run.py gives the pads of this build")
                            + ". " + holders(lambda f, b=pad: re.search(rf"\b{b}\b", _fact_words(f))))
    if inference and not basis:
        # spec §4.1: an inference still names the facts it starts from when there are any (v2r1 2026-11-24: C1 said "PA27"
        # with no basis while the ledger held the facts of the pin it is about)
        named = {re.sub(r"\(\)$", "", n) for n in names_in(text)} | \
                {m.group(0) for m in re.finditer(r"\b[A-Z][A-Z0-9]{2,}\b", text)}
        held = {n: [fid for fid, f in facts.items() if re.search(rf"\b{re.escape(n)}\b", _fact_words(f))][:3] for n in named}
        held = {n: ids for n, ids in held.items() if ids}
        if held:
            problems.append("an inference names things the ledger has facts for: "
                            + "; ".join(f"{n}: {', '.join(ids)}" for n, ids in sorted(held.items())[:6])
                            + ": add the facts you start from to --basis (keep --inference for the part beyond them)")
    dropped = [f["id"] for f in used if f["kind"] == "line" and str(f.get("text", "")).startswith("NOT compiled")]
    if dropped and not re.search(r"\bnot (?:be )?compiled\b|\bnot built\b|\bexcluded\b|\binactive\b", text, re.I):
        problems.append(f"{', '.join(dropped)} {'is a line' if len(dropped) == 1 else 'are lines'} this build does not compile "
                        "(another build's branch): a claim about this build cannot rest on it. Cite the compiled branch, or say "
                        "the line is not compiled (v2r2: PA27 came from the IO_PIN_PA27 branch)")
    bo = [f for f in facts.values() if f["tool"] == "bit_order" and f.get("kind") == "derived" and f.get("value") in ("LSB first", "MSB first")]
    for f in bo:                                              # v2r27: "MSB first" for `b >>= 1; b |= 0x80` (LSB first). bit_order decided it from the code.
        other = "MSB" if f["value"] == "LSB first" else "LSB"
        if re.search(rf"\b{other}[- ]?first\b", text, re.I) and f["name"].rstrip("()") in text:
            problems.append(f"{f['id']} (bit_order) says {f['subject']} is {f['value']} ({f['text'].split(';')[0]}); the claim says {other} first for the same function. "
                            "Rewrite it with the bit order the fact gives, or say what in the code the tool did not see")
    te = [f for f in facts.values() if f["tool"] == "timer_events" and re.search(r"compare", f.get("subject", "") + str(f.get("value", "")), re.I)]
    if te and re.search(r"(?:every|each|per|on each|at each)\s+half[- ]?bit\b|\bhalf[- ]?bit\s+(?:compare|tick|boundary|interrupt|event)", text, re.I):
        # v2r18, v2r24: "the compare fires every half bit" (and "sendbuf sends each bit on the half-bit compare"). timer_events has the rate: once per period.
        problems.append(f"'half bit' used as a rate: {te[0]['id']} (timer_events) says a compare event happens once per period, and one period is one bit; "
                        "a compare value of half the period marks the MIDDLE of each bit, it does not fire twice per bit. Write 'once per bit, at its middle' "
                        "(sampling in the middle of the bit), and name the event the code really waits on (the RIS flag in the loop)")
    names = register_names(facts) if not inference else None
    if names:
        docs = " ".join(f["subject"] for f in used if f["kind"] == "doc")
        need = [n for n in hardware_names(text, names)
                if not any(re.search(rf"\b{re.escape(c)}(?:_y)?\b", docs) for c in _short_forms(n, names))]
        if need:
            # v2r22 2026-11-25: 213 refusals in an hour: the ledger already held the doc facts (F720...) and the message did not name them
            held = {n: [fid for fid, f in facts.items() if f["kind"] == "doc" and any(re.search(rf"\b{re.escape(c)}(?:_y)?\b", f["subject"]) for c in _short_forms(n, names))][:4] for n in need}
            have = {n: ids for n, ids in held.items() if ids}
            ids = sorted({i for v in have.values() for i in v})
            if ids:
                problems.append(f"the claim names the register or field {', '.join(need)}: what the hardware does with it rests on a document fact, and the ledger "
                                f"already has them ({'; '.join(f'{n}: ' + ', '.join(v) for n, v in have.items())}): add {', '.join(ids)} to --basis (or write the value by reference)")
            if set(need) - set(have):
                n0 = sorted(set(need) - set(have))[0]
                problems.append(f"the claim names the register or field {', '.join(sorted(set(need) - set(have)))}: no document fact yet: run doc_lookup.py PROJECT --build B --source FILE {n0}")
    return problems


def _short_forms(tok: str, names: dict) -> list[str]:
    """The register short names a document may use for tok (GPTIMER_CTRCTL_REPEAT_REPEAT_1 -> CTRCTL; CTRCTL.REPEAT -> CTRCTL)."""
    head = tok.split(".")[0]
    regs = [r for r in names["registers"] if tok == r or tok.startswith(r + "_") or head == r]
    forms = {head} if head in set(names["short"]) else set()
    for r in regs:
        t = r.split("_")
        forms.update("_".join(t[k:]) for k in range(len(t)) if len("_".join(t[k:])) >= 3)
    return sorted(forms) or [head]


def _retry_command(args, problems: list[str]) -> str:
    """The claim again with the fact ids the refusals name added to --basis (guide before refusing: copy and run)."""
    add = []
    for pr in problems:
        m = re.search(r"add ((?:F\d+(?:, )?)+) to --basis", pr)
        if m:
            add += re.findall(r"F\d+", m.group(1))
    basis = list(dict.fromkeys([b.strip() for b in (args.basis or "").split(",") if b.strip()] + add))
    if not add:
        return ""
    cmd = ["python3", str(Path(__file__).resolve()), "claim", "--text", shlex.quote(args.text), "--basis", ",".join(basis)]
    if args.inference:
        cmd.append("--inference")
    if args.part:
        cmd += ["--part", args.part]
    if args.replaces:
        cmd += ["--replaces", args.replaces]
    return " ".join(cmd)


def parts_of(d: Path) -> list[str]:
    qf = next((q for q in ((d.parent / "question.txt") if d.name == "ledger" else None, d / "question.txt") if q and q.is_file()), None)
    if not qf:
        return []
    sys.path.insert(0, str(HERE))
    import coverage as _cov
    return _cov.question_parts(qf.read_text(encoding="utf-8"))


def part_tip(d: Path, part: str | None) -> str:
    """Said after a claim that names no part of the question: the parts with their ids, so the next claim can."""
    parts = parts_of(d)
    ids = [f"A{n}" for n in range(1, len(parts) + 1)]
    if not parts or (part and part.strip().upper() in ids):
        return ""
    listed = "\n".join(f"  {i}: {p[:110]}" for i, p in zip(ids, parts))
    return "This claim names no part of the question, so no part counts as answered. The parts (add --part A<n>; --replaces fixes a claim):\n" + listed


def coverage_gaps(d: Path, facts: dict, claims: list[dict]) -> list[str]:
    """What the question asks for and no live claim says yet (coverage.py), each with the command that gives it. [] without question.txt."""
    qf = next((q for q in ((d.parent / "question.txt") if d.name == "ledger" else None, d / "question.txt") if q and q.is_file()), None)
    if not qf:
        return []
    sys.path.insert(0, str(HERE))
    import coverage as _cov
    P, B = "PROJECT", "BUILD"
    facts = list(facts.values()) if isinstance(facts, dict) else facts
    f = next((x for x in facts if x["tool"] == "firmware_facts"), None)
    if f and "--build" in f["argv"]:
        P, B = f["argv"][0], f["argv"][f["argv"].index("--build") + 1]
    q, texts = qf.read_text(encoding="utf-8"), [c["text"] for c in claims]
    free = [c["text"] for c in claims if not c.get("steps")]          # a program sentence full of "stopCounter" must not count as the stop-bit answer
    if f and P != "PROJECT" and not Path(P).expanduser().is_absolute():
        # bootmemmap 2026-11-25: the facts held the project as a relative name, verify ran in another folder, the linker checks found no file and
        # reported "no gaps", so the completion check never ran. The folder is the one the tool ran in; if it is not there, say so.
        full = Path(f.get("cwd") or os.getcwd()) / P
        if not full.is_dir():
            return [f"COVERAGE project folder: {full} is not a folder, so what the question asks for cannot be checked: give the project as a full path"]
        P = str(full)
    return _cov.part_gaps(q, claims, P, B) + _cov.case_gaps(q, free, P, B) + _cov.order_gap(q, facts, claims) + _cov.unclaimed_pads(q, facts, texts) + _cov.unclaimed_symbols(q, P, B, texts) + _cov.unclaimed_sections(q, P, B, texts)


ORDER_WORDS = re.compile(r"\b(?:first|then|before|after|afterwards|finally|per byte|each byte|every byte|stopp?ed|started|restart\w*|re-?armed|enabled|disabled)\b|之後|之前|然後|先|每(?:個)?|停(?!止位)|重置|啟動|啟用|停用", re.I)
# action stems matched between a sentence and a step's call name: no chip's function names here
STEP_STEMS = ("stop", "start", "reset", "restart", "clear", "enable", "disable", "output", "input", "arm", "set", "trigger", "interrupt")


def step_hint(text: str, basis: list[str], facts: dict) -> str:
    """Said right after an accepted claim (guidance, never a refusal): a claim about order or about an action, and none of the step facts that exist is cited."""
    steps = [f for f in facts.values() if f.get("tool") == "func_actions"]
    if not steps or not ORDER_WORDS.search(text) or any(facts.get(b, {}).get("tool") == "func_actions" for b in basis):
        return ""
    named = set(re.findall(r"\b(?:[A-Z]{2,}\d+|\w+_INST)\b", text))
    wanted = [w for w in STEP_STEMS if re.search(rf"\b{w}", text, re.I)]
    words = {w.lower() for w in re.findall(r"[A-Za-z_]{4,}", text)}

    def about(f):                                            # a word of the sentence is the function's name or part of it ("sendbuf", "sending" ...)
        fn = str(f.get("name", "")).rstrip("()").lower()
        return bool(fn) and any(w == fn or fn.startswith(w[:4]) for w in words)

    steps = [f for f in steps if about(f)] or steps

    def score(f):                                            # shared instance, then shared action
        v = str(f["value"])
        return 2 * sum(n in v for n in named) + sum(w in v.lower() for w in wanted)

    near = sorted(steps, key=score, reverse=True)
    shown = "\n".join(f"  [{f['id']}] {f.get('name', '')} {str(f['value'])[:170]}" for f in near[:8])
    return ("CHECK THE ORDER: this claim speaks of order or of an action and cites no func_actions.py step fact. Compare it with the steps below; if it holds, cite them "
            "(--replaces, add them to --basis), if not, correct it:\n" + shown)


# ---------- claims about actions are written by the program (user 2026-11-27 "A": the model merged facts into a wrong sentence, e.g. "and the bit timer is rearmed") ----------

_VERB = r"(?:(?:is|are|gets?|being)\s+reset\b|stops|stopped|starts|started|restarts?|restarted|resets|re-?arm(?:s|ed)?|clears|cleared|enables|enabled|disables|disabled|停(?!止位)|啟動|啟用|停用|重置|重新啟動|清除)"
# what code acts on, in any family: an instance name (TIM1, ADC0, UART2 ...), an SDK instance macro, or the common peripheral words
_WHAT = r"(?:\b[A-Z]{2,}\d+\b|\w+_INST\b|\b(?:timer|counter|dma|interrupt|compare|channel|output|pin|pwm|adc|uart|comparator|clock gate)\b|計時器|計數器|中斷|腳位|輸出|通道)"
ACTION = re.compile(rf"{_VERB}[^.;。；\n]{{0,40}}?{_WHAT}|{_WHAT}[^.;。；\n]{{0,25}}?{_VERB}", re.I)


def place_words(path: list[str]) -> str:
    out = ["in the loop" if p.startswith("loop") else p for p in path]
    return ", ".join(out[:1]) + ("".join(" > " + p for p in out[1:])) if out else "function body"


def step_text(steps: list[dict]) -> str:
    """The sentence of the selected func_actions facts: by function and source order; the place is said once per group, a gap in the steps is said."""
    out, last = [], None
    frames = sorted((f for f in steps if "head" in f), key=lambda f: (f["func"], f["step"]))
    for f in sorted((f for f in steps if "head" not in f), key=lambda f: (f["func"], f["step"])):
        key = (f["func"], tuple(f["place"]))
        what = f["action"] + (f" on {', '.join(f['on'])}" if f.get("on") else "")
        if last and (last["func"], tuple(last["place"])) == key:
            out[-1] += ("; then " if f["step"] == last["step"] + 1 else "; later (other steps between) ") + what
        else:
            out.append(f"{f['func']}(), {place_words(f['place'])}: {what}")
        last = f
    out += [f"{f['func']}(), pass with {f['head']} at its start: {'; '.join(f['does']) or 'nothing beyond what every pass does'}" for f in frames]
    return ". ".join(out) + "."


def step_tree(facts: dict, claims: list[dict]) -> str:
    """The step facts of the live step claims as an indented list: function, then the loop and branch they sit in, each step once, in source order."""
    ids = list(dict.fromkeys(b for c in claims if c.get("steps") for b in c["basis"] if b in facts and "step" in facts[b]))
    frames = sorted((facts[i] for i in ids if "head" in facts[i]), key=lambda f: (f["func"], f["step"]))
    steps = sorted((facts[i] for i in ids if "head" not in facts[i]), key=lambda f: (f["func"], f["step"]))
    out, func, path = [], None, []
    for f in steps:
        if f["func"] != func:
            func, path = f["func"], []
            out += ["", f"### {func}()"]
        now = ["in the loop" if p.startswith("loop") else p for p in f["place"]]
        same = 0
        while same < min(len(now), len(path)) and now[same] == path[same]:
            same += 1
        out += ["  " * k + f"- {now[k]}" for k in range(same, len(now))]
        path = now
        cited = ", ".join(c["id"] for c in claims if c.get("steps") and f["id"] in c["basis"])
        on = f" — on {', '.join(f['on'])}" if f.get("on") else ""
        out.append("  " * len(now) + f"- `{f['action']}`{on} (line {f['cite']['first']}; {cited})")
    func = None
    for f in frames:
        if f["func"] != func:
            func = f["func"]
            out += ["", f"### {func}(): passes of the loop by the value of {f['var']} at the start (counted by the compiler)"]
        cited = ", ".join(c["id"] for c in claims if c.get("steps") and f["id"] in c["basis"])
        out.append(f"- **{f['head']}** ({cited})" + ("" if f["does"] else ": nothing beyond what every pass does"))
        out += [f"  - `{a}`" for a in f["does"]]
    if not frames:                                            # a frame table already says the counts; else the counted branch summary
        for f in count_facts(facts, {f["func"] for f in steps}):
            out += ["", f"{f['name']} {f['value']} ({f['id']})"]
    return "\n".join(out).strip()


def command_claims(command: str) -> list[dict]:
    """[{part, steps, inference}] of every `ledger.py claim` in a shell command, as the shell would pass them."""
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
        lex.whitespace_split = True
        words = list(lex)
    except ValueError:                                      # unbalanced quotes: the shell will say so
        return []
    out = []
    for i, w in enumerate(words):
        if w != "claim" or not i or not words[i - 1].endswith(("ledger.py", "$L", "$LG", "$PY")):
            continue
        c = {"part": "", "steps": "", "inference": False, "basis": ""}
        j = i + 1
        while j < len(words) and not re.fullmatch(r"[;&|<>]+", words[j]):
            key, _, value = words[j].partition("=")
            if key in ("--part", "--steps", "--basis"):
                c[key[2:]] = value or (words[j + 1] if j + 1 < len(words) else "")
            elif key == "--inference":
                c["inference"] = True
            elif key == "--text":
                j += 0 if value else 1                      # the sentence is not looked at
            j += 1
        out.append(c)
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


def skipped_tool(d: Path, command: str) -> str:
    """Which tool use a claim command skips; "" when it skips none. Decided from the question and the ledger, never from the claim's words."""
    asked = command_claims(command)
    if not asked:
        return ""
    facts = _read(d, FACTS)
    parts = parts_of(d)
    if not parts:
        return ""
    sys.path.insert(0, str(HERE))
    import coverage as _cov
    ids = [f"A{n}" for n in range(1, len(parts) + 1)]
    done = {str(c.get("part", "")).upper() for c in live_claims(d) if c.get("steps")}
    built = next((f for f in facts if f.get("tool") == "firmware_facts" and re.search(r"gcc|armllvm|clang", str(f.get("build", "")))), None)
    has_steps = any(f.get("tool") == "func_actions" for f in facts)
    for c in asked:
        part = c["part"].strip().upper()
        if part not in ids:
            return part_tip(d, c["part"])
        if c["steps"]:
            done.add(part)
        elif not c["inference"] and (built or has_steps) and part not in done and re.search(_cov.ORDER_Q, parts[int(part[1:]) - 1], re.I):
            argv = (built or {}).get("argv") or ["PROJECT"]
            build = argv[argv.index("--build") + 1] if "--build" in argv else "BUILD"
            run = "" if has_steps else (f"Run python3 {HERE.parent / 'firmware' / 'func_actions.py'} {argv[0]} --build {build} FILE FUNCTION (the functions this part is about). ")
            return (f"Part {part} (\"{parts[int(part[1:]) - 1][:100]}\") asks how or in which order the code works: record its steps first. {run}"
                    f"Then: ledger.py claim --steps F..,F.. --part {part}. After that, text claims for {part} are accepted. (--inference records a sentence as not established.)")
    return ""


def required_tool(d: Path, command: str) -> str:
    """For the harness: why this claim command waits: a tool use it skips."""
    return skipped_tool(d, command)


def step_sections(d: Path) -> str:
    """The answer sections the program writes: one per part of the question that has step claims, with the question's words, then the steps."""
    facts, claims = {f["id"]: f for f in _read(d, FACTS)}, live_claims(d)
    parts = parts_of(d)
    by_part: dict[str, list[dict]] = {}
    for c in claims:
        if c.get("steps"):
            by_part.setdefault(str(c.get("part", "")).strip().upper(), []).append(c)
    out, printed = [], {}
    for key in sorted(by_part, key=lambda k: (not k, int(k[1:]) if k[1:].isdigit() else 0)):
        n = int(key[1:]) if key[1:].isdigit() else 0
        title = parts[n - 1] if 0 < n <= len(parts) else "other steps"
        tree = step_tree(facts, by_part[key])
        shape = re.sub(r"\bC\d+(?:, )?", "", tree)                  # the same steps cited by another claim are the same list
        if shape in printed:
            tree = f"Same list as under {printed[shape]}."
        else:
            printed[shape] = key
        out += [f"## {key or '-'} {title}: what the code does (written by the program from the build)", "", tree, ""]
    return "\n".join(out).strip()


def strip_actions(text: str) -> tuple[str, int]:
    """The answer's prose without the sentences that say what is done to a peripheral: those are in the program's list. Headings stay."""
    out, removed = [], 0
    for line in text.splitlines():
        if line.lstrip().startswith("#") or not ACTION.search(line):
            out.append(line); continue
        head = re.match(r"\s*(?:Answer:|Reasoning:|\d+\.|[-*])\s*", line)
        head, body = (head.group(0), line[head.end():]) if head else ("", line)
        parts = re.split(r"(?<=[.;。；])\s+", body)
        keep = [p for p in parts if not ACTION.search(p)]
        removed += len(parts) - len(keep)
        tags = " ".join(dict.fromkeys(re.findall(r"\[[FC]\d+\]", body)))
        out.append(head + (" ".join(keep) if keep else f"See the program's list of actions below. {tags}".rstrip()))
    return "\n".join(out) + "\n", removed


def count_facts(facts: dict, functions: set) -> list[dict]:
    """The latest counted branch summary (state_trace) of each function and variable among these functions."""
    latest = {}
    for f in facts.values():
        if f.get("tool") == "state_trace" and str(f.get("subject", "")).endswith(" summary") and str(f.get("name", "")).rstrip("()") in functions:
            latest[f["subject"]] = f
    return [latest[k] for k in sorted(latest)]


def cmd_claim_steps(d: Path, args, facts: dict, claims: dict) -> int:
    ids = [b.strip() for b in args.steps.split(",") if b.strip()]
    bad = [i for i in ids if facts.get(i, {}).get("tool") not in ("func_actions", "frame_table") or "step" not in facts.get(i, {})]
    problems = []
    if not ids or bad:
        problems.append(f"--steps takes ids of func_actions.py or frame_table.py facts (one fact per counter group) only{'; not: ' + ', '.join(bad) if bad else ''}. Run func_actions.py PROJECT --build B FILE FUNCTION and use the ids it prints")
    if args.text:
        problems.append("with --steps the program writes the sentence: leave --text out (--part says which part of the question it answers)")
    if args.replaces:
        bad_replaces = [r for r in args.replaces.split(",") if r.strip() not in claims]
        if bad_replaces:
            problems.append(f"{','.join(bad_replaces)} is not a claim")
    if problems:
        _event(d, "REFUSED claim: " + " | ".join(problems)); print("REFUSED:\n- " + "\n- ".join(problems)); return 1
    text = "[steps] " + step_text([facts[i] for i in ids])
    same = next((c for c in live_claims(d) if c["text"] == text and (c.get("part") or "").strip() == (args.part or "").strip()), None)
    if same:                                                 # one sentence recorded five times (steps claims)
        if args.replaces:
            new_ids = [r.strip() for r in args.replaces.split(",") if r.strip()]
            merged = ",".join(dict.fromkeys(replaces_ids(same) + new_ids))
            update_claim(d, same["id"], {"replaces": merged})
            _event(d, f"claim {same['id']} supersedes {merged}")
            print(f"OK {same['id']} (this sentence is already recorded; supersedes {merged})")
            return 0
        print(f"OK {same['id']} (this sentence is already recorded; nothing new)")
        return 0
    counts = count_facts(facts, {facts[i]["func"] for i in ids}) if not any("head" in facts[i] for i in ids) else []
    if counts:
        ids += [f["id"] for f in counts]
        text += " " + " ".join(f"{f['name']} {f['value']}" for f in counts)
    cid = _append(d, CLAIMS, "C", {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "text": text, "template": "", "basis": ids, "inference": False,
                                    "part": args.part or "", "replaces": args.replaces or "", "steps": True})
    _event(d, f"claim {cid}")
    (d / ".since_claim").write_text("0")
    print(f"OK {cid}" + (f" (replaces {args.replaces})" if args.replaces else "") + f"\n  {text}")
    gaps = coverage_gaps(d, facts, live_claims(d))
    if gaps:
        print("STILL MISSING for the question (not an error; the answer is judged on these):\n- " + "\n- ".join(g.replace("COVERAGE ", "", 1) for g in gaps[:5]))
    if part_tip(d, args.part):
        print(part_tip(d, args.part))
    return 0


def action_tip(text: str, inference: bool, facts: dict) -> str:
    """Said after a free sentence about what is done to a peripheral, while step facts exist: the ready command that lets the program write it."""
    steps = [f for f in facts.values() if f.get("tool") == "func_actions"]
    m = ACTION.search(text)
    if inference or not m:
        return ""
    if not steps:                                             # never ran the tool (dshot v2r46): name it, where it can read the build
        built = next((f for f in facts.values() if f.get("tool") == "firmware_facts" and re.search(r"gcc|armllvm|clang", str(f.get("build", "")))), None)
        if not built:
            return ""
        a = built.get("argv") or ["PROJECT"]
        build = a[a.index("--build") + 1] if "--build" in a else "BUILD"
        return (f"'{m.group(0)}' says what is done to a peripheral: take that from the step facts. Run python3 {HERE.parent / 'firmware' / 'func_actions.py'} {a[0]} --build {build} "
                "FILE FUNCTION (the file and the function that do it), then: ledger.py claim --replaces C.. --steps F..,F.. --part A..")
    listed = step_hint(text, [], facts).split("\n")[1:]
    ids = [x.split("]")[0].split("[")[1] for x in listed][:6]
    ids.sort(key=lambda i: (str(facts[i].get("name", "")), int(i[1:])))
    cmd = f"python3 {HERE / 'ledger.py'} claim --steps {','.join(ids)}"
    # the command is said first AND last: the model pipes through `| head` or `| tail -3` and lost it (softuart v2r41 2026-11-27)
    return (f"'{m.group(0)}' says what is done to a peripheral; let the program write it from the facts (--replaces this claim). BETTER: {cmd}\n" + "\n".join(listed[:6]) +
            "\nKeep only the ids that belong to this statement; --text claims carry values and meaning without actions. A sentence that mixes actions and values becomes two claims.\n"
            f"BETTER: {cmd}")


def cmd_claim(d: Path, args) -> int:
    facts = {f["id"]: f for f in _read(d, FACTS)}
    claims = {c["id"]: c for c in _read(d, CLAIMS)}
    if args.steps:
        return cmd_claim_steps(d, args, facts, claims)
    if not args.text:
        print("REFUSED:\n- give --text (or --steps F..,F.. for what a function does)"); return 1
    basis = [b.strip() for b in (args.basis or "").split(",") if b.strip()]
    template = args.text
    args.text, used, ref_problems = expand_refs(args.text, facts)
    basis += [i for i in used if i not in basis]
    left = re.findall(r"\{\s*F\d+[^{}]{0,40}\}", args.text) if not ref_problems else []
    if left:                                     # "{F1139.value2}" is no reference form: it stayed in the claim as written (softuart v2r30 2026-11-27, accepted)
        ref_problems = [f"{', '.join(dict.fromkeys(left))} is not a reference the ledger can fill in: the forms are {{F<id>.value}}, {{F<id>.subject}}, {{F<id>.name}}, {{F<id>.at}}"]
    problems = ref_problems + (check_claim(args.text, basis, args.inference, facts, claims, args.replaces) if not ref_problems else [])
    same = next((c for c in live_claims(d) if not problems and c["text"] == args.text and (c.get("part") or "").strip() == (args.part or "").strip()), None)
    if same:                                                 # softuart v2r44: one sentence recorded five times; v2r45 (2026-11-30): reuse the id and supersede in place
        if args.replaces:
            new_ids = [r.strip() for r in args.replaces.split(",") if r.strip()]
            merged = ",".join(dict.fromkeys(replaces_ids(same) + new_ids))
            update_claim(d, same["id"], {"replaces": merged})
            _event(d, f"claim {same['id']} supersedes {merged}")
            print(f"OK {same['id']} (this sentence is already recorded; supersedes {merged})")
            return 0
        print(f"OK {same['id']} (this sentence is already recorded; nothing new)")
        return 0
    if problems:
        _event(d, "REFUSED claim: " + " | ".join(problems))
        print("REFUSED:\n- " + "\n- ".join(problems))
        retry = _retry_command(args, problems)
        if retry:
            print("\nWith the facts it names added, this may pass (check each fact is what you mean to rest on):\n" + retry)
        return 1
    cid = _append(d, CLAIMS, "C", {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "text": args.text, "template": template if template != args.text else "", "basis": basis,
                                    "inference": bool(args.inference), "part": args.part or "", "replaces": args.replaces or ""})
    _event(d, f"claim {cid}")
    (d / ".since_claim").write_text("0")
    print(f"OK {cid}" + (f" (replaces {args.replaces})" if args.replaces else ""))
    if template != args.text:                                  # a human reading the pane sees the sentence, not the {F..} template
        print(f"  {args.text}  [{', '.join(basis)}]")
    tip = action_tip(args.text, args.inference, facts) or step_hint(args.text, basis, facts)
    if tip:
        print(tip)
    gaps = coverage_gaps(d, facts, live_claims(d))             # what the question still needs: the model never ran verify (v2r20)
    if gaps:
        print("STILL MISSING for the question (not an error; the answer is judged on these):\n- " + "\n- ".join(g.replace("COVERAGE ", "", 1) for g in gaps[:5]))
    if part_tip(d, args.part):
        print(part_tip(d, args.part))
    return 0


# ---------- views ----------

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


FACT_CAP = 300


def _body(f: dict) -> str:
    """A fact's content once: 'X = X' is written X; a long one is cut and says where to read it."""
    s, v = str(f["subject"]), str(f["value"] if f["value"] not in ("", None) else f.get("text", ""))
    out = " ".join((v if s.replace("compiled: ", "").strip() == v.strip() else f"{s} = {v}").split())
    return out if len(out) <= FACT_CAP else out[:FACT_CAP] + f" … (cut, {len(out)} characters)"


def answer_view(d: Path, facts: dict, claims: list[dict]) -> str:
    """What the answer stage reads: the claims with the ids they rest on, then every cited fact once; facts with the same place and content share a line
    (2026-11-27: the same fact was repeated under every claim, half of a 164 KB input in softuart v2r25). Compared offline, 20 answers each."""
    out, order = [f"# Ledger {d}", "", f"## Claims ({len(claims)})"], []
    for c in claims:
        tag = " [inference]" if c["inference"] else ""
        basis = list(dict.fromkeys(c["basis"]))
        out.append(f"{c['id']}{tag}{' (' + c['part'] + ')' if c.get('part') else ''}: {c['text']}")
        out.append("    rests on " + ", ".join(basis))
        order += [b for b in basis if b in facts and b not in order]
    groups: dict[tuple, list[str]] = {}
    for i in order:
        f = facts[i]
        c = f["cite"]
        where = f"{os.path.basename(c['file'])}:{c['first']}" + (f"-{c['last']}" if c["last"] != c["first"] else "") if c["file"] else f["tool"]
        groups.setdefault((f["kind"], where, _body(f)), []).append(i)
    out += ["", f"## Facts the claims rest on ({len(order)}), each once"]
    out += [f"{', '.join(ids)} [{k}] {where} {text}" for (k, where, text), ids in groups.items()]
    return "\n".join(out)


def cmd_show(d: Path, part: str | None, answer: bool = False) -> int:
    facts = {f["id"]: f for f in _read(d, FACTS)}
    claims = [c for c in live_claims(d) if not part or c.get("part") == part]
    if answer:                              # the answer stage reads claims and the facts they rest on, nothing else
        print(answer_view(d, facts, claims))
        return 0
    used = set()
    print(f"# Ledger {d}\n\n## Claims ({len(claims)})")
    for c in claims:
        tag = " [inference]" if c["inference"] else ""
        print(f"{c['id']}{tag}{' (' + c['part'] + ')' if c.get('part') else ''}: {c['text']}")
        for b in c["basis"]:
            used.add(b)
            if b in facts:
                print(f"    {_fact_line(facts[b])}")
    rest = [f for fid, f in facts.items() if fid not in used]
    groups: dict[str, list[dict]] = {}
    for f in rest:
        groups.setdefault(f.get("name") or f.get("subject") or "(other)", []).append(f)
    print(f"\n## Facts no claim uses yet ({len(rest)}), by function or subject")
    for g, fs in groups.items():
        ids = ", ".join(f["id"] for f in fs)
        print(f"- {g} ({len(fs)}): {ids}")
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


# ---------- verify (spec §6) ----------

def _key(f: dict) -> tuple:
    c = f["cite"]
    # a branch fact is one statement of a line (a `for` line holds an init and a step on the same variable): the value is part of its identity
    # a doc fact of an array register is one per index ("CC_01_y (TIMG4 [0], offset 0x1810 ..."): the header is part of its identity (v2r14 2026-11-24)
    ident = f["value"] if f["kind"] == "branch" else (str(f["value"]).split(":", 1)[0] if f["kind"] == "doc" else "")
    return (f["kind"], f["subject"], c["file"], c["first"], c["last"], f.get("build", ""), ident)


def replay(f: dict, default_cwd: str | None = None) -> list[dict]:
    """Run the fact's tool again with the same arguments into a fresh ledger; return the facts it writes."""
    tool = next((HERE.parent / d / f"{f['tool']}.py" for d in ("firmware", "ledger", "notes")
                 if (HERE.parent / d / f"{f['tool']}.py").is_file()), HERE / f"{f['tool']}.py")
    with tempfile.TemporaryDirectory(prefix="ledger_replay_") as tmp:
        env = {**os.environ, "LEDGER_DIR": tmp}
        # the tool runs in the folder it ran in first: its arguments may be relative (v2r2 2026-11-24: `firmware_facts . ...`)
        subprocess.run([sys.executable, str(tool), *f["argv"]], capture_output=True, text=True, timeout=900, env=env,
                       cwd=f.get("cwd") or default_cwd or None)
        return _read(Path(tmp), FACTS)


def cmd_verify(d: Path, n_replay: int, default_cwd: str | None = None, budget: float | None = None) -> int:
    facts = _read(d, FACTS)
    findings = []
    snap = json.loads((d / SNAP).read_text()) if (d / SNAP).is_file() else {}
    changed = {p for p, sha in snap.items() if _sha(p) != sha}
    for p in sorted(changed):
        ids = [f["id"] for f in facts if f["cite"]["file"] == p]
        findings.append(f"CHANGED FILE {p}: it changed after it was read; facts {', '.join(ids)} describe an older version")
    versions: dict[str, str] = {}                    # cheap: a tool that changed after its facts were written (no re-run needed)
    for f in facts:
        tool = next((HERE.parent / d_ / f"{f['tool']}.py" for d_ in ("firmware", "ledger", "notes")
                     if (HERE.parent / d_ / f"{f['tool']}.py").is_file()), None)
        if tool and f.get("version") and f["tool"] not in versions:
            versions[f["tool"]] = tool_version(str(tool))
            if versions[f["tool"]] != f["version"]:
                findings.append(f"TOOL CHANGED {f['tool']}: facts were written by version {f['version']}, the tool is now {versions[f['tool']]}")
    seen: dict[tuple, dict] = {}
    for f in facts:
        k = _key(f)
        if k in seen and seen[k]["value"] != f["value"]:
            findings.append(f"FACT CONFLICT {seen[k]['id']} vs {f['id']}: {f['subject']} = {seen[k]['value']!r} / {f['value']!r}")
        seen.setdefault(k, f)
    by_subject: dict[str, tuple] = {}
    claims = live_claims(d)
    for c in [c for c in claims if not c.get("steps")]:
        for m in re.finditer(r"\b([A-Za-z_][\w>.\-\[\]]*)\s*(?:=|is)\s*(0[xX][0-9A-Fa-f]+|\d+)\b", c["text"]):
            subj, val = m.group(1), value_check.value(m.group(2))
            if not re.search(r"[A-Z_]{2}|->|\.|_", subj):
                continue                                  # softuart v2r6: `n = 10` (receive) and `n = 0` (send): a local variable changes; constants and register fields do not
            if subj in by_subject and by_subject[subj][1] != val and by_subject[subj][0] != c["id"]:   # one claim may describe a change (n = 0 ... n = 10)
                findings.append(f"CLAIM CONFLICT {by_subject[subj][0]} vs {c['id']}: {subj} = {by_subject[subj][1]} / {val}")
            by_subject.setdefault(subj, (c["id"], val))
    findings += coverage_gaps(d, facts, claims)
    sample = random.Random(0).sample([f for f in facts if f["cite"]["file"] not in changed], min(n_replay, len(facts)))
    runs: dict[tuple, dict] = {}                     # one run of the tool per (tool, argv), shared by its facts
    started, done = time.monotonic(), 0
    for f in sample:
        k = (f["tool"], tuple(f["argv"]))
        if k not in runs and budget is not None and time.monotonic() - started > budget:
            break
        done += 1
        if k not in runs:
            runs[k] = {_key(x): x for x in replay(f, default_cwd)}
        again = runs[k]
        g = again.get(_key(f))
        if g is None:
            findings.append(f"REPLAY {f['id']}: running {f['tool']} {' '.join(f['argv'])} again does not give this fact")
        elif g["value"] != f["value"]:
            findings.append(f"REPLAY {f['id']}: value {f['value']!r} now {g['value']!r}")
    for x in findings:
        print(x)
    print(f"VERIFY findings={len(findings)} facts={len(facts)} claims={len(claims)} replayed={done}")
    _event(d, f"verify findings={len(findings)}")
    return 1 if findings else 0


def cmd_check_answer(d: Path, answer_path: str) -> int:
    """An answer may use only the ledger: every cited id exists, every number is a value of a fact or in a claim."""
    facts = {f["id"]: f for f in _read(d, FACTS)}
    claims = {c["id"]: c for c in live_claims(d)}
    text = Path(answer_path).read_text(encoding="utf-8", errors="replace")
    findings = []
    if not text.strip():
        findings.append("EMPTY answer file")
    findings += [f"UNKNOWN ID {i}" for i in sorted(set(re.findall(r"\b([FC]\d+)\b", text))) if i not in facts and i not in claims]
    pool = set().union(*(_fact_numbers(f) for f in facts.values())) if facts else set()
    for c in claims.values():
        pool.update(v for _, v in value_check.numbers(c["text"]))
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
        prose = re.sub(r"\[[FC]\d+\]|\b[FC]\d+\b", " ", prose)       # the ids themselves are not values
        # "all 18 claims are used" counts the ledger itself, it is not a hardware value (softuart v2r23 2026-11-27)
        prose = re.sub(rf"\b(?:{len(claims)}(?=\s+(?:live\s+)?claims?\b)|{len(facts)}(?=\s+facts?\b))", " ", prose)
        for raw, v, alts in numbers_in(prose):
            if not same_any(alts, pool):
                findings.append(f"NUMBER line {n}: {raw} is in no fact or claim")
    if any("once per period" in str(f.get("text", "")) for f in facts.values()):
        for n, line in enumerate(text.splitlines(), 1):
            m = wording.HALF_BIT_ANSWER.search(line)
            if m and not re.search(r"\bnot\b|\bnever\b", line[max(0, m.start() - 40):m.start()], re.I):
                findings.append(f"WORDING line {n}: '{m.group(0)}' reads as a rate, but the timer facts say the event fires once per period. Write the event, 'once per period' and its tick number")
    if any(c.get("steps") for c in claims.values()):
        for n, line in enumerate(text.splitlines(), 1):
            m = ACTION.search(line)
            if m:
                findings.append(f"ACTION line {n}: '{m.group(0)}': what is done to a timer is in the [steps] claims, which the program appends to the answer. Refer to the claim id and delete these words")
    counted = [f for f in facts.values() if f["tool"] in ("frame_table", "state_trace")]
    for n, line in enumerate(text.splitlines(), 1):
        for problem in range_problems(line, counted):
            findings.append(f"COUNT line {n}: {problem}")
        for problem in size_problems(line, list(facts.values()) + [{"value": c["text"]} for c in claims.values()]):
            findings.append(f"UNIT line {n}: {problem}")
    uncited = [cid for cid in claims if cid not in text and not claims[cid].get("steps")]
    for x in findings:
        print(x)
    print(f"ANSWERCHECK findings={len(findings)} claims_not_used={len(uncited)} ({', '.join(uncited[:10])})")
    return 1 if findings else 0


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="ledger.py", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("claim")
    c.add_argument("--text", default="")
    c.add_argument("--steps", default="", help="func_actions fact ids: the program writes the sentence")
    c.add_argument("--basis", default="")
    c.add_argument("--inference", action="store_true")
    c.add_argument("--part")
    c.add_argument("--replaces")
    s = sub.add_parser("show")
    s.add_argument("--part")
    s.add_argument("--answer", action="store_true", help="claims with their basis facts only (the answer stage's view)")
    s.add_argument("--steps", action="store_true", help="the program-written list of what the code does, from the step claims")
    v = sub.add_parser("verify")
    v.add_argument("--cwd", help="the folder to replay facts in that did not record theirs (ledgers before 2026-11-24 19:00)")
    v.add_argument("--replay", help="how many facts to run again, or 'all' (acceptance runs: the backstop against forged facts); default: up to 5, stopping after 30 s")
    ci = sub.add_parser("cite")
    ci.add_argument("fact")
    ca = sub.add_parser("check-answer")
    ca.add_argument("answer")
    rq = sub.add_parser("required")
    rq.add_argument("--command", required=True)
    sp = sub.add_parser("step-parts")
    sa = sub.add_parser("strip-actions")
    sa.add_argument("answer")
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("list", "status", "claims", "facts", "read"):
        argv[0] = "show"
    args, extra = ap.parse_known_args(argv)
    if extra:
        ap.error(f"unrecognized arguments: {' '.join(extra)[:120]}. --text and --basis each take ONE argument: put the whole text in quotes (an apostrophe inside '...' "
                 "ends the quote, so use \"...\" then) and write fact ids with commas, no spaces: --basis F1,F2")
    d = folder()
    if d is None:
        print("no ledger: set LEDGER_DIR to the run's ledger folder", file=sys.stderr)
        return 2
    if not d.is_dir():
        print(not_open(d), file=sys.stderr)
        return 2
    if args.cmd == "claim":
        return cmd_claim(d, args)
    if args.cmd == "required":
        why = required_tool(d, args.command)
        if why:
            print(why)
        return 0
    if args.cmd == "strip-actions":
        if any(c.get("steps") for c in live_claims(d)):
            p = Path(args.answer)
            text, n = strip_actions(p.read_text(encoding="utf-8", errors="replace"))
            p.write_text(text, encoding="utf-8")
            print(f"STRIPPED {n} sentences about actions")
        return 0
    if args.cmd == "show" and args.steps:
        facts, claims = {f["id"]: f for f in _read(d, FACTS)}, [c for c in live_claims(d) if not args.part or str(c.get("part", "")).upper() == args.part.upper()]
        print(step_tree(facts, claims))
        return 0
    if args.cmd == "step-parts":
        print(step_sections(d))
        return 0
    if args.cmd == "show":
        return cmd_show(d, args.part, args.answer)
    if args.cmd == "verify":
        return cmd_verify(d, 10 ** 9 if args.replay == "all" else int(args.replay or 5), args.cwd, None if args.replay else 30.0)
    if args.cmd == "check-answer":
        return cmd_check_answer(d, args.answer)
    return cmd_cite(d, args.fact)


if __name__ == "__main__":
    raise SystemExit(main())
