#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""loop_report.py compare QID : every run of one challenge question in ~/exploring_lab, oldest first, so a change of tools, skills or
harness can be judged against the runs before it (plan "exploring_lab 遞迴改進 — 實作計畫（2026-12-08）" S5).

One row per run: tool versions (HEAD, * = uncommitted changes), auditor version, tool calls, minutes, tool-utilization %,
harness blocks, problems, verdict. A changed auditor hash is flagged: its % is not comparable with the rows before.
Three failed runs (verdict "wrong") of the same question are flagged: consult the adviser before another retry (user 2026-12-04).
Standard library only."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

LAB = Path(os.environ.get("LOOP_LAB", Path.home() / "exploring_lab"))


def rows(qid: str) -> list[dict]:
    out = []
    for card in sorted((LAB / "scorecards").glob(f"*_{qid}_*.json")):
        c = json.loads(card.read_text())
        if c.get("qid") != qid:
            continue
        man = json.loads((LAB / "sessions" / c["run_id"] / "manifest.json").read_text())
        ver = " ".join(f"{k}:{v['head'][:7]}{'*' if v['dirty'] else ''}" for k, v in (man.get("tools") or {}).items() if v)
        out.append({"run_id": c["run_id"], "level": c["level"], "tools": ver, "auditor": man["auditor_sha256"]["session_audit.py"][:8],
                    "calls": c.get("tool_calls"), "min": round(c["duration_s"] / 60, 1) if c.get("duration_s") else None,
                    "util": c.get("utilization_pct"), "blocks": sum((c.get("harness_blocks") or {}).values()),
                    "problems": len(c.get("problems") or []), "verdict": c.get("verdict")})
    return out


def compare(qid: str) -> int:
    rs = rows(qid)
    if not rs:
        print(f"loop_report: no scorecard for {qid} in {LAB}/scorecards", file=sys.stderr)
        return 2
    print(f"{qid}: {len(rs)} run(s)")
    print("run_id | level | tools | auditor | calls | min | util% | blocks | problems | verdict")
    for i, r in enumerate(rs):
        flag = " (auditor changed: util% not comparable)" if i and r["auditor"] != rs[i - 1]["auditor"] else ""
        print(f"{r['run_id']} | {r['level']} | {r['tools']} | {r['auditor']} | {r['calls']} | {r['min']} | {r['util']} | {r['blocks']} | {r['problems']} | {r['verdict']}{flag}")
    wrong = sum(r["verdict"] == "wrong" for r in rs)
    if wrong >= 3:
        print(f"FLAG {wrong} wrong runs: ask the adviser to analyse the failure mode before another retry")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("compare").add_argument("qid")
    a = p.parse_args(argv)
    return compare(a.qid)


if __name__ == "__main__":
    raise SystemExit(main())
