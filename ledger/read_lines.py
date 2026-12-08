#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""read_lines.py [--no-build] FILE:A-B [FILE:A-B ...] : show exact text lines and write each as a ledger fact (spec_ledger.md §9 Q1).

For any text file no other tool covers (Python, shell, linker scripts, makefiles, JSON, vault notes as text).
It writes kind=line facts with file:line and sha256 and nothing else: it never infers a value or what hardware
does, and never writes doc facts. For C/C++ and headers of a build use firmware_facts.py (compiled view).
--no-build: C/C++ files when there is no project build to compile them with (a task given only a linked image, an SDK
header read on its own). Comments are removed, and every line inside #if/#ifdef/#else is marked with its condition,
because without a build it is not known which branch is compiled (2026-12-08: the AES run had no legal way to read
an SDK header and used a forbidden project as PROJECT).
Output: `[F12] file:N: text`. Without $LEDGER_DIR it only prints. Standard library only.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ledger  # noqa: E402

C_SUFFIXES = {".c", ".h", ".cc", ".cpp", ".hpp", ".cxx", ".hh"}
MAX = 400                                     # lines per cite
PP = re.compile(r"\s*#\s*(if|ifdef|ifndef|elif|else|endif)\b(.*)")


def strip_comments(rows):
    """The rows with C/C++ comments blanked out (strings and char literals kept); line count unchanged."""
    out, in_block = [], False
    for row in rows:
        res, i, q = [], 0, None
        while i < len(row):
            c, nxt = row[i], row[i:i + 2]
            if in_block:
                if nxt == "*/":
                    in_block, i = False, i + 2
                else:
                    i += 1
                continue
            if q:
                res.append(c)
                if c == "\\" and i + 1 < len(row):
                    res.append(row[i + 1]); i += 2; continue
                if c == q:
                    q = None
                i += 1
                continue
            if nxt == "//":
                break
            if nxt == "/*":
                in_block, i = True, i + 2
                continue
            if c in "\"'":
                q = c
            res.append(c)
            i += 1
        out.append("".join(res).rstrip())
    return out


def conditions(rows):
    """For each row, the stack of preprocessor conditions it sits in, e.g. ['#ifdef DEBUG', '#else of #if X > 1']."""
    stack, out = [], []
    for i, row in enumerate(rows):
        m = PP.match(row)
        if m and m.group(1) in ("if", "ifdef", "ifndef"):
            out.append([c for c in stack if c])     # the directive line itself belongs to the outer level
            name = m.group(2).strip()
            nxt = next((r for r in rows[i + 1:] if r.strip()), "")
            guard = m.group(1) == "ifndef" and re.match(rf"\s*#\s*define\s+{re.escape(name)}\b", nxt)
            stack.append("" if guard else f"#{m.group(1)} {name}")   # an include guard is not a branch choice: not shown
            continue
        if m and m.group(1) in ("elif", "else") and stack:
            first = stack[-1].split(" of ", 1)[-1] if " of " in stack[-1] else stack[-1]
            stack[-1] = f"#{m.group(1)}{' ' + m.group(2).strip() if m.group(1) == 'elif' else ''} of {first}"
            out.append([c for c in stack[:-1] if c])
            continue
        if m and m.group(1) == "endif" and stack:
            stack.pop()
            out.append([c for c in stack if c])
            continue
        out.append([c for c in stack if c])
    return out


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    no_build = "--no-build" in args
    args = [a for a in args if a != "--no-build"]
    if not args:
        print(__doc__.splitlines()[0], file=sys.stderr)
        return 2
    rc = 0
    me = str(Path(__file__).resolve())
    for cite in args:
        m = re.fullmatch(r"(.+?):(\d+)(?:-(\d+))?", cite)
        if not m:
            print(f"{cite}: not FILE:A or FILE:A-B")
            rc = 2
            continue
        path = Path(m.group(1)).expanduser().resolve()
        is_c = path.suffix.lower() in C_SUFFIXES
        if is_c and not no_build:
            # v2r9 2026-11-24: Ornith read config.h with this tool, took the inactive `#ifdef IO_PIN_PA27` branch as a fact and answered PA27;
            # the build defines another pin. Plain text does not know which preprocessor branch is compiled.
            print(f"{cite}: C/C++ source is not read as plain text (it hides which #if branch is compiled). "
                  f"Use firmware_facts.py PROJECT --build B {path}:{m.group(2)}" + (f"-{m.group(3)}" if m.group(3) else "") +
                  f". Only when there is no project build to use (a task given only an image, an SDK header on its own): "
                  f"read_lines.py --no-build {cite} (comments removed, #if branches marked as not known).")
            rc = 2
            continue
        a, b = int(m.group(2)), int(m.group(3) or m.group(2))
        try:
            rows = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as e:
            print(f"{cite}: {e.strerror}")
            rc = 2
            continue
        total = len(rows)
        conds = None
        if is_c:
            conds = conditions(rows)
            rows = strip_comments(rows)
        if not 1 <= a <= b or a > total or b - a + 1 > MAX:
            print(f"{cite}: range outside the file ({total} lines) or over {MAX} lines")
            rc = 2
            continue
        # WatchWindowVariables, 2026-12-02: a one-line file read as 1-40 failed and cost a retry. The end of the file is not an error: read up to it and say so.
        clipped = b > total
        b = min(b, total)
        if is_c:
            print(f"{path.name}: NO BUILD: comments removed; a line marked [#if ...] is inside a preprocessor conditional and "
                  f"whether it is compiled is NOT known without a build (do not state it as compiled).")
        for n in range(a, b + 1):
            text = rows[n - 1]
            if is_c and conds[n - 1]:
                text = f"[{' / '.join(conds[n - 1])}] {text}"
            fid = ledger.record_fact("read_lines", [f"{path}:{a}-{b}"], "line", str(path), n, n, text.strip(), text.strip(),
                                     text=text, tool_path=me)
            print(f"{'[' + fid + '] ' if fid else ''}{path.name}:{n}: {text}")
        print(f"{path.name}: read lines {a}-{b} of {total}" + (" (end of file; the range asked for ran past it)" if clipped else " (end of file)" if b == total else f"; lines {b + 1}-{total} not read"))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
