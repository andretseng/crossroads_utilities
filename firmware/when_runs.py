#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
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
import relations  # noqa: E402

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


def _strip_comments_and_if0(text: str) -> list[str]:
    """Strip /* ... */ and // ... comments and blank out top-level #if 0 .. #endif blocks, preserving 1-based line count."""
    cleaned = re.sub(r"/\*.*?\*/|//[^\n]*", lambda m: "\n" * m.group().count("\n"), text, flags=re.S)
    out, depth, skip_depth = [], 0, None
    for line in cleaned.splitlines():
        s = line.strip()
        if re.match(r"#\s*if\b", s):
            depth += 1
            if skip_depth is None and re.match(r"#\s*if\s+0\b", s):
                skip_depth = depth
            out.append("")
        elif re.match(r"#\s*(?:else|elif)\b", s) and skip_depth == depth:
            skip_depth = None
            out.append("")
        elif re.match(r"#\s*endif\b", s) and depth > 0:
            if skip_depth == depth:
                skip_depth = None
            depth -= 1
            out.append("")
        else:
            out.append("" if skip_depth is not None else line)
    return out


def counted_in(files: list[Path], conditions: list[str], caller: str) -> list[str]:
    """Where the variables a condition compares are stepped: 'x++ in ADC0_INT1_IRQHandler() isr.c:111'; when the caller testing it is not one
    of those places, say that the limit does not count its passes."""
    from formula_view import enclosing
    out = []
    for member in sorted({m for c in conditions for m in re.findall(r"(?:\.|->)\s*([A-Za-z_]\w*)\s*(?:[<>]=?|[=!]=)", c)}):
        steps = []
        for path in files:
            for i, line in enumerate(_strip_comments_and_if0(path.read_text(encoding="utf-8", errors="replace")), 1):
                if re.search(rf"\b{member}\s*(?:\+\+|\+=|--|-=)|(?:\+\+|--)\s*[\w.>-]*\b{member}\b", line):
                    steps.append((enclosing(str(path), i), f"{path.name}:{i}"))
        elsewhere = all(fn != caller for fn, _ in steps)
        out += [f"{member} is stepped in {fn}() {at}" + (f", not in {caller}(): the limit counts these steps, not passes through {caller}() "
                "[textual candidates, comments/#if 0 stripped]" if elsewhere else "") for fn, at in steps]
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
                strict = [s for a, b, s in relations.strict_minimums(fn, text, c_facts._make_offset_to_line(text)) if a <= r["line"] <= b]
                out.append({"depth": depth, "caller": caller, "callee": callee, "file": defined_in, "line": r["line"], "conditions": conditions,
                            "strict": strict})
            if rows and caller not in seen and depth + 1 < MAX_DEPTH and caller != "main" and not caller.endswith("IRQHandler"):
                seen.add(caller)
                todo.append((caller, depth + 1))
    return out


MASKS = re.compile(r"^\W*(__disable_irq|__disable_fault_irq|__set_PRIMASK|__set_BASEPRI|__disable_interrupts|_disable_IRQ|HwiP_disable\w*|"
                   r"DINT|Interrupt_disableGlobal|taskENTER_CRITICAL\w*|portDISABLE_INTERRUPTS)\s*\(")


def snapshot_note(project: Path, build: str, name: str, rows: list[dict]) -> str:
    """For a function main() reaches: whether the chain masks interrupts; unmasked, what it reads is not shown to be one snapshot."""
    callers = {r["caller"]: r["file"] for r in rows}
    if "main" not in callers or any(c.endswith("IRQHandler") for c in callers):
        return ""
    from formula_view import enclosing
    own = next((str(p) for p in compiled_files(project, build) if p.suffix == ".c"
                for i, line in enumerate(p.read_text(errors="replace").splitlines(), 1)
                if re.match(rf"[A-Za-z_][^;=]*\b{re.escape(name)}\s*\(", line) and not line.rstrip().endswith(";") and enclosing(str(p), i) == name), "")
    found, unread = [], []
    for fn_name, path in [(name, own)] + list(callers.items()):
        try:
            fn, _, text = func_actions.definition(project, build, path or next(iter(callers.values())), fn_name)
        except (LookupError, c_facts.EvalError):
            unread.append(fn_name)
            continue
        for r in func_actions.actions(fn, text, c_facts._make_offset_to_line(text)):
            m = r["what"] == "call" and MASKS.match(r["full"])
            if m:
                found.append(f"{fn_name}() calls {m.group(1)} at line {r['line']}")
    chain_names = ", ".join(f"{n}()" for n in [name] + list(callers))
    if found:
        masking = "; ".join(found) + "; whether that covers a given read is not established here"
    else:
        masking = (f"SCOPE LIMIT: searched only the own bodies of {chain_names}: no interrupt-mask call of a known name found there; functions they call were "
                   "not searched, so this does not show that the path never masks interrupts")
    if unread:
        masking += "; not read: " + ", ".join(unread)
    return (f"Snapshot coherence and fixed lag: not established by this analysis. "
            f"{name}() is reached from main(): {masking}. Unless interrupts are masked, an interrupt can run between any two of its statements, so "
            f"values it reads that an interrupt handler also writes are not shown to be one snapshot of one interrupt. "
            "[not checked: other ways of masking, callees, which handlers write these values]")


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
            steps = counted_in(compiled_files(project, args.build), r["conditions"], r["caller"]) + r["strict"]
            sentence = f"{r['caller']}() calls {r['callee']}() [{where}]" + (f" with {values}" if values else "") + ("; " + "; ".join(steps) if steps else "")
            fid = ledger.record_fact("when_runs", a, "call", r["file"], r["line"], r["line"], f"{r['caller']}() -> {r['callee']}()", sentence,
                                     text=sentence, name=f"{r['caller']}()", build=args.build, tool_path=str(Path(__file__).resolve()))
            print(f"{'[' + fid + '] ' if fid else ''}{'  ' * r['depth']}{Path(r['file']).name}:{r['line']}  {sentence}")
        note = snapshot_note(project, args.build, name, rows)
        if note:
            top = next(r for r in rows if r["caller"] == "main")
            fid = ledger.record_fact("when_runs", a, "derived", top["file"], top["line"], top["line"], f"{name}() interrupt masking", note,
                                     text=note, name=f"{name}()", build=args.build, tool_path=str(Path(__file__).resolve()))
            print(f"{'[' + fid + '] ' if fid else ''}{note}")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
