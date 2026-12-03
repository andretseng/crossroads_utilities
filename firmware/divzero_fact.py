"""A floating division by a value the function does not test against zero: when that value is 0 the result is +-Inf (or NaN for 0/0), and a
NaN passes every <, >, <=, >= comparison as false, so a later compare-and-clamp does not catch it. Printed with the source read of the
function. Idc_A run 26 (26.02): VdcBus_V = 0 was said to saturate into the duty clamps through oneOverDcBus_invV = 1.0f / VdcBus_V."""
import re

from c_unparse import Unparser

FLOAT = re.compile(r"\b(float|double|float32_t|float64_t)\b")


def kids(n):
    return n.get("inner") or []


def strip(n):
    while n.get("kind") in ("ParenExpr", "ImplicitCastExpr", "CStyleCastExpr") and kids(n):
        n = kids(n)[0]
    return n


def constant(n):
    n = strip(n)
    if n.get("kind") in ("IntegerLiteral", "FloatingLiteral"):
        return True
    if n.get("kind") == "UnaryOperator" and kids(n):
        return constant(kids(n)[0])
    if n.get("kind") == "BinaryOperator":
        return all(constant(k) for k in kids(n))
    return n.get("kind") == "DeclRefExpr" and (n.get("referencedDecl") or {}).get("kind") == "EnumConstantDecl"


def line_at(n, line_of):
    b = (n.get("range") or {}).get("begin") or {}
    off = (b.get("expansionLoc") or b).get("offset")
    return None if off is None else line_of(off)


def divisions(fn, source, line_of):
    """[(line, line, sentence)] for each floating division whose divisor is not a constant and is not named in an enclosing if/?:/while
    condition of the same function."""
    render = Unparser(source.encode("utf-8", errors="surrogateescape"))
    text = lambda n: re.sub(r"\s+", "", render.text(n)[0])
    out, seen = [], set()

    def visit(n, conds):
        k = n.get("kind")
        if k in ("IfStmt", "ConditionalOperator", "WhileStmt") and kids(n):
            cond = text(kids(n)[0])
            for c in kids(n)[1:]:
                visit(c, conds + [cond])
            visit(kids(n)[0], conds)
            return
        if k in ("BinaryOperator", "CompoundAssignOperator") and n.get("opcode") in ("/", "/=") and len(kids(n)) == 2 \
                and FLOAT.search((n.get("type") or {}).get("qualType", "")):
            den = kids(n)[1]
            d = text(strip(den))
            if not constant(den) and not any(d in c for c in conds) and d not in seen:
                seen.add(d)
                at = line_at(n, line_of)
                nan = float("nan")
                out.append((at, at, f"{fn.get('name')}() line {at}: `{text(n)}` divides by `{d}`, which this function does not test before "
                            f"dividing. Floating point (IEEE 754): if `{d}` is 0 the result is +-Inf (numerator not 0) or NaN (0/0), not a large "
                            f"finite number; every <, >, <=, >= with a NaN is false (computed: nan > 1 is {nan > 1}, nan < 1 is {nan < 1}), so a "
                            f"later `v > hi ? hi : v` or `if (v < lo)` clamp lets a NaN through unchanged, and an Inf is clamped only if a "
                            f"comparison against it is written. Whether `{d}` can be 0 is decided where it is written, not here"))
        for c in kids(n):
            visit(c, conds)

    visit(fn, [])
    return out
