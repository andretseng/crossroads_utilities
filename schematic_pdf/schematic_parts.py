#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pymupdf>=1.27,<3"]
# ///
"""schematic_parts.py PDF [--page N] DESIGNATOR [DESIGNATOR ...] | --all : the value printed with each part on a schematic PDF
(2026-12-04, e63 bus-voltage run: the model found R53 on the page with pdf_facts but could not tell which printed value is R53's, so the
real bus voltage behind the firmware thresholds was left open).

Method: `pdftotext -bbox` word positions. A part's value is the value-looking word printed closest below the designator and roughly left-aligned
with it (OrCAD Capture PDF export: designator on one line, value on the next). The nearest candidate is printed; a second candidate at almost the
same distance is printed as AMBIGUOUS. Families: schematic PDFs with a text layer where values sit under designators (OrCAD Capture export).
Not covered, and printed as such: which net or pin a part is connected to (wires are graphics, not text: read that from the drawing), parts
whose value is printed neither under the designator nor to its right on the same line, scanned PDFs without a text layer (fails loudly).
Standard library + poppler pdftotext."""
from __future__ import annotations

import argparse
import re
import subprocess
import sys

WORD = re.compile(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">([^<]*)</word>')
PAGE = re.compile(r"<page ")
DESIG = re.compile(r"^(?:R|RS|C|L|D|U|Q|Y|J|CN|TP|F|FB|PAD)\d+[A-Z]?$")
PASSIVE = re.compile(r"^(?:R|RS|C)\d")                                                # value = a number with unit/suffix
RAIL = re.compile(r"^\d+(?:\.\d+)?V$")                                               # 3.3V, 5V: a power label, not a value
PASSIVE_VALUE = re.compile(r"^\d+(?:\.\d+)?[pnuµmkKMGR]?\d*[A-Za-z]*(?:[_/%].*)?$")
JUMPER_VALUE = re.compile(r"^\*?(?:Short|Open|Jumper|NetTie)(?:_\w+)?$", re.I)   # *Short_0201: a zero-ohm link (E63 R74, 2026-12-05 task 12)
PART_NUMBER = re.compile(r"^(?=.*[A-Z])(?=.*\d)[A-Z0-9][A-Z0-9\-()./]{5,}$")            # e.g. AM13E23019RGZ, MMZ1005B601CT000; no '_' (net labels)


def looks_like_value(desig: str, text: str) -> bool:
    """A pin number (bare integer) or a net label (IS_B, CAN_RX) is never a value."""
    if text.isdigit() or RAIL.match(text):
        return False
    if JUMPER_VALUE.match(text):
        return True
    return bool(PASSIVE_VALUE.match(text)) if PASSIVE.match(desig) else bool(PART_NUMBER.match(text) or PASSIVE_VALUE.match(text))


DX, DY, TIE, RIGHT = 40.0, 25.0, 2.0, 120.0
DY_IC = 45.0                                         # E63 U7: INA181A2IDCKR 33 pt under the designator          # points: left-alignment window, how far below, and what counts as "the same distance"


def words_by_page(pdf: str, page: int | None) -> dict[int, list]:
    cmd = ["pdftotext", "-bbox"] + (["-f", str(page), "-l", str(page)] if page else []) + [pdf, "-"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise SystemExit(f"schematic_parts: pdftotext failed: {r.stderr.strip()[:300]}")
    out, n = {}, (page or 1) - 1
    for chunk in PAGE.split(r.stdout)[1:]:
        n += 1
        out[n] = [(float(a), float(b), float(c), float(d), t) for a, b, c, d, t in WORD.findall(chunk)]
    return drop_net_labels(pdf, out)


def drop_net_labels(pdf: str, pages: dict) -> dict:
    """OrCAD prints net labels and off-page names red (0xff0000); a red word is never a value (2026-12-05: U7's value read as the
    REF1V65 label). Needs PyMuPDF; without it the words are kept as they are."""
    try:
        import pymupdf as fitz
    except ImportError:
        return pages
    doc = fitz.open(pdf)
    for n, words in pages.items():
        red = [sp["bbox"] for b in doc[n - 1].get_text("dict")["blocks"] for ln in b.get("lines", []) for sp in ln["spans"]
               if sp["color"] == 0xFF0000 and sp["text"].strip()]
        pages[n] = [w for w in words if not any(abs(w[0] - r[0]) < 1 and abs(w[1] - r[1]) < 1.5 for r in red)]
    return pages


def value_of(words: list, d: tuple) -> list:
    x0, y0 = d[0], d[1]
    dy = DY if PASSIVE.match(d[4]) else DY_IC                 # an IC prints its part number under the body, below the pins
    cands = [w for w in words if w is not d and not DESIG.match(w[4]) and looks_like_value(d[4], w[4]) and abs(w[0] - x0) < DX and 0 < w[1] - y0 < dy]
    # a value word clearly nearer another designator is that one's (2026-12-05: R74's "*Short_0201" sits as far from R13 as R13's value)
    def dist(e, w):
        return (w[1] - e[1]) + abs(w[0] - e[0]) if abs(w[0] - e[0]) < DX and 0 < w[1] - e[1] < DY else 1e9
    def best(e):                                             # e's own nearest value-looking word below it
        ws = [w for w in words if not DESIG.match(w[4]) and looks_like_value(e[4], w[4]) and dist(e, w) < 1e9]
        return min(ws, key=lambda w: dist(e, w)) if ws else None
    others = [e for e in words if e is not d and DESIG.match(e[4])]
    cands = [w for w in cands if not any(dist(e, w) < dist(d, w) - TIE and best(e) is w for e in others)]
    cands.sort(key=lambda w: (w[1] - y0) + abs(w[0] - x0))
    if not cands:                                            # value printed to the right on the same line (R3 ---- 4.02K_1%_4)
        cands = [w for w in words if w is not d and not DESIG.match(w[4]) and looks_like_value(d[4], w[4])
                 and abs(w[1] - y0) < 4 and 0 < w[0] - d[2] < RIGHT]
        cands.sort(key=lambda w: w[0] - d[2])
        return [(w[4], w[0] - d[2]) for w in cands[:2]]
    return [(w[4], (w[1] - y0) + abs(w[0] - x0)) for w in cands[:2]]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("pdf"); p.add_argument("designators", nargs="*")
    p.add_argument("--page", type=int); p.add_argument("--all", action="store_true", help="every designator found")
    a = p.parse_args(argv)
    if not a.designators and not a.all:
        p.error("give designators or --all")
    pages = words_by_page(a.pdf, a.page)
    if not any(pages.values()):
        print(f"schematic_parts: {a.pdf} has no text layer on the pages read; values cannot be read from text (use the drawing)", file=sys.stderr)
        return 3
    want = set(a.designators)
    found = set()
    print(f"# values printed under each designator in {a.pdf} (pdftotext -bbox); connections/nets are NOT in the text layer: read them from the drawing")
    for n, words in pages.items():
        for d in words:
            if not DESIG.match(d[4]) or (want and d[4] not in want):
                continue
            c = value_of(words, d)
            found.add(d[4])
            if not c:
                print(f"{d[4]}  p.{n}  value: none printed under it")
            elif len(c) > 1 and c[1][1] - c[0][1] < TIE:
                print(f"{d[4]}  p.{n}  AMBIGUOUS: {c[0][0]} or {c[1][0]} (same distance; read the drawing)")
            else:
                print(f"{d[4]}  p.{n}  value: {c[0][0]}")
    for m in sorted(want - found):
        print(f"{m}  not found as a designator in the text layer of the pages read")
    return 0 if found else 3


if __name__ == "__main__":
    raise SystemExit(main())
