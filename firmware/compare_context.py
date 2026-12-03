#!/usr/bin/env python3
"""compare_context.py: chip-neutral part of the compare-write context (2026-12-01, Idc_A runs: `compare/P = duty` was assumed; the action
settings were never asked for). The PWM IP adapter (utilities/periph/<ip>/compare_adapter.py, e.g. pwm_mcpwm) finds the compare writes and
the configured output actions; this module traces the casts and limits before the write and renders the HARDWARE CONTEXT lines.
Standard library only."""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "foc"))   # FOC theory checks

TERM = re.compile(r"([+-]) ([\d.]+)\*(Cmp\w+)/P")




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



def base_of(expr: str) -> str:
    """`a->b[i]` and `a->b[0]` name the same array: subscripts and blanks removed."""
    return re.sub(r"\[[^\]]*\]|\s", "", expr)


def chain_rows(rows: list[dict], values: list[str], is_write) -> list[dict]:
    """The assignments before the first compare write (is_write(call text) from the PWM IP adapter) that give these values: writes to the
    same array or member, and the locals they use."""
    first = min((r["line"] for r in rows if r["what"] == "call" and is_write(r["full"] + ";")), default=None)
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


def limit_lines(project: Path, build: str, group: dict, is_write) -> list[str]:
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
    found = chain_rows(rows, values, is_write)
    if not found:
        return [f"  {name}() assigns nothing to `{'`, `'.join(values)}` before the write: where the value comes from is not established here"]
    source = text.splitlines()
    out = [f"  software value -> compare write in {name}() (compiled, source order; casts and limits included):"]
    for r in found:
        under = " and ".join(" ".join(source[at - 1].split()) + ("" if then else " (else branch)") for at, then in r["guards"] if 0 < at <= len(source))
        out.append(f"    line {r['line']}: {r['full']}" + (f"   under: {under}" if under else ""))
    return out + ["    The value written is what remains after all of these; no single line gives it, and a relation to the software input holds only "
                  "where none of the limits changes the value. Writes inside called functions, other functions or interrupts are not listed."]


def application_lines(project: Path, build: str, api, ip: str) -> list[str]:
    """RUNTIME WRITES: every compiled call of this IP's setter API outside the generated init (syscfg/), so a runtime change of period,
    compare, trigger, dead band or actions is seen with the compare write (replaces the harness gate that forced overwrite_trace.py)."""
    import overwrite_trace
    try:
        rows, failed = overwrite_trace.application_calls(project, build, api, limit=80)
    except Exception as e:
        return [f"RUNTIME WRITES ({ip}) not established: {str(e)[:120]}"]
    head = (f"RUNTIME WRITES ({ip}): calls of /{api.pattern}/ in compiled application code outside the generated syscfg/ init"
            + (f" ({failed} file(s) could not be scanned)" if failed else "") + ". Each one may change the generated configuration, at "
            "application init or while running; which instance a handle names and when each function runs (call_chain.py / when_runs.py) are not established here:")
    if not rows:
        return [head, "  none found"]
    out, by_fn = [head], {}
    for r in rows:
        if "more" in r:
            continue
        fn = f"{r['function']}()" if r.get("function") else "file scope"
        by_fn.setdefault((fn, Path(r["file"]).name), {}).setdefault(r["name"], []).append(r["line"])
    for (fn, file), calls in by_fn.items():
        out.append(f"  {fn} ({file}): " + "; ".join(f"{name} at line {', '.join(map(str, lines))}" for name, lines in calls.items()))
    if rows and "more" in rows[-1]:
        out.append(f"  ... {rows[-1]['more']} more calls: overwrite_trace.py PROJECT --build B 'REGEX' lists them with their arguments")
    return out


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
    out.append(half_bridge_average.measured_sum_note())
    return out


def lines_for(writes: dict, cands: list[dict], dot: str, where: str = "in the requested lines") -> list[str]:
    groups = [{"writes": writes, "where": where}] if writes else []
    return lines_for_groups(groups, cands, dot)
