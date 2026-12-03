"""A product of two vector lengths (each written as sqrt of a sum of squares in the same function) is an apparent quantity: it carries no
angle between the vectors. Printed with the source read of the function. Idc_A runs 13, 14, 22: 1.5*|Vdq|*|Idq| (powerInvtOut_W) was
called an output power / power-factor product."""
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "firmware"))

from c_unparse import Unparser, walk

SQRT = re.compile(r"^_*sqrt[fl]?(?:_\w+)?$")      # sqrtf, __sqrt, sqrtf_tmu (a device square root behind the sqrtf macro)


def kids(n):
    return n.get("inner") or []


def strip(n):
    while n.get("kind") in ("ParenExpr", "ImplicitCastExpr", "CStyleCastExpr") and kids(n):
        n = kids(n)[0]
    return n


def squares(n, render):
    """[component text] when n is a sum of two or more x*x terms, else None."""
    n = strip(n)
    if n.get("kind") == "BinaryOperator" and n.get("opcode") == "+":
        a, b = squares(kids(n)[0], render), squares(kids(n)[1], render)
        return None if a is None or b is None else a + b
    if n.get("kind") == "BinaryOperator" and n.get("opcode") == "*":
        x, y = (re.sub(r"\s+", "", render.text(strip(k))[0]) for k in kids(n))
        return [x] if x == y else None
    return None


def factors(n, render):
    """[factor text] of a product chain a*b*c (casts and brackets removed)."""
    n = strip(n)
    if n.get("kind") == "BinaryOperator" and n.get("opcode") == "*":
        return factors(kids(n)[0], render) + factors(kids(n)[1], render)
    return [re.sub(r"\s+", "", render.text(n)[0])]


def line_at(n, line_of):
    b = (n.get("range") or {}).get("begin") or {}
    off = (b.get("expansionLoc") or b).get("offset")
    return None if off is None else line_of(off)


def magnitude_products(fn, source, line_of):
    """[(line, last line, sentence)] for each assignment whose right side multiplies two or more values that the same function wrote as
    sqrt(x*x + y*y + ...)."""
    render = Unparser(source.encode("utf-8", errors="surrogateescape"))
    mags, out = {}, []
    for n in walk(fn):
        if n.get("kind") != "BinaryOperator" or n.get("opcode") != "=":
            continue
        left, right = kids(n)
        lhs = re.sub(r"\s+", "", render.text(left)[0])
        r = strip(right)
        if r.get("kind") == "CallExpr":
            callee = strip(kids(r)[0])
            name = (callee.get("referencedDecl") or {}).get("name")
            comps = squares(kids(r)[1], render) if name and SQRT.match(name) and len(kids(r)) == 2 else None
            if comps and len(comps) >= 2:
                mags[lhs] = (line_at(n, line_of), comps)
                continue
        used = [f for f in factors(right, render) if f in mags]
        if len(used) >= 2:
            at = line_at(n, line_of)
            parts = "; ".join(f"`{u}` = sqrt({' + '.join(c + '^2' for c in mags[u][1])}) (line {mags[u][0]})" for u in used)
            v, i = (6.0, 8.0), (-2.0, 4.0)
            s = math.hypot(*v) * math.hypot(*i)
            p = v[0] * i[0] + v[1] * i[1]
            out.append((at, at, f"{fn.get('name')}() line {at}: `{lhs}` multiplies vector lengths: {parts}. A product of lengths is >= 0 and has "
                        f"no angle between the vectors: it is |a|*|b| (an apparent quantity, e.g. apparent power), not the dot product a.b = |a|*|b|*cos(phi) "
                        f"(e.g. real power). Computed: a = (6, 8), b = (-2, 4): |a|*|b| = {s:.4g}, a.b = {p:.4g}. Real and apparent are equal only when "
                        f"the vectors are parallel (phi = 0); the sign of power flow (motoring or regenerating) is not in a product of lengths"))
    return out
