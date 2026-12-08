#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""tool_gaps.py [SESSION.jsonl ...] [--last N] [--dir SESSION_DIR] [--json] : where the model spends its calls and time doing by hand what
a tool could do, across one or more Pi sessions (2026-12-04, user request: "a tool to inspect what tool we are missing").

No model. It measures, it does not decide: the output is a ranked list of candidate gaps with examples and the model's own words just before
each call, for a person (or Claude) to decide whether a tool is missing, a tool exists but is not used, or the work is genuine.
Signals:
  time        model time (thinking and writing) vs tool time, output tokens
  histogram   calls per tool and subcommand
  piecewise   many range reads of code (firmware_facts FILE:A-B, read_lines): the model assembling a chain by reading
  streaks     5+ consecutive calls to the same tool with different arguments: a loop a single tool call could replace
  adhoc       python -c / awk / bc computations and inline scripts typed by the model: a computation with no tool
  docs        repeated page reads of the same PDF: a document fact with no direct lookup
  refusals    harness refusals by rule: an action the model keeps trying
  unbacked    answer numbers in no tool output (session_audit.py): model arithmetic
Standard library only."""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import session_audit  # noqa: E402

SESS = Path.home() / ".pi/agent/sessions"
RANGE = re.compile(r"([\w./-]+\.(?:c|h|cpp|hpp|s|S|asm|cmd|syscfg|md|txt)):(\d+)-(\d+)")
ADHOC = re.compile(r"python3?\s+-c\b|python3?\s+-\s*<<|\bawk\b|\bbc\b|node\s+-e\b")


def tool_key(cmd: str, name: str) -> str:
    m = re.search(r"utilities/([\w/]+\.py)\s*(.*)", cmd)
    if not m:
        return name if name != "bash" else "bash:" + (cmd.strip().split() or ["?"])[0][:20]
    tool, rest = m.group(1), m.group(2).split()
    sub = next((a for a in rest if re.fullmatch(r"[a-z][a-z_-]{2,}", a) and a not in ("python3",)), "")
    return f"{tool} {sub}".strip()


def load(path: Path) -> dict:
    calls, results, times, think, out_tok = [], {}, [], "", 0
    model_t = tool_t = 0.0
    last, last_role = None, None
    for line in path.read_text(errors="replace").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        m = d.get("message") or {}
        role = m.get("role")
        t = d.get("timestamp")
        if t and role:
            t = datetime.fromisoformat(t.replace("Z", "+00:00"))
            if last is not None:
                dt = (t - last).total_seconds()
                if role == "assistant":
                    model_t += dt
                elif role == "toolResult":
                    tool_t += dt
            last = t
            times.append(t)
        if role == "assistant":
            out_tok += (m.get("usage") or {}).get("output", 0) or 0
            txt = " ".join((c.get("thinking") or c.get("text") or "") for c in m.get("content", []) or [] if c.get("type") in ("thinking", "text"))
            if txt.strip():
                think = txt
            for c in m.get("content", []) or []:
                if c.get("type") == "toolCall":
                    a = c.get("arguments") or {}
                    cmd = a.get("command") or a.get("path") or ""
                    calls.append({"id": c.get("id"), "name": c.get("name"), "cmd": cmd, "why": " ".join(think.split())[-220:],
                                  "key": tool_key(cmd, c.get("name"))})
        elif role == "toolResult":
            results[m.get("toolCallId")] = "".join(x.get("text", "") for x in m.get("content", []) or [] if isinstance(x, dict))
    for c in calls:
        c["result"] = results.get(c["id"], "")
    return {"path": str(path), "calls": calls, "model_s": model_t, "tool_s": tool_t, "out_tokens": out_tok,
            "total_s": (times[-1] - times[0]).total_seconds() if len(times) > 1 else 0.0}


def analyse(sessions: list[dict]) -> dict:
    hist = collections.Counter()
    piece = {"calls": 0, "lines": 0, "files": collections.Counter(), "examples": []}
    streaks, adhoc, docs, refusals, unbacked = [], [], collections.Counter(), collections.Counter(), collections.Counter()
    for s in sessions:
        calls = s["calls"]
        for c in calls:
            hist[c["key"]] += 1
            rs = RANGE.findall(c["cmd"])
            if rs and ("firmware_facts" in c["cmd"] or "read_lines" in c["cmd"]):
                piece["calls"] += 1
                for f, a, b in rs:
                    piece["lines"] += int(b) - int(a) + 1
                    piece["files"][f.split("/")[-1]] += 1
                if len(piece["examples"]) < 8:
                    piece["examples"].append({"read": " ".join(f"{f.split('/')[-1]}:{a}-{b}" for f, a, b in rs), "why": c["why"]})
            if c["name"] == "bash" and ADHOC.search(c["cmd"]) and "utilities/" not in c["cmd"].split("|")[0]:
                adhoc.append({"cmd": " ".join(c["cmd"].split())[:160], "why": c["why"]})
            pdf = re.search(r"pdf_facts\.py\s+(\S+\.pdf)\s+(pages|find)", c["cmd"])
            if pdf:
                docs[(Path(pdf.group(1)).name, pdf.group(2))] += 1
            head = c["result"][:300]
            if "refused" in head:
                m = re.search(r"([\w-]+) refused|refused: ([^.]{0,60})", head)
                refusals[(m.group(1) or m.group(2) or "?").strip() if m else "?"] += 1
        i = 0
        while i < len(calls):
            j = i
            while j + 1 < len(calls) and calls[j + 1]["key"] == calls[i]["key"] and calls[j + 1]["cmd"] != calls[j]["cmd"]:
                j += 1
            if j - i + 1 >= 5:
                streaks.append({"tool": calls[i]["key"], "length": j - i + 1, "why": calls[i]["why"],
                                "args": [" ".join(calls[k]["cmd"].split())[-70:] for k in range(i, min(j + 1, i + 3))]})
            i = j + 1
        sa_calls = session_audit.load(Path(s["path"]))
        ans = session_audit.answer_of(sa_calls, None)
        if ans.strip():
            pool = session_audit.tool_numbers(sa_calls)
            for n in set(session_audit.numbers(ans)):
                if not session_audit.matched(n, pool):
                    unbacked[Path(s["path"]).name[:19]] += 1
    gaps = []
    if piece["calls"]:
        gaps.append({"signal": "piecewise", "calls": piece["calls"],
                     "what": f"{piece['calls']} range reads, {piece['lines']} lines, top files {piece['files'].most_common(5)}",
                     "examples": piece["examples"]})
    for st in sorted(streaks, key=lambda x: -x["length"])[:6]:
        gaps.append({"signal": "streak", "calls": st["length"], "what": f"{st['length']} consecutive {st['tool']} calls", "examples": [st]})
    if adhoc:
        gaps.append({"signal": "adhoc", "calls": len(adhoc), "what": f"{len(adhoc)} computations typed by the model", "examples": adhoc[:6]})
    for (pdf, mode), n in docs.most_common(4):
        if n >= 4:
            gaps.append({"signal": "docs", "calls": n, "what": f"{n} pdf_facts {mode} calls on {pdf}", "examples": []})
    for rule, n in refusals.most_common():
        gaps.append({"signal": "refusal", "calls": n, "what": f"{n} refusals: {rule}", "examples": []})
    gaps.sort(key=lambda g: -g["calls"])
    tot = {k: sum(s[k] for s in sessions) for k in ("model_s", "tool_s", "total_s", "out_tokens")}
    tot["calls"] = sum(len(s["calls"]) for s in sessions)
    return {"sessions": [s["path"] for s in sessions], "totals": tot, "histogram": hist.most_common(15), "gaps": gaps,
            "unbacked_numbers": dict(unbacked)}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("sessions", nargs="*"); p.add_argument("--last", type=int, default=0, help="the N newest sessions in --dir")
    p.add_argument("--dir", default=str(SESS)); p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    paths = [Path(x) for x in a.sessions]
    if a.last:
        paths += sorted(Path(a.dir).rglob("*.jsonl"), key=lambda f: f.stat().st_mtime)[-a.last:]
    if not paths:
        p.error("give SESSION.jsonl files or --last N")
    r = analyse([load(x) for x in paths])
    if a.json:
        print(json.dumps(r, indent=1, default=str)); return 0
    t = r["totals"]
    print(f"{len(paths)} session(s): {t['calls']} tool calls, {t['total_s']/60:.0f} min total; model {t['model_s']/60:.0f} min "
          f"({100*t['model_s']/max(t['total_s'],1):.0f}%), tools {t['tool_s']/60:.0f} min; {t['out_tokens']} output tokens")
    print("calls per tool: " + ", ".join(f"{k} {n}" for k, n in r["histogram"]))
    if r["unbacked_numbers"]:
        print("answer numbers in no tool output (model arithmetic): " + ", ".join(f"{k} {n}" for k, n in r["unbacked_numbers"].items()))
    print("\nCANDIDATE GAPS (most calls first; decide per gap: missing tool / existing tool not used / genuine work):")
    for g in r["gaps"]:
        print(f"- [{g['signal']}] {g['what']}")
        for e in g["examples"][:4]:
            if "read" in e:
                print(f"    read {e['read']}   <- {e['why'][-150:]}")
            elif "cmd" in e:
                print(f"    {e['cmd'][:120]}   <- {e['why'][-120:]}")
            else:
                print(f"    {' | '.join(e['args'])}   <- {e['why'][-120:]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
