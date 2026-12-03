#!/usr/bin/env python3
"""line_error.py -- what an error in some operands does to ONE source line, computed by the build's compiler.

Idc_A runs 11-32 (2026-12-02/03): models kept writing "a residual in the measured currents is the dropped 0.5*sum(i) term" although
relations.py printed the partial derivatives of the line in words. Words did not hold; this tool gives the number. It takes the
line's own right-hand side (not a rearranged form), puts the given values on its operands, adds the given errors, and lets
c_eval.py (the build's compiler, so float32 and casts as built) evaluate: the result at the values, the result with the errors,
their difference, and optionally a claimed formula for that difference, at the values with the errors.

CLI: line_error.py PROJECT --build B FILE:LINE --at NAME=V [NAME=V ...] --error NAME=E [NAME=E ...] [--claim 'EXPR']
  NAME is an operand exactly as the line writes it (`ia`, `obj->x.value[0]`, `*pVa`). Every operand of the line that is not a
  macro needs a value. A claim is written in the same operand names and is evaluated at the values WITH the errors (the values a
  bench would read). Every number comes from c_eval.py and is a ledger fact there.
Scope: one operating point; the error is added to the operand, nothing else changes. Which operands are measurements, and what
errors they carry, is not established here.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import facts_log  # noqa: E402
from linked_resources import resolve_in_project  # noqa: E402


def statement(path: Path, line: int) -> str:
    """The statement that starts on `line`, comments removed, up to its `;`."""
    rows = path.read_text(encoding="utf-8", errors="replace").splitlines()
    code = [c for c, _ in facts_log.split_comments(rows)]
    text = ""
    for c in code[line - 1:line + 40]:
        text += " " + c.strip()
        if ";" in c:
            return text.split(";")[0].strip()
    raise SystemExit(f"line_error: no `;` within 40 lines of line {line}")


def split_assignment(stmt: str) -> tuple[str, str]:
    m = re.search(r"(?<![=!<>+\-*/%&|^])=(?!=)", stmt)
    if not m:
        raise SystemExit(f"line_error: `{stmt}` is not an assignment `x = ...` (compound `+=` and the like are not handled)")
    return stmt[:m.start()].strip(), stmt[m.end():].strip()


def substitute(expr: str, values: dict[str, str]) -> tuple[str, set[str]]:
    """expr with every operand named in `values` replaced by ((float)(value)); returns the names that were found."""
    found = set()
    for name in sorted(values, key=len, reverse=True):            # longest first: `a.b[0]` before `a`
        pat = r"\s*".join(re.escape(t) for t in re.findall(r"->|\w+|\S", name))
        out, pos = [], 0
        for m in re.finditer(pat, expr):
            before = expr[:m.start()].rstrip()
            after = expr[m.end():].lstrip()
            if before.endswith(("->", ".")) or re.search(r"\w$", expr[:m.start()]) or re.match(r"[\w\[]", expr[m.end():]):
                continue                                           # part of a longer operand
            if name.startswith("*") and re.search(r"[\w)\]]$", before):
                continue                                           # `x * p` is a product, not `*p`
            if after.startswith(("->", ".", "(")):
                continue
            out.append(expr[pos:m.start()] + f"((float)({values[name]}))")
            pos = m.end()
            found.add(name)
        expr = "".join(out) + expr[pos:]
    return expr, found


def evaluate(project: str, build: str, at: str, exprs: list[str]) -> list[float]:
    r = subprocess.run([sys.executable, str(HERE / "c_eval.py"), project, "--build", build, "--at", at, *exprs, "--json"],
                       capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise SystemExit(f"line_error: c_eval could not evaluate (exit {r.returncode}); an operand without a value is named below. "
                         f"Give it with --at NAME=V.\n{r.stderr.strip()}")
    return [x["value"] for x in json.loads(r.stdout)["results"]]


def pairs(items: list[str], flag: str) -> dict[str, str]:
    out = {}
    for it in items:
        name, eq, val = it.partition("=")
        if not eq or not name.strip() or not val.strip():
            raise SystemExit(f"line_error: {flag} takes NAME=VALUE, got `{it}`")
        float(val)                                                  # a number, not an expression
        out[name.strip()] = val.strip()
    return out


def main(argv: list[str]) -> int:
    if len(argv) < 4 or "--build" not in argv:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 64
    project, rest, build, cite, at, err, claim, cur = argv[0], argv[1:], None, None, [], [], None, None
    i = 0
    while i < len(rest):
        a = rest[i]
        if a == "--build":
            build, i = rest[i + 1], i + 2
            continue
        if a == "--claim":
            claim, i = rest[i + 1], i + 2
            continue
        if a in ("--at", "--error"):
            cur = at if a == "--at" else err
        elif cur is None:
            cite = a
        else:
            cur.append(a)
        i += 1
    if not cite or not re.match(r".+:\d+$", cite):
        raise SystemExit("line_error: give the line as FILE:LINE")
    file, line = cite.rsplit(":", 1)
    path = resolve_in_project(Path(project).expanduser().resolve(), file)
    if path is None:
        raise SystemExit(f"line_error: no project or linked source {file}")
    values, errors = pairs(at, "--at"), pairs(err, "--error")
    if not errors:
        raise SystemExit("line_error: give at least one --error NAME=E")
    if set(errors) - set(values):
        raise SystemExit(f"line_error: --error on operand(s) without a value: {sorted(set(errors) - set(values))}")
    lhs, rhs = split_assignment(statement(path, int(line)))
    true_e, found = substitute(rhs, values)
    missing = set(values) - found
    if missing:
        raise SystemExit(f"line_error: not an operand of `{rhs}` as written: {sorted(missing)}")
    measured = {k: f"({v}) + ({errors.get(k, '0')})" for k, v in values.items()}
    meas_e, _ = substitute(rhs, measured)
    exprs = [true_e, meas_e, f"({meas_e}) - ({true_e})"]
    if claim:
        claim_e, cfound = substitute(claim, measured)
        exprs += [claim_e, f"(({meas_e}) - ({true_e})) - ({claim_e})"]
    v = evaluate(project, build, cite, exprs)
    print(f"LINE ERROR {file}:{line} `{lhs} = {rhs}` (each number below computed by c_eval.py with this build's compiler; operands cast to float)")
    print("values: " + ", ".join(f"{k} = {x}" for k, x in values.items()))
    print("errors added: " + ", ".join(f"{k} + {x}" for k, x in errors.items()))
    print(f"result at the values: {v[0]:.9g}")
    print(f"result with the errors: {v[1]:.9g}")
    print(f"change caused by the errors (with - at): {v[2]:.9g}")
    if claim:
        tol = 1e-6 * max(1.0, abs(v[2]), abs(v[3]))
        same = abs(v[4]) <= tol
        print(f"claim `{claim}` at the values with the errors: {v[3]:.9g}; change - claim = {v[4]:.9g}: "
              + ("EQUAL (within float rounding)" if same else "NOT EQUAL: the claim is not the change this line makes at these values"))
    print("scope: this one set of values; the error is added to the named operands only. Which operands are measurements and what "
          "errors they carry is not established here.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
