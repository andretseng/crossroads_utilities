#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""pin_facts.py PROJECT : the pins a SysConfig project uses, as ledger facts (one fact per pin, with its package pin number, the
SysConfig line that assigns it, every other SysConfig line that sets the same pad, signal names, peripheral instance and channel, the reserved debug pins,
and with --build B the hardware route SysConfig draws from the pad (X-BAR, comparator, trip zone ...), read from <B>/syscfg/internalConnections.dot).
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
        elif cur and line.startswith("         ") and re.match(r"\s+(also set|used|names|instance|channel|signal|routed in code):", line):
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


def _routes_from(edges: list, pad: str, limit: int = 8, reverse: bool = False) -> list[str]:
    """Every chain SysConfig draws from the pad to a node with no further connection, as 'PB13 -> INPUTXBAR2 -> ... (label)';
    with reverse, every chain that ends at the pad (what drives an output pad), printed source first."""
    if reverse:
        flipped = [{"from": e["to"], "to": e["from"], "label": ""} for e in edges]
        labels = {(e["from"], e["to"]): e["label"] for e in edges}
        chains = _routes_from(flipped, pad, limit)
        out = []
        for c in chains:
            nodes = c.split(" -> ")[::-1]
            out.append(" -> ".join(n + (f" ({labels[(nodes[i - 1], n)]})" if i and labels.get((nodes[i - 1], n)) else "") for i, n in enumerate(nodes)))
        return out
    out_of = {}
    for e in edges:
        out_of.setdefault(e["from"], []).append(e)
    chains, stack = [], [(pad, [pad])]
    while stack and len(chains) < limit:
        node, path = stack.pop()
        nxt = [e for e in out_of.get(node, []) if e["to"] not in path]
        if not nxt and len(path) > 1:
            chains.append(" -> ".join(path))
        for e in reversed(nxt):
            stack.append((e["to"], path + [e["to"] + (f" ({e['label']})" if e["label"] else "")]))
    return chains


def _dot_for(project: Path, build: str):
    """The connection graph SysConfig wrote for this build, and a line saying where it came from or why there is none."""
    dots = sorted((project / build).rglob("internalConnections.dot"))
    if not dots:
        return None, f"routes not established: no internalConnections.dot under {project / build} (the build has not run SysConfig)"
    dot = dots[0]
    newer = [c.name for c in project.glob("*.syscfg") if c.stat().st_mtime > dot.stat().st_mtime]
    note = f"routes: SysConfig connection graph {dot}"
    if newer:
        note += f"; older than {', '.join(newer)}, so routes may be stale until the project is built again"
    return dot, note


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    build = None
    if "--build" in a[:-1]:                                  # the pin list does not depend on it; the routes come from that build's graph
        build = a[a.index("--build") + 1]
        del a[a.index("--build"):a.index("--build") + 2]
    if len(a) != 1 or a[0].startswith("-"):
        print(__doc__.splitlines()[0] + "\nusage: pin_facts.py PROJECT [--build B]   (pads named by the code of a build: gpio_pads.py PROJECT --build B)", file=sys.stderr)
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
              f"uv run {Path(__file__).resolve().parent}/gpio_pads.py {project} --build B", file=sys.stderr)
        return 3
    if r.returncode not in (0, 1) or not r.stdout.startswith("PIN INVENTORY"):
        print(f"pin_facts: pin_inventory failed: {(r.stderr or r.stdout)[:300]}", file=sys.stderr)
        return 3
    pins = parse(r.stdout, project)
    if not pins:
        print("pin_facts: no pins parsed from the inventory output", file=sys.stderr)
        return 3
    print(r.stdout.splitlines()[0])
    edges = None
    if build:
        dot, note = _dot_for(project, build)
        print(note)
        if dot:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from syscfg_graph import parse as parse_dot
            edges = parse_dot(dot)[1]
    else:
        print("routes not shown: add --build B to list the hardware route SysConfig draws from each pad (X-BAR, comparator, trip zone)")
    print("Pads this project sets up (these are the only ones; a pad not listed here is not used): " + ", ".join(dict.fromkeys(p["pad"] for p in pins)))
    for p in pins:
        from linked_resources import resolve_in_project
        resolved = resolve_in_project(project, p["file"]) if p["file"] else None
        if not resolved and p["file"]:
            resolved = _syscfg_named(p["file"], syscfgs)
        path = str(resolved or (project / p["file"]).resolve()) if p["file"] else ""
        value = f"pin {p['pin']}; {p['assign']}" + "".join(f"; {n}" for n in p["notes"])
        if edges is not None:
            chains = _routes_from(edges, p["pad"])
            drivers = _routes_from(edges, p["pad"], reverse=True)
            value += "".join(f"; driven by: {c}" for c in drivers)
            value += "".join(f"; route: {c}" for c in chains) if chains else "" if drivers else "; route: none drawn by SysConfig from this pad (the graph covers SysConfig modules only; code-level routing is in 'routed in code')"
        fid = ledger.record_fact("pin_facts", [str(project)], "config", path, p["line"], p["line"], p["pad"], value, text=value,
                                 name=p["pad"], tool_path=ME)
        print(f"{'[' + fid + '] ' if fid else ''}{p['pad']} {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
