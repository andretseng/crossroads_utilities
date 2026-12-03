#!/usr/bin/env python3
"""Run one C function's own code (its clang AST, as this build compiles it) on chosen inputs and print what it does to a balanced
three-phase set or a rotating two-axis vector: output peaks and the angles where they occur, the common-mode (VCOM) part of three outputs,
the output sum, the vector-length ratio, the rotation angle, the inner-product (power) factor, and whether the outputs stay linear in
amplitude. The numbers come from executing the code, not from the function's name; every line says which inputs were set.
Idc_A runs 1-17 (2026-12-02/03): SVPWM ranges (0.5, 0.75, 74 %), Clarke/Park scale and power factors were written from memory and wrong.

  transform_response.py PROJECT --build B FILE FUNCTION [--abc X,Y,Z] [--ab X,Y] [--angle COS,SIN] [--set NAME=VALUE ...]

Inputs are named as the code reads them (a parameter name, or an access such as pInVec->value[0] or obj->cosTh). Without --abc/--ab/--angle
the roles are guessed from the input names and printed; any other input is 1.0 unless --set gives it. Standard library only.
"""
from __future__ import annotations

import argparse
import math
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "firmware"))
sys.path.insert(0, str(HERE.parent / "ledger"))

from c_unparse import Unparser  # noqa: E402

REAL = ("float", "double", "long double", "float32_t", "float64_t")
MATH = {"fmaxf": max, "fmax": max, "fminf": min, "fmin": min, "fabsf": abs, "fabs": abs, "sqrtf": math.sqrt, "sqrt": math.sqrt,
        "__sqrtf": math.sqrt, "sinf": math.sin, "sin": math.sin, "cosf": math.cos, "cos": math.cos}


class Unsupported(Exception):
    pass


class _Return(Exception):
    pass


def kids(n):
    return n.get("inner") or []


def qual(n):
    t = n.get("type") or {}
    return t.get("desugaredQualType") or t.get("qualType", "")


def is_real(n):
    return any(r in qual(n) for r in ("float", "double"))


def is_pointer(n):
    return "*" in qual(n) or "[" in qual(n)


class Machine:
    """Executes the statements of one function. Locals live in `local`; anything read through a parameter or a pointer is an input
    (looked up by its text); anything written through one is an output."""

    def __init__(self, fn, source: bytes, inputs: dict[str, float]):
        self.fn, self.render = fn, Unparser(source)
        self.inputs, self.local, self.out, self.read, self.order = dict(inputs), {}, {}, [], []
        self.params = {p.get("name") for p in kids(fn) if p.get("kind") == "ParmVarDecl"}

    def key(self, n):
        return re.sub(r"\s+", "", self.render.text(n)[0])

    def run(self):
        body = next((c for c in kids(self.fn) if c.get("kind") == "CompoundStmt"), None)
        if body is None:
            raise Unsupported("no body")
        try:
            self.stmt(body)
        except _Return:
            pass
        return self.out

    def get(self, k):
        if k in self.out:
            return self.out[k]
        if k not in self.read:
            self.read.append(k)
        return self.inputs.get(k, 1.0)

    def stmt(self, n):
        k = n.get("kind")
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
                self.local[d["name"]] = self.expr(init) if init else 0.0
        elif k == "IfStmt":
            c = kids(n)
            if self.expr(c[0]):
                self.stmt(c[1])
            elif len(c) > 2:
                self.stmt(c[2])
        elif k == "ReturnStmt":
            raise _Return()
        elif k in ("NullStmt",):
            return
        elif k in ("ForStmt", "WhileStmt", "DoStmt", "SwitchStmt", "GotoStmt"):
            raise Unsupported(k)
        else:
            self.expr(n)

    def store(self, lhs, v):
        while lhs.get("kind") in ("ParenExpr", "ImplicitCastExpr"):
            lhs = kids(lhs)[0]
        if lhs.get("kind") == "DeclRefExpr" and (lhs.get("referencedDecl") or {}).get("name") in self.local:
            self.local[lhs["referencedDecl"]["name"]] = v
            return v
        key = self.key(lhs)
        if key not in self.out:
            self.order.append(key)
        self.out[key] = v
        return v

    def expr(self, n):
        k, c = n.get("kind"), kids(n)
        if k in ("ParenExpr", "ConstantExpr", "ExprWithCleanups"):
            return self.expr(c[0])
        if k in ("ImplicitCastExpr", "CStyleCastExpr"):
            v = self.expr(c[0])
            if n.get("castKind") in ("FloatingToIntegral",) or (k == "CStyleCastExpr" and not is_real(n) and not is_pointer(n)):
                return float(math.trunc(v))
            return float(v)
        if k == "FloatingLiteral" or k == "IntegerLiteral":
            return float(n["value"])
        if k == "DeclRefExpr":
            d = n.get("referencedDecl") or {}
            name = d.get("name")
            if name in self.local:
                return self.local[name]
            if d.get("kind") == "EnumConstantDecl":
                raise Unsupported("enum constant " + str(name))
            return self.get(name)
        if k in ("MemberExpr", "ArraySubscriptExpr") or (k == "UnaryOperator" and n.get("opcode") == "*"):
            return self.get(self.key(n))
        if k == "UnaryOperator":
            op, v = n.get("opcode"), None
            if op in ("++", "--"):
                raise Unsupported("increment")
            v = self.expr(c[0])
            return {"-": -v, "+": v, "!": float(not v)}.get(op, None) if op in ("-", "+", "!") else self._bad(op)
        if k == "BinaryOperator":
            op = n.get("opcode")
            if op == "=":
                return self.store(c[0], self.expr(c[1]))
            if op == "&&":
                return float(bool(self.expr(c[0])) and bool(self.expr(c[1])))
            if op == "||":
                return float(bool(self.expr(c[0])) or bool(self.expr(c[1])))
            a, b = self.expr(c[0]), self.expr(c[1])
            if op == "/" and not is_real(n):
                return float(math.trunc(a / b))
            ops = {"+": a + b if op == "+" else 0, "-": a - b, "*": a * b, "/": (a / b) if op == "/" else 0, "<": float(a < b), ">": float(a > b),
                   "<=": float(a <= b), ">=": float(a >= b), "==": float(a == b), "!=": float(a != b)}
            if op not in ops:
                raise Unsupported("operator " + str(op))
            return ops[op]
        if k == "CompoundAssignOperator":
            op = n.get("opcode")[0]
            cur = self.expr(c[0])
            v = self.expr(c[1])
            return self.store(c[0], {"+": cur + v, "-": cur - v, "*": cur * v, "/": cur / v}[op])
        if k == "ConditionalOperator":
            return self.expr(c[1]) if self.expr(c[0]) else self.expr(c[2])
        if k == "CallExpr":
            callee = c[0]
            while callee.get("kind") in ("ImplicitCastExpr", "ParenExpr"):
                callee = kids(callee)[0]
            name = (callee.get("referencedDecl") or {}).get("name")
            if name in MATH:
                return float(MATH[name](*[self.expr(a) for a in c[1:]]))
            if name and re.match(r"^_*sqrt[fl]?(?:_\w+)?$", name) and len(c) == 2:     # a device square root behind the sqrtf macro (sqrtf_tmu)
                return math.sqrt(self.expr(c[1]))
            raise Unsupported("call to " + str(name))
        raise Unsupported(str(k))

    def _bad(self, op):
        raise Unsupported("operator " + str(op))


def execute(fn, source: bytes, inputs: dict[str, float]):
    m = Machine(fn, source, inputs)
    out = m.run()
    return out, m.read, m.order


def families(names):
    fam = {}
    for n in names:
        if re.search(r"\[\d+\]$", n):
            fam.setdefault(re.sub(r"\[\d+\]$", "", n), []).append(n)
    return {k: sorted(v, key=lambda x: int(re.search(r"\[(\d+)\]$", x).group(1))) for k, v in fam.items()}


def guess_roles(read):
    """Input roles from the inputs the code reads: three indexed members or names ending a/b/c -> abc; two indexed members or names with
    alpha/beta -> ab; names with cos/sin -> angle. Only selects which inputs to drive; the printed result names them."""
    roles = {}
    cos = [r for r in read if re.search(r"cos", r, re.I)]
    sin = [r for r in read if re.search(r"sin", r, re.I)]
    if len(cos) == 1 and len(sin) == 1:
        roles["angle"] = [cos[0], sin[0]]
    rest = [r for r in read if r not in roles.get("angle", [])]
    al = [r for r in rest if re.search(r"alpha", r, re.I)]
    be = [r for r in rest if re.search(r"beta", r, re.I)]
    if len(al) == 1 and len(be) == 1:
        roles["ab"] = [al[0], be[0]]
    for base, members in families(rest).items():
        if len(members) == 3 and "abc" not in roles:
            roles["abc"] = members
        elif len(members) == 2 and "ab" not in roles:
            roles["ab"] = members
    if "abc" not in roles and "ab" not in roles:
        by = {}
        for r in rest:
            if len(r) > 1 and r[-1].lower() in "abc":
                by.setdefault(r[:-1], {})[r[-1].lower()] = r
        for prefix, named in by.items():
            if set(named) == {"a", "b", "c"}:
                roles["abc"] = [named["a"], named["b"], named["c"]]
                break
    return roles


def drive(roles, amp, theta, phi, fixed):
    v = dict(fixed)
    if "abc" in roles:
        for k, name in enumerate(roles["abc"]):
            v[name] = amp * math.cos(theta - k * 2 * math.pi / 3)
    if "ab" in roles:
        v[roles["ab"][0]], v[roles["ab"][1]] = amp * math.cos(theta), amp * math.sin(theta)
    if "angle" in roles:
        v[roles["angle"][0]], v[roles["angle"][1]] = math.cos(phi), math.sin(phi)
    return v


def fmt(x):
    return f"{x:.6g}"


def spans(degs):
    """[0, 1, 2, 5, 359] -> '0-2, 5, 359': whole-degree angles as ranges."""
    out, start, prev = [], None, None
    for d in sorted(degs):
        if start is None:
            start = prev = d
        elif d == prev + 1:
            prev = d
        else:
            out.append(f"{start}-{prev}" if prev > start else f"{start}"); start = prev = d
    if start is not None:
        out.append(f"{start}-{prev}" if prev > start else f"{start}")
    return ", ".join(out)


def probe(fn, source: bytes, roles=None, fixed=None, name="f"):
    fixed = dict(fixed or {})
    _, read, order = execute(fn, source, fixed)
    roles = roles or guess_roles(read)
    driven = [x for r in roles.values() for x in r]
    if not roles:
        return [f"PROBE {name}(): no input set to drive (inputs read: {', '.join(read) or 'none'}); give --abc/--ab/--angle"]
    for deg in range(0, 360, 15):                                  # inputs read only on some branches (a clamp's lower limit) are inputs too
        for r in execute(fn, source, drive(roles, 1.0, math.radians(deg), math.radians(30.0), fixed))[1]:
            if r not in read:
                read.append(r)
    others = [r for r in read if r not in driven]
    setting = "; ".join(f"{r} = {'/'.join(v)}" for r, v in roles.items())
    phi = math.radians(30.0)
    lines = [f"PROBE {name}() (the program executed this function's compiled code; not taken from its name). Driven inputs: {setting}. "
             f"abc = A*cos(theta - k*120 deg), ab = A*(cos theta, sin theta)" + (", angle = (cos 30 deg, sin 30 deg)" if "angle" in roles else "") +
             f"; other inputs = " + (", ".join(f"{o} = {fmt(fixed.get(o, 1.0))}" for o in others) or "none") + "."]
    outs = [o for o in order]
    lin = True
    for amp in (0.5, 2.0, 4.0):
        big = [execute(fn, source, drive(roles, amp, math.radians(d), phi, fixed))[0] for d in range(0, 360, 5)]
        ref = [execute(fn, source, drive(roles, 1.0, math.radians(d), phi, fixed))[0] for d in range(0, 360, 5)]
        if not all(abs(b.get(o, 0) - amp * r.get(o, 0)) <= 1e-9 * max(1.0, abs(amp * r.get(o, 0))) for b, r in zip(big, ref) for o in outs):
            lin, bad = False, amp
            break
    affine = None                                                # not linear: is it linear plus a constant (output at A = 0)?
    if not lin:
        zero = execute(fn, source, drive(roles, 0.0, 0.0, phi, fixed))[0]
        ok = True
        for amp in (0.5, 2.0, 4.0):
            for d in range(0, 360, 5):
                b = execute(fn, source, drive(roles, amp, math.radians(d), phi, fixed))[0]
                r = execute(fn, source, drive(roles, 1.0, math.radians(d), phi, fixed))[0]
                if not all(abs((b.get(o, 0) - zero.get(o, 0)) - amp * (r.get(o, 0) - zero.get(o, 0))) <= 1e-9 * max(1.0, abs(amp * r.get(o, 0))) for o in outs):
                    ok = False
        affine = zero if ok else None
    scales = []                                                  # other inputs every output is proportional to (checked by doubling each)
    if lin:
        base_in = drive(roles, 1.0, 0.7, phi, fixed)
        base_out = execute(fn, source, base_in)[0]
        for o in others:
            twice = execute(fn, source, {**base_in, o: 2 * base_in.get(o, 1.0)})[0]
            if all(abs(twice.get(k, 0) - 2 * base_out.get(k, 0)) <= 1e-9 * max(1.0, abs(base_out.get(k, 0))) for k in outs):
                scales.append(o)
    unit = (" x A" + "".join(f" x {o}" for o in scales)) if lin else " (at A = 1" + "".join(f", {o} = {fmt(fixed.get(o, 1.0))}" for o in others) + " only)"
    sweep = []
    for deg in range(360):
        out, _, _ = execute(fn, source, drive(roles, 1.0, math.radians(deg), phi, fixed))
        sweep.append((deg, [out.get(o, float("nan")) for o in outs]))
    for i, o in enumerate(outs):
        vals = [(s[1][i], s[0]) for s in sweep]
        hi, lo = max(v for v, _ in vals), min(v for v, _ in vals)
        at_hi = spans([d for v, d in vals if abs(v - hi) < 1e-6])
        at_lo = spans([d for v, d in vals if abs(v - lo) < 1e-6])
        lines.append(f"- {o}: over theta 0-359 deg: max {fmt(hi)}{unit} at {at_hi} deg, min {fmt(lo)}{unit} at {at_lo} deg")
    if all(abs(s_[1][i] - sweep[0][1][i]) < 1e-12 for s_ in sweep for i in range(len(outs))):
        lines.append("- the outputs do not change with the driven inputs at these settings: the other inputs (set with --set NAME=VALUE) "
                     "decide them; nothing below describes the function in general")
    if len(outs) == 3:
        cm = [sum(s[1]) / 3 for s in sweep]
        peak = max(max(abs(x) for x in s[1]) for s in sweep)
        at = [s[0] for s in sweep if abs(max(abs(x) for x in s[1]) - peak) < 1e-6]
        lines.append(f"- common mode (VCOM) of the three outputs, (sum)/3: from {fmt(min(cm))}{unit} to {fmt(max(cm))}{unit} over theta"
                     + (" (always 0: the outputs carry no common-mode part)" if max(abs(x) for x in cm) < 1e-9 else
                        f"; it is not 0, so each output = its zero-sum part + this common-mode part"))
        lines.append(f"- largest |output| over all three and all theta: {fmt(peak)}{unit} (at theta {spans(at)} deg)")
        if max(abs(x) for x in cm) >= 1e-9 and ("ab" in roles or "abc" in roles):
            lag = math.radians(30.0)                                  # balanced currents, amplitude 1, lagging the drive by 30 deg; they sum to 0
            prod = [sum(v * math.cos(math.radians(d) - k * 2 * math.pi / 3 - lag) for k, v in enumerate(vals_)) for d, vals_ in sweep]
            lines.append(f"- times balanced currents i_k = cos(theta - k*120 deg - 30 deg) (sum of the currents 0): sum_k output_k*i_k over theta "
                         f"from {fmt(min(prod))}{unit} to {fmt(max(prod))}{unit} (1.5*cos(30 deg) = {fmt(1.5 * math.cos(lag))}); the common-mode "
                         f"part adds VCOM*sum(i_k) = 0, so it puts no ripple into this sum while the currents sum to 0")
    if len(outs) == 2:
        mags = [math.hypot(*s[1]) for s in sweep]
        lines.append(f"- output vector length / A over theta: {fmt(min(mags))} to {fmt(max(mags))}")
        if "angle" in roles:
            rot = [math.degrees(math.atan2(s[1][1], s[1][0])) - s[0] for s in sweep]
            rot = [((r + 180) % 360) - 180 for r in rot]
            lines.append(f"- output angle minus input angle (input angle theta, angle input 30 deg): {fmt(min(rot))} to {fmt(max(rot))} deg")
    if lin:
        lines.append("- linear in amplitude for A = 0.5, 2 and 4 (outputs scale with A; no limit or clamp acts in this function at these amplitudes)"
                     + (f"; every output is also proportional to {', '.join(scales)} (checked by doubling it), so the numbers above carry these factors" if scales else ""))
    else:
        if affine is not None:
            lines.append(f"- NOT linear but AFFINE in amplitude: output = A x (a part that scales with A) + a constant offset "
                         f"({', '.join(f'{o} = {fmt(affine.get(o, 0))}' for o in outs)} at A = 0), checked for A = 0.5, 2 and 4 at every theta; "
                         f"no limit or clamp acts at these amplitudes (an offset is not a clamp); the numbers above hold only at the stated inputs")
        else:
            lines.append(f"- NOT linear in amplitude: at A = {fmt(bad)} the outputs are not {fmt(bad)} x those at A = 1, and not linear plus a constant "
                         f"offset either (a limit, clamp or other nonlinearity acts); the numbers above hold only at the stated inputs")
    if "abc" in roles:
        base = execute(fn, source, drive(roles, 1.0, 0.7, phi, fixed))[0]
        shifted_in = drive(roles, 1.0, 0.7, phi, fixed)
        for name_ in roles["abc"]:
            shifted_in[name_] += 0.25
        moved = execute(fn, source, shifted_in)[0]
        delta = {o: moved.get(o, 0) - base.get(o, 0) for o in outs}
        lines.append("- adding 0.25 to all three abc inputs changes the outputs by: " + ", ".join(f"{o} {fmt(d)}" for o, d in delta.items())
                     + (" (the common mode of the inputs does not reach the outputs)" if all(abs(d) < 1e-9 for d in delta.values()) else ""))
        if len(outs) == 2:
            x = drive(roles, 1.3, 0.4, phi, fixed)
            y = drive(roles, 0.8, 1.9, phi, fixed)
            ox, oy = execute(fn, source, x)[0], execute(fn, source, y)[0]
            dot_in = sum(x[n] * y[n] for n in roles["abc"])
            dot_out = sum(ox.get(o, 0) * oy.get(o, 0) for o in outs)
            if abs(dot_out) > 1e-12:
                lines.append(f"- inner product of two balanced abc sets / inner product of their outputs = {fmt(dot_in / dot_out)} "
                             f"(the factor between sum_k x_k*y_k and the two-axis product; holds for balanced (zero-sum) inputs. With phase voltages and currents, "
                             f"sum_k v_k*i_k is the instantaneous power through those three terminals, losses beyond them included: not air-gap or shaft power)")
                X, Y, ph = 1.3, 0.8, math.radians(40.0)
                xs = [X * math.cos(0.4 - k * 2 * math.pi / 3) for k in range(3)]
                ys = [Y * math.cos(0.4 - ph - k * 2 * math.pi / 3) for k in range(3)]
                lines.append(f"- two balanced sets of amplitudes X and Y with phase difference phi: sum_k x_k*y_k = 1.5*X*Y*cos(phi) at every theta "
                             f"(computed: X = 1.3, Y = 0.8, phi = 40 deg gives {fmt(sum(a * b for a, b in zip(xs, ys)))} = 1.5*1.3*0.8*cos 40 deg = "
                             f"{fmt(1.5 * X * Y * math.cos(ph))}); without cos(phi) it is the apparent power, not the real power")
    return lines


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("file"); p.add_argument("function")
    p.add_argument("--abc"); p.add_argument("--ab"); p.add_argument("--angle"); p.add_argument("--set", action="append", default=[])
    a = p.parse_args(argv)
    import func_actions
    import c_facts
    project = Path(a.project).resolve()
    try:
        fn, defined_in, text = func_actions.definition(project, a.build, a.file, a.function)
    except (LookupError, c_facts.EvalError, OSError) as e:
        print(f"transform_response: {e}", file=sys.stderr); return 2
    roles = {}
    for r in ("abc", "ab", "angle"):
        if getattr(a, r):
            roles[r] = [x.strip() for x in getattr(a, r).split(",")]
    fixed = {}
    for s in a.set:
        k, _, v = s.partition("=")
        fixed[k.strip()] = float(v)
    try:
        lines = probe(fn, text.encode("utf-8", errors="surrogateescape"), roles or None, fixed, a.function)
    except Unsupported as e:
        print(f"PROBE {a.function}() not run: the function uses {e}, which this probe does not execute; nothing is measured")
        return 3
    except (ZeroDivisionError, OverflowError, ValueError) as e:
        print(f"PROBE {a.function}() stopped: {e} for the chosen inputs (set the divisor input with --set NAME=VALUE)")
        return 3
    print(f"{Path(defined_in).name}: {a.function}()")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
