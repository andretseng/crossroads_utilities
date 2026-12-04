#!/usr/bin/env python3
"""compare_adapter.py: MCPWM IP adapter (AM13E230x) for the compare-write context.

TI MCPWM DriverLib `DL_MCPWM_setCounterCompare*Value(base, DL_MCPWM_COUNTER_COMPARE_<n><A|B>, VALUE)` with SysConfig's
internalConnections.dot (`_AQ_` action nodes). Any other compare API gets no block (nothing is claimed). Configured instances are listed
as candidates: which one a handle drives is not established here. The chip-neutral tracing and rendering is firmware/compare_context.py.
Standard library only."""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "firmware"))
import compare_context as core  # noqa: E402
import syscfg_graph as G  # noqa: E402

CALL = re.compile(r"\bDL_MCPWM_setCounterCompare\w*Value\s*\(([^;]*?)DL_MCPWM_COUNTER_COMPARE_(\d)([A-D])\s*,\s*([^;]*?)\)\s*;", re.S)
CALL_NAME = re.compile(r"\bDL_MCPWM_setCounterCompare\w*Value\b")
# setters of this IP (period, clock, compare, actions, dead band, trigger, force); compare values written by the FOC loop are listed separately
SETTER_API = re.compile(r"^DL_MCPWM_(?:set|configure|enable|disable|force)(?!CounterCompare\w*Value$)\w*$")   # clear* only acknowledges flags

# SysConfig properties of this IP that compiled code may rewrite at run time (2026-12-04, e63 trip-path run: `pwmFreq = 10.00 kHz` from
# SysConfig was taken as the running frequency; HAL_setupPWMs() writes the period 1666 = 60 kHz). syscfg_query.py prints, next to each
# matching property, the run-time writes overwrite_trace.py finds. `writes`: setter / field names (exact, case-insensitive) that write
# the same register; `value_fields`: fields whose constant is the value written; `whatif`: the SysConfig property to set to that value
# so SysConfig itself recomputes the derived ones (frequency). Only the properties listed here are checked.
RUNTIME_PROPS = [
    {"prop": r"\.timeBase\.(?:periodValue|pwmFreq|pwmPeriod)$",
     "what": "time-base period (TBPRD)",
     "writes": r"^(?:DL_MCPWM_setTimeBasePeriod(?:Active|Shadow)?|periodValue|pwmPeriod)$",
     "value_fields": r"^(?:pwmPeriod|periodValue)$",
     "whatif": "timeBase.periodValue",
     "recompute": ["timeBase.pwmFreq", "timeBase.periodValue"]},
    {"prop": r"\.timeBase\.(?:clockDivider|hsClockDivider|tbClkFreq)$",
     "what": "time-base clock prescaler (TBCTL CLKDIV/HSPCLKDIV)",
     "writes": r"^(?:DL_MCPWM_setClockPrescaler|clockDivider|hsClockDivider)$",
     "value_fields": None, "whatif": None, "recompute": []},
    {"prop": r"\.timeBase\.counterMode$",
     "what": "time-base counter mode (TBCTL CTRMODE)",
     "writes": r"^(?:DL_MCPWM_setTimeBaseCounterMode|counterMode)$",
     "value_fields": None, "whatif": None, "recompute": []},
]


def is_compare_call(name: str) -> bool:
    """Return True when a call name matches a compare-write API handled by this adapter."""
    return bool(re.match(r"^DL_MCPWM_setCounterCompare\w*Value$", name or ""))


def is_write(text: str) -> bool:
    """True when this call text (ending with ';') is a compare write of this adapter."""
    return bool(CALL.search(text))


def compare_writes(code: str) -> dict[tuple[str, str], list[str]]:
    """{(output number, compare letter): value expressions} of the compare writes in this code (comments removed first)."""
    code = re.sub(r"//[^\n]*|/\*.*?\*/", " ", code, flags=re.S)
    out: dict[tuple[str, str], list[str]] = {}
    for m in CALL.finditer(code):
        value = " ".join(m.group(4).split())
        if value not in out.setdefault((m.group(2), m.group(3)), []):
            out[(m.group(2), m.group(3))].append(value)
    return out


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


def block(project: Path, build: str, code: str | list[dict]) -> list[str]:
    """The context lines for this code (or per-region dicts), or [] when it writes no supported compare value."""
    items = [{"code": code, "where": "in the requested lines", "expanded": None}] if isinstance(code, str) else code
    groups = [{**item, "writes": w} for item in items if (w := compare_writes(item["code"]))]
    if not groups:
        return []
    limits = [line for g in groups for line in core.limit_lines(project, build, g, is_write)] + core.application_lines(project, build, SETTER_API, "MCPWM")
    dot = next(iter(sorted((project / build).rglob("internalConnections.dot"))), None)
    cfg = next(iter(sorted(x for x in project.glob("**/*.syscfg") if not {"Debug", "Release"} & set(x.parts))), None)
    if not dot or not cfg:
        return core.lines_for_groups(groups, [], "") + limits
    nodes, edges = G.parse(dot)
    return core.lines_for_groups(groups, candidates(cfg.read_text(errors="replace").splitlines(), nodes, edges), dot.name) + limits
