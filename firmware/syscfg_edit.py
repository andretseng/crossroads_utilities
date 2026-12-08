#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""syscfg_edit.py PROJECT --build B 'LHS = value' ['LHS = value' ...] [--apply] [--json] : change a project's .syscfg by script, only while CCS Studio is closed (user 2026-11-25).

Why not edit the file blindly: the .syscfg header says a hand edit gets no validation until SysConfig loads it. So this tool does what CCS would do with it first:
  1. CCS Studio must not be running (a running CCS keeps the file open and would overwrite or flag it): if a ccstudio / eclipse process is found the tool stops, exit 4, and says which.
  2. what-if: the assignments are appended to a COPY and SysConfig (headless, the project's own command) runs; SysConfig errors stop the tool; the generated values that change are listed (syscfg_run.py whatif).
  3. Without --apply that is all (a dry run). With --apply: the real file is backed up (~/.cache/syscfg_edit_backups/), each assignment replaces the one existing line with the same left side (exactly one;
     none -> inserted before the pinmux-solution block / at the end; several -> refused), and SysConfig is run on the real file: its values must equal the what-if's, else the backup is restored.
The generated files of the build (ti_msp_dl_config.*) are made by the next build (CCS or syscfg_run's regenerate); this tool does not write them. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import syscfg_run  # noqa: E402

BACKUPS = Path.home() / ".cache" / "syscfg_edit_backups"
ASSIGN = re.compile(r"^\s*([A-Za-z_$][\w$.\[\]\"']*)\s*=\s*(.+?)\s*;?\s*$")


def ccs_running() -> list[str]:
    """Command lines of running CCS Studio / Theia / Eclipse processes (a locator for the stop message)."""
    out = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True).stdout.splitlines()
    return [l.strip()[:160] for l in out if re.search(r"/ccs/(?:theia/ccstudio|eclipse/)|ccstudio\b(?!.*--type)", l) and "syscfg_edit" not in l and "grep" not in l][:3]


def edit_text(text: str, assignments: list[str]):
    """The new text and what happened to each assignment; raises ValueError for an assignment that cannot be placed safely."""
    lines, notes = text.split("\n"), []
    for a in assignments:
        m = ASSIGN.match(a)
        if not m:
            raise ValueError(f"not an assignment 'LEFT = value': {a!r}")
        lhs, rhs = m.group(1), m.group(2)
        hits = [i for i, l in enumerate(lines) if (mm := ASSIGN.match(l)) and mm.group(1) == lhs and not l.lstrip().startswith(("//", "*"))]
        if len(hits) > 1:
            raise ValueError(f"{lhs} is assigned {len(hits)} times in the file (lines {', '.join(str(h + 1) for h in hits)}): edit by hand or name one")
        if hits:
            i = hits[0]
            indent = re.match(r"\s*", lines[i]).group(0)
            lines[i] = f"{indent}{lhs} = {rhs};" if not lines[i].rstrip().endswith(";") or True else lines[i]
            notes.append(f"{lhs}: replaced line {i + 1}")
        else:
            at = next((i for i, l in enumerate(lines) if "Pinmux solution" in l), None)
            at = (at - 1) if at is not None and at > 0 and lines[at - 1].strip() == "/**" else at
            if at is None:
                lines.append(f"{lhs} = {rhs};")
                notes.append(f"{lhs}: appended at the end")
            else:
                lines[at:at] = [f"{lhs} = {rhs};", ""]
                notes.append(f"{lhs}: inserted before the pinmux-solution block (line {at + 1})")
    return "\n".join(lines), notes


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="syscfg_edit.py")
    p.add_argument("project")
    p.add_argument("--build", required=True)
    p.add_argument("assignments", nargs="+")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    running = ccs_running()
    if running:
        print("syscfg_edit: CCS Studio is running; close it first (it keeps the .syscfg open). Found:\n  " + "\n  ".join(running), file=sys.stderr)
        return 4
    try:
        mode = syscfg_run._project_mode(a.project, a.build)
    except (OSError, ValueError) as e:
        print(f"syscfg_edit: {e}", file=sys.stderr)
        return 2
    if mode.get("blocked"):
        print("syscfg_edit: blocked: " + "; ".join(mode["asks"]), file=sys.stderr)
        return 3
    script = Path(mode["scripts"][0]).resolve()
    proj = Path(a.project).expanduser().resolve()
    if proj not in script.parents:        # a copied project still names the ORIGINAL file in its build recipe: never write through it
        print(f"syscfg_edit: the build's SysConfig script {script} is not inside {proj}; refusing to write a file outside the project given "
              "(a project copy keeps the original path in Debug/subdir_rules.mk; a linked .syscfg is not supported yet)", file=sys.stderr)
        return 3
    try:
        new_text, notes = edit_text(script.read_text(encoding="utf-8"), a.assignments)
    except ValueError as e:
        print(f"syscfg_edit: {e}", file=sys.stderr)
        return 2
    res = syscfg_run.calculate(mode, "whatif", a.assignments)
    wi = res.get("whatif") or {}
    if res["base"]["exit_code"] or res["base"]["errors"]:
        print("syscfg_edit: SysConfig already fails on the unchanged file: " + "; ".join(map(str, res["base"]["errors"]))[:300], file=sys.stderr)
        return 1
    if wi.get("exit_code") or wi.get("errors"):
        print("syscfg_edit: SysConfig rejects the change: " + "; ".join(map(str, wi.get("errors", [])))[:400], file=sys.stderr)
        return 1
    diff = res.get("diff")
    out = {"file": str(script), "placement": notes, "changes": diff, "applied": False}
    if a.apply:
        BACKUPS.mkdir(parents=True, exist_ok=True)
        backup = BACKUPS / f"{script.name}.{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(script, backup)
        script.write_text(new_text, encoding="utf-8")
        again = syscfg_run.calculate(syscfg_run._project_mode(a.project, a.build), "facts", [])
        ok = not again["base"]["exit_code"] and not again["base"]["errors"] and \
            (again["base"].get("facts") or {}).get("values") == (wi.get("facts") or {}).get("values")
        if not ok:
            shutil.copy2(backup, script)
            print(f"syscfg_edit: the written file does not give what the what-if gave; the backup {backup} was restored", file=sys.stderr)
            return 1
        out.update(applied=True, backup=str(backup))
    if a.json:
        print(json.dumps(out, indent=1, default=str))
    else:
        print(f"{'APPLIED' if out['applied'] else 'DRY RUN (nothing written; add --apply)'}: {script}")
        for n in notes:
            print(f"  {n}")
        print("  generated values that change:", json.dumps(diff, default=str)[:1500] if diff else "none")
        if out["applied"]:
            print(f"  backup: {out['backup']}   (the build's generated files are made by the next build)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
