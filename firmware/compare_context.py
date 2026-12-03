#!/usr/bin/env python3
"""compare_context.py: when source lines shown by firmware_facts.py write an MCPWM compare value, give the output-action result with them,
so a compare count is not read as a duty (2026-12-01, Idc_A runs: `compare/P = duty` was assumed; the action settings were never asked for).

One family only: TI MCPWM DriverLib `DL_MCPWM_setCounterCompare*Value(base, DL_MCPWM_COUNTER_COMPARE_<n><A|B>, VALUE)` with SysConfig's
internalConnections.dot. Any other compare API gets no block (nothing is claimed). Configured instances are listed as candidates: which one a
handle drives is not established here. Standard library only."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import syscfg_graph as G

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "foc"))   # FOC theory checks

CALL = re.compile(r"\bDL_MCPWM_setCounterCompare\w*Value\s*\(([^;]*?)DL_MCPWM_COUNTER_COMPARE_(\d)([A-D])\s*,\s*([^;]*?)\)\s*;", re.S)
TERM = re.compile(r"([+-]) ([\d.]+)\*(Cmp\w+)/P")


def is_compare_call(name: str) -> bool:
    """Return True when a call name matches a compare-write API handled by this module."""
    return bool(re.match(r"^DL_MCPWM_setCounterCompare\w*Value$", name or ""))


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


def base_of(expr: str) -> str:
    """`a->b[i]` and `a->b[0]` name the same array: subscripts and blanks removed."""
    return re.sub(r"\[[^\]]*\]|\s", "", expr)


def chain_rows(rows: list[dict], values: list[str]) -> list[dict]:
    """The assignments before the first compare write that give these values: writes to the same array or member, and the locals they use."""
    first = min((r["line"] for r in rows if r["what"] == "call" and CALL.search(r["full"] + ";")), default=None)
    before = [r for r in rows if r["what"] in ("write", "set") and (first is None or r["line"] < first)]
    wanted = {base_of(v) for v in values}
    used: dict[int, dict] = {}
    def receives(r: dict) -> bool:
        """A call that gets the address of the value, or the object or pointer that holds it, can change it."""
        args = r["full"].partition("(")[2]
        for w in wanted:
            root = re.match(r"[*&(]*([A-Za-z_]\w*)", w)
            if not root:
                continue
            by_address = r"&\s*" + re.escape(w) + r"(?![\w])"
            holder = r"(?<![\w.>])&?\s*" + re.escape(root.group(1)) + r"(?![\w])(?!\s*(?:->|\.|\[|\())"
            if re.search(by_address, args) or re.search(holder, args):
                return True
        return False

    while True:
        new = [(i, r) for i, r in enumerate(before) if i not in used and base_of(re.split(r"[-+*/%&|^<>]*=", r["full"], 1)[0]) in wanted]
        if not new:                              # `a = b = c` gives two rows for one statement: the longer one holds both
            calls = {i: {**r, "full": r["full"] + "   [this call receives the value or the object holding it: it may change it; what it does is not established here]"}
                     for i, r in enumerate(rows) if r["what"] == "call" and (first is None or r["line"] < first) and receives(r)}
            whole = [used[i] for i in sorted(used)]
            whole = [r for r in whole if not any(o is not r and o["line"] == r["line"] and r["full"] in o["full"] for o in whole)]
            return sorted(whole + list(calls.values()), key=lambda r: r["line"])
        for i, r in new:
            used[i] = r
            parts = re.split(r"[-+*/%&|^<>]*=", r["full"], 1)
            wanted |= set(re.findall(r"(?<![\w.>])[A-Za-z_]\w*(?![\w(])(?!\s*(?:->|\.|\())", parts[-1]))


def limit_lines(project: Path, build: str, group: dict) -> list[str]:
    """Casts and limits between the software value and the compare write, from the compiled function that holds the write."""
    values = list(dict.fromkeys(v for found in group["writes"].values() for v in found))
    name = group.get("function")
    if not name:
        return [f"  where `{'`, `'.join(values)}` come from is not established here (enclosing function unknown): casts and limits before the write are not listed"]
    import c_facts
    import func_actions
    try:
        fn, _, text = func_actions.definition(project, build, group["path"], name)
        rows = func_actions.actions(fn, text, c_facts._make_offset_to_line(text), locals_too=True)
    except (Exception, SystemExit) as e:
        return [f"  casts and limits before the compare write in {name}() are not established ({str(e)[:100]})"]
    found = chain_rows(rows, values)
    if not found:
        return [f"  {name}() assigns nothing to `{'`, `'.join(values)}` before the write: where the value comes from is not established here"]
    source = text.splitlines()
    out = [f"  software value -> compare write in {name}() (compiled, source order; casts and limits included):"]
    for r in found:
        under = " and ".join(" ".join(source[at - 1].split()) + ("" if then else " (else branch)") for at, then in r["guards"] if 0 < at <= len(source))
        out.append(f"    line {r['line']}: {r['full']}" + (f"   under: {under}" if under else ""))
    return out + ["    The value written is what remains after all of these; no single line gives it, and a relation to the software input holds only "
                  "where none of the limits changes the value. Writes inside called functions, other functions or interrupts are not listed."]


def lines_for_groups(groups: list[dict], cands: list[dict], dot: str) -> list[str]:
    out = ["HARDWARE CONTEXT for the compare writes below (computed from this build's SysConfig graph; a compare count is NOT a duty until this is applied)"]
    expanded = [g["expanded"] for g in groups if g.get("expanded")]
    if expanded:
        out.append("  Context expanded beyond requested range: " + "; ".join(dict.fromkeys(expanded)))
    if not cands:
        return out + ["  not established: no configured output actions found; do not state any compare-to-output relation"]
    for c in cands:
        out.append(f"  configured instance {c['instance']} ($name {c['name']}, {c['block']}), counter mode {c['mode'] or 'not set'}, source {dot}. "
                   "That the written handle drives this instance is not established here.")
        for key, o in c["outputs"].items():
            n, letter = key[:-1], key[-1]
            out.append(f"    output {key} actions: {o['actions']}  routes: {'; '.join(o['routes']) or 'none'}")
            out.append(f"    output {key}: {o['fraction']}")
            same = with_equal_compares(o["fraction"])
            if letter == "A" and same:
                for g in groups:
                    w = g["writes"]
                    a, b = w.get((n, "A")), w.get((n, "B"))
                    if a and a == b and len(a) == 1:
                        out.append(f"    output {key}: compares {n}A and {n}B are both written with C = `{a[0]}` {g['where']}, so high fraction = {same} (it {'falls' if ' - ' in same else 'rises'} when C rises; output-action stage only, NOT physical switch duty)")
    out.append("  Scope: 0 < C < P, output-action stage only (NOT physical upper-switch duty), before dead-band, trip and software force, and subject to integer compare quantization (e.g. int16_t cast: in the high-fraction formulas above one count of C moves the fraction by 1/P; a C cast truncates toward zero, so for a non-negative value it lowers C by 0 to <1 count, an error of one sign only, never +-half a count); generated or runtime settings (such as period/prescaler changes) are not checked here; the switch or current this drives needs the circuit.")
    import half_bridge_average
    out.append(half_bridge_average.SENTENCE)
    return out


def lines_for(writes: dict, cands: list[dict], dot: str, where: str = "in the requested lines") -> list[str]:
    groups = [{"writes": writes, "where": where}] if writes else []
    return lines_for_groups(groups, cands, dot)


def block(project: Path, build: str, code: str | list[dict]) -> list[str]:
    """The context lines for this code (or per-region dicts), or [] when it writes no supported compare value."""
    items = [{"code": code, "where": "in the requested lines", "expanded": None}] if isinstance(code, str) else code
    groups = [{**item, "writes": w} for item in items if (w := compare_writes(item["code"]))]
    if not groups:
        return []
    limits = [line for g in groups for line in limit_lines(project, build, g)]
    dot = next(iter(sorted((project / build).rglob("internalConnections.dot"))), None)
    cfg = next(iter(sorted(x for x in project.glob("**/*.syscfg") if not {"Debug", "Release"} & set(x.parts))), None)
    if not dot or not cfg:
        return lines_for_groups(groups, [], "") + limits
    nodes, edges = G.parse(dot)
    return lines_for_groups(groups, candidates(cfg.read_text(errors="replace").splitlines(), nodes, edges), dot.name) + limits
