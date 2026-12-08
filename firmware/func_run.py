#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""func_run.py -- execute one C function from a build's clang AST on chosen inputs or a sweep.

Pi sessions repeatedly rewrote firmware functions (cmp_value with __fsat/clamp/int16 truncation,
ADC-to-voltage OV threshold scans) in ad-hoc Python scripts, introducing mistakes in float32
rounding, integer width wrapping, and branch paths. This CLI runs the build's own compiled AST
via ``c_exec.Machine`` with C semantics (IEEE float32 rounding, target integer widths, truncation
toward zero) and refuses to guess on missing inputs or unsupported constructs.

CLI:
  func_run.py PROJECT --build B FILE FUNCTION --set NAME=V ...
              [--sweep NAME=START:STOP:STEP] [--find 'OUTPUT OP VALUE'] [--json]

Missing inputs -> exit 2 (listed, never defaulted). Unsupported AST/call -> exit 3.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import operator
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import c_eval  # noqa: E402
import c_exec  # noqa: E402
import c_facts  # noqa: E402
import func_actions  # noqa: E402
import platforms  # noqa: E402
import project_facts  # noqa: E402

EXIT_OK = 0
EXIT_ERROR = 2
EXIT_UNSUPPORTED = 3

_OPS = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "==": operator.eq,
    "!=": operator.ne,
}


def parse_number(text: str) -> int | float:
    s = text.strip()
    if re.fullmatch(r"[+-]?(?:0[xX][0-9a-fA-F]+|[0-9]+)", s):
        return int(s, 0)
    return float(s)


def parse_sweep(spec: str) -> tuple[str, list[int | float]]:
    if "=" not in spec:
        raise ValueError(f"--sweep expects NAME=START:STOP:STEP, got {spec!r}")
    name, rhs = spec.split("=", 1)
    name = name.strip()
    parts = rhs.split(":")
    if not name or len(parts) != 3:
        raise ValueError(f"--sweep expects NAME=START:STOP:STEP, got {spec!r}")
    start = parse_number(parts[0])
    stop = parse_number(parts[1])
    step = parse_number(parts[2])
    if step == 0:
        raise ValueError("--sweep step cannot be 0")
    vals: list[int | float] = []
    if all(isinstance(x, int) for x in (start, stop, step)):
        cur = start
        if step > 0:
            while cur <= stop:
                vals.append(cur)
                cur += step
        else:
            while cur >= stop:
                vals.append(cur)
                cur += step
    else:
        i = 0
        fstart, fstop, fstep = float(start), float(stop), float(step)
        eps = abs(fstep) * 1e-9 + 1e-12
        if fstep > 0:
            while fstart + i * fstep <= fstop + eps:
                vals.append(fstart + i * fstep)
                i += 1
        else:
            while fstart + i * fstep >= fstop - eps:
                vals.append(fstart + i * fstep)
                i += 1
    if not vals:
        raise ValueError(f"--sweep {spec!r} produced 0 values")
    return name, vals


def parse_find(spec: str) -> tuple[str, str, int | float]:
    m = re.fullmatch(r"\s*(\S+)\s*(>=|<=|==|!=|>|<)\s*(\S+)\s*", spec)
    if not m:
        raise ValueError(f"--find expects 'OUTPUT OP VALUE', got {spec!r}")
    return m.group(1), m.group(2), parse_number(m.group(3))


def run_once(
    fn: dict,
    source: bytes,
    inputs: dict[str, int | float],
    type_sizes: dict[str, int],
    const_eval=None,
) -> dict:
    m = c_exec.Machine(
        fn,
        source,
        inputs,
        c_semantics=True,
        type_sizes=type_sizes,
        missing_default=None,
        const_eval=const_eval,
    )
    out = m.run()
    outputs = {
        k: {"value": out[k], "type": m.out_types.get(k, "unknown")}
        for k in m.order
    }
    return {
        "inputs": dict(inputs),
        "outputs": outputs,
        "calls": list(m.calls),
        "lines": list(m.lines),
    }


def _fmt_val(v: int | float) -> str:
    if isinstance(v, int):
        return str(v)
    return f"{v:.9g}"


def format_row(row: dict, prefix: str = "") -> str:
    ins = ", ".join(f"{k}={_fmt_val(v)}" for k, v in row["inputs"].items()) or "(none)"
    outs = ", ".join(
        f"{k}={_fmt_val(d['value'])} ({d['type']})" for k, d in row["outputs"].items()
    ) or "(none)"
    lines = ",".join(str(ln) for ln in row["lines"])
    calls = f" | calls: [{'; '.join(row['calls'])}]" if row.get("calls") else ""
    p = f"{prefix}: " if prefix else ""
    return f"{p}in: [{ins}] -> out: [{outs}]{calls} | lines: [{lines}]"


def _resolve_type_sizes(project: Path, build: str, file: str) -> dict[str, int]:
    sizes = func_actions.type_sizes(project, build, file)
    if sizes:
        return sizes
    try:
        comp, _ = project_facts.compile_command(project, build, source=file)
        if comp and platforms.for_compiler(comp)["unit"] == "word16":
            return dict(c_exec.DEFAULT_WORD16_SIZES)
    except Exception:
        pass
    return dict(c_exec.DEFAULT_BYTE_SIZES)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("project")
    p.add_argument("--build", required=True)
    p.add_argument("file")
    p.add_argument("function")
    p.add_argument("--set", action="append", default=[], metavar="NAME=V")
    p.add_argument("--sweep", default=None, metavar="NAME=START:STOP:STEP")
    p.add_argument("--find", default=None, metavar="'OUTPUT OP VALUE'")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)

    if a.find and not a.sweep:
        print("func_run: --find requires --sweep", file=sys.stderr)
        return EXIT_ERROR

    base_inputs: dict[str, int | float] = {}
    for item in a.set:
        if "=" not in item:
            print(f"func_run: --set expects NAME=V, got {item!r}", file=sys.stderr)
            return EXIT_ERROR
        k, v = item.split("=", 1)
        try:
            base_inputs[k.strip()] = parse_number(v)
        except ValueError:
            print(f"func_run: bad number for --set {item!r}", file=sys.stderr)
            return EXIT_ERROR

    sweep_name = None
    sweep_vals: list[int | float] = []
    if a.sweep:
        try:
            sweep_name, sweep_vals = parse_sweep(a.sweep)
        except ValueError as e:
            print(f"func_run: {e}", file=sys.stderr)
            return EXIT_ERROR

    find_spec = None
    if a.find:
        try:
            find_spec = parse_find(a.find)
        except ValueError as e:
            print(f"func_run: {e}", file=sys.stderr)
            return EXIT_ERROR

    project = Path(a.project).expanduser().resolve()
    try:
        fn, defined_in, text = func_actions.definition(project, a.build, a.file, a.function)
    except (LookupError, c_facts.EvalError, OSError) as e:
        print(f"func_run: {e}", file=sys.stderr)
        return EXIT_ERROR

    source = text.encode("utf-8", errors="surrogateescape")
    type_sizes = _resolve_type_sizes(project, a.build, a.file)

    evaluator = c_eval.Evaluator(project, a.build)
    fn_loc = fn.get("loc") or {}
    fn_loc = fn_loc.get("expansionLoc") or fn_loc
    fn_line = fn_loc.get("line") or 1
    try:
        rel_defined = str(Path(defined_in).resolve().relative_to(project))
    except ValueError:
        rel_defined = a.file

    def const_eval(name: str):
        return evaluator.value(rel_defined, Path(defined_in), fn_line, name)

    try:
        if sweep_name is None:
            row = run_once(fn, source, base_inputs, type_sizes, const_eval=const_eval)
            if a.json:
                print(json.dumps({"function": a.function, "file": defined_in, "rows": [row]}, indent=1))
            else:
                print(f"{Path(defined_in).name}: {a.function}()")
                print(format_row(row))
            return EXIT_OK

        if find_spec is not None:
            out_name, op_str, target = find_spec
            op_fn = _OPS[op_str]
            prev_row = None
            for val in sweep_vals:
                ins = dict(base_inputs)
                ins[sweep_name] = val
                row = run_once(fn, source, ins, type_sizes, const_eval=const_eval)
                if out_name in row["outputs"] and op_fn(row["outputs"][out_name]["value"], target):
                    if a.json:
                        print(json.dumps({"function": a.function, "file": defined_in, "prev": prev_row, "match": row}, indent=1))
                    else:
                        print(f"{Path(defined_in).name}: {a.function}()")
                        if prev_row is not None:
                            print(format_row(prev_row, prefix="prev"))
                        print(format_row(row, prefix="match"))
                    return EXIT_OK
                prev_row = row
            if a.json:
                print(json.dumps({"function": a.function, "file": defined_in, "prev": prev_row, "match": None}, indent=1))
            else:
                print(f"{Path(defined_in).name}: {a.function}(): no sweep value satisfied {a.find}", file=sys.stderr)
            return EXIT_ERROR

        rows = []
        for val in sweep_vals:
            ins = dict(base_inputs)
            ins[sweep_name] = val
            rows.append(run_once(fn, source, ins, type_sizes, const_eval=const_eval))
        if a.json:
            print(json.dumps({"function": a.function, "file": defined_in, "rows": rows}, indent=1))
        else:
            print(f"{Path(defined_in).name}: {a.function}()")
            for row in rows:
                print(format_row(row))
        return EXIT_OK

    except c_exec.MissingInputs as e:
        print(f"func_run: missing inputs (pass with --set NAME=VALUE): {', '.join(e.missing)}", file=sys.stderr)
        return EXIT_ERROR
    except c_exec.Unsupported as e:
        print(f"func_run: unsupported: {e}", file=sys.stderr)
        return EXIT_UNSUPPORTED
    except (ZeroDivisionError, OverflowError, ValueError) as e:
        print(f"func_run: runtime error: {e}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
