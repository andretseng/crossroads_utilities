# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""lineage_check.py -- prove the annotated/addressed .s layers are faithful to the raw objdump.

Run with uv:
  uv run lineage_check.py RAW.s FINAL.s --mapfile PROJ.map [--project P --build B]   # archive listing
  uv run lineage_check.py RAW_OUT.s FINAL_OUT.s --kind elf                            # linked-ELF listing

Deterministic checks (exit 0 pass, exit 2 fail; each failure printed with the
line number, nothing is repaired or guessed):

1. append-only: every line of RAW.s appears in FINAL.s, in order, byte-identical
   after removing ONLY the suffixes these tools append (`; TMU ...`, ` @abs 0x..`,
   `; ADDR ...`/`; TMU ...` headers) and skipping only lines these tools insert
   (`; ADDR ...`, `; TMU-HEADER ...`, `; >>> ...`).
2. addresses (archive listings): every `@abs` stamp in FINAL.s equals (map
   section load + listing offset), where the load is re-derived independently
   here from --mapfile (and, if given, cross-checked against link_facts.py,
   same rules as addr_annotate.py). A stamp whose section is absent/ambiguous
   -> failure. A `; ADDR base=` header whose section got no stamps at all ->
   failure (that is what a silently skipped stamping run looks like).
3. addresses (linked-ELF listings, --kind elf): nothing is stamped there, so
   instead every `; ADDR VERIFIED` header from addr_annotate --elf-verify must
   still be present, and no `@abs` stamp may exist. This is what makes the
   "original is a .out, not a .a" flow checkable.
4. annotation hygiene: a FINAL carrying `TMU [CONFLICT]` notes (two channels
   disagree) is not a verified artifact -> failure. `[unresolved]` notes are
   counted and reported (legitimate when the probe sweep did not cover that
   register allocation, but they must be visible in the PASS line).
5. no stale layers: duplicate `; ADDR` headers for one section (a file stamped
   twice) -> failure.

This is the check to run BEFORE deleting any intermediate layer.
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from addr_annotate import Source, SEC_HDR, die  # same lookup rules, no fork
from tmu_annotate import input_kind, NOTE

TMU_SUFFIX = re.compile(r"\s*;\s*TMU .*$")
ABS_SUFFIX = re.compile(r"\s+@abs (0x[0-9a-f]+)$")
NOTLINKED_SUFFIX = re.compile(r"\s*;\s*addr n/a \(not linked\)$")   # written by addr_annotate.py for an unlinked section
INSERTED = re.compile(r"^\s*;\s*(ADDR|TMU-HEADER|>>>)")  # tool-inserted comment lines
INS_ADDR = re.compile(r"^\s+([0-9a-f]+):\s.*@abs (0x[0-9a-f]+)")
SYM_ADDR = re.compile(r"^([0-9a-f]{8}) <[^>]+>:\s+@abs (0x[0-9a-f]+)")
ADDR_HDR = re.compile(r"^; ADDR (base|VERIFIED|UNVERIFIED|NOT LINKED|REFUSED)(.*)$")


def addr_hdr_key(line: str) -> str | None:
    """ELF-mode headers name their section inline; archive headers do not, so
    the following 'Disassembly of section' line supplies the key."""
    m = re.search(r"section=(\S+)", line)
    return m.group(1) if m else None


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("raw"); ap.add_argument("final")
    ap.add_argument("--mapfile"); ap.add_argument("--project"); ap.add_argument("--build", default="Debug")
    ap.add_argument("--utilities-dir", default=str(Path(__file__).resolve().parent.parent))
    ap.add_argument("--kind", choices=["auto", "archive", "elf"], default="auto",
                    help="listing kind; 'elf' skips address re-derivation (linked ELF: nothing is "
                         "stamped) and checks the ADDR VERIFIED headers instead")
    a = ap.parse_args()

    raw = Path(a.raw).read_text(errors="replace").splitlines()
    fin = Path(a.final).read_text(errors="replace").splitlines()
    kind_raw, probs_r = input_kind(raw)
    kind_fin, probs_f = input_kind(fin)
    for p in probs_r + probs_f:
        print(f"lineage_check: NOTE {p}", file=sys.stderr)
    kind = a.kind if a.kind != "auto" else kind_fin
    if kind_raw != kind_fin:
        die(2, f"RAW is '{kind_raw}' but FINAL is '{kind_fin}' -- layers must be the same artifact")
    if kind == "archive" and not (a.mapfile or a.project):
        die(2, "archive listing: need --mapfile and/or --project for the address re-derivation")
    if kind == "elf" and (a.mapfile or a.project):
        print("lineage_check: NOTE --kind elf ignores --mapfile/--project (linked ELF: objdump "
              "addresses are absolute and are verified by addr_annotate --elf-verify)", file=sys.stderr)
    print(f"lineage_check: listing kind = {kind}", file=sys.stderr)
    fails: list[str] = []

    # -- 1. append-only ------------------------------------------------------
    i = 0
    for n, line in enumerate(fin, 1):
        if i < len(raw):
            core = NOTLINKED_SUFFIX.sub("", ABS_SUFFIX.sub("", TMU_SUFFIX.sub("", line)))
            if line == raw[i] or core == raw[i]:
                i += 1
                continue
            if INSERTED.match(line):
                continue                      # tool-inserted comment: allowed
            fails.append(f"FINAL:{n}: line modified or unexpected: {line[:80]}")
        # trailing fin lines after raw exhausted must be inserted comments
        elif not INSERTED.match(line):
            fails.append(f"FINAL:{n}: extra content after end of RAW: {line[:80]}")
    if i < len(raw):
        fails.append(f"RAW lines missing from FINAL: matched {i}/{len(raw)}")

    # -- 2/3. addresses ------------------------------------------------------
    src = None if kind == "elf" else Source(a, Path(a.utilities_dir))
    base = None
    seen_secs: dict[str, tuple[int, str]] = {}   # section -> (ADDR header line, header kind)
    stamped_sections: Counter[str] = Counter()
    cur_sec = None
    pending_hdr: tuple[int, str, str | None] | None = None
    n_abs = 0
    for n, line in enumerate(fin, 1):
        m = SEC_HDR.match(line)
        if m:
            cur_sec = m.group(1)
            if pending_hdr:
                ln, hkind, inline_sec = pending_hdr
                key = inline_sec or cur_sec
                if key in seen_secs:
                    fails.append(f"FINAL:{n}: section {key} has two ADDR headers (lines "
                                 f"{seen_secs[key][0]} and {ln}) -- file stamped twice?")
                seen_secs[key] = (ln, hkind)
                if kind == "elf" and hkind != "VERIFIED":
                    fails.append(f"FINAL:{ln}: {hkind} ADDR header -- an ELF section that could not "
                                 f"be anchored is not a verified layer")
                pending_hdr = None
            if src is not None:
                entry, probs = src.lookup(cur_sec)
                for p in probs:
                    fails.append(f"lookup {cur_sec}: {p}")
                base = entry["load"] if entry else None
            continue
        for rx in (INS_ADDR, SYM_ADDR):
            m = rx.search(line)
            if m:
                n_abs += 1
                if kind == "elf":
                    fails.append(f"FINAL:{n}: @abs stamp in a linked-ELF listing -- those addresses "
                                 f"are already absolute; stamping map bases on top double-counts")
                    continue
                if base is None:
                    fails.append(f"FINAL:{n}: @abs stamp but section has no map base")
                else:
                    off = int(m.group(1), 16)
                    want = base + off
                    got = int(m.group(2), 16)
                    if got != want:
                        fails.append(f"FINAL:{n}: @abs {got:#x} != recomputed {want:#x} "
                                     f"(base {base:#x} + {off:#x})")
                if cur_sec:
                    stamped_sections[cur_sec] += 1
        m = ADDR_HDR.match(line)
        if m:
            pending_hdr = (n, m.group(1), addr_hdr_key(line))

    if pending_hdr:   # ADDR header with no following section header
        ln, hkind, inline_sec = pending_hdr
        key = inline_sec or "<no section header follows>"
        seen_secs.setdefault(key, (ln, hkind))
        if kind == "elf" and hkind != "VERIFIED":
            fails.append(f"FINAL:{ln}: {hkind} ADDR header -- an ELF section that could not be "
                         f"anchored is not a verified layer")

    # -- 4. annotation hygiene ----------------------------------------------
    notes = Counter()
    for n, line in enumerate(fin, 1):
        t = NOTE.search(line)
        if not t:
            continue
        chan, field = t.group(1).strip(), (t.group(2) or "").strip()
        if chan == "unresolved":
            notes["unresolved"] += 1
            continue
        if chan == "CONFLICT":
            fails.append(f"FINAL:{n}: TMU [CONFLICT] note -- the DWARF and probe-signature channels "
                         f"disagree, this layer is not verified: {line.strip()[:110]}")
            continue
        notes[field or chan] += 1

    # every section that got an ADDR base header must actually carry stamps
    if kind == "archive":
        for key, (ln, hkind) in seen_secs.items():
            if hkind == "base" and stamped_sections[key] == 0:
                fails.append(f"FINAL:{ln}: section {key} has an ADDR base header but zero @abs "
                             f"stamps -- stamping did not run over this section")

    if fails:
        for f in fails[:50]:
            print("FAIL:", f)
        print(f"lineage_check: {len(fails)} failure(s) -> do NOT delete intermediates", file=sys.stderr)
        return 2
    unresolved = notes.get("unresolved", 0)
    n_secs = len(seen_secs)
    print(f"lineage_check: PASS -- kind={kind}; {len(raw)} raw lines preserved in order; "
          + (f"{n_secs} section(s) anchored to ELF section headers, {n_abs} @abs stamp(s) (0 expected)"
             if kind == "elf" else
             f"all {n_abs} @abs stamps match map-recomputed addresses ({n_secs} section headers)")
          + f"; TMU notes: {dict(notes) or 'none'}"
          + (f" -- {unresolved} unresolved site(s), names incomplete, widen the probe sweep"
             if unresolved else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
