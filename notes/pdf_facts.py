#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""pdf_facts.py PDF find REGEX [--limit N] | pages A[-B] [--grep REGEX] : text of a datasheet / TRM / errata PDF as ledger facts, with the page.

Why (AM275x crystal question 2026-11-26): "how to connect an unused oscillator" and "reset value of the oscillator control" are document text; no tool could record a line of a PDF, so a claim about them
had no basis.
  find REGEX        the pages whose text matches, each matching line with one line before and after (case ignored)
  pages A-B         the lines of those PDF pages (at most 6 pages), or only those matching --grep (with one line around)
Pages are the PDF's page numbers. The text is what pdftotext gives: a figure's wiring or a table's layout may be lost; say so when the answer rests on a figure.
Each printed block is a fact of kind `doc`. The converted text is cached under ~/.cache/pdf_facts. Never infers. Standard library only."""
from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ledger"))
import ledger  # noqa: E402

MAX_PAGES = 6
HEADING = re.compile(r"^\s*((?:\d{1,2}\.){1,6}\d{1,3})\s+([A-Z][^\n]{2,90}?)\s*$")
INDEX_MAX = 60


def headings_for(pages: list[str], wanted: list[int]) -> dict[int, list[str]]:
    """{page: section headings}: those on the page, else the last one before it. Table-of-contents lines (dot leaders) are not headings."""
    last, out = "", {}
    for n, text in enumerate(pages, 1):
        here = []
        for line in text.split("\n"):
            m = HEADING.match(line)
            if m and "....." not in line:
                here.append(f"{m.group(1)} {' '.join(m.group(2).split())}")
        if n in wanted:
            out[n] = here or ([last] if last else [])
        if here:
            last = here[-1]
    return out


def pages_of(pdf: Path) -> list[str]:
    st = pdf.stat()
    key = hashlib.sha256(f"{pdf}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:16]
    cache = Path.home() / ".cache/pdf_facts" / f"{pdf.stem}-{key}.txt"
    if not cache.is_file():
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(".new")
        r = subprocess.run(["pdftotext", "-layout", str(pdf), str(tmp)], capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip()[:200] or f"pdftotext exit {r.returncode}")
        tmp.replace(cache)
    out = cache.read_text(errors="replace").split("\f")
    return out[:-1] if out and not out[-1].strip() else out


def outline(pdf: Path, limit: int = 45) -> list[str]:
    """The numbered section headings with the page each first appears on ("p.N  8.3.1.2 Mode ..."); table-of-contents lines excluded."""
    pages = pages_of(pdf)
    seen, out = set(), []
    for n, heads in sorted(headings_for(pages, list(range(1, len(pages) + 1))).items()):
        for h in heads:
            if h not in seen:
                seen.add(h); out.append(f"p.{n}  {h}")
    return out[:limit] + ([f"... {len(out) - limit} more headings"] if len(out) > limit else [])


def blocks(page: str, pattern):
    """The matching lines with one line before and after, neighbouring matches joined; empty lines dropped, runs of blanks shortened."""
    lines = [re.sub(r" {3,}", "  ", l).strip() for l in page.split("\n")]
    lines = [l for l in lines if l]
    if pattern is None:
        return ["\n".join(lines)] if lines else []
    keep = sorted({j for i, l in enumerate(lines) if pattern.search(l) for j in (i - 1, i, i + 1) if 0 <= j < len(lines)})
    out, run = [], []
    for j in keep:
        if run and j != run[-1] + 1:
            out.append("\n".join(lines[k] for k in run)); run = []
        run.append(j)
    if run:
        out.append("\n".join(lines[k] for k in run))
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="pdf_facts.py")
    p.add_argument("pdf"); p.add_argument("command", choices=("find", "pages")); p.add_argument("what"); p.add_argument("--grep"); p.add_argument("--limit", type=int, default=12)
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    argv_rec = sys.argv[1:] if argv is None else list(argv)
    me = str(Path(__file__).resolve())
    pdf = Path(a.pdf).expanduser().resolve()
    if not pdf.is_file():
        print(f"pdf_facts: no such file: {pdf}", file=sys.stderr); return 2
    try:
        pages = pages_of(pdf)
        if a.command == "find":
            pattern = re.compile(a.what, re.I)
            wanted = [(n, b) for n, t in enumerate(pages, 1) for b in blocks(t, pattern)]
        else:
            m = re.fullmatch(r"(\d+)(?:-(\d+))?", a.what)
            if not m:
                print("pdf_facts: pages takes A or A-B", file=sys.stderr); return 2
            first, last = int(m.group(1)), int(m.group(2) or m.group(1))
            if not 1 <= first <= last <= len(pages) or last - first >= MAX_PAGES:
                print(f"pdf_facts: pages 1..{len(pages)}, at most {MAX_PAGES} at a time", file=sys.stderr); return 2
            pattern = re.compile(a.grep, re.I) if a.grep else None
            wanted = [(n, b) for n in range(first, last + 1) for b in blocks(pages[n - 1], pattern)]
    except (RuntimeError, re.error) as e:
        print(f"pdf_facts: {e}", file=sys.stderr); return 2
    if not wanted:
        scope = f"pages {first}-{last} of {len(pages)}" if a.command == "pages" else f"all {len(pages)} pages"
        print(f"pdf_facts: nothing matches '{a.what}'{(' --grep ' + repr(a.grep)) if a.grep else ''} in {pdf.name} ({scope} searched). NOT FOUND. Nothing in this document establishes it. "
              f"Next: at most one more `find` with a different pattern (the first may simply have been the wrong words). If that is not found either, write nothing about it in the answer: "
              f"no description, no 'not found' sentence, no derivation from it, no substitute description from elsewhere; leave the feature out. "
              f"A search here is not evidence about any part this document does not cover (check that {pdf.name} is the document of the part you are asking about)."); return 3
    limit = a.limit if a.command == "find" else len(wanted)
    if a.command == "find":
        # AM275x 2026-11-26: only the first 12 blocks were shown and cut again with `head`; the two pages that held the answer were never seen. So the whole list of hits comes first.
        hit_pages = sorted({n for n, _ in wanted})
        heads = headings_for(pages, hit_pages[:INDEX_MAX])
        print(f"ALL pages of {pdf.name} that match ({len(hit_pages)} of {len(pages)} pages); read the ones whose section fits with `pages N --grep REGEX`:")
        for n in hit_pages[:INDEX_MAX]:
            print(f"  p.{n}: {' | '.join(heads.get(n, [])[:3]) or '(no section heading found)'}")
        if len(hit_pages) > INDEX_MAX:
            print(f"  ... and {len(hit_pages) - INDEX_MAX} more pages: narrow the pattern")
        print()
    for n, text in wanted[:limit]:
        text = text[:2500]
        if re.search(r"\bFigure \d+-\d+", text) or re.search(r"\bFigure \d+-\d+\b.*(?:shows|connections)", pages[n - 1]):
            # AM275x 2026-11-26: "XI to ground, XO not connected" is drawn, not written
            text += "\n[note: this page has a figure; wiring and levels drawn in it are NOT in this text. Do not infer them: say the figure on this page must be read by a person]"
        part = hashlib.sha256(text.encode()).hexdigest()[:8]        # two searches of one page give two facts, not a conflict (AM275x v2r3)
        fid = ledger.record_fact("pdf_facts", argv_rec, "doc", str(pdf), n, n, f"{pdf.name} p.{n} #{part}", text, text=text, name=f"{pdf.name} p.{n}", tool_path=me,
                                 extra={"source": pdf.name, "match": "text", "page": n})
        print(f"{('[' + fid + '] ') if fid else ''}{pdf.name} p.{n}:\n{text}\n")
    if len(wanted) > limit:
        print(f"{len(wanted) - limit} more block(s) on pages {', '.join(str(x) for x in sorted({n for n, _ in wanted[limit:]})[:30])}: use `pages A-B --grep`, or --limit")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
