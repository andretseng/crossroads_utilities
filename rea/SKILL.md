---
name: lib-inspect
description: "Use when working with a prebuilt ARM static library (.a), a linked firmware image (.out) or its disassembly: identifying TI AM13E230x TMU (CDE p0) instructions with TRM cross-check, stamping/verifying link addresses from a .map, proving annotated listings faithful to the raw objdump, or rebuild-verifying reconstructed C sources."
---

# Library inspection (disassembly, TMU, link addresses)

The point of this flow is that **every claim in a listing is produced by a tool
run and re-derivable afterwards**. A gate that cannot fail proves nothing, so
each step below states which exit code means what, and the suite in
`selftest.py` keeps proving the gates still fire.

## Ground rules

- **State the artifact kind first.** `ar t LIB.a` (unlinked: every objdump
  offset is section-relative, VMA 0) vs `readelf -h APP.out | grep Type`
  (linked: objdump already prints absolute addresses). The two kinds need
  *different* address steps; stamping map bases onto a `.out` listing
  double-counts, and treating `.a` offsets as addresses invents them.
- Disassemble with **the project's own toolchain**, and pick `--mattr` by
  **measurement**, not by copying a flag string: count `<unknown>` decodes.
  A wrong/missing feature set silently decodes instructions as `<unknown>`,
  and then a coprocessor instruction can vanish from the listing entirely.
  Measured here: `.a` objects decode with `+fp-armv8,+d16,-fp64`, but the
  linked image needs `+simd,+dsp` as well (33 `<unknown>` -> 0).
- A number is only quoted together with the tool line that printed it
  (`tiarmobjdump`, `tmu_*`, `addr_annotate`, `link_facts.py`). If a tool prints
  nothing, say Not established.
- Layers are append-only and built **once**: `RAW -> TMU -> ADDR`. The
  annotator refuses input that already carries notes; `lineage_check.py`
  proves the layering before anything is deleted. Never hand-edit a generated
  `.s`; regenerate it from the artifact.
- Linker **symbol** values carry the Thumb bit (`0x23a1`); instruction bases
  come from the section address (`0x23a0`).

## Flow (all tools run with `uv` from this directory)

| # | gate | command | pass |
|---|---|---|---|
| 0 | which artifact | `ar t LIB.a`; `readelf -h APP.out \| grep Type` | kind known |
| 1 | this copy is the linked copy | `cmp PROJ/lib/rtlib/LIB.a SDK/.../LIB.a` | byte-identical |
| 2 | feature set decodes everything | `uv run recon_verify.py --discover-mattr --objdump OD --readelf RE --obj ARTIFACT` | prints a `--mattr` with 0 `<unknown>`, plus the count per candidate |
| 3 | the one raw artifact | `tiarmobjdump -d -h -r -t -l --symbolize-operands --mattr=<step 2> ARTIFACT > ART_raw.s` and `grep -c '<unknown>' ART_raw.s` | 0 unknowns |
| 4 | TMU sites named | `uv run tmu_annotate.py --map tmu_map.json --trm trm_tmu.json ART_raw.s -o ART_tmu.s` | 0 (all named, notes self-checked) |
| 5a | addresses, `.a` listing | `uv run addr_annotate.py --mapfile PROJ.map [--project P --build B] ART_tmu.s -o ART_abs.s` | 0 (every section linked; both sources = cross-check) |
| 5b | addresses, `.out` listing | `uv run addr_annotate.py --elf-verify --elf APP.out --readelf RE [--mapfile PROJ.map] ART_tmu.s -o ART_abs.s` | 0 (sections anchored to section headers; with `--mapfile`, every function symbol matched to the map) |
| 6 | layer is faithful | `uv run lineage_check.py ART_raw.s ART_abs.s --mapfile PROJ.map` (or `--kind elf` for a `.out` listing) | 0, **before** deleting any intermediate |
| 7 | reconstruction equivalent | `uv run recon_verify.py --orig ART_raw.s --recon RECON.o --objdump OD --readelf RE --tmu-map tmu_map.json --functions a,b,c [--allow 'mnem:#off:n'] [--allow-recon ...] [--allow-missing FN]` | 0 |
| 8 | the flow itself still works | `uv run selftest.py` (no toolchain needed) | 0, `selftest: N/N checks passed, 0 FAILED` |

Run step 8 after **any** change to these tools, and before trusting a run: the
flow's only defence against a tool that reports success while writing wrong
text is that suite plus the note self-check inside `tmu_annotate.py`.

## What each gate actually proves (and does not)

- Step 1 proves the `.a` you disassembled is the `.a` the project linked, so
  the project `.map` may be quoted against it.
- Step 2/3 prove nothing was left undecoded. `+d16` is *ignored* by this
  objdump (it prints a feature warning) -- harmless only because the
  `<unknown>` count is 0; always read both.
- Step 4 names each `ldc/ldcl/stc/stcl/cdp p0` site and, before exiting,
  re-reads every note from its own **output** and compares it with the
  internal classification (exit 5 on disagreement). Note grammar:
  `; TMU [channel] name[/name…] | TRM row, cycles, equivalent, page`, channel ∈
  `dwarf@fastrts_tmu.h:LINE`, `dwarf-inherited@…`, `probe-sig`,
  `dwarf+probe`, `…+composite`, `CONFLICT`, `unresolved`.
  Exit codes: 0 all named · 3 channels disagree · 4 some site unresolved
  (3 wins over 4) · 5 note/classification mismatch · 2 bad input, undecodable
  listing, already-annotated input, or header hash not anchored.
- Step 5a proves each `@abs` = map section load + listing offset, with
  member-name and size guards. Step 5b proves the listing's offsets *are* the
  ELF section addresses and, with `--mapfile`, that each function's address
  matches the map (symbol table for globals, input-section name for statics,
  containing input-section range for locals; ramfunc addresses are translated
  run→load). Neither step proves *which* build the artifact came from beyond
  what the map can contradict: pass both `--mapfile` and `--project` in step 5a
  when identity matters.
- Step 6 proves the final layer contains every raw line, in order, byte-identical
  apart from the suffixes these tools append; that every `@abs` re-derives from
  the map independently; that no section got an ADDR header without stamps; and
  that no `CONFLICT` note survived. Its PASS line prints the note summary, so
  `unresolved` gaps are visible in the same line as the verdict.
- Step 7 compares **per function**: TMU-helper multiset **and** field
  memory-op multiset (`mnemonic:#offset`). Exceptions exist only as explicit
  `--allow`/`--allow-recon`/`--allow-missing` entries, each justified from both
  listings in your notes (see VERIFICATION.md pattern). `--functions` states
  the campaign scope: without it, a recon `.o` covering 2 of 9 functions could
  report a bare PASS.

## Reading the result

- Site classes must match per function between original and reconstruction; a
  missing instruction is a missing call in the reconstruction when the field-op
  diff is otherwise clean (this is how a missing `cosf` was once found).
- `dwarf-inherited@fastrts_tmu.h:LINE`: objdump prints a source line only when
  it changes, so a second TMU load under one line inherits that line. The
  channel says so explicitly instead of pretending to be directly attributed.
- `unresolved` = not covered by the probe sweep (widen with
  `tmu_map.py --sweep N`) or a site with no covering fastrts line (stripped
  listing without DWARF, or another file's line in between). It is a gap in
  naming, never a wrong name.
- Known encoding truths (probe-established): encodings shift with register
  allocation; `cosf_tmu`/one `sqrtf_tmu` emit `ldcl`;
  `FASTRTS_TMU_setFlags`/`clearFlags` share one encoding (direction lives in
  GPR operand values); `acosf_tmu`/`asinf_tmu` are composite SQRT+ATAN2 and
  overlap their constituents -- that overlap is resolved as
  `…+composite`, and only DWARF tells the composite from its parts; masking the
  `[rN]` nibble merges `logf_tmu` with `cosf_tmu` and creates false positives,
  so signatures are full 32-bit words.
- DWARF line attribution is only valid while the local header is bit-identical
  to the one that built the artifact: both tools print
  `header_sha256[:16]` vs the map's recorded hash and refuse a mismatch
  (`--allow-header-mismatch` downgrades the names to unverified leads).
- TMU *cycle counts* are TRM M33 values from the PDF table, not measurements.

## Limits (state them, do not paper over them)

- The signature channel recognizes only encodings the probe produced.
- `addr_annotate.py` in archive mode parses the three TI ARM Clang input-section
  line shapes in its docstring and treats `(.a .b)` shared-size lines without
  the size guard; in ELF mode it accepts EXEC/DYN and refuses REL.
- A *different* build whose names, sizes and symbol addresses all match is
  accepted (observed with two drone projects sharing a library): the tools
  verify structure, not build identity.
- `recon_verify.py` compares multisets, not instruction order, and cannot see
  arithmetic/constant differences -- it decides "same TMU operations, same
  field accesses", nothing more.
- `lineage_check.py --kind elf` checks ELF anchoring; only `--kind archive`
  re-derives `@abs` from a map, because a linked image needs no stamping.
