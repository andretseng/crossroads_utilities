"""Which bits a write touches, worked out from the compiler's AST: |=, &= ~, ^=, and (REG & ~MASK) | (value << SHIFT), also through
temporaries (tmp = REG; tmp &= ~M; tmp |= v; REG = tmp). Only constant masks give bit numbers; anything else gives no note, never a guess.
A tree is ('const', value) | ('op', op, a, b) | ('inv', a) | ('leaf', text). Standard library only."""
from __future__ import annotations

import os
import re
import subprocess

from c_unparse import closes_at_end

BINARY = {"|": lambda a, b: a | b, "&": lambda a, b: a & b, "^": lambda a, b: a ^ b, "<<": lambda a, b: a << b if 0 <= b < 64 else None,
          ">>": lambda a, b: a >> b if 0 <= b < 64 else None, "+": lambda a, b: a + b, "-": lambda a, b: a - b, "*": lambda a, b: a * b}


TYPES = {"char": "CHAR", "signed char": "CHAR", "unsigned char": "CHAR", "short": "SHORT", "unsigned short": "SHORT", "int": "INT",
         "unsigned int": "INT", "long": "LONG", "unsigned long": "LONG", "long long": "LONG_LONG", "unsigned long long": "LONG_LONG"}


def sizes(compiler: str, flags: list[str], cwd) -> dict[str, int]:
    """{'CHAR': bits, 'SHORT': bits, ...} as this build's compiler defines them ({} when it does not say). int and char are not the same
    width on every TI core, so nothing is assumed."""
    r = subprocess.run([compiler, *flags, "-dM", "-E", "-x", "c", os.devnull], cwd=str(cwd), capture_output=True, text=True, timeout=120)
    macros = dict(re.findall(r"^#define (__\w+__) (\d+)$", r.stdout, re.M))
    char = int(macros.get("__CHAR_BIT__", 0))
    out = {"CHAR": char} if char else {}
    for name in ("SHORT", "INT", "LONG", "LONG_LONG"):
        if char and f"__SIZEOF_{name}__" in macros:
            out[name] = int(macros[f"__SIZEOF_{name}__"]) * char
    return out


def width(node: dict, known_sizes: dict) -> int | None:
    """Bits of a node's type: the compiler's own underlying type (desugared), None if it is not a plain integer type."""
    t = node.get("type") or {}
    name = re.sub(r"\b(const|volatile)\b", "", str(t.get("desugaredQualType") or t.get("qualType", ""))).strip()
    return known_sizes.get(TYPES.get(name, ""))


def tree(node: dict, text_of, known, ks: dict) -> tuple:
    """known(DeclRefExpr) -> the tree a local holds, or None."""
    kind, inner = node.get("kind"), node.get("inner") or []
    if kind in ("ParenExpr", "ImplicitCastExpr", "ConstantExpr") and inner:
        return tree(inner[0], text_of, known, ks)
    if kind == "CStyleCastExpr" and inner:
        t = tree(inner[-1], text_of, known, ks)
        if t[0] == "const":
            n = width(node, ks)
            return ("const", t[1] & ((1 << n) - 1)) if n else ("leaf", text_of(node))
        return t
    if kind in ("IntegerLiteral", "CharacterLiteral"):
        try:
            return ("const", int(node.get("value")))
        except (TypeError, ValueError):
            return ("leaf", text_of(node))
    if kind == "DeclRefExpr":
        t = known(node)
        return t if t else ("leaf", text_of(node))
    if kind == "UnaryOperator" and node.get("opcode") == "~" and inner:
        t = tree(inner[0], text_of, known, ks)
        n = width(node, ks)
        if t[0] == "const" and n:
            return ("const", ~t[1] & ((1 << n) - 1))
        return ("inv", t)
    if kind == "BinaryOperator" and node.get("opcode") in BINARY and len(inner) == 2:
        return join(node["opcode"], tree(inner[0], text_of, known, ks), tree(inner[1], text_of, known, ks))
    return ("leaf", text_of(node))


def join(op: str, a: tuple, b: tuple) -> tuple:
    if a[0] == b[0] == "const":
        v = BINARY[op](a[1], b[1])
        if v is not None:
            return ("const", v & 0xFFFFFFFFFFFFFFFF)
    return ("op", op, a, b)


def bits(mask: int) -> str:
    """'bits 9:7, 3 (mask 0x388)'"""
    runs, i = [], 0
    while mask >> i:
        if mask >> i & 1:
            j = i
            while mask >> (j + 1) & 1:
                j += 1
            runs.append(f"{j}:{i}" if j > i else str(i))
            i = j
        i += 1
    one = len(runs) == 1 and ":" not in runs[0]
    return f"bit{'' if one else 's'} {', '.join(reversed(runs))} (mask 0x{mask:X})" if runs else "no bits (mask 0)"


def chain(t: tuple, op: str) -> list[tuple]:
    return chain(t[2], op) + chain(t[3], op) if t[0] == "op" and t[1] == op else [t]


def possible(t: tuple) -> int | None:
    """The bits a value can have at most (None: not limited by anything constant)."""
    if t[0] == "const":
        return t[1]
    if t[0] == "op":
        a, b = possible(t[2]), possible(t[3])
        if t[1] == "&":
            return a & b if a is not None and b is not None else a if b is None else b
        if t[1] in ("|", "^"):
            return a | b if a is not None and b is not None else None
        if t[1] in ("<<", ">>") and a is not None and t[3][0] == "const":
            return BINARY[t[1]](a, t[3][1])
    return None


def show(t: tuple) -> str:
    if t[0] == "const":
        return f"0x{t[1]:X}"
    if t[0] == "leaf":
        return t[1]
    if t[0] == "inv":
        return f"~{show(t[1])}"
    return f"({show(t[2])} {t[1]} {show(t[3])})"


def note(op: str, target: str, value: tuple, size: int | None) -> str:
    """What the write `target op value` does to the bits ('' when that is not a constant-mask operation)."""
    full = (1 << size) - 1 if size else None
    if op == "|=" and value[0] != "const":
        return f"sets the bits that are 1 in {show(value)}; other bits unchanged"
    if op == "&=" and value[0] == "inv" and value[1][0] != "const":
        return f"clears the bits that are 1 in {show(value[1])}; other bits unchanged"
    if op in ("|=", "^=") and value[0] == "const" and value[1] >= 0:
        return f"{'sets' if op == '|=' else 'toggles'} {bits(value[1] if full is None else value[1] & full)}; other bits unchanged"
    if full is None:                                             # the width of the target is unknown: "cleared" bits cannot be counted
        return ""
    if op == "&=" and value[0] == "const":
        return f"clears {bits(~value[1] & full)}; other bits unchanged"
    if op == "&=":
        return f"keeps only the bits that are 1 in {show(value)}; all other bits become 0"
    if op != "=":
        return ""
    is_old = lambda t: t[0] == "leaf" and same(t[1], target)
    parts = chain(value, "|")
    old = [p for p in parts if is_old(p) or (p[0] == "op" and p[1] == "&" and any(is_old(x) for x in chain(p, "&")))]
    if not old:                                                   # a register written from fields only
        limits = [possible(p) for p in parts]
        if all(x is not None for x in limits) and any(p[0] == "op" for p in parts):
            union = 0
            for x in limits:
                union |= x
            return f"writes the whole value without reading it: only {bits(union & full)} can be 1, every other bit becomes 0"
        return ""
    if len(old) != 1:
        return ""
    new = [p for p in parts if p is not old[0]]
    if is_old(old[0]):
        if new and all(p[0] == "const" for p in new):
            m = 0
            for p in new:
                m |= p[1]
            return f"sets {bits(m & full)}; other bits unchanged"
        return f"sets the bits that are 1 in {' | '.join(map(show, new))}; other bits unchanged" if new else ""
    masks = [x for x in chain(old[0], "&") if not is_old(x)]
    if not new and len(masks) == 1 and masks[0][0] == "inv" and masks[0][1][0] != "const":
        return f"clears the bits that are 1 in {show(masks[0][1])}; other bits unchanged"
    if len(masks) == 1 and masks[0][0] == "inv" and masks[0][1][0] != "const":
        return (f"read-modify-write: clears the bits that are 1 in {show(masks[0][1])}, then ORs in {' | '.join(map(show, new))}; other bits keep their "
                "old value (whether the ORed value stays inside those bits is not checked: the mask is not a constant)")
    if not masks or any(x[0] != "const" for x in masks):
        return ""
    keep = full
    for x in masks:
        keep &= x[1]
    cleared = ~keep & full
    if not new:
        return f"clears {bits(cleared)}; other bits unchanged"
    pieces, outside = [], False
    for p in new:
        m = possible(p)
        pieces.append(show(p))
        if m is None or m & keep:
            outside = True
    text = f"read-modify-write: clears {bits(cleared)}, then ORs in {' | '.join(pieces)}; other bits keep their old value"
    if outside:
        text += f" EXCEPT where the ORed value reaches outside the cleared bits (it is not limited to them by a constant mask here)"
    return text


def same(a: str, b: str) -> bool:
    """The same storage: a target and a value read, also *(volatile uint16_t *)((uintptr_t)X) against HW_RD_REG16[_RAW](X) (AM2x hw_types.h)."""
    def strip(s):
        s = re.sub(r"\s+", "", s)
        s = re.sub(r"\((?:const|volatile)*(?:unsigned)?(?:u?int\d+_t|uintptr_t|int|long|short|char)\)", "", s)
        s = unwrap(s)
        m = re.fullmatch(r"\*(?:\((?:const|volatile)*u?int(\d+)_t\*\))(.+)", s)
        if m:
            return f"REG{m.group(1)}[{unwrap(m.group(2)).replace('(', '').replace(')', '')}]"
        m = re.fullmatch(r"HW_RD_REG(\d+)(?:_RAW)?(\(.+\))", s)
        if m:
            return f"REG{m.group(1)}[{unwrap(m.group(2)).replace('(', '').replace(')', '')}]"
        return s

    def unwrap(s):
        while s.startswith("(") and closes_at_end(s):
            s = s[1:-1]
        return s
    return strip(a) == strip(b)
