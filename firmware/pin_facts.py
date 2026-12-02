#!/usr/bin/env python3
"""pin_facts.py PROJECT : the pins a SysConfig project uses, as ledger facts (one fact per pin, with its package pin number, the
SysConfig line that assigns it, signal names, peripheral instance and channel, and the reserved debug pins).
It runs the old system's pin_inventory.py (a program: SysConfig text + the device data of the SysConfig install, nothing from comments)
and turns its fixed output format into facts; it adds no knowledge of its own. Without $LEDGER_DIR it only prints.
Limit: it depends on pin_inventory's text format (tested against the escape32 project in test_pin_facts.py). Standard library only."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ledger"))
import ledger  # noqa: E402

INVENTORY = Path(__file__).resolve().parent / "pin_inventory.py"
ME = str(Path(__file__).resolve())
HEAD = re.compile(r"^(P[A-D]\d{1,2})\s+pin\s+(\d+)\s+(\S+?):(\d+):\s*(.*)$")
DEBUG = re.compile(r"^(P[A-D]\d{1,2})\s+pin\s+(\d+)\s+reserved debug pin (\S+)")


def parse(text: str, project: Path) -> list[dict]:
    pins, cur = [], None
    for line in text.splitlines():
        m, d = HEAD.match(line), DEBUG.match(line)
        if m:
            cur = {"pad": m.group(1), "pin": int(m.group(2)), "file": m.group(3), "line": int(m.group(4)), "assign": m.group(5).strip(), "notes": []}
            pins.append(cur)
        elif d:
            cur = {"pad": d.group(1), "pin": int(d.group(2)), "file": "", "line": 0, "assign": f"reserved debug pin {d.group(3)}", "notes": []}
            pins.append(cur)
        elif cur and line.startswith("         ") and re.match(r"\s+(names|instance|channel|signal|routed in code):", line):
            cur["notes"].append(line.strip())
        elif line and not line.startswith(" "):
            cur = None
    return pins


def _syscfg_named(file: str, syscfgs: list) -> "Path | None":
    """The linked SysConfig file the inventory named by its bare file name; None when no file or several different files carry that name
    (it used to take the first), or when the name has a directory part (a mismatching directory is not rescued by the base name)."""
    if Path(file).name != file:
        return None
    same = list(dict.fromkeys(x for x in syscfgs if x.name == file))
    return same[0] if len(same) == 1 else None


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    if "--build" in a[:-1]:                                  # models pass it as to every other tool; the .syscfg does not depend on it
        del a[a.index("--build"):a.index("--build") + 2]
    if len(a) != 1 or a[0].startswith("-"):
        print(__doc__.splitlines()[0] + "\nusage: pin_facts.py PROJECT   (pads named by the code of a build: gpio_pads.py PROJECT --build B)", file=sys.stderr)
        return 2
    project = Path(a[0]).expanduser().resolve()
    from linked_resources import linked_resources
    syscfgs = [Path(x["real_path"]) for x in linked_resources(project) if x["exists"] and x["real_path"].lower().endswith(".syscfg")]
    run_project = project
    temp = None
    if not list(project.glob("*.syscfg")) and syscfgs:
        temp = tempfile.TemporaryDirectory(prefix="pin_facts_")
        run_project = Path(temp.name)
        for src in syscfgs:
            (run_project / src.name).symlink_to(src)
        cp = project / ".cproject"
        if cp.is_file(): (run_project / ".cproject").symlink_to(cp)
    r = subprocess.run([sys.executable, str(INVENTORY), str(run_project)], capture_output=True, text=True, timeout=300)
    if temp: temp.cleanup()
    if "no .syscfg" in r.stderr + r.stdout:
        print(f"pin_facts: {project.name} has no .syscfg, so there is no SysConfig pin list. The pads the code sets up: "
              f"python3 {Path(__file__).resolve().parent}/gpio_pads.py {project} --build B", file=sys.stderr)
        return 3
    if r.returncode not in (0, 1) or not r.stdout.startswith("PIN INVENTORY"):
        print(f"pin_facts: pin_inventory failed: {(r.stderr or r.stdout)[:300]}", file=sys.stderr)
        return 3
    pins = parse(r.stdout, project)
    if not pins:
        print("pin_facts: no pins parsed from the inventory output", file=sys.stderr)
        return 3
    print(r.stdout.splitlines()[0])
    print("Pads this project sets up (these are the only ones; a pad not listed here is not used): " + ", ".join(dict.fromkeys(p["pad"] for p in pins)))
    for p in pins:
        from linked_resources import resolve_in_project
        resolved = resolve_in_project(project, p["file"]) if p["file"] else None
        if not resolved and p["file"]:
            resolved = _syscfg_named(p["file"], syscfgs)
        path = str(resolved or (project / p["file"]).resolve()) if p["file"] else ""
        value = f"pin {p['pin']}; {p['assign']}" + "".join(f"; {n}" for n in p["notes"])
        fid = ledger.record_fact("pin_facts", [str(project)], "config", path, p["line"], p["line"], p["pad"], value, text=value,
                                 name=p["pad"], tool_path=ME)
        print(f"{'[' + fid + '] ' if fid else ''}{p['pad']} {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
