#!/usr/bin/env python3
"""compare_context.py: when source lines shown by firmware_facts.py write an MCPWM compare value, give the output-action result with them,
so a compare count is not read as a duty (2026-12-01, Idc_A runs: `compare/P = duty` was assumed; the action settings were never asked for).

One family only: TI MCPWM DriverLib `DL_MCPWM_setCounterCompare*Value(base, DL_MCPWM_COUNTER_COMPARE_<n><A|B>, VALUE)` with SysConfig's
internalConnections.dot. Any other compare API gets no block (nothing is claimed). Configured instances are listed as candidates: which one a
handle drives is not established here. Standard library only."""
from __future__ import annotations

import re
from pathlib import Path

import syscfg_graph as G

CALL = re.compile(r"\bDL_MCPWM_setCounterCompare\w*Value\s*\(([^;]*?)DL_MCPWM_COUNTER_COMPARE_(\d)([A-D])\s*,\s*([^;]*?)\)\s*;", re.S)
TERM = re.compile(r"([+-]) ([\d.]+)\*(Cmp\w+)/P")


def compare_writes(code: str) -> dict[tuple[str, str], list[str]]:
    """{(output number, compare letter): value expressions} of the compare writes in this code (comments removed first)."""
    code = re.sub(r"//[^\n]*|/\*.*?\*/", " ", code, flags=re.S)
    out: dict[tuple[str, str], list[str]] = {}
    for m in CALL.finditer(code):
        value = " ".join(m.group(4).split())
        if value not in out.setdefault((m.group(2), m.group(3)), []):
            out[(m.group(2), m.group(3))].append(value)
    return out


def with_equal_compares(fraction: str) -> str | None:
    """'1 - 0.5*CmpA/P - 0.5*CmpB/P' with CmpA = CmpB = C -> '1 - 1*C/P'; None when other compares take part."""
    m = re.match(r"high fraction of one up-down period = ([\d.]+)((?: [+-] [\d.]+\*Cmp\w+/P)*)", fraction)
    if not m:
        return None
    terms = TERM.findall(m.group(2))
    if any(name not in ("CmpA", "CmpB") for _, _, name in terms):
        return None
    k = sum(float(v) * (1 if sign == "+" else -1) for sign, v, _ in terms)
    return m.group(1) + (f" {'+' if k > 0 else '-'} {abs(k):g}*C/P" if k else "")


def candidates(rows: list[str], nodes: dict, edges: list) -> list[dict]:
    found = []
    for var, name, block in G.instances(rows):
        prefix = next((x for x in (block, block[1:], block[2:]) if x and any(n.startswith(x + "_AQ_") for n in nodes)), "")
        if not prefix:
            continue
        mode = next((m.group(1) for l in rows if (m := re.match(rf'^\s*{re.escape(var)}\..*counterMode\s*=\s*"([^"]+)"', l))), "")
        outputs = {}
        for node, label in sorted(nodes.items()):
            if node.startswith(prefix + "_AQ_") and "CountUp" in label:
                outputs[node[len(prefix) + 4:]] = {"node": node, "actions": label.split(" / ", 1)[-1], "fraction": G.high_fraction(label, mode),
                                                  "routes": [f"{e['to']} [{e['label']}]" for e in edges if e["from"] == node and e["label"]]}
        found.append({"instance": var, "name": name, "block": block, "mode": mode, "outputs": outputs})
    return found


def lines_for(writes: dict, cands: list[dict], dot: str) -> list[str]:
    out = ["HARDWARE CONTEXT for the compare writes below (computed from this build's SysConfig graph; a compare count is NOT a duty until this is applied)"]
    if not cands:
        return out + ["  not established: no configured output actions found; do not state any compare-to-output relation"]
    for c in cands:
        out.append(f"  configured instance {c['instance']} ($name {c['name']}, {c['block']}), counter mode {c['mode'] or 'not set'}, source {dot}. "
                   "That the written handle drives this instance is not established here.")
        for key, o in c["outputs"].items():
            n, letter = key[:-1], key[-1]
            out.append(f"    output {key} actions: {o['actions']}  routes: {'; '.join(o['routes']) or 'none'}")
            out.append(f"    output {key}: {o['fraction']}")
            a, b = writes.get((n, "A")), writes.get((n, "B"))
            same = with_equal_compares(o["fraction"])
            if letter == "A" and same and a and a == b and len(a) == 1:
                out.append(f"    output {key}: compares {n}A and {n}B are both written with C = `{a[0]}` in the requested lines, so high fraction = {same} (it {'falls' if ' - ' in same else 'rises'} when C rises)")
    out.append("  Scope: 0 < C < P, output-action stage only, before dead-band, trip and software force; generated or runtime settings that change "
               "actions are not checked here; the switch or current this drives needs the circuit.")
    return out


def block(project: Path, build: str, code: str) -> list[str]:
    """The context lines for this code, or [] when it writes no supported compare value."""
    writes = compare_writes(code)
    if not writes:
        return []
    dot = next(iter(sorted((project / build).rglob("internalConnections.dot"))), None)
    cfg = next(iter(sorted(x for x in project.glob("**/*.syscfg") if not {"Debug", "Release"} & set(x.parts))), None)
    if not dot or not cfg:
        return lines_for(writes, [], "")
    nodes, edges = G.parse(dot)
    return lines_for(writes, candidates(cfg.read_text(errors="replace").splitlines(), nodes, edges), dot.name)
