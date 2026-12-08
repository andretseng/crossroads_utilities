#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""c_eval.py -- the build's own compiler evaluates C constant expressions (T5 part 1).

A model can hand-evaluate simple arithmetic, but it cannot see what a *particular* build computes
once the build's ``#define`` macros and the target's integer types come in: C integer division
truncates, a C28x ``int`` is 16 bits and wraps, casts and overflow follow the target ABI. This tool
asks the real toolchain.

Method (verified by Claude): write a probe file that ``#include``s the requested headers and then
one ``const long long __eN = (EXPR);`` line per expression, and compile it with the build's own
compiler and flags. clang family runs ``-S -emit-llvm -o -`` and the LLVM IR names each value as
``@__eN = hidden constant i64 <value>``; TI legacy runs ``-k`` into a temp dir and the assembly lists
each value at ``||__eN||:`` followed by ``.bits <value>,64``. The value is read as a signed 64-bit
two's-complement integer. The back end is chosen with ``platforms.for_compiler``; this front end
carries no compiler-specific strings.

CLI: ``c_eval.py PROJECT --build B [--source FILE] [--include H ...] EXPR [EXPR ...] [--json]`` (the
compiler and flags come from ``project_facts.compile_command``); or explicitly
``c_eval.py --compiler C --flags "..." [--include H] EXPR...``. JSON is
``{"results": [{"expr": str, "value": int}], "compiler": path, "unit": "byte"|"word16"}`` (unit is
the target's ``sizeof`` unit from ``platforms``). A non-constant expression or compile error exits 2
with the compiler text; a stale / not built / FOREIGN build exits 3 with ASK USER.

Standard library only. No chip or case names. Work in the tool's own folder; all compiler output
goes to /tmp.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import facts_log  # noqa: E402  (every result is logged for value_check.py)

EXIT_OK = 0
EXIT_COMPILER_ERROR = 2
EXIT_ASK_USER = 3

ASK_USER = "ASK USER"


# --------------------------------------------------------------------------- #
# project_facts / platforms / backends import
# --------------------------------------------------------------------------- #

def _load_project_facts():
    here = Path(__file__).resolve().parent / "project_facts.py"
    if not here.is_file():
        raise RuntimeError("project_facts.py not found")
    sys.path.insert(0, str(here.parent))
    import project_facts  # noqa: E402
    return project_facts


def _load_platforms():
    here = Path(__file__).resolve().parent / "platforms.py"
    if not here.is_file():
        raise RuntimeError("platforms.py not found")
    if str(here.parent) not in sys.path:
        sys.path.insert(0, str(here.parent))
    import platforms  # noqa: E402
    return platforms


def _load_backends():
    here = Path(__file__).resolve().parent / "backends"
    if not (here / "__init__.py").is_file():
        raise RuntimeError("backends package not found")
    # Insert at the FRONT so ``import backends`` finds this one even when another package named
    # ``backends`` is already on sys.path.
    if str(here.parent) not in sys.path:
        sys.path.insert(0, str(here.parent))
    import backends  # noqa: E402
    return backends


# --------------------------------------------------------------------------- #
# back end / staleness selection
# --------------------------------------------------------------------------- #

def _back_end_for(compiler: str, platforms, backends):
    """Return the back-end module for the compiler, or exit 3 for an unknown compiler."""
    try:
        platform = platforms.for_compiler(compiler)
    except KeyError as error:
        print(f"{ASK_USER}: {error}", file=sys.stderr)
        sys.exit(EXIT_ASK_USER)
    return (backends.gnu if platform["family_kind"] == "gnu" else backends.clang if platform["family_kind"] == "clang" else backends.ti_legacy), platform


def resolve_project(project_facts, project: Path, build_name: str):
    """Return build_dir, compiler, flags or exit 3 with ASK USER for stale / not built / foreign."""
    installed = project_facts.inventory([project_facts.DEFAULT_ROOT])
    headers = project_facts.syscfg_headers(project)
    entries = project_facts.cproject_builds(project)
    if not entries:
        print(f"{ASK_USER}: no .cproject with builds in {project}", file=sys.stderr)
        sys.exit(EXIT_ASK_USER)
    facts_by_name = {e["name"]: project_facts.build_facts(project, e, headers, installed,
                                                          __import__("platform").system()) for e in entries}
    if build_name not in facts_by_name:
        print(f"{ASK_USER}: unknown build {build_name!r}; builds: {[e['name'] for e in entries]}",
              file=sys.stderr)
        sys.exit(EXIT_ASK_USER)
    facts = facts_by_name[build_name]
    build_dir = project / build_name
    if not facts["built"]:
        print(f"{ASK_USER}: {build_name} was never built; build it in CCS then run c_eval again",
              file=sys.stderr)
        sys.exit(EXIT_ASK_USER)
    for item in facts["foreign"]:
        print(f"{ASK_USER}: {build_name} was generated on {item['os']} ({item['path']}); rebuild on this machine",
              file=sys.stderr)
        sys.exit(EXIT_ASK_USER)
    if facts["stale"]:   # a stale build is used; only an empty build stops (user 2026-11-24)
        print(f"NOTE: stale build used: {facts['stale'][0]}", file=sys.stderr)
    return build_dir, facts


# --------------------------------------------------------------------------- #
# command
# --------------------------------------------------------------------------- #

def _fraction(module, backends, compiler, args, expr, includes, workdir):
    """The value of a floating expression whose value has a fraction, else None. The probes hold each value as `long long`, which cut 0.5 to 0 without a word.
    Integer expressions (and C integer division) give no fraction; a pointer expression does not compile in the test and is left as it is."""
    try:
        if not module.evaluate_one(compiler, args, f"(((double)1.0 * ({expr})) != (double)(long long)({expr}))", includes, workdir):
            return None
        return module.evaluate_one(compiler, args, f"(long long)((double)({expr}) * 1000000000.0)", includes, workdir) / 1000000000
    except backends.CompileError:
        return None


def cmd_eval(compiler: str, args: str, exprs: list[str], includes: list[str],
             platforms, backends, workdir: Path) -> dict:
    """Evaluate each expression in ``exprs`` with the matching compiler-family back end.

    Every expression is compiled in its own probe so one bad expression cannot drop the others; the
    results are returned in the given order. If any expression fails to evaluate, ``EvalError`` is
    raised naming every expression that could not be evaluated (the front end exits 2) -- a missing
    answer never looks like success.

    ``workdir`` is where the compiler is invoked from: the build folder for project mode (so a
    relative ``--cmd_file=...`` response and make-relative include paths resolve), or ``.`` for the
    explicit ``--compiler``/``--flags`` form (whose flags carry absolute paths)."""
    module, platform = _back_end_for(compiler, platforms, backends)
    results: list[dict] = []
    failed: list[str] = []
    for expr in exprs:
        try:
            value = module.evaluate_one(compiler, args, expr, includes, workdir)
            real = _fraction(module, backends, compiler, args, expr, includes, workdir)
            results.append({"expr": expr, "value": value if real is None else real, **({} if real is None else {"type": "floating point (to 9 decimals)"})})
        except backends.CompileError as error:
            # This expression is not a constant (or otherwise fails to compile); remember it with the
            # compiler's own first error line (e.g. an undeclared identifier) and keep going.
            first = next((ln.strip() for ln in str(error).splitlines() if "error" in ln.lower()), "")
            failed.append(f"{expr}  [{first.split('error:', 1)[-1].strip() or 'not a constant'}]")
    if failed:
        raise EvalError("could not evaluate constant expression(s): " + "; ".join(failed)
                        + "\nA name the compiler does not know is defined elsewhere: pass --at FILE:LINE (the line where the"
                        " expression is used) so the macros of that line are in scope, or add --include H.")
    return {
        "results": results,
        "compiler": compiler,
        "unit": platform["unit"],
    }


class Evaluator:
    """`c_eval.py PROJECT --build B --at FILE:LINE EXPR` inside the calling process, for tools that evaluate many expressions
    (firmware_facts constant folds, overwrite_trace values). Same compile command, back end and per-line macro context as the CLI;
    the compile command per source file and the context header per line are computed once. value() gives the value or None.
    2026-12-03: one c_eval process per expression made these tools take 35 s and 146 s per call in the Idc_A runs."""

    def __init__(self, project: Path, build: str):
        import platforms as _pl, backends as _be, project_facts as _pf
        self.project, self.build, self.pl, self.be, self.pf = Path(project), build, _pl, _be, _pf
        self.build_dir = None
        self.cmds, self.headers, self.values = {}, {}, {}

    def _cmd(self, rel: str, source_path: Path):
        if rel not in self.cmds:
            if self.build_dir is None:
                self.build_dir, _f = resolve_project(self.pf, self.project, self.build)
            comp, flgs = self.pf.compile_command(self.project, self.build, source=rel)
            if comp and self.pl.for_compiler(comp)["family_kind"] == "gnu":
                flgs = [*flgs, "-include", str(source_path)]
            self.cmds[rel] = (comp, " ".join(flgs)) if comp else None
        return self.cmds[rel]

    def value(self, rel: str, source_path: Path, line: int, expr: str):
        key = (rel, line, expr)
        if key not in self.values:
            try:
                cmd = self._cmd(rel, source_path)
                if cmd is None:
                    raise EvalError("no compile command")
                if (rel, line) not in self.headers:
                    self.headers[(rel, line)] = str(context_header(Path(source_path), line))
                data = cmd_eval(cmd[0], cmd[1], [expr], [self.headers[(rel, line)]], self.pl, self.be, self.build_dir)
                self.values[key] = data["results"][0]["value"] if data.get("results") else None
            except (Exception, SystemExit):
                self.values[key] = None
        return self.values[key]


# --------------------------------------------------------------------------- #
# output
# --------------------------------------------------------------------------- #

def emit(data: dict) -> None:
    print(json.dumps(data, indent=1))


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

class EvalError(Exception):
    """Raised by the front end when a back end reports a compiler/parse error."""


def context_header(source: Path, line: int) -> Path:
    """A header with the preprocessor directives of ``source`` before ``line`` (comments removed), so a probe
    that includes it sees the macros exactly as that line does; the compiler, not this tool, decides every
    #if. A quoted #include of a file next to the source gets its absolute path (the header lives in /tmp)."""
    import facts_log, tempfile
    rows = [c for c, _ in facts_log.split_comments(source.read_text(encoding="utf-8", errors="replace").splitlines()[:line - 1])]
    out, cont = [], False
    for code in rows:
        s = code.strip()
        if cont or s.startswith("#"):
            m = re.match(r'#\s*include\s*"([^"]+)"', s)
            if m and (source.parent / m.group(1)).is_file():
                s = f'#include "{(source.parent / m.group(1)).resolve()}"'
            out.append(s)
            cont = s.endswith("\\")
    depth = 0                                        # conditionals still open at `line`: close them after the context
    for s in out:
        if re.match(r"#\s*if", s):
            depth += 1
        elif re.match(r"#\s*endif\b", s):
            depth -= 1
    out += ["#endif"] * max(depth, 0)
    path = Path(tempfile.mkdtemp(prefix="c_eval_at_")) / f"at_{source.stem}_{line}.h"
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return path


def _to_ledger(argv, project_dir, at, source, build_name, data) -> None:
    """Each result is a ledger fact (kind value), cited at the --at line when given (spec_ledger.md)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ledger"))
    import ledger
    if ledger.folder() is None:
        return
    base = Path(project_dir).expanduser().resolve() if project_dir else Path(".")
    file, line = "", 0
    if at:
        f, _, ln = at.rpartition(":")
        file, line = str(base / f), int(ln)
    elif source:
        file = str(base / source)
    argv = [a for a in argv if a != "--json"]
    for r in data.get("results", []):
        unit = f" ({data['unit']})" if data.get("unit") and re.search(r"\b(?:sizeof|offsetof)\b", r["expr"]) else ""
        r["fact"] = ledger.record_fact("c_eval", argv, "value", file, line, line, r["expr"], r["value"],
                                       text=f"{r['expr']} = {r['value']}{unit}", name=r["expr"],
                                       build=f"{build_name or ''} ({data.get('compiler', '')})", tool_path=str(Path(__file__).resolve()))


def main(argv=None) -> int:
    project_facts = _load_project_facts()
    platforms = _load_platforms()
    backends = _load_backends()

    tokens = list(argv if argv is not None else sys.argv[1:])
    # Flat interface (no subcommands):
    #   c_eval.py PROJECT --build B [--source FILE] [--include H ...] EXPR [EXPR ...] [--json]
    #   c_eval.py --compiler C --flags "..." [--include H ...] EXPR [EXPR ...] [--json]
    project_dir = None
    build_name = None
    source = None
    compiler = None
    flags = ""
    includes: list[str] = []
    as_json = False
    at = None

    exprs: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--build":
            build_name = tokens[i + 1]; i += 2; continue
        if tok.startswith("--build="):
            build_name = tok.split("=", 1)[1]; i += 1; continue
        if tok == "--source":
            source = tokens[i + 1]; i += 2; continue
        if tok.startswith("--source="):
            source = tok.split("=", 1)[1]; i += 1; continue
        if tok == "--compiler":
            compiler = tokens[i + 1]; i += 2; continue
        if tok.startswith("--compiler="):
            compiler = tok.split("=", 1)[1]; i += 1; continue
        if tok == "--flags":
            flags = tokens[i + 1]; i += 2; continue
        if tok.startswith("--flags="):
            flags = tok.split("=", 1)[1]; i += 1; continue
        if tok == "--at":
            at = tokens[i + 1]; i += 2; continue
        if tok == "--include":
            includes.append(tokens[i + 1]); i += 2; continue
        if tok.startswith("--include="):
            includes.append(tok.split("=", 1)[1]); i += 1; continue
        if tok == "--json":
            as_json = True; i += 1; continue
        if tok == "--":
            # End-of-options marker: it changes nothing here, because a single-dash token (``-1``,
            # ``-7 / 2``) is already treated as an expression and only ``--`` double-dash tokens are
            # flags. Kept so callers can pass ``--`` to force expression mode without breaking the
            # trailing ``--json`` that the test harness appends.
            i += 1; continue
        if tok.startswith("--"):
            # An unknown ``--`` double-dash token is a flag; skip it so it is never mistaken for an
            # expression. (Known ``--`` flags are handled above.)
            i += 1; continue
        # A bare token: the first one (before any --compiler) is the project directory in project
        # mode; every later bare token is a constant expression to evaluate.
        if project_dir is None and compiler is None:
            project_dir = tok
        else:
            exprs.append(tok)
        i += 1

    if not exprs:
        print("usage: c_eval.py PROJECT --build B [--source FILE] [--include H ...] EXPR [EXPR ...] [--json]"
              " | c_eval.py --compiler C --flags \"...\" [--include H ...] EXPR [EXPR ...] [--json]",
              file=sys.stderr)
        return EXIT_COMPILER_ERROR

    try:
        if compiler is not None:
            data = cmd_eval(compiler, flags or "", exprs, includes, platforms, backends, Path("."))
        else:
            if project_dir is None:
                print("usage: c_eval.py PROJECT --build B [--source FILE] [--include H ...] EXPR [EXPR ...] [--json]",
                      file=sys.stderr)
                return EXIT_ASK_USER
            if build_name is None:
                print(f"{ASK_USER}: --build NAME required", file=sys.stderr)
                return EXIT_ASK_USER
            project = Path(project_dir).expanduser().resolve()
            build_dir, _facts = resolve_project(project_facts, project, build_name)
            if at:
                at_file, _, at_line = at.rpartition(":")
                if not at_file or not at_line.isdigit(): raise EvalError(f"--at is FILE:LINE (the line whose macros are in scope), got {at}")
                source = source or at_file
                from linked_resources import resolve_in_project
                at_path = resolve_in_project(project, at_file)
                if at_path is None: raise EvalError(f"no linked or project source {at_file}")
                includes = [str(context_header(at_path, int(at_line)))] + includes
            # Compile command comes from project_facts (the build's real compile recipe, with any
            # @response file expanded), not from a makefile read here.
            comp, flgs = project_facts.compile_command(project, build_name, source=source)
            if not comp:
                print(f"{ASK_USER}: could not determine a compile command for {build_name}",
                      file=sys.stderr)
                return EXIT_ASK_USER
            from linked_resources import resolve_in_project
            if source and platforms.for_compiler(comp)["family_kind"] == "gnu":
                source_path = resolve_in_project(project, source)
                if not source_path:
                    raise EvalError(f"no source file {source}")
                flgs = [*flgs, "-include", str(source_path)]
            data = cmd_eval(comp, " ".join(flgs), exprs, includes, platforms, backends, build_dir)
    except EvalError as error:
        # Compiler failed (non-constant expression, undeclared identifier, ...): print its text and
        # exit 2, exactly as the back end reported it.
        sys.stderr.write(str(error).rstrip() + "\n")
        return EXIT_COMPILER_ERROR
    for r in data.get("results", []):                        # C semantics, but a model read 0 as the duration (gpt-6-luna 2026-11-27)
        if r.get("value") == 0 and "/" in str(r.get("expr", "")):
            r["note"] = "0 is C integer division (the fraction is dropped). For the fraction write one divisor as floating point, e.g. /80000000.0"
    facts_log.record("c_eval", sys.argv[1:] if argv is None else list(argv), data)
    _to_ledger(sys.argv[1:] if argv is None else list(argv), project_dir, at, source, build_name, data)
    if as_json:
        emit(data)
    else:
        print(json.dumps(data, indent=1))
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
