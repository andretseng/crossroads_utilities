#!/usr/bin/env python3
"""session_audit.py [SESSION.jsonl | --latest [SESSION_DIR]] [--answer FILE] [--skills DIR] [--json] : did the model use the tools it
should have, in one Pi session? No model; every count is read from the session log (2026-12-04, user request: "confidence level shows
used / should use x 100% and what is missing").

Each check derives "should use" from the session itself, so the denominator is countable:
  numbers      every number in the answer should come from a tool result (code, c_eval, value_origin, a script the model ran),
               not from the model's own arithmetic or memory. A number equal to a tool number rounded to the answer's digits counts as used.
  identifiers  every `code identifier` in the answer should appear in some tool result (it was read, not recalled).
  parts        every schematic designator (R53, C48, U12) in the answer should appear in a schematic tool result (schematic_parts.py,
               or the text of the schematic the model read).
  skills       every skill the model loaded (read its SKILL.md) should have at least one tool of its tool table used.
  refusals     after each harness refusal that names a tool, that tool should be used within the next 3 calls (not worked around).
Confidence = all used / all should x 100%. "Missing" lists every item not used, with what to use instead.
Not judged: whether a fact is right (that is the grader's job); a number that a tool printed can still be misapplied.
Standard library only."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SESS = Path.home() / ".pi/agent/sessions"
SKILLS = Path.home() / ".agents/pool/evidence/skills"
NUM = re.compile(r"(?<![\w.])-?(0[xX][0-9A-Fa-f]+|\d+(?:\.\d+)?)(?![\w.]*[A-Za-z_]\w*\()")
CITE = re.compile(r"[\w./-]+\.(?:c|h|cpp|hpp|s|S|asm|cmd|map|md|json|syscfg|py|pdf|png|txt)(?::\d+(?:\s*[-–]\s*\d+)?)?|\bp\.\s?\d+|\bpages?\s+\d+(?:\s*[-–]\s*\d+)?")
IDENT = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*(?:(?:->|\.)[A-Za-z_][A-Za-z0-9_]*)*)(?:\(\))?`")
DESIG = re.compile(r"\b((?:R|C|U|L|D|Q|J|TP)\d{1,3})\b")
TOOL = re.compile(r"(?:utilities/)?([\w/]+\.py)")
SKIP_NUM_LINE = re.compile(r"^\s*(?:#|\|\s*-)")


def load(path: Path):
    calls, results, texts = [], {}, []
    for line in path.read_text(errors="replace").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        m = d.get("message") or {}
        if m.get("role") == "assistant":
            t = "".join(c.get("text", "") for c in m.get("content", []) or [] if c.get("type") == "text")
            if t.strip():
                texts.append(t)
            for c in m.get("content", []) or []:
                if c.get("type") == "toolCall":
                    calls.append({"id": c.get("id"), "name": c.get("name"), "args": c.get("arguments") or {}})
        elif m.get("role") == "toolResult":
            results[m.get("toolCallId")] = "".join(x.get("text", "") for x in m.get("content", []) or [] if isinstance(x, dict))
    for c in calls:
        c["result"] = results.get(c["id"], "")
        c["cmd"] = c["args"].get("command") or c["args"].get("path") or ""
    load.texts = texts
    return calls


def answer_of(calls, given: str | None) -> str:
    if given:
        return Path(given).read_text(errors="replace")
    for c in reversed(calls):          # orca-ask: the answer is the last file written under /tmp/orca-ops, else the last write
        if c["name"] == "write" and "/tmp/orca-ops/" in str(c["args"].get("path", "")):
            return c["args"].get("content", "")
    for c in reversed(calls):
        if c["name"] == "write":
            return c["args"].get("content", "")
    texts = getattr(load, "texts", [])
    return texts[-1] if texts else ""       # interactive CLI: the answer is the model's last text reply


def numbers(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        if SKIP_NUM_LINE.match(line):
            continue
        line = CITE.sub(" ", line)
        line = re.sub(r"^\s*(?:\d+\.|[-*])\s+", " ", line)          # list markers
        line = re.sub(r"\b[A-Za-z_]+\d+[A-Za-z_\d]*\b", " ", line)  # names with digits: MCPWM4, R53, AIN18, TZ2
        for m in NUM.finditer(line):
            v = m.group(1)
            if v in ("0", "1"):
                continue
            out.append(v)
    return out


def as_float(s: str):
    try:
        return float(int(s, 16)) if s.lower().startswith("0x") else float(s)
    except ValueError:
        return None


def tool_numbers(calls) -> set:
    vals = set()
    for c in calls:
        if c["name"] == "write":
            continue
        for m in NUM.finditer(c["result"]):
            f = as_float(m.group(1))
            if f is not None:
                vals.add(f)
    return vals


def matched(v: str, pool: set) -> bool:
    f = as_float(v)
    if f is None:
        return True
    if f in pool:
        return True
    digits = len(v.split(".")[1]) if "." in v and not v.lower().startswith("0x") else 0
    return any(round(p, digits) == f or round(p * 1000, digits) == f or round(p / 1000, digits) == f for p in pool if abs(p) < 1e12)


def skill_tools(skills_dir: Path) -> dict:
    out = {}
    for sk in skills_dir.glob("*/SKILL.md"):
        tools = set()
        for line in sk.read_text(errors="replace").splitlines():
            if line.startswith("|"):
                tools |= {t.split("/")[-1] for t in TOOL.findall(line)}
        out[sk.parent.name] = tools
    return out


def audit(calls, answer: str, skills_dir: Path) -> dict:
    reads = "\n".join(c["result"] for c in calls if c["name"] != "write")
    checks = {}

    pool = tool_numbers(calls)
    nums = numbers(answer)
    miss = sorted({n for n in nums if not matched(n, pool)}, key=lambda x: (len(x), x))
    checks["numbers"] = {"should": len(set(nums)), "used": len(set(nums)) - len(miss),
                         "missing": [f"{n}: in no tool output (model arithmetic or memory): compute it with c_eval.py / value_origin.py" for n in miss]}

    ids = sorted({i for i in IDENT.findall(answer) if ("_" in i or re.search(r"[a-z][A-Z]", i) or "->" in i or "." in i) and not re.fullmatch(r"[\w.-]+\.(?:c|h|py|md|pdf|syscfg)", i)})
    miss = [i for i in ids if not all(part in reads for part in re.split(r"->|\.", i))]
    checks["identifiers"] = {"should": len(ids), "used": len(ids) - len(miss),
                             "missing": [f"`{i}`: in no tool output: locate it with find_name.py / symbol_uses.py before citing" for i in miss]}

    sch = "\n".join(c["result"] for c in calls if "schematic_parts" in c["cmd"] or re.search(r"schematic|E6\d_Gan", c["cmd"], re.I))
    des = sorted(set(DESIG.findall(answer)))
    miss = [d for d in des if not re.search(rf"\b{d}\b", sch)]
    checks["parts"] = {"should": len(des), "used": len(des) - len(miss),
                       "missing": [f"{d}: not in any schematic tool output: schematic_parts.py SCHEMATIC.pdf {d}" for d in miss]}

    table = skill_tools(skills_dir)
    loaded = []
    for c in calls:
        m = re.search(r"skills/([\w-]+)/SKILL\.md", c["cmd"])
        if m and m.group(1) not in loaded:
            loaded.append(m.group(1))
    used_tools = {t.split("/")[-1] for c in calls for t in TOOL.findall(c["cmd"])}
    miss = [s for s in loaded if table.get(s) and not (table[s] & used_tools)]
    rows = [s for s in loaded if table.get(s)]
    checks["skills"] = {"should": len(rows), "used": len(rows) - len(miss),
                        "missing": [f"skill {s} loaded, none of its tools used ({', '.join(sorted(table[s]))})" for s in miss],
                        "detail": {s: sorted(table[s] & used_tools) for s in rows}}

    should, miss = 0, []
    for i, c in enumerate(calls):
        if "refused" not in c["result"][:300]:
            continue
        named = {t.split("/")[-1] for t in TOOL.findall(c["result"])} - {t.split("/")[-1] for t in TOOL.findall(c["cmd"])}
        if not named:
            continue
        should += 1
        nxt = calls[i + 1:i + 4]
        if not any(t in n["cmd"] for n in nxt for t in named):
            miss.append(f"call {i + 1} refused ({c['cmd'][:70]!r}); named {', '.join(sorted(named))}; next: "
                        + " | ".join(n["cmd"][:60] for n in nxt))
    checks["refusals"] = {"should": should, "used": should - len(miss), "missing": miss}
    s = sum(v["should"] for v in checks.values())
    u = sum(v["used"] for v in checks.values())
    return {"checks": checks, "should": s, "used": u, "confidence": round(100.0 * u / s, 1) if s else None, "tool_calls": len(calls)}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("session", nargs="?"); p.add_argument("--latest", nargs="?", const=str(SESS), metavar="SESSION_DIR")
    p.add_argument("--answer"); p.add_argument("--skills", default=str(SKILLS)); p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    if a.session:
        path = Path(a.session)
    elif a.latest:
        files = sorted(Path(a.latest).rglob("*.jsonl"), key=lambda f: f.stat().st_mtime)
        if not files:
            print(f"session_audit: no session under {a.latest}", file=sys.stderr); return 2
        path = files[-1]
    else:
        p.error("give SESSION.jsonl or --latest")
    calls = load(path)
    answer = answer_of(calls, a.answer)
    if not answer.strip():
        print(f"session_audit: {path.name}: no answer found (no write call); pass --answer FILE", file=sys.stderr); return 2
    r = audit(calls, answer, Path(a.skills))
    r["session"] = str(path)
    if a.json:
        print(json.dumps(r, indent=1)); return 0
    print(f"session {path.name}: {r['tool_calls']} tool calls")
    for k, v in r["checks"].items():
        pct = f"{100.0 * v['used'] / v['should']:.0f}%" if v["should"] else "n/a"
        print(f"  {k:<12} used {v['used']}/{v['should']} = {pct}")
    print(f"CONFIDENCE {r['confidence']}%  (used {r['used']} / should {r['should']})" if r["should"] else "CONFIDENCE n/a (nothing to check)")
    for k, v in r["checks"].items():
        for m in v["missing"]:
            print(f"MISSING [{k}] {m}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
