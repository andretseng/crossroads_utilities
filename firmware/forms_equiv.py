#!/usr/bin/env python3
"""forms_equiv.py: equivalent forms of the expressions func_formulas.py prints in one call (2026-12-04).

Why (voltage reconstruction run, session 2026-12-03T13-00-41): the model saw beta = (Va + 2*Vb)/sqrt(3) in one function and
(Vb - Vc)/sqrt(3) in another, and wrote that the two use different sign conventions. With Va + Vb + Vc = 0 they are the same value.
The model did that algebra in its final text and got it wrong; this module does it by evaluation.

What it states, from the expressions as printed (locals written out, macros evaluated by the build compiler):
  - ZERO-SUM: three expressions over the same inputs whose sum is 0 for every input value (checked at random input values);
  - EQUIVALENT FORM: an expression over those inputs rewritten with two of the three, one line per pair, so a form seen in
    another function can be matched by reading, not by algebra;
  - SAME VALUE: expressions that are equal for every input value.
Only + - * / of numbers, macros and plain variable paths (a->b.c[0]); any other expression is left out. Standard library only."""
from __future__ import annotations

import itertools
import random
import re

LEAF = re.compile(r"[A-Za-z_]\w*(?:(?:->|\.)[A-Za-z_]\w*|\[\d+\])*")
NUM = re.compile(r"\d+\.?\d*(?:[eE][-+]?\d+)?[fFuUlL]*")
MACRO = re.compile(r"[A-Z][A-Z0-9_]*")


def _parse(expr: str, locals_: dict[str, str], depth: int = 0):
    """(python text with leaves as v['name'], set of leaf names, set of macro names) or None if the expression is not + - * / of names and numbers."""
    out, leaves, macros, i = [], set(), set(), 0
    while i < len(expr):
        c = expr[i]
        if c.isspace():
            i += 1; continue
        if c in "+-*/()":
            out.append(c); i += 1; continue
        m = NUM.match(expr, i)
        if m and (i == 0 or not (expr[i - 1].isalnum() or expr[i - 1] == "_")):
            out.append(re.sub(r"[fFuUlL]+$", "", m.group(0))); i = m.end(); continue
        m = LEAF.match(expr, i)
        if not m:
            return None
        name = m.group(0); i = m.end()
        if expr[i:i + 1] == "(":                                   # a call
            return None
        if name in locals_ and depth < 5:
            sub = _parse(locals_[name], locals_, depth + 1)
            if sub is None:
                return None
            out.append(f"({sub[0]})"); leaves |= sub[1]; macros |= sub[2]
        elif MACRO.fullmatch(name):
            macros.add(name); out.append(f"m[{name!r}]")
        else:
            leaves.add(name); out.append(f"v[{name!r}]")
    if re.search(r"\(\s*\)", "".join(out)):
        return None
    return "".join(out), leaves, macros


def analyse(rows: list[dict], macro_values: dict[str, float], seed: int = 7) -> list[str]:
    """rows: {"label", "expr", "local": name or None, "scope"}; locals are substituted within the same scope. Returns sentences."""
    by_scope: dict[str, dict[str, str]] = {}
    for r in rows:
        if r.get("local"):
            by_scope.setdefault(r["scope"], {})
            by_scope[r["scope"]][r["local"]] = None if r["local"] in by_scope[r["scope"]] else r["expr"]   # set twice -> not substituted
    exprs = []
    for r in rows:
        if r.get("local"):
            continue
        p = _parse(r["expr"], {k: v for k, v in by_scope.get(r["scope"], {}).items() if v})
        if p is None or not p[1] or not p[2] <= set(macro_values):
            continue
        try:
            code = compile(p[0], "<expr>", "eval")
        except SyntaxError:                                      # a cast such as (uint32_t)x
            continue
        exprs.append({"label": r["label"], "code": code, "leaves": p[1]})
    if not exprs:
        return []
    rnd = random.Random(seed)
    names = sorted(set().union(*(e["leaves"] for e in exprs)))
    samples = [{n: rnd.uniform(-2, 2) for n in names} for _ in range(6)]
    for e in exprs:
        try:
            e["vals"] = [float(eval(e["code"], {}, {"v": s, "m": macro_values})) for s in samples]
        except ZeroDivisionError:
            e["vals"] = None
    exprs = [e for e in exprs if e["vals"] and max(abs(x) for x in e["vals"]) > 1e-9]
    tol = lambda a, b: abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))
    out, groups = [], []                                         # groups of expressions with the same value
    for e in exprs:
        g = next((g for g in groups if all(tol(a, b) for a, b in zip(g[0]["vals"], e["vals"]))), None)
        (g.append(e) if g else groups.append([e]))
    for g in groups:
        if len(g) > 1:
            out.append("SAME VALUE for every input value: " + " = ".join(x["label"] for x in g))
    reps = [g[0] for g in groups]
    triples = []
    for a, b, c in itertools.combinations(reps, 3):
        if a["leaves"] == b["leaves"] == c["leaves"] and all(tol(x + y + z, 0) for x, y, z in zip(a["vals"], b["vals"], c["vals"])):
            triples.append((a, b, c))
            out.append(f"ZERO-SUM for every input value: {a['label']} + {b['label']} + {c['label']} = 0")
    for t in triples:
        for e in reps:
            if any(e is x for x in t) or not e["leaves"] <= t[0]["leaves"]:
                continue
            forms = []
            for p, q in itertools.combinations(t, 2):
                (x1, x2), (y1, y2), (z1, z2) = (p["vals"][:2], q["vals"][:2], e["vals"][:2])
                det = x1 * y2 - x2 * y1
                if abs(det) < 1e-12:
                    continue
                a = (z1 * y2 - z2 * y1) / det; b = (x1 * z2 - x2 * z1) / det
                if all(tol(a * u + b * w, z) for u, w, z in zip(p["vals"], q["vals"], e["vals"])):
                    forms.append(f"{a:+.6g}*{p['label']} {b:+.6g}*{q['label']}")
            if forms:
                out.append(f"EQUIVALENT FORM (uses the ZERO-SUM above): {e['label']} = " + "  =  ".join(forms))
    return out
