#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""syscfg_graph.py PROJECT --build B <command> [names...] [--dot FILE] [--json] : the signal routing of a SysConfig project, read from SysConfig's own connection graph (2026-11-25).

SysConfig writes `internalConnections.dot` for every project: each module (pin mux, ADC, CMPSS, X-BAR, MCPWM, eCAP, ...) adds its connections to one graph when its settings are valid
(the modules' own scripts do `dataBase.addConnection(from, to, label)`; pwmxbar.syscfg.js: TRIPn -> TZn, optional "Invert"). So the routing is what SysConfig says it is for THIS configuration, with no TRM
and no reading of C code. Even when the firmware sets a peripheral at run time, copy the setting into the .syscfg (syscfg_run.py ... whatif) and ask again.
Commands:
  path FROM TO     every route from node FROM to node TO, with each edge's label (Invert, TripLogic, P/N input of a comparator, ...)
  to NODE          every node that reaches NODE (the sources), with the route
  from NODE        every node NODE reaches
  edges NODE       the connections that touch NODE (in and out) and its label (the SysConfig instance name)
  nodes            all nodes with their labels
  power            the peripherals SysConfig powers and resets at start-up (`enablePower` / `resetPeripheral` lines of the generated ti_*_config.c)
  interrupts       the interrupt lines SysConfig defines (`..._INT_IRQn`), sets the priority of or enables (`NVIC_*`, `DL_*_enableInterrupt`) in the generated code
  events           the event routing SysConfig configures (publisher / subscriber channels, `enableEvent`) in the generated code (MSPM0)
  reference NAME   how SysConfig itself maps a driver call (DL_MCPWM_configureTripZone, DL_Timer_initTimerMode) or a property (oneShotSource) to its settings: the SDK template line that writes the call, the SysConfig properties the call's configuration comes from, and each property's own definition (display name, default, the allowed options). The reference for a setting the firmware makes at run time: give the values to `--whatif` to let SysConfig judge them
  clocks           every clock frequency SysConfig's clock tree computed for this project (the `#define ..._FREQ...` lines of the generated header) and the `sysctl` settings that choose the sources
  clockpath NAME   the device's clock tree (SysConfig deviceData clocktree.json): every connection from a clock source to NAME (a clock or a peripheral domain), with the allowed Min/Max MHz
  settings NAME    the .syscfg lines that configure the SysConfig instance NAME (a node, its label name in parentheses, or the instance `$name`): every `inst.property = value;` with its line
Where the graph comes from: <build>/syscfg/internalConnections.dot of the project; if it is missing, SysConfig is run headless (syscfg_run.py) and the file is read from its output.
Every edge printed is a ledger fact (the dot file and line). Standard library only."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "ledger"))
import ledger  # noqa: E402

EDGE = re.compile(r"^\s*(\{[^}]*\}|[\w.\[\]]+)\s*->\s*(\{[^}]*\}|[\w.\[\]]+)\s*(?:\[(.*)\])?\s*$")
NODE = re.compile(r'^\s*([\w.\[\]]+)\s*\[label="([^"]*)"')
ATTR = re.compile(r'(\w+)="([^"]*)"')


def members(token: str) -> list[str]:
    return token.strip("{}").split() if token.startswith("{") else [token]


def parse(path: Path):
    nodes, edges = {}, []
    for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
        m = EDGE.match(line)
        if m:
            attrs = dict(ATTR.findall(m.group(3) or ""))
            label = ", ".join(x for x in (attrs.get("label", ""), attrs.get("headlabel", "")) if x)
            for a in members(m.group(1)):
                for b in members(m.group(2)):
                    edges.append({"from": a, "to": b, "label": label, "line": n, "dir_none": "dir=none" in (m.group(3) or "")})
            continue
        m = NODE.match(line)
        if m:
            nodes[m.group(1)] = m.group(2).replace("\\n", " / ")
    return nodes, edges


def find_dot(project: Path, build: str, given: str | None) -> Path | None:
    if given:
        return Path(given)
    for f in sorted((project / build).rglob("internalConnections.dot")):
        return f
    try:
        import syscfg_run
        mode = syscfg_run._project_mode(str(project), build)
        if mode.get("blocked"):
            return None
        res = syscfg_run.calculate(mode, "facts", [])
        ws = Path(res["workspace"])
        for f in sorted(ws.rglob("internalConnections.dot")):
            return f
    except Exception:
        return None
    return None


def routes(edges, src, dst, limit=40):
    out_of = {}
    for e in edges:
        out_of.setdefault(e["from"], []).append(e)
    found, stack = [], [(src, [])]
    while stack and len(found) < limit:
        node, path = stack.pop()
        if node == dst and path:
            found.append(path); continue
        if len(path) > 25:
            continue
        for e in out_of.get(node, []):
            if all(e is not x for x in path) and e["to"] not in [p["from"] for p in path] + [src] or e["to"] == dst:
                stack.append((e["to"], path + [e]))
    return found


def syscfg_file(project: Path):
    cfgs = [x for x in project.glob("**/*.syscfg") if not {"Debug", "Release"} & set(x.parts)]
    try:
        from linked_resources import linked_resources
        cfgs += [Path(x["real_path"]) for x in linked_resources(project) if x.get("exists") and x["real_path"].endswith(".syscfg")]
    except ImportError:
        pass
    return next(iter(sorted(set(cfgs))), None)


def clock_command(a, project: Path, argv_rec, me) -> int:
    cfg = syscfg_file(project)
    if a.command == "clocks":
        headers = [h for h in (project / a.build).rglob("ti_*_config.h")]
        if not headers:
            print("syscfg_graph: no generated ti_*_config.h in the build folder (build the project once, or run syscfg_run.py)", file=sys.stderr); return 2
        h = sorted(headers)[0]
        out = []
        for n, l in enumerate(h.read_text(errors="replace").splitlines(), 1):
            m = re.match(r"#define\s+(\w*(?:CLK|CLOCK|OSC)\w*FREQ\w*|\w*FREQ\w*)\s+\(?(\d+)\)?\s*$", l)
            if m:
                fid = ledger.record_fact("syscfg_graph", argv_rec, "config", str(h), n, n, m.group(1), int(m.group(2)), text=f"{m.group(1)} = {m.group(2)} Hz (SysConfig clock tree)",
                                         name="clock tree", build=a.build, tool_path=me)
                out.append((m.group(1), int(m.group(2)), n, fid))
        sysctl = []
        if cfg:
            for n, l in enumerate(cfg.read_text(errors="replace").splitlines(), 1):
                if re.match(r"^\s*(?:sysctl|SYSCTL)\d*\.", l) and "=" in l:
                    fid = ledger.record_fact("syscfg_graph", argv_rec, "config", str(cfg), n, n, l.split("=")[0].strip(), l.split("=", 1)[1].strip().rstrip(";"), text=l.strip(),
                                             name="sysctl", build=a.build, tool_path=me)
                    sysctl.append((n, l.strip(), fid))
        if a.json:
            print(json.dumps({"header": str(h), "frequencies": [{"name": x[0], "hz": x[1], "line": x[2]} for x in out], "sysctl": [{"line": x[0], "text": x[1]} for x in sysctl]}, indent=1)); return 0
        print(f"# SysConfig clock tree results: {h.name}")
        for name, hz, n, fid in out:
            print(f"{('[' + fid + '] ') if fid else ''}{h.name}:{n}: {name} = {hz} Hz")
        if sysctl:
            print(f"# the settings that choose the sources ({cfg.name})")
            for n, t, fid in sysctl:
                print(f"{('[' + fid + '] ') if fid else ''}{cfg.name}:{n}: {t}")
        return 0
    # clockpath: the device's own clock tree
    dev = None
    if cfg:
        m = re.search(r'--device\s+"([^"]+)"', cfg.read_text(errors="replace"))
        dev = m.group(1) if m else None
    cands = sorted(Path.home().glob("ti/sysconfig_*/dist/deviceData/*/clocktree.json"), reverse=True)
    pick = next((c for c in cands if dev and c.parent.name.lower() == dev.lower()), None) or next((c for c in cands if dev and c.parent.name.lower().startswith(dev.lower()[:6])), None)
    if not pick:
        print(f"syscfg_graph: no clocktree.json for device {dev!r} under ~/ti/sysconfig_*/dist/deviceData", file=sys.stderr); return 2
    tree = json.loads(pick.read_text())
    edges2 = [{"name": c.get("name"), "from": c["source"]["instName"], "to": t["instName"], "min": c.get("Min"), "max": c.get("Max")} for c in tree.get("connectivity", []) for t in c.get("targets", [])]
    target = a.names[0]
    names = {e["name"] for e in edges2} | {e["to"] for e in edges2} | {e["from"] for e in edges2}
    if target not in names:
        print(f"syscfg_graph: {target!r} is not in the {pick.parent.name} clock tree; names: {', '.join(sorted(names))[:300]}", file=sys.stderr); return 2
    seen, frontier, rows = {target}, [target], []
    while frontier:
        nxt = []
        for n in frontier:
            for e in edges2:
                if (e["to"] == n or e["name"] == n) and e["from"] not in seen:
                    seen.add(e["from"]); nxt.append(e["from"]); rows.append(e)
        frontier = nxt
    print(f"# device clock tree {pick} (all possible sources of {target}; the project's own choice is in the sysctl settings of `clocks`)")
    for e in rows:
        rng = f" [{e['min']}..{e['max']} MHz]" if e["min"] is not None else ""
        print(f"{e['from']} -> {e['to']} ({e['name']}){rng}")
    return 0


GEN_PATTERNS = {
    "power": r"\b(?:\w+_enablePower|\w*resetPeripheral|\w*_reset)\s*\(",
    "interrupts": r"\bNVIC_\w+\s*\(|\bDL_\w+_(?:enable|disable|clear)Interrupt\w*\s*\(|_INT_IRQ[nN]\b|\bDL_\w+_(?:enable|set)\w*Interrupt\w*\s*\(",
    "events": r"\bDL_\w+_(?:config|enable|set)(?:Subscriber|Publisher)\w*\s*\(|\bDL_\w+_(?:enable|disable)Event\w*\s*\(|_EVENT_(?:SUBSCRIBER|PUBLISHER)\w*",
}


def generated_command(a, project: Path, argv_rec, me) -> int:
    """Lines of the SysConfig-generated ti_*_config.c / .h that power, interrupt or route events: a list of what SysConfig itself configures (what only the firmware configures is not here)."""
    files = sorted((project / a.build).rglob("ti_*_config.[ch]"))
    if not files:
        print("syscfg_graph: no generated ti_*_config.[ch] in the build folder (build the project once, or run syscfg_run.py)", file=sys.stderr); return 2
    rx = re.compile(GEN_PATTERNS[a.command])
    out = []
    for f in files:
        for n, l in enumerate(f.read_text(errors="replace").splitlines(), 1):
            if rx.search(l) and not l.lstrip().startswith(("*", "/*", "//")):
                fid = ledger.record_fact("syscfg_graph", argv_rec, "config", str(f), n, n, a.command + ": " + l.strip()[:80], l.strip(), text=l.strip(), name="generated " + a.command, build=a.build, tool_path=me)
                out.append({"file": f.name, "line": n, "text": l.strip(), "fact": fid})
    if a.json:
        print(json.dumps({"command": a.command, "lines": out}, indent=1)); return 0
    print(f"# what SysConfig configures ({a.command}) in the generated code of {a.build}")
    for r in out:
        print(f"{('[' + r['fact'] + '] ') if r['fact'] else ''}{r['file']}:{r['line']}: {r['text']}")
    if not out:
        print("(nothing of this kind in the generated code: if the firmware does it, it does it itself)")
    return 0


def sdk_meta_dirs(project: Path, build: str):
    roots = []
    try:
        import syscfg_run
        mode = syscfg_run._project_mode(str(project), build)
        for sdk in (mode.get("project_facts") or {}).get("sdks", []):
            if sdk.get("path") and Path(sdk["path"]).is_dir():
                roots.append(Path(sdk["path"]))
        for pj in ((mode.get("project_facts") or {}).get("sysconfig") or {}).get("product_jsons", []):
            roots.append(Path(pj).parent.parent)
    except Exception:
        pass
    out = []
    for r in dict.fromkeys(roots):
        out += [d for d in list(r.glob("source/.meta")) + list(r.glob("source/ti/*/.meta")) + list(r.glob("source/ti/driverlib/.meta")) + list(r.glob("source/driverlib/.meta")) if d.is_dir()]
    return list(dict.fromkeys(out))


def reference_command(a, project: Path, argv_rec, me) -> int:
    name = a.names[0]
    metas = sdk_meta_dirs(project, a.build)
    if not metas:
        print("syscfg_graph: could not find the SDK's SysConfig module scripts (.meta) for this project", file=sys.stderr); return 2
    tail = re.sub(r"^DL_\w+?_", "", name) if name.startswith("DL_") else name       # templates write DL_`flavorCat`_initTimerMode: match the part after the type
    call_rx = re.compile(r"\b" + (r"DL_[\w`]*_" if name.startswith("DL_") else "") + re.escape(tail) + r"\s*\(") if name.startswith("DL_") else None
    files = [f for m in metas for f in m.rglob("*") if f.suffix in (".xdt", ".js") and f.is_file()]
    out, props = [], []
    for f in sorted(files):
        if f.suffix != ".xdt" or call_rx is None:
            continue
        rows = f.read_text(errors="replace").splitlines()
        for i, l in enumerate(rows):
            if call_rx.search(l):
                out.append((f, i + 1, l.strip()))
                token = re.search(r"&\s*(g[^,)\s]*)", " ".join(rows[i:i + 3]))
                blk = []
                if token:
                    stem = re.sub(r"`[^`]*`", "", token.group(1)).strip("_") or token.group(1)
                    for j, r in enumerate(rows):
                        if re.search(re.escape(stem) + r"\s*(?:\[\])?\s*=\s*\{?\s*$", re.sub(r"`[^`]*`", "", r)) and "static" in r:
                            k = j
                            while k < len(rows) and "};" not in rows[k]: k += 1
                            blk = list(range(max(0, j - 4), k + 1)); break
                use = blk or list(range(max(0, i - 6), i + 1))
                for j in use:
                    for pr in re.findall(r"inst\.([\w.$]+)", rows[j]):
                        if pr not in [x[0] for x in props] and not pr.startswith("$"):
                            props.append((pr, f, j + 1, rows[j].strip()))
    if call_rx is None:                                      # NAME is a property, not a driver call
        props = [(name, None, 0, "")]
    if not out and call_rx is not None:
        print(f"syscfg_graph: no SysConfig template writes {name} in {[str(m) for m in metas][:2]}", file=sys.stderr); return 2
    lines = []
    for f, n, t in out:
        fid = ledger.record_fact("syscfg_graph", argv_rec, "config", str(f), n, n, f"template writes {name}", t, text=t, name="SysConfig template", build=a.build, tool_path=me)
        lines.append(f"{('[' + fid + '] ') if fid else ''}template {f.relative_to(f.parents[len(f.parents) - 4] if len(f.parents) > 4 else f.parent)}:{n}: {t}")
    seen = set()
    for pr, f, n, t in props:
        leaf = pr.split(".")[-1]
        for g in sorted(files):
            if g.suffix != ".js" or (f is not None and g.parent != f.parent and g.parent.parent != f.parent):
                continue
            rows = g.read_text(errors="replace").splitlines()
            for i, l in enumerate(rows):
                if re.search(r"""\bname\s*:\s*["']""" + re.escape(leaf) + r"""["']""", l) and (leaf, g) not in seen:
                    seen.add((leaf, g))
                    blk = []
                    for r in rows[i:i + 14]:
                        blk.append(r.strip())
                        if r.strip().startswith("}"): break
                    desc = " ".join(blk)
                    fid = ledger.record_fact("syscfg_graph", argv_rec, "config", str(g), i + 1, i + 1, f"property {pr}", desc[:200], text=desc[:400], name="SysConfig property", build=a.build, tool_path=me)
                    lines.append(f"{('[' + fid + '] ') if fid else ''}property {pr} <- {g.name}:{i + 1}: {desc[:360]}")
                    opt = re.search(r"options\s*:\s*([\w.]+)", desc)
                    if opt:
                        arr = opt.group(1).split(".")[-1]
                        for h in files:
                            if h.suffix == ".js" and h.parent.name != "v0" and "driverlib" in str(h):
                                hr = h.read_text(errors="replace").splitlines()
                                st = next((k for k, x in enumerate(hr) if re.search(rf"\b{re.escape(arr)}\s*[:=]", x)), None)
                                if st is not None:
                                    ops = [re.sub(r"\s+", " ", x.strip()) for x in hr[st + 1:st + 40] if "name" in x][:10]
                                    lines.append(f"    allowed values ({arr}, {h.name}:{st + 1}): " + "; ".join(ops))
                                    break
    if a.json:
        print(json.dumps({"lines": lines}, indent=1)); return 0
    print(f"# how SysConfig maps {name} (SDK module scripts under {metas[0].parent})")
    for l in lines:
        print(l)
    return 0


def instances(rows: list[str]) -> list[tuple[str, str, str]]:
    """(script variable, $name, assigned hardware block or '') of every module instance of a .syscfg."""
    names, blocks = {}, {}
    for line in rows:
        m = re.match(r'^\s*(\w+)\.\$name\s*=\s*"([^"]+)"', line)
        if m:
            names.setdefault(m.group(1), m.group(2))
        m = re.match(r'^\s*(\w+)\.peripheral\.\$(?:assign|suggestSolution)\s*=\s*"([^"]+)"', line)
        if m:
            blocks.setdefault(m.group(1), m.group(2))
    return [(v, n, blocks.get(v, "")) for v, n in names.items()]


EVENT = re.compile(r"^(Zero|Period|CountUpCmp\w+|CountDownCmp\w+):(\w+)$")


def high_fraction(label: str, counter_mode: str) -> str:
    """High fraction of one up-down period from an output-action node label ('X / (Zero:LOW / Period:HIGH / CountUpCmpA:HIGH / ...)'),
    by counting. Says why when it cannot: nothing is assumed for another counter mode, action or event."""
    parts = [x.strip(" ()") for x in label.split(" / ")][1:]
    found = [EVENT.match(x) for x in parts]
    if not parts or not all(found):
        return "waveform not computed: the label holds an event this tool does not know"
    ev = {m.group(1): m.group(2) for m in found}
    ups = [k for k in ev if k.startswith("CountUp")]
    downs = [k for k in ev if k.startswith("CountDown")]
    if not counter_mode.endswith("UP_DOWN"):
        return f"waveform not computed: counter mode {counter_mode or 'not set in the .syscfg'} (only up-down is computed)"
    if len(ups) != 1 or len(downs) != 1 or not {"Zero", "Period"} <= set(ev) or any(v not in ("HIGH", "LOW") for v in ev.values()):
        return "waveform not computed: needs HIGH/LOW at Zero, Period, one up compare and one down compare"
    z, a, p, b = (int(ev[k] == "HIGH") for k in ("Zero", ups[0], "Period", downs[0]))
    cu, cd = ups[0][len("CountUp"):], downs[0][len("CountDown"):]
    text = f"{(a + p) / 2:g}"
    for k, name in (((z - a) / 2, cu), ((b - p) / 2, cd)):
        if k:
            text += f" {'+' if k > 0 else '-'} {abs(k):g}*{name}/P"
    return (f"high fraction of one up-down period = {text}  (P = period count, {cu}/{cd} = compare counts, 0 < compare < P; at this output-action stage, "
            "before dead-band, trip and software force)")


def find_instance(text: str, known: list[tuple[str, str, str]]) -> str | None:
    """The variable of the instance meant by `text`: its variable, $name or block exactly, else the only one whose variable or $name contains it."""
    low = text.lower()
    for test in (lambda v, n, b: low in (v.lower(), n.lower(), b.lower()), lambda v, n, b: low in v.lower() or low in n.lower()):
        hit = [v for v, n, b in known if test(v, n, b)]
        if hit:
            return hit[0] if len(hit) == 1 else None
    return None


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="syscfg_graph.py")
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("--dot")
    p.add_argument("--json", action="store_true"); p.add_argument("--whatif", action="append", default=[], help="a .syscfg assignment applied to a COPY before asking (run-time configuration, or a design change); SysConfig errors and warnings are printed")
    p.add_argument("command"); p.add_argument("names", nargs="*")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    argv_rec = sys.argv[1:] if argv is None else list(argv)
    me = str(Path(__file__).resolve())
    project = Path(a.project).expanduser().resolve()
    if a.command in ("clocks", "clockpath"):
        return clock_command(a, project, argv_rec, me)
    if a.command == "reference":
        return reference_command(a, project, argv_rec, me)
    if a.command in ("power", "interrupts", "events"):
        return generated_command(a, project, argv_rec, me)
    whatif_notes = []
    if a.whatif:
        import syscfg_run
        mode = syscfg_run._project_mode(str(project), a.build)
        if mode.get("blocked"):
            print("syscfg_graph: " + "; ".join(mode["asks"]), file=sys.stderr); return 3
        res = syscfg_run.calculate(mode, "whatif", a.whatif)
        wi = res.get("whatif") or {}
        for kind in ("errors", "warnings"):
            for l in wi.get(kind, []) or []:
                whatif_notes.append(f"SysConfig {kind[:-1]} after the change: {l}")
        dots = sorted(Path(res["workspace"]).glob("whatif_output/**/internalConnections.dot"))
        dot = dots[0] if dots else None
        if not dot:
            print("syscfg_graph: SysConfig wrote no connection graph for the what-if" + ("; " + "; ".join(whatif_notes) if whatif_notes else ""), file=sys.stderr); return 2
    else:
        dot = find_dot(project, a.build, a.dot)
    if not dot or not dot.is_file():
        print("syscfg_graph: no internalConnections.dot (this build has no SysConfig output and SysConfig could not be run headless)", file=sys.stderr)
        return 2
    nodes, edges = parse(dot)
    if not edges:
        print(f"syscfg_graph: {dot} holds no connections", file=sys.stderr); return 2
    known = set(nodes) | {e["from"] for e in edges} | {e["to"] for e in edges}
    need = {"path": 2, "to": 1, "from": 1, "edges": 1, "nodes": 0, "settings": 1, "clocks": 0, "clockpath": 1, "power": 0, "interrupts": 0, "events": 0, "reference": 1}
    if a.command not in need or len(a.names) != need[a.command]:
        print(__doc__.split("Commands:")[1].split("Where the graph")[0], file=sys.stderr); return 2
    for n in (a.names if a.command != "settings" else []):
        if n not in known:
            near = sorted(x for x in known if n.lower() in x.lower())[:8]
            print(f"syscfg_graph: no node {n!r} in the graph" + (f"; similar: {', '.join(near)}" if near else ""), file=sys.stderr); return 2
    result = {"graph": str(dot), "command": a.command}
    shown: dict[int, str | None] = {}

    def fact(e):
        if e["line"] not in shown:
            shown[e["line"]] = ledger.record_fact("syscfg_graph", argv_rec, "config", str(dot), e["line"], e["line"], f"{e['from']} -> {e['to']}",
                                                   e["label"] or "connected", text=f"{e['from']} -> {e['to']}" + (f" [{e['label']}]" if e["label"] else ""),
                                                   name="internalConnections", build=a.build, tool_path=me)
        return shown[e["line"]]

    def describe(path):
        parts = []
        for e in path:
            fid = fact(e)
            parts.append(f"{e['from']} -{('[' + e['label'] + ']-') if e['label'] else ''}> {e['to']}" + (f" [{fid}]" if fid else ""))
        return "; ".join(parts)

    lines = []
    if a.command == "path":
        rs = routes(edges, a.names[0], a.names[1])
        result["routes"] = [[{k: e[k] for k in ("from", "to", "label", "line")} for e in r] for r in rs]
        lines = [f"route {i + 1}: {describe(r)}" for i, r in enumerate(rs)] or [f"no route from {a.names[0]} to {a.names[1]} in this configuration (SysConfig draws none)"]
    elif a.command in ("to", "from"):
        key, other = ("to", "from") if a.command == "to" else ("from", "to")
        seen, frontier, tree = {a.names[0]}, [a.names[0]], []
        while frontier:
            nxt = []
            for n in frontier:
                for e in edges:
                    if e[key] == n and e[other] not in seen:
                        seen.add(e[other]); nxt.append(e[other]); tree.append(e)
            frontier = nxt
        result["edges"] = [{k: e[k] for k in ("from", "to", "label", "line")} for e in tree]
        lines = [describe([e]) for e in tree] or [f"nothing {'reaches' if a.command == 'to' else 'is reached by'} {a.names[0]}"]
    elif a.command == "edges":
        n = a.names[0]
        touch = [e for e in edges if n in (e["from"], e["to"])]
        lines = [f"{n}: {nodes.get(n, '(no label)')}"] + [describe([e]) for e in touch]
        result["edges"] = [{k: e[k] for k in ("from", "to", "label", "line")} for e in touch]
    elif a.command == "settings":
        name = a.names[0]
        m = re.search(r"\(([^)]+)\)", nodes.get(name, ""))
        want = {name, m.group(1) if m else name}
        cfgs = [x for x in project.glob("**/*.syscfg") if "Debug" not in x.parts and "Release" not in x.parts]
        try:
            from linked_resources import linked_resources
            cfgs += [Path(x["real_path"]) for x in linked_resources(project) if x.get("exists") and x["real_path"].endswith(".syscfg")]
        except ImportError:
            pass
        cfg = next(iter(sorted(set(cfgs))), None)
        if not cfg:
            print("syscfg_graph: no .syscfg in the project", file=sys.stderr); return 2
        rows = cfg.read_text(errors="replace").splitlines()
        var = None
        for i, l in enumerate(rows):
            mm = re.match(r'^\s*(\w+)\.\$name\s*=\s*"([^"]+)"', l)
            if mm and mm.group(2) in want:
                var = mm.group(1); break
        if not var:                                            # a node of a hardware block (CMPSS2_COMPH, PWM4_TripZone): the instance whose setting names that block (cmpssliteBase = "CMPSS2", peripheral = "MCPWM4")
            block = re.split(r"_", name)[0]
            targets = {block, "M" + block, "MC" + block}
            for l in rows:
                mm = re.match(r'^\s*(\w+)\.[\w.$\[\]"]+\s*=\s*"(\w+)"\s*;', l)
                if mm and mm.group(2) in targets and not mm.group(1).startswith(("scripting", "sysctl")):
                    var = mm.group(1); break
        if not var:                                            # the script variable (mcpwm1), or the only instance whose variable or $name holds the text
            var = find_instance(name, instances(rows))
        if not var:
            known = "; ".join(f"{v} ({n}{', ' + b if b else ''})" for v, n, b in instances(rows))
            print(f"syscfg_graph: no SysConfig instance matches {name!r} (not found, or more than one) in {cfg.name}. "
                  f"Run `settings` again with one of: {known or 'no instance with a $name'}", file=sys.stderr); return 2
        lines = []
        inst_name = None
        for i, l in enumerate(rows, 1):
            if re.match(rf"^\s*{re.escape(var)}[.\[]", l) and "=" in l:
                if inst_name is None:
                    mn = re.match(rf'^\s*{re.escape(var)}\.\$name\s*=\s*"([^"]+)"', l)
                    if mn:
                        inst_name = mn.group(1)
                fid = ledger.record_fact("syscfg_graph", argv_rec, "config", str(cfg), i, i, l.split("=")[0].strip(), l.split("=", 1)[1].strip().rstrip(";"),
                                         text=l.strip(), name=var, build=a.build, tool_path=me)
                lines.append(f"{('[' + fid + '] ') if fid else ''}{cfg.name}:{i}: {l.strip()}")
        # what the connection graph says about this instance's hardware block: configured nodes, their routes, and computed output fractions
        block = next((b for v, _, b in instances(rows) if v == var), "")
        prefix = next((x for x in (block, block[1:], block[2:]) if x and any(n.startswith(x + "_") for n in nodes)), "")
        mode = next((m.group(1) for l in rows if (m := re.match(rf'^\s*{re.escape(var)}\..*counterMode\s*=\s*"([^"]+)"', l))), "")
        for node in sorted(n for n in nodes if prefix and n.startswith(prefix + "_") and "(" in nodes[n]):
            wires = "; ".join(f"-> {e['to']} [{e['label']}]" for e in edges if e["from"] == node and e["label"])
            text = f"{node}: {nodes[node]}" + (f"  {wires}" if wires else "")
            extra = [high_fraction(nodes[node], mode)] if "CountUp" in nodes[node] else []
            for t_ in [text] + [f"{node} {x}" for x in extra]:
                fid = ledger.record_fact("syscfg_graph", argv_rec, "config" if t_ == text else "derived", str(dot), 0, 0, node, t_, text=t_, name=var, build=a.build, tool_path=me)
                lines.append(f"{('[' + fid + '] ') if fid else ''}graph {t_}")
        result.update(instance=var, file=str(cfg))
        lines.insert(0, f"instance {var} ({', '.join(sorted(want))}) in {cfg.name}")
        gen_files = sorted((project / a.build).rglob("ti_*_config.c"))
        if gen_files:
            gf = gen_files[0]
            rel = gf.relative_to(project) if gf.is_relative_to(project) else gf
            hit_lines = []
            if inst_name:
                pat = re.compile(rf"^\s*(?:static\b|SYSCONFIG_WEAK\b|void\b).*\b(?:g|SYSCFG_DL_){re.escape(inst_name)}(?:_|\b)")
                grows = gf.read_text(errors="replace").splitlines()
                for gi, gl in enumerate(grows, 1):
                    if pat.search(gl):
                        hit_lines.append(gi)
            if hit_lines:
                first_l, last_l = hit_lines[0], min(len(grows), hit_lines[-1] + 25)
                result["generated"] = {"file": str(gf), "first": first_l, "last": last_l}
                lines.append(f"# note: .syscfg stores non-default overrides only; resolved defaults are in {rel}:{first_l}-{last_l} (inspect with firmware_facts.py)")
            else:
                result["generated"] = {"file": str(gf)}
                lines.append(f"# note: .syscfg stores non-default overrides only; check {rel} with firmware_facts.py for resolved defaults")
    else:
        lines = [f"{k}: {v}" for k, v in sorted(nodes.items())]
    if a.json:
        print(json.dumps(result, indent=1)); return 0
    print(f"# SysConfig connection graph: {dot}" + (f"   (WHAT-IF: {'; '.join(a.whatif)} applied to a copy)" if a.whatif else ""))
    for n_ in whatif_notes:
        print(n_)
    for l in lines:
        print(l)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
