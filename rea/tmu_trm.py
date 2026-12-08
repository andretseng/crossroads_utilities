# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""tmu_trm.py -- extract the TMU instruction table (Table 5-1) from the AM13E230x TRM PDF.

Run with uv:  uv run tmu_trm.py [--pdf PATH] [-o trm_tmu.json]

Input : SPRUJF2A (AM13E230x Microcontrollers Technical Reference Manual) PDF,
        default /home/andre/llm-wiki/RAW/sprujf2a.pdf.
Output: trm_tmu.json -- per instruction: name, description, inputs, outputs,
        equivalent operation, M33 cycles, PDF page, and the verbatim layout-mode
        text lines the facts were parsed from (so every field is checkable).

Parsing rule: pages containing "Table 5-1" are located with pdftotext -layout;
a row starts at a line beginning with a known TMU instruction name; fields are
split on runs of 2+ spaces; continuation lines (column wraps across lines or
pages) extend the row until the next instruction name or table end.  A row that
yields no integer cycles field is kept with cycles=None and a warning -- the
tool never invents a value.

Exit: 0 wrote the json; 2 pdftotext missing / PDF unreadable / table not found.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_PDF = str(Path.home() / "llm-wiki/RAW/sprujf2a.pdf")
INSTRUCTIONS = ["SINPUF32", "COSPUF32", "ATANPUF32", "DIVF32", "QUADF32",
                "SQRTF32", "IEXP2F32", "LOG2F32", "ISQRTF32", "RSCTFLG"]
ROW_START = re.compile(rf"^\s*({'|'.join(INSTRUCTIONS)})\s+(.*)$")


def die(code: int, msg: str):
    sys.stderr.write(f"tmu_trm: {msg}\n")
    sys.exit(code)


def pdf_pages(pdf: Path) -> list[tuple[int, str]]:
    """[(printed-page-hint, layout text)] for the whole PDF via one pdftotext run."""
    out = subprocess.run(["pdftotext", "-layout", str(pdf), "-"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        die(2, f"pdftotext failed on {pdf}: {out.stderr.strip()}")
    pages = out.stdout.split("\f")
    return [(i + 1, p) for i, p in enumerate(pages)]  # 1-based pdftotext page number


def parse_rows(pages: list[tuple[int, str]]):
    """collect Table 5-1 rows; returns (rows, table_pages, warnings)."""
    rows, warnings = [], []
    tpages = [n for n, p in pages if "Table 5-1" in p]
    if not tpages:
        die(2, "no page contains 'Table 5-1' -- wrong PDF or renamed table?")
    tset = set(tpages)
    cur, start = None, min(tpages)
    for n, p in pages:
        if n < start or n > max(tpages) + 1:
            continue
        for line in p.splitlines():
            m = ROW_START.match(line)
            if m:
                if cur:
                    rows.append(cur)
                cur = {"instruction": m.group(1), "page_first": n,
                       "lines": [line.rstrip()]}
                continue
            if cur is not None:
                # stop at page footer/header noise or the Sd:/Sn: legend
                if re.search(r"SPRUJF2A|AM13E230x Microcontrollers|Submit Document|Copyright|www\.ti\.com|^\s*$|^\s*[•·]", line):
                    continue
                if re.match(r"^\s*(Sd|Sn|Sm|Rd|Rn|Rm):", line):
                    rows.append(cur)
                    cur = None
                    continue
                cur["lines"].append(line.rstrip())
        # page boundary: keep cur open only if next page continues the table
        if n not in tset and n > max(tpages):
            if cur:
                rows.append(cur)
                cur = None
    if cur:
        rows.append(cur)

    parsed = []
    for r in rows:
        fields = []
        for ln in r["lines"]:
            fields.extend(f.strip() for f in re.split(r"\s{2,}", ln.strip()) if f.strip())
        # drop the instruction name itself when it split as its own field
        fields = [f for f in fields if f != r["instruction"]] or fields
        cycles = None
        for f in reversed(fields):
            if re.fullmatch(r"\d+", f):
                cycles = int(f)
                break
        inputs = outputs = equivalent = None
        mi = next((f for f in fields if re.match(r"^\d\s*:", f) and re.search(r"S[nm]", f)), None)
        mo = next((f for f in fields if re.match(r"^\d\s*[:=]", f) and "Sd" in f), None)
        me = next((f for f in fields if ("(" in f and re.match(r"^[A-Za-z1 ]", f) and not f[0].isdigit())
                   or f.startswith("Quadrant")), None)
        inputs, outputs, equivalent = mi, mo, me
        desc = " ".join(fields[1:2]) if len(fields) > 1 else None
        if cycles is None:
            warnings.append(f"{r['instruction']}: no integer cycles field found; kept raw lines for review")
        parsed.append({"instruction": r["instruction"], "page": r["page_first"],
                       "cycles_m33": cycles, "inputs": inputs, "outputs": outputs,
                       "equivalent": equivalent, "description": desc,
                       "raw_lines": r["lines"]})
    return parsed, sorted(tset), warnings


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--pdf", default=DEFAULT_PDF)
    ap.add_argument("-o", "--out", default="trm_tmu.json")
    a = ap.parse_args()

    if shutil.which("pdftotext") is None:
        die(2, "pdftotext (poppler-utils) not found on PATH")
    pdf = Path(a.pdf)
    if not pdf.is_file():
        die(2, f"PDF not found: {pdf}")

    rows, tpages, warnings = parse_rows(pdf_pages(pdf))
    got = {r["instruction"] for r in rows}
    missing = [i for i in INSTRUCTIONS if i not in got]
    out = {
        "meta": {
            "generated_by": "tmu_trm.py",
            "doc": "SPRUJF2A AM13E230x TRM (verify doc id on the PDF cover yourself)",
            "pdf": str(pdf),
            "table": "Table 5-1 M33 CDE TMU Instructions",
            "table_pages": tpages,
            "warnings": warnings,
            "missing_instructions": missing,
        },
        "instructions": rows,
    }
    Path(a.out).write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(f"tmu_trm: wrote {a.out}: {len(rows)} rows from pages {tpages}; "
          f"missing={missing or 'none'} warnings={len(warnings)}")
    for w in warnings:
        print(f"  warn: {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
