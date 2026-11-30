"""C expression text rebuilt from clang's JSON AST: what the COMPILER sees, so macros are already expanded and no source offsets are sliced
(a slice of a macro statement printed "SET(out[4], y) = SET(out[4], y)", 2026-11-27). An object-like macro keeps its name.
A node kind this does not know is printed as <Kind>: visible, never guessed. Standard library only."""
from __future__ import annotations

import re

LITERALS = ("IntegerLiteral", "FloatingLiteral", "CharacterLiteral", "StringLiteral")


def walk(node):
    if isinstance(node, dict):
        yield node
        for child in node.get("inner") or []:
            yield from walk(child)


def macro_name(node: dict, data: bytes) -> str:
    """The object-like macro a whole expression comes from ('' if none)."""
    r = node.get("range") or {}
    b, e = (r.get("begin") or {}).get("expansionLoc"), (r.get("end") or {}).get("expansionLoc")
    if not b or not e or b.get("isMacroArgExpansion") or b.get("offset") != e.get("offset") or b.get("file", "") != e.get("file", ""):
        return ""
    at = b.get("offset", -1)
    m = re.compile(rb"[A-Za-z_]\w*").match(data, at) if 0 <= at < len(data) else None
    if not m or len(m.group()) != b.get("tokLen") or re.compile(rb"\s*\(").match(data, m.end()):
        return ""
    return m.group().decode()


class Unparser:
    """text(node) -> (string, atom). lookup(DeclRefExpr node) may give (replacement, atom) for a name."""

    def __init__(self, data: bytes, lookup=None):
        self.data, self.lookup = data, lookup

    def operand(self, node) -> str:
        """As part of a larger expression: a replaced value that is not one unit gets brackets (source brackets are ParenExpr nodes)."""
        s, atom = self.text(node)
        return s if atom else f"({s})"

    def text(self, node) -> tuple[str, bool]:
        if not isinstance(node, dict) or not node.get("kind"):
            return "", True
        kind, inner = node["kind"], node.get("inner") or []
        if kind in LITERALS + ("ParenExpr", "BinaryOperator", "UnaryOperator", "CStyleCastExpr", "ConstantExpr"):
            name = macro_name(node, self.data)
            if name and not any((n.get("referencedDecl") or {}).get("kind") in ("VarDecl", "ParmVarDecl") for n in walk(node)):
                return name, True
        if kind == "DeclRefExpr":
            if self.lookup:
                found = self.lookup(node)
                if found:
                    return found
            return (node.get("referencedDecl") or {}).get("name") or "<name>", True
        if kind in ("ImplicitCastExpr", "ConstantExpr", "ExprWithCleanups") and inner:
            return self.text(inner[0])
        if kind == "ParenExpr" and inner:
            s, _ = self.text(inner[0])
            return (s if s.startswith("(") and closes_at_end(s) else f"({s})"), True
        if kind in ("IntegerLiteral", "CharacterLiteral", "StringLiteral", "FloatingLiteral"):
            v = str(node.get("value", "?"))
            t = str((node.get("type") or {}).get("qualType", ""))
            if kind == "FloatingLiteral":
                v = f"{float(v):.9g}" if v != "?" else v
                v += ("" if re.search(r"[.einf]", v) else ".0") + ("f" if t == "float" else "")
            elif kind == "IntegerLiteral":
                v += ("U" if t.startswith("unsigned") else "") + ("L" * t.count("long"))
            return v, True
        if kind == "MemberExpr" and inner:
            base, atom = self.text(inner[0])
            name = node.get("name", "")
            if not name:                                              # an unnamed union / struct on the way
                return base, atom
            arrow = bool(node.get("isArrow"))
            if arrow and re.fullmatch(r"&[\w.\[\]]+(->[\w.\[\]]+)*", base):
                base, arrow, atom = base[1:], False, True
            return f"{postfix(base if atom else f'({base})')}{'->' if arrow else '.'}{name}", True
        if kind == "ArraySubscriptExpr" and len(inner) == 2:
            return f"{postfix(self.operand(inner[0]))}[{self.text(inner[1])[0]}]", True
        if kind == "CallExpr" and inner:
            return f"{postfix(self.operand(inner[0]))}({', '.join(self.text(a)[0] for a in inner[1:])})", True
        if kind == "UnaryOperator" and inner:
            op, v = node.get("opcode", "?"), self.operand(inner[0])
            if node.get("isPostfix"):
                return f"{v}{op}", False
            if op == "*" and re.fullmatch(r"\(&[\w.\[\]]+(->[\w.\[\]]+)*\)", v):
                return v[2:-1], True
            if op == "*" and re.fullmatch(r"&[\w.\[\]]+(->[\w.\[\]]+)*", v):
                return v[1:], True
            return f"{op}{v}", op in ("*", "&", "-", "!", "~")
        if kind in ("BinaryOperator", "CompoundAssignOperator") and len(inner) == 2:
            return f"{self.operand(inner[0])} {node.get('opcode', '?')} {self.operand(inner[1])}", False
        if kind == "ConditionalOperator" and len(inner) == 3:
            return f"{self.operand(inner[0])} ? {self.operand(inner[1])} : {self.operand(inner[2])}", False
        if kind == "CStyleCastExpr" and inner:
            return f"({(node.get('type') or {}).get('qualType', '?')}){self.operand(inner[-1])}", True
        if kind == "InitListExpr":
            items = inner or [x for x in node.get("array_filler") or [] if x.get("kind") != "ImplicitValueInitExpr"]
            return "{" + ", ".join(self.text(x)[0] for x in items) + "}", True
        if kind == "ImplicitValueInitExpr":
            return "0", True
        if kind == "PredefinedExpr":
            return "__func__", True
        if kind == "CompoundLiteralExpr" and inner:
            return f"({(node.get('type') or {}).get('qualType', '?')}){self.text(inner[0])[0]}", True
        if kind == "UnaryExprOrTypeTraitExpr":
            arg = (node.get("argType") or {}).get("qualType") or (self.text(inner[0])[0] if inner else "?")
            return f"{node.get('name', 'sizeof')}({arg})", True
        return f"<{kind}>", True


def postfix(base: str) -> str:
    """A cast in front of -> . [] () needs its own brackets: ((T *)p)->x, not (T *)p->x."""
    return f"({base})" if base.startswith("(") and not closes_at_end(base) else base


def closes_at_end(s: str) -> bool:
    depth = 0
    for i, c in enumerate(s):
        depth += {"(": 1, ")": -1}.get(c, 0)
        if depth == 0:
            return i == len(s) - 1
    return False
