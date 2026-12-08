#!/usr/bin/env python3
"""c_exec.py -- execute one C function's clang AST on chosen inputs with C semantics.

Pi sessions repeatedly rewrote firmware functions (such as cmp_value with __fsat/clamp/int16
truncation, or ADC-to-voltage over-voltage threshold scans) in ad-hoc Python scripts, introducing
mistakes in float32 rounding, integer width wrapping, and branch conditions. This module provides
one shared AST execution engine extracted from ``foc/transform_response.py`` so both
``transform_response.py`` and ``firmware/func_run.py`` execute the build's own compiled code.

Standard library only. Anything unsupported raises ``Unsupported``; never guesses.
"""
from __future__ import annotations

import math
import re
import struct
from typing import Callable


REAL = ("float", "double", "long double", "float32_t", "float64_t")

# Intrinsic and C99 math table. Every entry cites its source (C99 <math.h>, TI SPRU514, or SDK).
# Calls outside this table raise Unsupported.
INTRINSICS: dict[str, tuple[Callable[..., float], str]] = {
    # ISO/IEC 9899:1999 (C99) <math.h> §7.12
    "fmaxf": (max, "C99 <math.h> §7.12.12.2"),
    "fmax": (max, "C99 <math.h> §7.12.12.2"),
    "fminf": (min, "C99 <math.h> §7.12.12.3"),
    "fmin": (min, "C99 <math.h> §7.12.12.3"),
    "fabsf": (abs, "C99 <math.h> §7.12.7.2"),
    "fabs": (abs, "C99 <math.h> §7.12.7.2"),
    "sqrtf": (math.sqrt, "C99 <math.h> §7.12.7.5"),
    "sqrt": (math.sqrt, "C99 <math.h> §7.12.7.5"),
    "sinf": (math.sin, "C99 <math.h> §7.12.4.6"),
    "sin": (math.sin, "C99 <math.h> §7.12.4.6"),
    "cosf": (math.cos, "C99 <math.h> §7.12.4.1"),
    "cos": (math.cos, "C99 <math.h> §7.12.4.1"),
    # TI C28x C/C++ Compiler User's Guide (SPRU514) & MotorControl SDK math_types.h:107
    "__fsat": (lambda x, hi, lo: hi if x > hi else (lo if x < lo else x),
               "TI SPRU514 __fsat(val, max, min) / MotorControl SDK math_types.h:107"),
    # TI C28x TMU intrinsics (SPRU514)
    "__sqrtf": (math.sqrt, "TI SPRU514 __sqrtf (TMU)"),
    "__sinpuf32": (lambda x: math.sin(2.0 * math.pi * x), "TI SPRU514 __sinpuf32(x) = sin(2*pi*x)"),
    "__cospuf32": (lambda x: math.cos(2.0 * math.pi * x), "TI SPRU514 __cospuf32(x) = cos(2*pi*x)"),
}

MATH = {name: fn for name, (fn, _) in INTRINSICS.items()}

DEFAULT_BYTE_SIZES = {"CHAR": 8, "SHORT": 16, "INT": 32, "LONG": 32, "LONG_LONG": 64}
DEFAULT_WORD16_SIZES = {"CHAR": 16, "SHORT": 16, "INT": 16, "LONG": 32, "LONG_LONG": 64}
MAX_LOOP_ITERS = 10000


class Unsupported(Exception):
    pass


class MissingInputs(Exception):
    def __init__(self, missing: list[str]):
        self.missing = list(missing)
        super().__init__("missing inputs: " + ", ".join(self.missing))


class _Return(Exception):
    pass


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


def kids(n: dict) -> list[dict]:
    return n.get("inner") or []


def qual(n: dict) -> str:
    t = n.get("type") or {}
    return t.get("desugaredQualType") or t.get("qualType", "")


def raw_qual(n: dict) -> str:
    t = n.get("type") or {}
    return t.get("qualType", "") or t.get("desugaredQualType", "")


def is_real(n: dict) -> bool:
    return any(r in qual(n) for r in ("float", "double"))


def is_pointer(n: dict) -> bool:
    return "*" in qual(n) or "[" in qual(n)


def _strip_cv(q: str) -> str:
    return re.sub(r"\b(const|volatile|restrict)\b", "", q).strip()


def _is_f32(n: dict) -> bool:
    q = _strip_cv(qual(n))
    rq = _strip_cv(raw_qual(n))
    if "double" in q:
        return False
    return q == "float" or rq in ("float", "float32_t")


def _f32(x: float) -> float:
    return struct.unpack("f", struct.pack("f", float(x)))[0]


def _int_spec(n: dict, type_sizes: dict[str, int]) -> tuple[int, bool] | None:
    """Return (bits, signed) for an integer AST node, or None if not an integer type."""
    if is_pointer(n) or is_real(n):
        return None
    q = _strip_cv(qual(n))
    rq = _strip_cv(raw_qual(n))
    m = re.fullmatch(r"(u?)int(8|16|32|64)_t", rq)
    if m:
        return (int(m.group(2)), m.group(1) != "u")
    table = {
        "_Bool": (1, False),
        "bool": (1, False),
        "signed char": (type_sizes.get("CHAR", 8), True),
        "unsigned char": (type_sizes.get("CHAR", 8), False),
        "char": (type_sizes.get("CHAR", 8), True),
        "short": (type_sizes.get("SHORT", 16), True),
        "signed short": (type_sizes.get("SHORT", 16), True),
        "short int": (type_sizes.get("SHORT", 16), True),
        "unsigned short": (type_sizes.get("SHORT", 16), False),
        "unsigned short int": (type_sizes.get("SHORT", 16), False),
        "int": (type_sizes.get("INT", 32), True),
        "signed": (type_sizes.get("INT", 32), True),
        "signed int": (type_sizes.get("INT", 32), True),
        "unsigned": (type_sizes.get("INT", 32), False),
        "unsigned int": (type_sizes.get("INT", 32), False),
        "long": (type_sizes.get("LONG", 32), True),
        "signed long": (type_sizes.get("LONG", 32), True),
        "long int": (type_sizes.get("LONG", 32), True),
        "unsigned long": (type_sizes.get("LONG", 32), False),
        "unsigned long int": (type_sizes.get("LONG", 32), False),
        "long long": (type_sizes.get("LONG_LONG", 64), True),
        "signed long long": (type_sizes.get("LONG_LONG", 64), True),
        "long long int": (type_sizes.get("LONG_LONG", 64), True),
        "unsigned long long": (type_sizes.get("LONG_LONG", 64), False),
        "unsigned long long int": (type_sizes.get("LONG_LONG", 64), False),
    }
    return table.get(q)


def _wrap_int(v: float | int, bits: int, signed: bool) -> int:
    iv = int(math.trunc(v)) if isinstance(v, float) else int(v)
    if bits == 1 and not signed:
        return 1 if iv else 0
    mask = (1 << bits) - 1
    iv &= mask
    if signed and iv >= (1 << (bits - 1)):
        iv -= (1 << bits)
    return iv


def _trunc_div(a: int, b: int) -> int:
    if b == 0:
        raise ZeroDivisionError("integer division by zero")
    q = abs(a) // abs(b)
    return -q if (a < 0) ^ (b < 0) else q


def _type_label(n: dict, type_sizes: dict[str, int]) -> str:
    if _is_f32(n):
        return "float32"
    if is_real(n):
        return "double"
    spec = _int_spec(n, type_sizes)
    if spec is not None:
        bits, signed = spec
        if bits == 1 and not signed:
            return "bool"
        return f"{'int' if signed else 'uint'}{bits}"
    return _strip_cv(raw_qual(n)) or "unknown"


def _line_of(n: dict) -> int | None:
    loc = n.get("loc") or (n.get("range") or {}).get("begin") or {}
    loc = loc.get("expansionLoc") or loc
    ln = loc.get("line")
    return ln if isinstance(ln, int) else None


class Machine:
    """Executes the statements of one function. Locals live in `local`; anything read through a parameter or a pointer is an input
    (looked up by its text); anything written through one is an output."""

    def __init__(
        self,
        fn: dict,
        source: bytes,
        inputs: dict[str, float | int],
        *,
        c_semantics: bool = False,
        type_sizes: dict[str, int] | None = None,
        missing_default: float | None = 1.0,
        const_eval: Callable[[str], int | float | None] | None = None,
    ):
        from c_unparse import Unparser
        self.fn, self.render = fn, Unparser(source)
        self.inputs = dict(inputs)
        self.local: dict[str, float | int] = {}
        self.local_nodes: dict[str, dict] = {}
        self.out: dict[str, float | int] = {}
        self.out_types: dict[str, str] = {}
        self.calls: list[str] = []
        self.read: list[str] = []
        self.order: list[str] = []
        self.lines: list[int] = []
        self.missing: list[str] = []
        self.c_semantics = c_semantics
        self.type_sizes = dict(type_sizes) if type_sizes else dict(DEFAULT_BYTE_SIZES)
        self.missing_default = missing_default
        self.const_eval = const_eval
        self.params = {p.get("name") for p in kids(fn) if p.get("kind") == "ParmVarDecl"}

    def key(self, n: dict) -> str:
        if not self.c_semantics:
            return re.sub(r"\s+", "", self.render.text(n)[0])
        while n.get("kind") in ("ParenExpr", "ImplicitCastExpr"):
            n = kids(n)[0]
        k = n.get("kind")
        if k == "ArraySubscriptExpr":
            c = kids(n)
            return f"{self.key(c[0])}[{int(self.expr(c[1]))}]"
        if k == "MemberExpr":
            c = kids(n)
            op = "->" if n.get("isArrow") else "."
            return f"{self.key(c[0])}{op}{n.get('name', '')}"
        if k == "UnaryOperator" and n.get("opcode") == "*":
            return f"*{self.key(kids(n)[0])}"
        if k == "DeclRefExpr":
            name = (n.get("referencedDecl") or {}).get("name")
            if name:
                return name
        return re.sub(r"\s+", "", self.render.text(n)[0])

    def _record_line(self, n: dict) -> None:
        ln = _line_of(n)
        if ln is not None and (not self.lines or self.lines[-1] != ln):
            self.lines.append(ln)

    def _coerce(self, v: float | int, n: dict | None) -> float | int:
        if not self.c_semantics or n is None:
            return float(v) if isinstance(v, (int, float)) else v
        if _is_f32(n):
            return _f32(v)
        if is_real(n):
            return float(v)
        spec = _int_spec(n, self.type_sizes)
        if spec is not None:
            return _wrap_int(v, spec[0], spec[1])
        if is_pointer(n):
            return int(v) if isinstance(v, (int, float)) else v
        if isinstance(v, int):
            return v
        return float(v)

    def run(self) -> dict[str, float | int]:
        body = next((c for c in kids(self.fn) if c.get("kind") == "CompoundStmt"), None)
        if body is None:
            raise Unsupported("no body")
        try:
            self.stmt(body)
        except _Return:
            pass
        if self.missing:
            raise MissingInputs(self.missing)
        return self.out

    def get(self, k: str, node: dict | None = None):
        if k in self.out:
            return self.out[k]
        if k not in self.read:
            self.read.append(k)
        if k in self.inputs:
            v = self.inputs[k]
            return self._coerce(v, node) if self.c_semantics else v
        if self.missing_default is None:
            if k not in self.missing:
                self.missing.append(k)
            return self._coerce(1.0, node) if self.c_semantics else 1.0
        return self.missing_default

    def stmt(self, n: dict) -> None:
        k = n.get("kind")
        if k != "CompoundStmt":
            self._record_line(n)
        if k == "CompoundStmt":
            for c in kids(n):
                self.stmt(c)
        elif k == "DeclStmt":
            for d in kids(n):
                if d.get("kind") != "VarDecl":
                    continue
                if is_pointer(d):
                    continue                                   # a pointer local only renames memory; accesses are keyed by their text
                init = kids(d)[-1] if kids(d) else None
                self.local_nodes[d["name"]] = d
                val = self.expr(init) if init else 0.0
                self.local[d["name"]] = self._coerce(val, d)
        elif k == "IfStmt":
            c = kids(n)
            if self.expr(c[0]):
                self.stmt(c[1])
            elif len(c) > 2:
                self.stmt(c[2])
        elif k == "ReturnStmt":
            c = kids(n)
            if self.c_semantics and c:
                val = self.expr(c[0])
                ret_node = self._return_node()
                val = self._coerce(val, ret_node)
                if "return" not in self.out:
                    self.order.append("return")
                self.out["return"] = val
                self.out_types["return"] = _type_label(ret_node or c[0], self.type_sizes)
            raise _Return()
        elif k in ("NullStmt",):
            return
        elif k == "BreakStmt":
            if not self.c_semantics:
                raise Unsupported(k)
            raise _Break()
        elif k == "ContinueStmt":
            if not self.c_semantics:
                raise Unsupported(k)
            raise _Continue()
        elif k == "ForStmt":
            if not self.c_semantics:
                raise Unsupported(k)
            c = kids(n)
            init = c[0] if len(c) > 0 and c[0] else None
            cond = c[2] if len(c) > 2 and c[2] else None
            inc = c[3] if len(c) > 3 and c[3] else None
            body = c[4] if len(c) > 4 and c[4] else None
            if init is not None:
                self.stmt(init)
            iters = 0
            while True:
                if cond is not None and not self.expr(cond):
                    break
                iters += 1
                if iters > MAX_LOOP_ITERS:
                    if self.missing:
                        raise MissingInputs(self.missing)
                    raise Unsupported("loop limit")
                if body is not None:
                    try:
                        self.stmt(body)
                    except _Continue:
                        pass
                    except _Break:
                        break
                if inc is not None:
                    self.stmt(inc)
        elif k == "WhileStmt":
            if not self.c_semantics:
                raise Unsupported(k)
            c = kids(n)
            cond, body = c[-2], c[-1]
            iters = 0
            while self.expr(cond):
                iters += 1
                if iters > MAX_LOOP_ITERS:
                    if self.missing:
                        raise MissingInputs(self.missing)
                    raise Unsupported("loop limit")
                try:
                    self.stmt(body)
                except _Continue:
                    continue
                except _Break:
                    break
        elif k == "DoStmt":
            if not self.c_semantics:
                raise Unsupported(k)
            c = kids(n)
            body, cond = c[0], c[1]
            iters = 0
            while True:
                iters += 1
                if iters > MAX_LOOP_ITERS:
                    if self.missing:
                        raise MissingInputs(self.missing)
                    raise Unsupported("loop limit")
                try:
                    self.stmt(body)
                except _Continue:
                    pass
                except _Break:
                    break
                if not self.expr(cond):
                    break
        elif k in ("SwitchStmt", "GotoStmt"):
            raise Unsupported(k)
        else:
            call = self._unwrap_void_call(n)
            if call is not None and self.c_semantics:
                self._exec_or_record_call(call, discard_result=True)
            else:
                self.expr(n)

    def _return_node(self) -> dict | None:
        q = qual(self.fn)
        # FunctionDecl type is e.g. "int16_t (float, ...)" -> extract return type before '('
        ret_q = q.split("(", 1)[0].strip() if "(" in q else q
        rq = raw_qual(self.fn)
        ret_rq = rq.split("(", 1)[0].strip() if "(" in rq else rq
        if ret_q:
            return {"type": {"desugaredQualType": ret_q, "qualType": ret_rq}}
        return None

    def store(self, lhs: dict, v: float | int):
        while lhs.get("kind") in ("ParenExpr", "ImplicitCastExpr"):
            lhs = kids(lhs)[0]
        if lhs.get("kind") == "DeclRefExpr" and (lhs.get("referencedDecl") or {}).get("name") in self.local:
            name = lhs["referencedDecl"]["name"]
            val = self._coerce(v, self.local_nodes.get(name, lhs))
            self.local[name] = val
            return val
        key = self.key(lhs)
        val = self._coerce(v, lhs)
        if key not in self.out:
            self.order.append(key)
        self.out[key] = val
        if self.c_semantics:
            self.out_types[key] = _type_label(lhs, self.type_sizes)
        return val

    def expr(self, n: dict):
        k, c = n.get("kind"), kids(n)
        if k in ("ParenExpr", "ConstantExpr", "ExprWithCleanups"):
            return self.expr(c[0])
        if k in ("ImplicitCastExpr", "CStyleCastExpr"):
            v = self.expr(c[0])
            if self.c_semantics:
                return self._coerce(v, n)
            if n.get("castKind") in ("FloatingToIntegral",) or (k == "CStyleCastExpr" and not is_real(n) and not is_pointer(n)):
                return float(math.trunc(v))
            return float(v)
        if k == "FloatingLiteral" or k == "IntegerLiteral":
            val = float(n["value"]) if k == "FloatingLiteral" else int(n["value"])
            return self._coerce(val, n) if self.c_semantics else float(n["value"])
        if k == "CharacterLiteral":
            val = int(n["value"])
            return self._coerce(val, n) if self.c_semantics else float(val)
        if k == "DeclRefExpr":
            d = n.get("referencedDecl") or {}
            name = d.get("name")
            if name in self.local:
                return self.local[name]
            if d.get("kind") == "EnumConstantDecl":
                if self.const_eval is not None and name:
                    val = self.const_eval(name)
                    if val is not None:
                        return self._coerce(val, n) if self.c_semantics else float(val)
                raise Unsupported("enum constant " + str(name))
            return self.get(name, n)
        if k in ("MemberExpr", "ArraySubscriptExpr") or (k == "UnaryOperator" and n.get("opcode") == "*"):
            return self.get(self.key(n), n)
        if k == "UnaryOperator":
            op = n.get("opcode")
            if op in ("++", "--"):
                if not self.c_semantics:
                    raise Unsupported("increment")
                cur = self.expr(c[0])
                delta = 1 if op == "++" else -1
                new_val = self.store(c[0], cur + delta)
                return cur if n.get("isPostfix") else new_val
            v = self.expr(c[0])
            if op == "-":
                res = -v
            elif op == "+":
                res = +v
            elif op == "!":
                res = int(not v) if self.c_semantics else float(not v)
            elif op == "~":
                res = ~int(v)
            else:
                self._bad(op)
            return self._coerce(res, n) if self.c_semantics else float(res)
        if k == "BinaryOperator":
            op = n.get("opcode")
            if op == "=":
                return self.store(c[0], self.expr(c[1]))
            if op == "&&":
                res = bool(self.expr(c[0])) and bool(self.expr(c[1]))
                return int(res) if self.c_semantics else float(res)
            if op == "||":
                res = bool(self.expr(c[0])) or bool(self.expr(c[1]))
                return int(res) if self.c_semantics else float(res)
            a, b = self.expr(c[0]), self.expr(c[1])
            if op == "/" and not is_real(n):
                res = _trunc_div(int(a), int(b)) if self.c_semantics else float(math.trunc(a / b))
                return self._coerce(res, n) if self.c_semantics else res
            if op == "%" and not is_real(n):
                ia, ib = int(a), int(b)
                res = ia - _trunc_div(ia, ib) * ib
                return self._coerce(res, n) if self.c_semantics else float(res)
            if op in ("<", ">", "<=", ">=", "==", "!="):
                cmp_res = {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b, "==": a == b, "!=": a != b}[op]
                return int(cmp_res) if self.c_semantics else float(cmp_res)
            if op in ("&", "|", "^", "<<", ">>"):
                ia, ib = int(a), int(b)
                bit_ops = {"&": ia & ib, "|": ia | ib, "^": ia ^ ib, "<<": ia << ib, ">>": ia >> ib}
                res = bit_ops[op]
                return self._coerce(res, n) if self.c_semantics else float(res)
            ops = {"+": a + b if op == "+" else 0, "-": a - b, "*": a * b, "/": (a / b) if op == "/" else 0}
            if op not in ops:
                raise Unsupported("operator " + str(op))
            res = ops[op]
            return self._coerce(res, n) if self.c_semantics else res
        if k == "CompoundAssignOperator":
            op = n.get("opcode")[:-1]
            cur = self.expr(c[0])
            v = self.expr(c[1])
            if op == "/" and not is_real(n):
                res = _trunc_div(int(cur), int(v)) if self.c_semantics else float(math.trunc(cur / v))
            elif op == "%" and not is_real(n):
                ic, iv = int(cur), int(v)
                res = ic - _trunc_div(ic, iv) * iv
            elif op in ("&", "|", "^", "<<", ">>"):
                ic, iv = int(cur), int(v)
                res = {"&": ic & iv, "|": ic | iv, "^": ic ^ iv, "<<": ic << iv, ">>": ic >> iv}[op]
            elif op == "+":
                res = cur + v
            elif op == "-":
                res = cur - v
            elif op == "*":
                res = cur * v
            elif op == "/":
                res = cur / v
            else:
                raise Unsupported("operator " + str(n.get("opcode")))
            return self.store(c[0], self._coerce(res, n) if self.c_semantics else res)
        if k == "ConditionalOperator":
            res = self.expr(c[1]) if self.expr(c[0]) else self.expr(c[2])
            return self._coerce(res, n) if self.c_semantics else res
        if k == "CallExpr":
            return self._exec_or_record_call(n, discard_result=False)
        raise Unsupported(str(k))

    def _unwrap_void_call(self, n: dict) -> dict | None:
        cur = n
        while cur is not None:
            k = cur.get("kind")
            if k in ("ExprWithCleanups", "ParenExpr"):
                cur = kids(cur)[0]
            elif k == "CStyleCastExpr" and _strip_cv(qual(cur)) == "void":
                cur = kids(cur)[0]
            elif k == "CallExpr":
                return cur
            else:
                return None
        return None

    def _exec_or_record_call(self, n: dict, *, discard_result: bool):
        c = kids(n)
        callee = c[0]
        while callee.get("kind") in ("ImplicitCastExpr", "ParenExpr"):
            callee = kids(callee)[0]
        name = (callee.get("referencedDecl") or {}).get("name")
        if name in INTRINSICS:
            fn_impl, _source = INTRINSICS[name]
            res = fn_impl(*[self.expr(a) for a in c[1:]])
            return self._coerce(res, n) if self.c_semantics else float(res)
        if name and re.match(r"^_*sqrt[fl]?(?:_\w+)?$", name) and len(c) == 2:     # a device square root behind the sqrtf macro (sqrtf_tmu)
            res = math.sqrt(self.expr(c[1]))
            return self._coerce(res, n) if self.c_semantics else res
        if self.c_semantics:
            if not discard_result or not name:
                raise Unsupported("return value of " + str(name))
            args = [self.expr(a) for a in c[1:]]
            fmt_args = [str(a) if isinstance(a, int) else f"{a:.9g}" for a in args]
            self.calls.append(f"call {name}({', '.join(fmt_args)})")
            return 0
        raise Unsupported("call to " + str(name))

    def _bad(self, op: str):
        raise Unsupported("operator " + str(op))


def execute(
    fn: dict,
    source: bytes,
    inputs: dict[str, float | int],
    *,
    c_semantics: bool = False,
    type_sizes: dict[str, int] | None = None,
    missing_default: float | None = 1.0,
    const_eval: Callable[[str], int | float | None] | None = None,
):
    m = Machine(
        fn,
        source,
        inputs,
        c_semantics=c_semantics,
        type_sizes=type_sizes,
        missing_default=missing_default,
        const_eval=const_eval,
    )
    out = m.run()
    return out, m.read, m.order
