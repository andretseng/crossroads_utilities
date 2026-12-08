#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""loop_run.py start QID LEVEL | collect RUN_ID [--session FILE] : one run of a challenge question in ~/exploring_lab (design: vault
"Mac Studio 本地 LLM 系統設計書" §5.1; plan: "exploring_lab 遞迴改進 — 實作計畫（2026-12-08）" S4).

start    makes an empty work folder /tmp/loop_<RUN_ID>/ (copies the question's input/ into it), writes sessions/<RUN_ID>/manifest.json
         (question hash, tool versions with uncommitted-change hashes, project git state) and prints the prompt to paste into Pi.
         Send /new in Pi first: the harness starts a new log file only on a new session.
collect  finds the Pi session that holds RUN_ID, copies it and the harness logs written since start, copies the answer to
         answers/QID/runs/, checks the project git state and reads of the lab, earlier sessions or other /tmp files (leaks),
         runs session_audit.py --answer and tool_gaps.py, and writes scorecards/RUN_ID.json with verdict "pending".
The tool-utilization % of session_audit is not a correctness predictor (user 2026-12-08); the verdict is set by the grader.
Standard library only."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

LAB = Path(os.environ.get("LOOP_LAB", Path.home() / "exploring_lab"))
SESS = Path(os.environ.get("LOOP_PI_SESSIONS", Path.home() / ".pi/agent/sessions"))
WORK_ROOT = Path(os.environ.get("LOOP_WORK_ROOT", "/tmp"))
EVAL = Path(__file__).resolve().parent
REPOS = {"utilities": Path.home() / "utilities", "agents": Path.home() / ".agents"}
LEVELS = ("low", "medium", "high")
LEAK = re.compile(r"exploring_lab|\.pi/agent/sessions")
TMP_PATH = re.compile(r"/tmp/[^\s'\"|;&<>)]+")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git(repo: Path) -> dict | None:
    def run(*a):
        return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True).stdout
    if not (repo / ".git").exists() and run("rev-parse", "--is-inside-work-tree").strip() != "true":
        return None
    status = run("status", "--porcelain")
    return {"head": run("rev-parse", "HEAD").strip(), "dirty": bool(status.strip()), "status_sha256": sha(status.encode()), "status": status}


def die(msg: str) -> int:
    print(f"loop_run: {msg}", file=sys.stderr)
    return 2


def start(qid: str, level: str) -> int:
    q = LAB / "questions" / qid
    if not (q / "question.md").is_file():
        return die(f"no question {q}/question.md")
    if level not in LEVELS:
        return die(f"level must be one of {LEVELS}")
    meta = json.loads((q / "meta.json").read_text())
    now = datetime.now(timezone.utc)
    run_id = f"{now:%Y%m%dT%H%M%SZ}_{qid}_{level}"
    work = WORK_ROOT / f"loop_{run_id}"
    if work.exists() and any(work.iterdir()):
        return die(f"work folder {work} is not empty")
    work.mkdir(parents=True, exist_ok=True)
    if (q / "input").is_dir():
        shutil.copytree(q / "input", work / "input")
    files = sorted(p for p in q.rglob("*") if p.is_file() and p.name != "meta.json")
    project = Path(meta.get("project") or "-")
    manifest = {
        "run_id": run_id, "qid": qid, "level": level, "started": now.isoformat(), "work": str(work), "answer": str(work / "answer.md"),
        "question_sha256": {str(p.relative_to(q)): sha(p.read_bytes()) for p in files},
        "tools": {k: git(v) for k, v in REPOS.items()},
        "auditor_sha256": {n: sha((EVAL / n).read_bytes()) for n in ("session_audit.py", "tool_gaps.py")},
        "project": str(project) if project.is_dir() else None,
        "project_git_before": git(project) if project.is_dir() else None,
        "forbidden": meta.get("forbidden", []),   # paths the run must not touch (e.g. the source a reconstruction question hides)
    }
    out = LAB / "sessions" / run_id
    out.mkdir(parents=True)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n")
    inputs = f"the question's input files are in {work}/input; " if (work / "input").is_dir() else ""
    prompt = (f"Run {run_id}. Work folder: {work} ({inputs}write scratch files only in this folder).\n"
              f"Write your final answer to {work}/answer.md.\n\n{(q / 'question.md').read_text().strip()}\n")
    (out / "prompt.md").write_text(prompt)
    print(f"run {run_id}\nmanifest {out}/manifest.json\nIn Pi: /new, thinking level {level}, then paste:\n---\n{prompt}---")
    return 0


def session_info(path: Path) -> dict:
    model, levels, stamps, calls = None, [], [], []
    for line in path.read_text(errors="replace").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("timestamp"):
            stamps.append(d["timestamp"])
        if d.get("type") == "model_change":
            model = f"{d.get('provider')}/{d.get('modelId')}"
        elif d.get("type") == "thinking_level_change":
            levels.append(d.get("thinkingLevel"))
        m = d.get("message") or {}
        if m.get("role") == "assistant":
            calls += [c for c in m.get("content") or [] if isinstance(c, dict) and c.get("type") == "toolCall"]
    return {"model": model, "thinking_levels": levels, "first": stamps[0] if stamps else None, "last": stamps[-1] if stamps else None, "calls": calls}


def leaks(calls: list, work: str, forbidden: list | None = None) -> list:
    out = []
    for c in calls:
        # a leak is a read: ledger_add records the model's own words, and write/edit contents are its output; only their target path
        # counts (2026-12-08 AES runs 4-5: project paths quoted in a ledger entry and "--source" in the answer text were reported)
        if c.get("name") == "ledger_add":
            continue
        args = c.get("arguments") or {}
        if c.get("name") in ("write", "edit"):
            args = {"path": args.get("path", "")}
        text = json.dumps(args)
        if LEAK.search(text):
            out.append({"call": c.get("name"), "why": "lab or earlier sessions", "input": text[:200]})
            continue
        hit = next((f for f in forbidden or [] if f in text.replace("\\/", "/")), None)
        if hit:
            out.append({"call": c.get("name"), "why": f"forbidden by the question: {hit}", "input": text[:200]})
            continue
        for p in TMP_PATH.findall(text.replace("\\/", "/")):
            # recon_verify --sweep-opt writes its per-level logs and sweep records itself (/tmp/recon-sweep-*, recon_verify_sweeps)
            if not p.startswith(work) and not p.startswith("/tmp/recon-sweep-") and "/recon_verify_sweeps" not in p:
                out.append({"call": c.get("name"), "why": f"/tmp outside the work folder: {p}", "input": text[:200]})
                break
    return out


def run_json(tool: str, *args) -> dict:
    r = subprocess.run(["uv", "run", str(EVAL / tool), *args, "--json"], capture_output=True, text=True)
    if r.returncode != 0:
        return {"error": f"exit {r.returncode}: {r.stderr.strip()[:400]}"}
    return json.loads(r.stdout)


def collect(run_id: str, session: str | None) -> int:
    out = LAB / "sessions" / run_id
    if not (out / "manifest.json").is_file():
        return die(f"no manifest {out}/manifest.json (run start first)")
    man = json.loads((out / "manifest.json").read_text())
    t0 = datetime.fromisoformat(man["started"]).timestamp()
    if session:
        sess = Path(session)
    else:
        found = [p for p in SESS.rglob("*.jsonl") if p.stat().st_mtime >= t0 and run_id in p.read_text(errors="replace")]
        if len(found) != 1:
            return die(f"{len(found)} Pi sessions since start hold {run_id}: {[str(p) for p in found]}; pass --session FILE")
        sess = found[0]
    shutil.copy(sess, out / "session.jsonl")
    logs = sorted(p for p in (LAB / "harness_logs").glob("*.log") if p.stat().st_mtime >= t0)
    for p in logs:
        shutil.copy(p, out / f"harness_{p.name}")
    blocks = {}
    for p in logs:
        for line in p.read_text(errors="replace").splitlines():
            try:
                rule = json.loads(line).get("rule", "other")
            except ValueError:
                continue
            if rule == "agent-end":   # an end-of-turn record, not a block
                continue
            blocks[rule] = blocks.get(rule, 0) + 1
    info = session_info(sess)
    answer = Path(man["answer"])
    problems = []
    if answer.is_file():
        dest = LAB / "answers" / man["qid"] / "runs"
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy(answer, dest / f"{run_id}.md")
        audit = run_json("session_audit.py", str(sess), "--answer", str(answer))
    else:
        problems.append(f"no answer file {answer}")
        audit = {"error": "no answer file"}
    if info["thinking_levels"] and info["thinking_levels"][-1] != man["level"]:
        problems.append(f"thinking level {info['thinking_levels'][-1]} in the session, {man['level']} planned")
    before = man.get("project_git_before")
    after = git(Path(man["project"])) if man.get("project") else None
    if before and after and (before["head"], before["status_sha256"]) != (after["head"], after["status_sha256"]):
        problems.append("project git state changed during the run")
    leak = leaks(info["calls"], man["work"], man.get("forbidden"))
    if leak:
        problems.append(f"{len(leak)} reads outside the allowed inputs (see leaks)")
    sec = None
    if info["first"] and info["last"]:
        sec = round((datetime.fromisoformat(info["last"].replace("Z", "+00:00")) - datetime.fromisoformat(info["first"].replace("Z", "+00:00"))).total_seconds())
    card = {
        "run_id": run_id, "qid": man["qid"], "level": man["level"], "model": info["model"], "session": str(sess),
        "tool_calls": len(info["calls"]), "duration_s": sec,
        "utilization_pct": audit.get("confidence"), "missing": {k: v.get("missing", []) for k, v in (audit.get("checks") or {}).items()},
        "harness_blocks": blocks, "leaks": leak, "project_git_after": after and {k: after[k] for k in ("head", "dirty", "status_sha256")},
        "problems": problems, "audit": audit, "tool_gaps": run_json("tool_gaps.py", str(sess)),
        "verdict": "pending", "wrong": [], "violations": [],
    }
    (LAB / "scorecards").mkdir(exist_ok=True)
    (LAB / "scorecards" / f"{run_id}.json").write_text(json.dumps(card, indent=1, ensure_ascii=False, default=str) + "\n")
    print(f"run {run_id}: {card['tool_calls']} tool calls, {sec} s, model {info['model']}, utilization {card['utilization_pct']}%, blocks {blocks}")
    for p in problems:
        print(f"PROBLEM {p}")
    print(f"scorecard {LAB}/scorecards/{run_id}.json (verdict pending)")
    return 1 if problems else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start"); s.add_argument("qid"); s.add_argument("level")
    c = sub.add_parser("collect"); c.add_argument("run_id"); c.add_argument("--session")
    a = p.parse_args(argv)
    return start(a.qid, a.level) if a.cmd == "start" else collect(a.run_id, a.session)


if __name__ == "__main__":
    raise SystemExit(main())
