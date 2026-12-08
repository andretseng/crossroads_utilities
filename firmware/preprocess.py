#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""preprocess.py -- which lines this build compiles, and their expanded text (D2).

A model can reason about preprocessor conditionals, but it cannot see what a *particular*
build actually compiles. This tool asks the real toolchain. Three levels, chosen
automatically; the result always says which level was used.

1. ``build`` -- a CCS build exists. ``project_facts.compile_command(project, build, source=<file>)``
   gives the compiler and flags; the compiler's preprocessor expands the file. clang family runs
   ``-E -dD`` (define lines stay at their line so they count); TI legacy runs
   ``--preproc_with_line`` plus ``--pp_directory`` into a temp dir. ``platforms.for_compiler``
   picks the family. STALE / not built / FOREIGN -> ASK USER, exit 3.

2. ``sdk_make`` -- a file inside an SDK library. ``--sdk-make <library makefile>`` with
   ``--make-var NAME=VALUE``; run ``make -s -n -f <makefile> <vars>`` in the library folder (dry
   run, writes nothing), take the compile line that names the file, drop ``-c``/``-o``/``-MMD`` and
   run ``-E``.

3. ``partial`` -- no build and no makefile. ``--define NAME[=V]`` / ``--undefine NAME`` on known
   symbols only; run ``unifdef`` (``-b`` keeps blank lines so output line numbers equal source line
   numbers). Lines decided by known symbols compile true/false; lines under an ``#if`` with an
   unknown symbol compile null and that symbol is listed in ``unknown_symbols``. Never guess unknown
   symbols.

Line mapping follows the ``# N "file"`` / ``#line N "file"`` markers where the compiler emits them.
The requested file is matched by its RESOLVED path (several headers can end in ``config.h``). A line
is compiled when it has text in the output at its source line number (define lines count via
``-dD``); after each marker, output lines follow source lines one to one (see ``_build_rows``). Checked
on tiarmclang and cl2000 (2026-11-24); cl7x, clpru and armcl output not checked yet.

Standard library + unifdef only. No chip or case names. Work in the tool's own folder.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

EXIT_OK = 0
EXIT_ERROR = 2
EXIT_STALE = 3
ASK_USER = "ASK USER"


# --------------------------------------------------------------------------- #
# project_facts / platforms import (build selection, staleness, FOREIGN)
# --------------------------------------------------------------------------- #

def _load_project_facts():
    here = Path(__file__).resolve().parent / "project_facts.py"
    for cand in (here,):
        if cand.is_file():
            sys.path.insert(0, str(cand.parent))
            import project_facts  # noqa: E402
            return project_facts
    raise RuntimeError("project_facts.py not found")


def _load_platforms():
    here = Path(__file__).resolve().parent / "platforms.py"
    # Prefer the local copy (the front end's own platform table); fall back to the shared one.
    for cand in (here,):
        if cand.is_file():
            sys.path.insert(0, str(cand.parent))
            import platforms  # noqa: E402
            return platforms
    raise RuntimeError("platforms.py not found")


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #

def _shlex_split(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def _resolve(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path))


def _run(cmd: list[str], cwd: str | None = None, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)


# --------------------------------------------------------------------------- #
# output
# --------------------------------------------------------------------------- #

def _emit(data: dict) -> None:
    print(json.dumps(data, indent=1))


def _usage_and_exit() -> int:
    print(
        "usage:\n"
        "  preprocess.py PROJECT --build B FILE [--via INCLUDER.c] [--lines A-B]\n"
        "  preprocess.py --sdk-make MK --make-var K=V... FILE [--lines A-B]\n"
        "  preprocess.py --partial FILE [--define X[=V]] [--undefine Y] [--lines A-B]",
        file=sys.stderr,
    )
    return EXIT_ERROR


# --------------------------------------------------------------------------- #
# line-range parsing
# --------------------------------------------------------------------------- #

def _parse_lines(spec: str | None) -> tuple[int | None, int | None]:
    """Parse ``"A-B"`` or ``"A"`` into (lo, hi); both None means whole file."""
    if not spec:
        return None, None
    if "-" in spec:
        lo, hi = spec.split("-", 1)
        return (int(lo) if lo else None), (int(hi) if hi else None)
    single = int(spec)
    return single, single


def _in_range(line: int, lo: int | None, hi: int | None) -> bool:
    if lo is not None and line < lo:
        return False
    if hi is not None and line > hi:
        return False
    return True


# --------------------------------------------------------------------------- #
# level 1: build
# --------------------------------------------------------------------------- #

def _build_facts(project_facts, project: Path, build_name: str):
    """Return (build_dir, compiler, flags) or exit 3 for stale / not built / FOREIGN."""
    installed = project_facts.inventory([project_facts.DEFAULT_ROOT])
    headers = project_facts.syscfg_headers(project)
    entries = project_facts.cproject_builds(project)
    if not entries:
        print(f"{ASK_USER}: no .cproject with builds in {project}", file=sys.stderr)
        sys.exit(EXIT_ERROR)
    facts_by_name = {e["name"]: project_facts.build_facts(project, e, headers, installed,
                                                          __import__("platform").system()) for e in entries}
    if build_name not in facts_by_name:
        print(f"{ASK_USER}: unknown build {build_name!r}; builds: {[e['name'] for e in entries]}",
              file=sys.stderr)
        sys.exit(EXIT_ERROR)
    facts = facts_by_name[build_name]
    build_dir = project / build_name
    if not facts["built"]:
        print(f"{ASK_USER}: {build_name} was never built; build it in CCS then run preprocess again",
              file=sys.stderr)
        sys.exit(EXIT_ERROR)
    for item in facts["foreign"]:
        print(f"{ASK_USER}: {build_name} was generated on {item['os']} ({item['path']}); rebuild on this machine",
              file=sys.stderr)
        sys.exit(EXIT_ERROR)
    if facts["stale"]:   # a stale build is used; only an empty build stops (user 2026-11-24)
        print(f"NOTE: stale build used: {facts['stale'][0]}", file=sys.stderr)
    return build_dir, facts


def _compile_command(project_facts, project: Path, build_name: str, source: str):
    """Return (compiler, flags) from project_facts, or (None, None)."""
    try:
        comp, flgs = project_facts.compile_command(project, build_name, source=source)
    except TypeError:
        comp, flgs = project_facts.compile_command(project, build_name)
    return comp, flgs


def _clang_preproc(compiler: str, flags: list[str], source: Path, workdir: Path) -> str:
    """Run clang family ``-E -dD -C``; return the expanded text.

    ``-C`` keeps comments in the output so comment lines in an active branch are named by a ``# N``
    marker exactly like code, and can be reported as compiled. ``-dD`` keeps ``#define`` lines at
    their source line so they count."""
    cmd = [compiler] + list(flags) + ["-E", "-dD", "-C", str(source)]
    proc = _run(cmd, cwd=str(workdir))
    if proc.returncode != 0 and not proc.stdout:
        raise RuntimeError(proc.stderr)
    return proc.stdout


def _ti_legacy_preproc(compiler: str, flags: list[str], source: Path, workdir: Path) -> tuple[str, Path]:
    """Run cl2000-style ``--preproc_with_line --pp_directory=<tmp>``.

    Returns (expanded_text, pp_path). The .pp file name is the source name with ``.c``/``.cpp``
    replaced by ``.pp`` (cl2000 writes ``<name>.pp`` into ``--pp_directory``). ``--preproc_macros``
    conflicts with ``--preproc_with_line`` on cl2000, so it is not used."""
    pp_dir = workdir / "pp"
    pp_dir.mkdir(exist_ok=True)
    stem = source.name
    for ext in (".c", ".cpp", ".cc", ".cxx"):
        if stem.endswith(ext):
            stem = stem[: -len(ext)] + ".pp"
            break
    else:
        stem += ".pp"
    pp_path = pp_dir / stem
    cmd = [compiler] + list(flags) + [
        "--preproc_only", "--preproc_with_line", "--preproc_with_comment",
        f"--pp_directory={pp_dir}", "-c", str(source),
    ]
    proc = _run(cmd, cwd=str(workdir))
    if not pp_path.is_file():
        candidates = sorted(pp_dir.glob("*.pp"))
        if not candidates:
            raise RuntimeError(proc.stderr or "ti legacy produced no .pp")
        pp_path = candidates[0]
    return pp_path.read_text(encoding="utf-8", errors="replace"), pp_path


def _counted_lines(expanded: list[str], target: str) -> dict[int, str]:
    """Return {source_line: output_text} for the target file, from the preprocessor's own line markers.

    After a marker ``# N "path"`` (or ``#line N "path"``) the next output line is source line N of that
    path, and every following output line is the next source line, until the next marker. clang and
    the TI legacy compilers both keep this alignment (they emit blank lines or a new marker to resync),
    so the mapping is exact; nothing is guessed. (Replaces an identifier-overlap pairing that put the
    expanded text of a nearby line on the wrong line, 2026-11-24.)"""
    out: dict[int, str] = {}
    in_target = False
    line_no: int | None = None
    for text in expanded:
        m = re.match(r'^#(?:line)?\s+(\d+)\s+"((?:[^"\\]|\\.)*)"', text)
        if m:
            in_target = _resolve(m.group(2)) == target
            line_no = int(m.group(1))
            continue
        if in_target and line_no is not None:
            out[line_no] = text
        if line_no is not None:
            line_no += 1
    return out


def _build_rows(source_path: Path, expanded: list[str], lo: int | None, hi: int | None,
                defines_kept: bool = False) -> list[dict]:
    """Assemble the ``lines`` array from the preprocessor's own output, nothing re-evaluated.

    :func:`_counted_lines` maps every output line to its source line. The output keeps comments
    (clang ``-C``, TI ``--preproc_with_comment``) and ``#define`` lines (clang ``-dD``), and an inactive
    ``#if`` branch comes out blank. So for a source line that is not blank:
    * ``True``  -- its output line has text (a backslash-continued line takes the value of the line it
      continues, because the preprocessor joins them onto that line);
    * ``False`` -- its output line is blank or absent, and it is not a directive;
    * ``None``  -- a directive (``#if``/``#else``/``#include``/...) whose output is blank; the output
      cannot tell whether its branch was active. Blank source lines are ``None``. A ``#define``/``#undef``
      is ``False`` when blank if the run keeps define lines (``defines_kept``: clang/gcc ``-dD``), else ``None``.
    (Replaces a Python re-evaluation of ``#if`` conditions and an assembly ``.loc`` pass, 2026-11-24:
    the re-evaluation marked 268 lines of a cl2000 project as not compiled that the compiler compiled.)"""
    source_lines = source_path.read_text(encoding="utf-8", errors="replace").splitlines()
    counted = _counted_lines(expanded, _resolve(str(source_path)))
    status: dict[int, bool | None] = {}
    for n, text in enumerate(source_lines, start=1):
        out = counted.get(n)
        has_text = bool(out and out.strip())
        stripped = text.strip()
        if n > 1 and source_lines[n - 2].rstrip().endswith("\\") and n - 1 in status:
            status[n] = status[n - 1]
        elif not stripped:
            status[n] = None
        elif has_text:
            status[n] = True
        elif defines_kept and re.match(r"#\s*(define|undef)\b", stripped):
            status[n] = False
        elif stripped.startswith("#"):
            status[n] = None
        else:
            status[n] = False
    rows = []
    for src_line in range(1, len(source_lines) + 1):
        if not _in_range(src_line, lo, hi):
            continue
        compiled = status[src_line]
        out = counted.get(src_line)
        rows.append({
            "line": src_line,
            "compiled": compiled,
            "expanded": out.strip() if compiled and out and out.strip() else None,
        })
    return rows


def _level_build(project_facts, platforms, project: Path, build_name: str, source: str,
                 lo: int | None, hi: int | None, via: str | None = None) -> dict:
    """``via``: a source file of the build that includes ``source`` (a header). The build compiles
    ``via``; the rows are the header's lines in that translation unit, so the includer's own
    ``#define``s and include order apply. Without ``via`` a header is preprocessed alone."""
    build_dir, _facts = _build_facts(project_facts, project, build_name)
    unit = via or source
    compiler, flags = _compile_command(project_facts, project, build_name, unit)
    if not compiler:
        print(f"{ASK_USER}: could not determine a compile command for {build_name}", file=sys.stderr)
        sys.exit(EXIT_ERROR)
    from linked_resources import resolve_in_project
    source_path = resolve_in_project(project, source) or ((project / source) if not Path(source).is_absolute() else Path(source))
    source_path = source_path.resolve()
    unit_path = resolve_in_project(project, unit) or ((project / unit) if not Path(unit).is_absolute() else Path(unit))
    unit_path = unit_path.resolve()
    family = platforms.for_compiler(compiler)["family_kind"]

    with tempfile.TemporaryDirectory(prefix="preprocess_build_") as tmp:
        workdir = Path(tmp)
        if family in ("clang", "gnu"):
            expanded_text = _clang_preproc(compiler, flags, unit_path, workdir)
        else:
            expanded_text, _pp_path = _ti_legacy_preproc(compiler, flags, unit_path, workdir)
    if via and not _counted_lines(expanded_text.splitlines(), _resolve(str(source_path))):
        raise RuntimeError(f"{via} does not include {source} in build {build_name}")


    expanded = expanded_text.splitlines()
    return {
        "level": "build",
        "file": _resolve(str(source_path)),
        "via": _resolve(str(unit_path)) if via else None,
        "command": [compiler] + flags,
        "unknown_symbols": [],
        "lines": _build_rows(source_path, expanded, lo, hi, family in ("clang", "gnu")),
    }


# --------------------------------------------------------------------------- #
# level 2b: plain repo Makefile (make-dir)
# --------------------------------------------------------------------------- #

def _repo_make_compile_line(make_dir: Path, make_file: str | None, target_file: str,
                            makevars: list[str]) -> list[str] | None:
    """Run ``make -s -n -B`` in ``make_dir`` and return the compile line naming ``target_file``.

    ``-B`` (equivalent to ``--always-make``) forces make to re-evaluate even if targets are up to
    date, which is what we want for a dry run of a plain repo Makefile. Writes nothing (``-n``)."""
    cmd = ["make", "-s", "-n", "-B"]
    if make_file:
        cmd += ["-f", str(make_file)]
    cmd += makevars
    cmd.append("all")  # build the default target(s)
    proc = _run(cmd, cwd=str(make_dir))
    target = _resolve(target_file)
    makefile_dir = str(make_dir)
    # The target as written in the recipe is relative to the make dir; resolve it the same way so the
    # per-token comparison below matches.
    target_in_make = _resolve(os.path.join(makefile_dir, target_file))
    for line in proc.stdout.splitlines():
        stripped = line.lstrip()
        first = stripped.split(" ", 1)[0]
        # A real compile command starts with a compiler: either an existing path (``/usr/bin/gcc`` or
        # ``./gcc``) or a bare name on PATH (``gcc``). This also skips ``echo ...`` recipe lines.
        is_exe = os.path.exists(first) or os.path.exists(first + (".exe" if os.name == "nt" else ""))
        if not is_exe and not first.startswith(("/", "./")):
            first_abs = shutil.which(first)
            if first_abs is None:
                continue
        if target_file.split("/")[-1] not in line:
            continue
        tokens = _shlex_split(line)
        out: list[str] = []
        skip_next = False
        for tok in tokens:
            if skip_next:
                skip_next = False
                continue
            if tok in ("-c", "-MMD", "-MF", "-MP", "-MQ"):
                continue
            if tok == "-o":
                skip_next = True
                continue
            if tok.startswith("-o"):
                continue
            out.append(tok)
            cand = tok if os.path.isabs(tok) else os.path.join(makefile_dir, tok)
            if cand == target_in_make or _resolve(cand) == target:
                return out
    return None


def _level_make(platforms, make_dir: Path, make_file: str | None, source: str, makevars: list[str],
                lo: int | None, hi: int | None) -> dict:
    """Plain-repo level: ``make -s -n -B`` in a repo, take the compile line naming FILE, then run the
    compiler's preprocessor. ``level`` is ``"make"``."""
    make_dir = make_dir.resolve()
    compile_line = _repo_make_compile_line(make_dir, make_file, source, makevars)
    if not compile_line:
        print(f"{ASK_USER}: no compile line naming {source} in makefile in {make_dir}", file=sys.stderr)
        sys.exit(EXIT_ERROR)
    compiler = compile_line[0]
    flags = compile_line[1:]
    family = platforms.for_compiler(compiler)["family_kind"]
    # The recipe's source token is relative to the make dir; resolve it there (fall back to cwd for
    # an absolute or already-resolved path).
    source_path = Path(source)
    if not source_path.is_absolute():
        source_path = (make_dir / source_path).resolve()
    source_path = source_path.resolve()
    source = Path(source_path)
    # Drop the trailing source token and make makefile-relative -I paths absolute.
    makefile_dir = str(make_dir)
    while flags:
        cand = flags[-1]
        if os.path.isabs(cand) and _resolve(cand) == source_path:
            flags.pop()
        elif not os.path.isabs(cand) and _resolve(os.path.join(makefile_dir, cand)) == source_path:
            flags.pop()
        else:
            break
    for idx, flag in enumerate(flags):
        if flag.startswith("-I") and len(flag) > 2 and not os.path.isabs(flag[2:]) and not os.path.exists(flag[2:]):
            flags[idx] = "-I" + os.path.join(makefile_dir, flag[2:])

    with tempfile.TemporaryDirectory(prefix="preprocess_make_") as tmp:
        workdir = Path(tmp)
        if family == "clang" or family == "gnu":
            expanded_text = _clang_preproc(compiler, flags, source, workdir)
        else:
            expanded_text, _ = _ti_legacy_preproc(compiler, flags, source, workdir)


    expanded = expanded_text.splitlines()
    return {
        "level": "make",
        "file": _resolve(str(source_path)),
        "command": compile_line,
        "unknown_symbols": [],
        "lines": _build_rows(source, expanded, lo, hi, family in ("clang", "gnu")),
    }


# --------------------------------------------------------------------------- #
# level 2: sdk_make
# --------------------------------------------------------------------------- #

def _sdk_make_compile_line(makefile: Path, target_file: str, makevars: list[str]) -> list[str] | None:
    """Run ``make -s -n -f <makefile> <vars>`` in the makefile folder and return the compile line
    that names ``target_file`` (as tokens), or None."""
    cmd = ["make", "-s", "-n", "-f", str(makefile)] + makevars
    proc = _run(cmd, cwd=str(makefile.parent))
    target = _resolve(target_file)
    makefile_dir = str(makefile.parent)
    for line in proc.stdout.splitlines():
        # Skip echo / recipe-continuation lines: only real compile commands start with an
        # executable path (the compiler). This avoids matching ``echo Compiling: ...psc.c`` lines.
        stripped = line.lstrip()
        first = stripped.split(" ", 1)[0]
        if not (first.startswith("/") or first.startswith("./")) or not os.path.exists(first):
            continue
        if target_file.split("/")[-1] not in line:
            continue
        tokens = _shlex_split(line)
        out: list[str] = []
        skip_next = False
        for tok in tokens:
            if skip_next:
                skip_next = False
                continue
            if tok in ("-c", "-MMD", "-MF", "-MP", "-MQ"):
                continue
            if tok == "-o":
                skip_next = True
                continue
            if tok.startswith("-o"):
                continue
            out.append(tok)
            # Resolve the source token relative to the makefile directory (the recipe uses paths
            # relative to the makefile), and compare against the resolved target.
            cand = tok if os.path.isabs(tok) else os.path.join(makefile_dir, tok)
            if cand == target_file or _resolve(cand) == target:
                return out
    return None


def _level_sdk_make(platforms, makefile: Path, target_file: str, makevars: list[str],
                    lo: int | None, hi: int | None) -> dict:
    compile_line = _sdk_make_compile_line(makefile, target_file, makevars)
    if not compile_line:
        print(f"{ASK_USER}: no compile line naming {target_file} in makefile {makefile}", file=sys.stderr)
        sys.exit(EXIT_ERROR)
    compiler = compile_line[0]
    flags = compile_line[1:]
    family = platforms.for_compiler(compiler)["family_kind"]
    source_path = _resolve(target_file)
    source = Path(source_path)
    # The compile line carries the source as its final token (possibly a makefile-relative path);
    # drop any trailing token that resolves to the target so the compiler is invoked with the
    # absolute source path instead.
    while flags:
        cand = flags[-1]
        if os.path.isabs(cand) and _resolve(cand) == source_path:
            flags.pop()
        elif not os.path.isabs(cand) and _resolve(os.path.join(str(makefile.parent), cand)) == source_path:
            flags.pop()
        else:
            break
    # The recipe uses makefile-relative -I paths; the compiler is run from a temp dir, so make them
    # absolute relative to the makefile directory.
    makefile_dir = str(makefile.parent)
    for idx, flag in enumerate(flags):
        if flag.startswith("-I") and len(flag) > 2 and not os.path.isabs(flag[2:]) and not os.path.exists(flag[2:]):
            flags[idx] = "-I" + os.path.join(makefile_dir, flag[2:])
    with tempfile.TemporaryDirectory(prefix="preprocess_sdk_") as tmp:
        workdir = Path(tmp)
        if family in ("clang", "gnu"):
            expanded_text = _clang_preproc(compiler, flags, source, workdir)
        else:
            expanded_text, _pp_path = _ti_legacy_preproc(compiler, flags, source, workdir)


    expanded = expanded_text.splitlines()
    return {
        "level": "sdk_make",
        "file": source_path,
        "command": compile_line,
        "unknown_symbols": [],
        "lines": _build_rows(source, expanded, lo, hi, family in ("clang", "gnu")),
    }


# --------------------------------------------------------------------------- #
# level 3a: partial seeded from a .cproject (from-cproject)
# --------------------------------------------------------------------------- #

def _unresolved(defs: list[str]) -> list[str]:
    """Return the defines that reference an unresolved ``${...}`` variable, in first-seen order."""
    out: list[str] = []
    for d in defs:
        if "${" in d and d not in out:
            out.append(d)
    return out


def _level_from_cproject(project_facts, platforms, cproject: str, build_name: str,
                         source: str, defines: dict[str, str | None], undefs: set[str],
                         lo: int | None, hi: int | None) -> dict:
    """Partial mode whose known symbols come from a build's ``.cproject`` defines/undefines.

    Entries containing an unresolved ``${...}`` are NOT known -- they are listed in ``unresolved``
    (such a variable may define symbols we cannot see). Explicit ``--define``/``--undefine`` are
    added on top. The rest of partial mode (unifdef + conditional walk) then runs with this seed."""
    project = Path(cproject).expanduser().resolve()
    entries = project_facts.cproject_builds(project)
    if build_name is None:
        print(f"{ASK_USER}: --from-cproject needs --build NAME; builds: {[e['name'] for e in entries]}",
              file=sys.stderr)
        sys.exit(EXIT_ERROR)
    entry = next((e for e in entries if e["name"] == build_name), None)
    if entry is None:
        print(f"{ASK_USER}: unknown build {build_name!r} in {project / '.cproject'}; builds: "
              f"{[e['name'] for e in entries]}", file=sys.stderr)
        sys.exit(EXIT_ERROR)

    # Known symbols: the concrete (unresolved-${}) defines plus the undefines. Unresolved ${...} go
    # to ``unresolved`` and are deliberately NOT treated as known.
    known: set[str] = set()
    for d in entry.get("defines", []):
        if "${" not in d:
            known.add(d)
    for u in entry.get("undefines", []):
        known.add(u)
    unresolved = _unresolved(entry.get("defines", []))

    # Apply command-line --define/--undefine on top. Undefines are removed from ``known`` so unifdef
    # actually drops them (a command-line --undefine overrides a cproject --define).
    for k in defines:
        known.add(k)
    for u in undefs:
        known.add(u)
        known.discard(u)
    known -= undefs

    source_path = Path(source)
    if not source_path.is_absolute():
        source_path = Path.cwd() / source_path
    source_path = source_path.resolve()

    data = _run_partial_from(source_path, known, undefs, lo, hi)
    data["level"] = "partial"
    data["command"] = None
    data["unresolved"] = unresolved
    data["defines_source"] = "cproject (inferred) + command line" if (defines or undefs) else "cproject (inferred)"
    return data


def _run_partial_from(source_path: Path, known: set[str], undefs: set[str],
                      lo: int | None, hi: int | None) -> dict:
    """Run unifdef and the conditional walk with a precomputed ``known`` symbol set.

    Shared by plain ``--partial`` (``known`` = command-line defines plus undefines) and
    ``--from-cproject`` (``known`` = the cproject seed plus command line). ``undefs`` are the symbols
    explicitly undefined (so unifdef drops them) and ``known`` are the symbols treated as defined.
    Returns the full result dict minus the ``defines_source`` / ``unresolved`` fields the caller
    sets."""
    source_lines = source_path.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(source_lines)

    # Build the unifdef argument list from ``known``: undefines first (-U), then defines (-D).
    args = ["unifdef", "-b"]
    for name in sorted(undefs):
        args.append(f"-U{name}")
    for name in sorted(known):
        args.append(f"-D{name}")
    args.append(str(source_path))

    proc = _run(args, timeout=120)
    if proc.returncode not in (0, 1):
        print(f"{ASK_USER}: unifdef error: {proc.stderr.strip() or proc.stdout.strip()}", file=sys.stderr)
        sys.exit(EXIT_ERROR)

    out_lines = proc.stdout.splitlines()
    # unifdef -b keeps blank lines for removed content, so output line N corresponds to source line N.
    kept: list[bool] = [False] * (total + 1)  # 1-indexed; True when output line N is non-blank
    for idx, line in enumerate(out_lines, start=1):
        if idx > total:
            break
        kept[idx] = bool(line.strip())

    def cond_tokens(expr: str) -> list[str]:
        """Identifier tokens in a #if/#elif expression, ignoring ``defined``."""
        expr = re.sub(r"defined\s*\(\s*\w+\s*\)", " ", expr)  # drop defined(X)
        return re.findall(r"\b[A-Za-z_]\w*\b", expr)

    def unknown_in(expr: str) -> list[str]:
        """Unknown symbols referenced in ``expr`` (not known, not an explicit undef, not a number,
        not ``defined``)."""
        found: list[str] = []
        for tok in cond_tokens(expr):
            if tok in known or tok in undefs or tok == "defined":
                continue
            if re.fullmatch(r"[-+]?0x[0-9a-fA-F]+|[-+]?\d+", tok):
                continue
            if tok not in found:
                found.append(tok)
        return found

    # Walk the source once, tracking conditional nesting, and record per-line whether the line lies
    # inside an unknown-controlled, not-yet-taken branch. A frame is (start_line, branch_unknown,
    # taken); branch_unknown is True if any branch in the #if chain references an unknown symbol.
    unknown: list[str] = []
    unknown_set: set[str] = set()

    def note_unknown(tok: str) -> None:
        if tok not in unknown_set:
            unknown_set.add(tok)
            unknown.append(tok)

    stack2: list[tuple[int, bool, bool]] = []
    unknown_controlled: list[bool] = [False] * (total + 2)
    for idx, raw in enumerate(source_lines, start=1):
        s = raw.strip()
        m_if = re.match(r"^#\s*(if|ifdef|ifndef)\b(.*)$", s)
        m_elif = re.match(r"^#\s*elif\b(.*)$", s)
        m_else = re.match(r"^#\s*else\b", s)
        m_endif = re.match(r"^#\s*endif\b", s)
        if m_if:
            expr = m_if.group(2).strip()
            unk = unknown_in(expr)
            for u in unk:
                note_unknown(u)
            parent_unknown = any(f[1] for f in stack2)
            branch_unknown = parent_unknown or bool(unk)
            stack2.append((idx, branch_unknown, False))
            continue
        if m_elif:
            if stack2:
                start, branch_unknown, taken = stack2.pop()
                expr = m_elif.group(1).strip()
                unk = unknown_in(expr)
                for u in unk:
                    note_unknown(u)
                new_branch_unknown = any(f[1] for f in stack2) or bool(unk)
                stack2.append((start, new_branch_unknown, taken or not new_branch_unknown))
            continue
        if m_else:
            if stack2:
                start, branch_unknown, taken = stack2.pop()
                # #else is unknown-controlled iff any branch in the #if chain was unknown-controlled.
                stack2.append((start, branch_unknown, taken or not branch_unknown))
            continue
        if m_endif:
            if stack2:
                stack2.pop()
            continue
        # Non-directive line: unknown-controlled iff some open branch is unknown-controlled and not
        # yet taken (unifdef kept it, but we cannot say it is built).
        unknown_controlled[idx] = any(f[1] and not f[2] for f in stack2)

    rows = []
    for src_line in range(1, total + 1):
        if not _in_range(src_line, lo, hi):
            continue
        kept_flag = kept[src_line]
        uc = unknown_controlled[src_line]
        if uc:
            # Under an unknown-controlled conditional: not built, regardless of what unifdef kept.
            compiled = None
        elif not kept_flag:
            # unifdef removed it (surrounding conditional not taken).
            compiled = False
        else:
            compiled = True
        rows.append({
            "line": src_line,
            "compiled": compiled,
            "expanded": source_lines[src_line - 1] if 0 <= src_line - 1 < total else None,
        })
    return {
        "file": _resolve(str(source_path)),
        "unknown_symbols": unknown,
        "lines": rows,
    }


# --------------------------------------------------------------------------- #
# level 3: partial (unifdef, command-line symbols only)
# --------------------------------------------------------------------------- #

def _level_partial(source: str, defines: dict[str, str | None], undefs: set[str],
                   lo: int | None, hi: int | None) -> dict:
    source_path = Path(source)
    if not source_path.is_absolute():
        source_path = Path.cwd() / source_path
    source_path = source_path.resolve()

    # ``known`` = command-line defines only; undefines are passed separately so unifdef drops them
    # (they must not also be passed as -D, which would re-define them).
    known = set(defines.keys())
    data = _run_partial_from(source_path, known, undefs, lo, hi)
    data["level"] = "partial"
    data["command"] = None
    data["unresolved"] = []
    data["defines_source"] = "command line"
    return data




# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main(argv=None) -> int:
    project_facts = _load_project_facts()
    platforms = _load_platforms()

    tokens = list(argv if argv is not None else sys.argv[1:])
    project_dir = None
    build_name = None
    sdk_make = None
    make_dir = None
    make_file = None
    from_cproject = None
    partial = False
    makevars: list[str] = []
    source = None
    lines_spec = None
    defines: dict[str, str | None] = {}
    undefs: set[str] = set()
    as_json = False
    via = None

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--build":
            build_name = tokens[i + 1]; i += 2; continue
        if tok.startswith("--build="):
            build_name = tok.split("=", 1)[1]; i += 1; continue
        if tok == "--sdk-make":
            sdk_make = tokens[i + 1]; i += 2; continue
        if tok.startswith("--sdk-make="):
            sdk_make = tok.split("=", 1)[1]; i += 1; continue
        if tok == "--make-dir":
            make_dir = tokens[i + 1]; i += 2; continue
        if tok.startswith("--make-dir="):
            make_dir = tok.split("=", 1)[1]; i += 1; continue
        if tok == "--make-file":
            make_file = tokens[i + 1]; i += 2; continue
        if tok.startswith("--make-file="):
            make_file = tok.split("=", 1)[1]; i += 1; continue
        if tok == "--from-cproject":
            from_cproject = tokens[i + 1]; i += 2; continue
        if tok.startswith("--from-cproject="):
            from_cproject = tok.split("=", 1)[1]; i += 1; continue
        if tok == "--make-var":
            makevars.append(tokens[i + 1]); i += 2; continue
        if tok == "--partial":
            partial = True; i += 1; continue
        if tok == "--define":
            spec = tokens[i + 1]; i += 2
            if "=" in spec:
                k, v = spec.split("=", 1)
                defines[k] = v
            else:
                defines[spec] = None
            continue
        if tok.startswith("--define="):
            spec = tok.split("=", 1)[1]
            if "=" in spec:
                k, v = spec.split("=", 1)
                defines[k] = v
            else:
                defines[spec] = None
            i += 1; continue
        if tok == "--undefine":
            undefs.add(tokens[i + 1]); i += 2; continue
        if tok.startswith("--undefine="):
            undefs.add(tok.split("=", 1)[1]); i += 1; continue
        if tok == "--lines":
            lines_spec = tokens[i + 1]; i += 2; continue
        if tok.startswith("--lines="):
            lines_spec = tok.split("=", 1)[1]; i += 1; continue
        if tok == "--via":
            via = tokens[i + 1]; i += 2; continue
        if tok == "--json":
            as_json = True; i += 1; continue
        if tok.startswith("-"):
            i += 1; continue
        # Positional: for --partial/--sdk-make/--make-dir the first is the source file, otherwise the
        # first is the project directory and the second is the source file.
        if partial or sdk_make is not None or make_dir is not None or from_cproject is not None:
            if source is None:
                source = tok
        elif project_dir is None:
            project_dir = tok
        elif source is None:
            source = tok
        i += 1

    if source is None:
        return _usage_and_exit()

    lo, hi = _parse_lines(lines_spec)

    try:
        if partial and from_cproject is not None:
            # Partial mode seeded from a .cproject build's defines/undefines.
            data = _level_from_cproject(project_facts, platforms, from_cproject, build_name,
                                        source, defines, undefs, lo, hi)
        elif partial:
            data = _level_partial(source, defines, undefs, lo, hi)
        elif make_dir is not None:
            data = _level_make(platforms, Path(make_dir).expanduser(), make_file, source, makevars, lo, hi)
        elif sdk_make is not None:
            data = _level_sdk_make(platforms, Path(sdk_make).expanduser(), source, makevars, lo, hi)
        elif build_name is not None and project_dir is not None:
            project = Path(project_dir).expanduser().resolve()
            data = _level_build(project_facts, platforms, project, build_name, source, lo, hi, via)
        else:
            return _usage_and_exit()
    except subprocess.TimeoutExpired:
        print(f"{ASK_USER}: compiler timed out", file=sys.stderr)
        return EXIT_ERROR
    except RuntimeError as error:
        print(f"{ASK_USER}: {error}", file=sys.stderr)
        return EXIT_ERROR

    if as_json:
        _emit(data)
    else:
        print(json.dumps(data, indent=1))
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
