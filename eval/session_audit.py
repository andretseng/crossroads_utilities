#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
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
  open items   every "not established" in the answer should have been tried with a tool: a name it mentions (identifier, register,
               designator) appears in some tool command. Items that name nothing checkable are listed, not counted.
A number that only a script typed by the model printed (python -c, python - <<EOF, awk, bc) is not backed: the constants were typed by
the model; c_eval.py evaluates the same expression with the build's own macros and logs it (2026-12-04 tool_gaps: 23 such scripts).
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
RAW = Path.home() / "llm-wiki/RAW"
GENERIC = {"PDF", "TRM", "SDK", "API", "CPU", "ISR", "GND", "PWM", "ADC", "MCU", "DAC", "GPIO", "SYSCLK", "MCLK", "FAQ", "FET", "GAN"}
PART = re.compile(r"[A-Z]{2,5}\d{3,}[A-Z0-9]*")     # LMG3105, INA181, TCAN3413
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


BARE_HEX = re.compile(r"(?<![\w.])[0-9A-Fa-f]{4,16}(?![\w.])")
ADHOC = re.compile(r"python3?\s+-c\b|python3?\s+-\s*<<|\bawk\b|\bbc\b|node\s+-e\b")


def adhoc(c) -> bool:
    return c["name"] == "bash" and bool(ADHOC.search(c["cmd"])) and "utilities/" not in c["cmd"].split("|")[0].split("<<")[0]


def own_files(calls) -> set:
    return {c["cmd"] for c in calls if c["name"] in ("write", "edit") and c["cmd"]}


def reads_own(c, own: set) -> bool:
    """A read of a file the model wrote itself (its answer read back) is not evidence for what is in it."""
    return any(p in c["cmd"] for p in own)


def tool_numbers(calls, scripts: bool = False) -> set:
    """Numbers printed by tools; with scripts=True, numbers printed by scripts the model typed."""
    vals, own = set(), own_files(calls)
    for c in calls:
        if c["name"] == "write" or adhoc(c) != scripts or reads_own(c, own):
            continue
        # also the numbers inside printed value strings: "0.0003_1%_2512" carries the case size 2512 (2026-12-05 task 12)
        for m in NUM.finditer(c["result"] + "\n" + c["result"].replace("_", " ")):
            f = as_float(m.group(1))
            if f is not None:
                vals.add(f)
        vals.update(bare_hex(c["result"]))
    return vals


def bare_hex(text: str) -> list:
    """Hex printed without 0x by objdump/readelf/nm (00000120, 00010c40): zero-padded or with a hex letter (2026-12-08 am13_app_vtor).
    A plain decimal like 2512 is not read as hex."""
    return [float(int(t, 16)) for t in BARE_HEX.findall(text) if t[0] == "0" or re.search(r"[A-Fa-f]", t)]


TRIVIAL = {0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 100.0, 1000.0, 1e6, 1e9, 1e-3, 1e-6, 1e-9}


def script_numbers(calls, pool: set) -> tuple[set, dict]:
    """Scripts the model typed, split by their constants (2026-12-04 task 11: 42 answer numbers from scripts whose constants were read
    from tools). A script whose every numeric constant is in a tool output, in the output of an already traced script (a chained
    computation), or is a small integer or a power of ten, is traced: its printed numbers count as backed. Otherwise each printed number
    maps to the constants that came from nowhere."""
    own = own_files(calls)
    scripts = []
    for c in calls:
        if c["name"] == "write" or not adhoc(c) or reads_own(c, own):
            continue
        code = c["cmd"].split("<<", 1)[-1] if "<<" in c["cmd"] else c["cmd"]
        outs = [f for f in (as_float(m.group(1)) for m in NUM.finditer(c["result"])) if f is not None] + bare_hex(c["result"])
        scripts.append(({m.group(1) for m in NUM.finditer(code)}, outs))
    traced, done = set(), set()
    while True:
        known = pool | traced
        new = [i for i, (consts, _) in enumerate(scripts) if i not in done
               and all(as_float(k) in TRIVIAL or matched(k, known) for k in consts)]
        if not new:
            break
        for i in new:
            done.add(i)
            traced.update(scripts[i][1])
    untraced = {}
    for i, (consts, outs) in enumerate(scripts):
        if i in done:
            continue
        loose = sorted(k for k in consts if as_float(k) not in TRIVIAL and not matched(k, pool | traced))
        for f in outs:
            untraced.setdefault(f, set()).update(loose)
    return traced, untraced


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
    own = own_files(calls)
    reads = "\n".join(c["result"] for c in calls if c["name"] != "write" and not reads_own(c, own))
    checks = {}

    pool = tool_numbers(calls)
    traced, untraced = script_numbers(calls, pool)
    nums = numbers(answer)
    miss = sorted({n for n in nums if not matched(n, pool) and not matched(n, traced)}, key=lambda x: (len(x), x))

    def why(n):
        loose = sorted({k for f, ks in untraced.items() if matched(n, {f}) for k in ks})
        if loose:
            return (f"{n}: from a script the model typed whose constant(s) {', '.join(loose[:4])} appear in no tool output: "
                    f"read them with a tool, or evaluate it with c_eval.py --at FILE:LINE 'EXPR'")
        return f"{n}: in no tool output (model arithmetic or memory): compute it with c_eval.py / value_origin.py"
    checks["numbers"] = {"should": len(set(nums)), "used": len(set(nums)) - len(miss), "missing": [why(n) for n in miss]}

    ids = sorted({i for i in IDENT.findall(answer) if ("_" in i or re.search(r"[a-z][A-Z]", i) or "->" in i or "." in i) and not re.fullmatch(r"[\w.-]+\.(?:c|h|py|md|pdf|syscfg)", i)
                  and not re.search(r"_[xXn]$", i)})                # IS_RC_x: a placeholder for A/B/C (2026-12-05 task 12), not a name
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
    commands = "\n".join(c["cmd"] for c in calls)
    docs = " ".join(p.name.lower() for p in RAW.glob("*")) if RAW.is_dir() else ""
    opens, tried, info, seen = 0, 0, [], set()
    for sent in re.split(r"(?<=[.;])\s+|\n", answer):
        if not re.search(r"not established|not\s+determined|could not be established|unestablished", sent, re.I):
            continue
        short = " ".join(re.sub(r"[*`]", "", sent).split())[:140]
        norm = re.sub(r"[^a-z0-9 ]", "", short.lower()).strip()
        if norm in seen:                     # the same sentence in the body and the summary
            continue
        seen.add(norm)
        keys = set(IDENT.findall(sent)) | set(DESIG.findall(sent)) | set(re.findall(r"\b[A-Z][A-Z0-9]{2,}(?:_[A-Z0-9]+)*(?:\.[A-Z0-9_]+)?\b", sent))
        keys = {k for k in keys if len(k) > 2 and k not in GENERIC}
        nodoc = sorted(k for k in keys if PART.fullmatch(k) and k.lower()[:6] not in docs)
        if nodoc:                            # a part with no document in the vault: open for lack of a source, not of effort
            info.append(f"(no document of {', '.join(nodoc)} in {RAW}) {short}")
            continue
        if not keys:
            info.append(f"(names nothing checkable) {short}")
            continue
        opens += 1
        hit = [k for k in keys if re.search(re.escape(k.split(".")[-1].split("->")[-1]), commands)]
        if hit:
            tried += 1
        else:
            info.append(f"not tried with any tool ({', '.join(sorted(keys))[:80]}): {short}")
    checks["open items"] = {"should": opens, "used": tried, "missing": [m for m in info if m.startswith("not tried")],
                            "listed": [m for m in info if not m.startswith("not tried")]}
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
