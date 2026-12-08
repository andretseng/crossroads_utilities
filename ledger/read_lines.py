#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""read_lines.py FILE:A-B [FILE:A-B ...] : show exact text lines and write each as a ledger fact (spec_ledger.md §9 Q1).

For any text file no other tool covers (Python, shell, linker scripts, makefiles, JSON, vault notes as text).
It writes kind=line facts with file:line and sha256 and nothing else: it never infers a value or what hardware
does, and never writes doc facts. For C/C++ and headers of a build use firmware_facts.py (compiled view).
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


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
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
        if path.suffix.lower() in C_SUFFIXES:
            # v2r9 2026-11-24: Ornith read config.h with this tool, took the inactive `#ifdef IO_PIN_PA27` branch as a fact and answered PA27;
            # the build defines another pin. Plain text does not know which preprocessor branch is compiled.
            print(f"{cite}: C/C++ source is not read as plain text (it hides which #if branch is compiled). "
                  f"Use firmware_facts.py PROJECT --build B {path.name}:{m.group(2)}" + (f"-{m.group(3)}" if m.group(3) else ""))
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
        if not 1 <= a <= b or a > total or b - a + 1 > MAX:
            print(f"{cite}: range outside the file ({total} lines) or over {MAX} lines")
            rc = 2
            continue
        # WatchWindowVariables, 2026-12-02: a one-line file read as 1-40 failed and cost a retry. The end of the file is not an error: read up to it and say so.
        clipped = b > total
        b = min(b, total)
        for n in range(a, b + 1):
            text = rows[n - 1]
            fid = ledger.record_fact("read_lines", [f"{path}:{a}-{b}"], "line", str(path), n, n, text.strip(), text.strip(),
                                     text=text, tool_path=me)
            print(f"{'[' + fid + '] ' if fid else ''}{path.name}:{n}: {text}")
        print(f"{path.name}: read lines {a}-{b} of {total}" + (" (end of file; the range asked for ran past it)" if clipped else " (end of file)" if b == total else f"; lines {b + 1}-{total} not read"))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
