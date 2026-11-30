#!/usr/bin/env python3
"""when_runs.py PROJECT --build B FUNCTION [FUNCTION ...] : who calls a function, up to main() or an interrupt handler, with the loops and
conditions each call sits in and the values of the constants in those conditions, from the compiler's AST. "How often is X computed" is read from
this chain, not guessed.
Not followed: calls through function pointers. Standard library only."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "ledger"))
import c_facts  # noqa: E402
import func_actions  # noqa: E402
import project_facts  # noqa: E402

MAX_DEPTH = 6
MAX_LINES = 24


def compiled_files(project: Path, build: str) -> list[Path]:
    """The project's sources and headers this build compiled (from the dependency files)."""
    builddir, _ = c_facts.resolve_build(project_facts, project, build)
    files = set()
    for dep in Path(builddir).rglob("*.d"):
        for token in dep.read_text(errors="replace").replace("\\\n", " ").split():
            path = (Path(builddir) / token.rstrip(":")).resolve()
            if path.suffix in (".c", ".h") and project in path.parents and path.is_file():
                files.add(path)
    return sorted(files)


def call_sites(files: list[Path], name: str) -> list[tuple[Path, str]]:
    """(file, enclosing function) of every textual call of `name`; the compiler confirms each one afterwards."""
    from formula_view import enclosing
    found = []
    for path in files:
        text = re.sub(r"/\*.*?\*/|//[^\n]*", lambda m: "\n" * m.group().count("\n"), path.read_text(encoding="utf-8", errors="replace"), flags=re.S)
        for m in re.finditer(rf"\b{re.escape(name)}\s*\(", text):
            line = text.count("\n", 0, m.start()) + 1
            outer = enclosing(str(path), line)
            if outer and outer != name and (path, outer) not in found:
                found.append((path, outer))
    return found


def constants(project: str, build: str, at: str, conditions: list[str]) -> str:
    """'NAME = value' for the upper-case names in the conditions, as this build evaluates them."""
    names = sorted({n for c in conditions for n in re.findall(r"\b[A-Z][A-Z0-9]*_\w{2,}\b", c)})[:6]
    out = []
    for name in names:
        r = subprocess.run([sys.executable, str(HERE / "c_eval.py"), project, "--build", build, "--at", at, name],
                           capture_output=True, text=True, timeout=300, env={k: v for k, v in os.environ.items() if k != "LEDGER_DIR"})
        try:
            value = json.loads(r.stdout)["results"][0]["value"]                  # c_eval prints JSON
        except (ValueError, KeyError, IndexError, TypeError):
            continue
        out.append(f"{name} = {value}")
    return ", ".join(out)


def counted_in(files: list[Path], conditions: list[str]) -> list[str]:
    """Where the variables a condition compares are stepped: 'x++ in ADC0_INT1_IRQHandler() isr.c:111'."""
    from formula_view import enclosing
    out = []
    for member in sorted({m for c in conditions for m in re.findall(r"(?:\.|->)\s*([A-Za-z_]\w*)\s*(?:[<>]=?|[=!]=)", c)}):
        for path in files:
            for i, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if re.search(rf"\b{member}\s*(?:\+\+|\+=|--|-=)|(?:\+\+|--)\s*[\w.>-]*\b{member}\b", line.split("//")[0]):
                    out.append(f"{member} is stepped in {enclosing(str(path), i)}() {path.name}:{i}")
    return out[:4]


def chain(project: Path, build: str, name: str) -> list[dict]:
    """[{depth, caller, callee, file, line, conditions}] walking callers upward from `name`."""
    files = compiled_files(project, build)
    out, seen, todo = [], {name}, [(name, 0)]
    while todo and len(out) < MAX_LINES:
        callee, depth = todo.pop(0)
        for path, caller in call_sites(files, callee):
            try:
                fn, defined_in, text = func_actions.definition(project, build, str(path), caller)
            except (LookupError, c_facts.EvalError):
                continue
            rows = [r for r in func_actions.actions(fn, text, c_facts._make_offset_to_line(text))
                    if r["what"] == "call" and re.match(rf"\W*{re.escape(callee)}\s*\(", r["full"])]
            for r in rows[:2]:
                source = text.splitlines()
                whole = [" ".join(source[at - 1].split()) + ("" if then else " (else branch)") for at, then in r["guards"] if 0 < at <= len(source)]
                conditions = [p for p in r["path"] if p.startswith("loop")] + whole      # the whole condition: a cut one loses the limit's name
                out.append({"depth": depth, "caller": caller, "callee": callee, "file": defined_in, "line": r["line"], "conditions": conditions})
            if rows and caller not in seen and depth + 1 < MAX_DEPTH and caller != "main" and not caller.endswith("IRQHandler"):
                seen.add(caller)
                todo.append((caller, depth + 1))
    return out


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="when_runs.py")
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("functions", nargs="+")
    args = p.parse_args(a)
    import ledger
    project = Path(args.project).expanduser().resolve()
    status = 0
    for name in args.functions:
        rows = chain(project, args.build, name)
        if not rows:
            print(f"when_runs: no direct call of {name}() in what build {args.build} compiles (a function pointer, an interrupt vector, or not used)", file=sys.stderr)
            status = 3; continue
        print(f"## who calls {name}() (build {args.build}), up to main() or an interrupt handler")
        for r in rows:
            where = " > ".join(r["conditions"]) or "unconditionally in the function body"
            values = constants(str(project), args.build, f"{r['file']}:{r['line']}", r["conditions"])
            steps = counted_in(compiled_files(project, args.build), r["conditions"])
            sentence = f"{r['caller']}() calls {r['callee']}() [{where}]" + (f" with {values}" if values else "") + ("; " + "; ".join(steps) if steps else "")
            fid = ledger.record_fact("when_runs", a, "call", r["file"], r["line"], r["line"], f"{r['caller']}() -> {r['callee']}()", sentence,
                                     text=sentence, name=f"{r['caller']}()", build=args.build, tool_path=str(Path(__file__).resolve()))
            print(f"{'[' + fid + '] ' if fid else ''}{'  ' * r['depth']}{Path(r['file']).name}:{r['line']}  {sentence}")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
