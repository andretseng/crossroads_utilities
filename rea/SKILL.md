---
name: lib-inspect
description: "Use when working with a prebuilt ARM static library (.a), a linked firmware image (.out) or its disassembly: identifying TI AM13E230x TMU (CDE p0) instructions with TRM cross-check, stamping/verifying link addresses from a .map, proving annotated listings faithful to the raw objdump, reading the initial values of data objects (.cinit) and .rodata strings, reading DWARF (signatures, locals, struct layouts, inlined functions), or rebuild-verifying reconstructed C sources (including which -O level reproduces the original)."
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

## One function of the linked image: `func_disasm.py`, not `tiarmobjdump -d > dis.txt`

Use `uv run /home/andre/utilities/rea/func_disasm.py PROJECT --build B FUNC` when the question is *what this one
linked function does* (which register it builds, which system address it writes,
which word its literal pool holds). Redirecting a whole `objdump -d` to a file
and reading slices back with `sed`/`awk` gives the same numbers once, but no tool
output carries them and nothing is traceable afterwards; `func_disasm.py` prints
the symbol range only and appends the resolution to the instruction that created
it, and every line ends with a source tag naming the `.out` and the command
(`# S4 = /path/APP.out via tiarmobjdump -d --start-address=... --stop-address=...`).
It fails loudly (exit 2) rather than guessing when the build folder holds no or
several `.out` (several: name one with `--out FILE`, which must be a file inside
`PROJECT/B`), when the symbol is absent or matches more than once, when `readelf -s`
and `nm` disagree, or when a listing line is not in the shape objdump prints.

## Is an address in the image at all? `--find-address`, not `objdump -d > file` + grep/python

When the question is about the whole image rather than one function -- *does any
code address SCB->VTOR (0xE000ED08)? does any table hold that pointer?* -- i.e. an
absence or presence claim you intend to assert, run
`uv run /home/andre/utilities/rea/func_disasm.py PROJECT --build B --find-address ADDR` (no FUNC; giving both is
refused). Do **not** run `tiarmobjdump -d APP.out > dis.txt` and count the hex
string with grep or a script: a text count misses the two forms a compiler
actually emits -- a value split into `movw`/`movt` halves, and a value reached as
`base + #offset` (`movw r0, #0xed00` + `movt r0, #0xe000` + `str r1, [r0, #8]`
addresses 0xE000ED08 while the string "ed08" need not appear anywhere) -- and the
listing it counts through is bigger than the context it is read in. The tool
prints only the findings: functions and instructions scanned, every code hit (the
function, the instruction, whether the value is a constant, a load address or a
store address, and how it was built), every data word equal to the address in the
loaded sections with its section and covering symbol (a pointer in a table holds
it without any instruction building it), and the two counts that bound the
answer: the address computations whose base or offset it could not resolve, and
the lines objdump printed as `<unknown>`. Zero hits is a normal, printable answer
(exit 0) -- but quote it only together with the tool's scope line, which says a
hit can hide in those two counts: "no code writes VTOR" is then established for
what the tool resolved, not for the image.

Use the RAW -> TMU -> ADDR layers above instead when the question is about a
*prebuilt library*, about TMU (`pN`) instructions, or about stamping/verifying
link addresses across a whole artifact: `func_disasm.py` reads a linked `.out`
only, decodes nothing beyond movw/movt pairs, PC-relative literal loads and
`add` of a resolved register with an immediate, and never names an address built
by other arithmetic at run time (a register offset such as `[r0, r3, lsl #2]` is
printed as NOT CONSTANT, and MSR/MRS registers are not addresses). It says so on
its own scope line; quote that line with any summary of its result.

## Flow (every tool runs as `uv run /home/andre/utilities/rea/TOOL.py`, from any directory)

Steps 7c/7d sit **after step 6**: once the listing is verified, they give the *data and types for
reconstruction* (what each initialized object holds at boot, what each function's signature and line
order are). Step 7b runs **before you call a rebuild "not equivalent"** -- a mismatch at one guessed
`-O` level is not a reconstruction failure until the sweep says no level matches.

| # | gate | command | pass |
|---|---|---|---|
| 0 | which artifact | `ar t LIB.a`; `readelf -h APP.out \| grep Type` | kind known |
| 1 | this copy is the linked copy | `cmp PROJ/lib/rtlib/LIB.a SDK/.../LIB.a` | byte-identical |
| 2 | feature set decodes everything | `uv run /home/andre/utilities/rea/recon_verify.py --discover-mattr --objdump OD --readelf RE --obj ARTIFACT` | prints a `--mattr` with 0 `<unknown>`, plus the count per candidate |
| 3 | the one raw artifact | `tiarmobjdump -d -h -r -t -l --symbolize-operands --mattr=<step 2> ARTIFACT > ART_raw.s` and `grep -c '<unknown>' ART_raw.s` | 0 unknowns |
| 4 | TMU sites named | `uv run /home/andre/utilities/rea/tmu_annotate.py --map tmu_map.json --trm trm_tmu.json ART_raw.s -o ART_tmu.s` | 0 (all named, notes self-checked) |
| 5a | addresses, `.a` listing | `uv run /home/andre/utilities/rea/addr_annotate.py --mapfile PROJ.map [--project P --build B] ART_tmu.s -o ART_abs.s` | 0 (every section linked; both sources = cross-check) |
| 5b | addresses, `.out` listing | `uv run /home/andre/utilities/rea/addr_annotate.py --elf-verify --elf APP.out --readelf RE [--mapfile PROJ.map] ART_tmu.s -o ART_abs.s` | 0 (sections anchored to section headers; with `--mapfile`, every function symbol matched to the map) |
| 6 | layer is faithful | `uv run /home/andre/utilities/rea/lineage_check.py ART_raw.s ART_abs.s --mapfile PROJ.map` (or `--kind elf` for a `.out` listing) | 0, **before** deleting any intermediate |
| 7 | reconstruction equivalent | `uv run /home/andre/utilities/rea/recon_verify.py --orig ART_raw.s --recon RECON.o --objdump OD --readelf RE --tmu-map tmu_map.json --functions a,b,c [--allow 'mnem:#off:n'] [--allow-recon ...] [--allow-missing FN]` | 0 |
| 7b | which `-O` level the original was built at | `uv run /home/andre/utilities/rea/recon_verify.py --sweep-opt --orig ART_raw.s --recon-src SRC_DIR/a.c --cflags "<flags without -O>" --objdump OD --readelf RE --elf APP.out --functions a,b,c [--keep-detail]` (all seven levels are always swept; `--levels` and `--allow*` are refused) | 0 only for `SWEEP PASS: LEVEL -Ox`: exactly one level compares every in-scope function with no difference and is far enough from the next level; otherwise 2. `SWEEP INCOMPLETE` (a level did not compile; the first error is printed, the full output is in the level's log) names no level: fix the flags and rerun the sweep, do not compile single levels by hand. `LEVEL NOT DETERMINED: ... match exactly at -Ox, -Oy` means the scope is too small to separate levels: add functions with more code. Otherwise the `LEVEL` line decides: `LEVEL -Ox:` names a level only when the recon error is under half the distance between the two best levels; `LEVEL NOT DETERMINED: -Ox or -Oy` means the answer states both levels as not determined and names neither (AES 2026-12-08: `-Og`/`-O1` differ by 73, the recon by 82) |
| 7c | the image's data side | `uv run /home/andre/utilities/rea/image_data.py APP.out [--strings] [--at ADDR] [--json]` | 0 (every `.cinit`/binit record decoded by a handler the tool knows; every decoded run equals its section size) |
| 7d | the image's DWARF side | `uv run /home/andre/utilities/rea/dwarf_facts.py APP.out [--cu N \| --func N \| --type N \| --producer]` | 0 (`--func` of an inline-only function legitimately exits 2: it has no line table of its own) |
| 8 | the flow itself still works | `uv run /home/andre/utilities/rea/selftest.py` (no toolchain needed), plus `test_image_data.py`, `test_dwarf_facts.py`, `test_recon_verify.py` | 0, `N/N checks passed, 0 FAILED` |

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
- Step 7b proves nothing about the source; it measures the **level**. The level
  is what decides how many field accesses survive into the listing, so a
  comparison at one guessed level can pass while the original was built at
  another. Quote the level with the result, and quote the table when levels
  tie. When `--cflags` is omitted the core flags are derived from the image's
  own `.ARM.attributes` (`CPU_name`→`-mcpu`, `THUMB_ISA_use`→`-mthumb`,
  `FP_arch`→`-mfpu`, `ABI_VFP_args`→`-mfloat-abi`) -- printed as derived, then
  round-trip checked by compiling the source and reading `CPU_arch`/`FP_arch`
  back out of the object; a `DIFFERS` line means fix `--cflags`, not the source.
  A level whose compile fails is printed as a row of dashes with the compiler's
  error, never dropped.
- Step 7c prints what the image's **data** holds before any code runs: the
  handler table names each copy record's handler (`__TI_Handler_Table_Base[i]`,
  Thumb bit cleared -- said on the line), the LZSS decoder is the one
  transcribed from `__TI_decompress_lzss`, and any handler outside
  `__TI_decompress_lzss / __TI_decompress_none / __TI_zero_init[_nomemset]`
  stops the tool by name (an undecoded record would otherwise show up as a
  symbol with no bytes). Each run's decoded length is compared with the section
  size, so a mis-read record fails rather than silently truncating. The bytes it
  prints for an `OBJECT` symbol are labelled with their origin (copy record /
  file bytes / zero); it is **not** established what a running program holds,
  nor what `.noinit`/`.persistent` objects contain.
- Step 7d prints DWARF facts and only DWARF facts, from **GNU** `readelf` (the
  TI readelf is used for the `CPU_arch` gate and nothing else; each line carries
  the source tag of the command that produced it). Type strings are built by
  following `DW_AT_type` references, so they are the tool's reconstruction of
  what the compiler saw -- and DWARF describes the level it was recorded at,
  never what the code does at run time. `DW_AT_HP_opt_level` values are printed
  verbatim and deliberately not turned into an `-O` name; that is step 7b's job.
  readelf's `[++]` view-marker rows carry no address: they are counted and
  skipped, so no address is attributed from them.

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

## Family scope (every tool here, including the 2026-12-08 additions)

- Cortex-M33 / **ARM v8-M Mainline** images built by TI Arm LLVM: each tool
  reads `CPU_arch` with `tiarmreadelf -A` first and refuses any other core with
  exit 2 (an MSPM0 GCC image prints `ARM v6S-M` and is refused -- M0+ and R5F
  need their own tools).
- Tool lookup: `FUNC_DISASM_TOOLS` directories first, then the CCS installs
  (`~/ti/ccs*/ccs/tools/compiler/ti-cgt-armllvm_*/bin`, then
  `~/ti/ti_cgt_arm_llvm_*/bin`), newest first; `--objdump/--readelf/--cc` and
  `--gnu-readelf` override it. Every external command is echoed as a `Sn`
  source tag on the lines it produced.
- DWARF is read by **GNU readelf only** (`/usr/bin/readelf` by default;
  `--gnu-readelf` to point elsewhere). TI's readelf prints no DWARF, so a tool
  that claimed to read it with TI's binary would be inventing the answer; every
  DWARF line in `dwarf_facts.py` output names the GNU command behind it.
- `recon_verify.py --sweep-opt` writes only into a `tempfile.mkdtemp` directory
  and prints its path; the vault, project and SDK trees stay read-only.

## Verify at the original's level (Claude 2026-12-08)

Run step 7b (`--sweep-opt`) before step 7, and compare at the level it gives. A step-7 FAIL is never "expected
optimization/inlining difference" on its own: the tool prints the sweep on record for the same `--orig`, or `NO SWEEP`, and only
that verdict may explain the differences (4th AES run: recon compiled at `-O2` without a sweep, FAILs explained away; the original was `-Og`).

## SDK headers in a task with no project build (Claude 2026-12-08)

A task that gives only a linked image has no PROJECT for `firmware_facts.py`. Read an SDK or driverlib header with
`uv run /home/andre/utilities/ledger/read_lines.py --no-build FILE:A-B`: comments removed, lines inside `#if` marked, because
without a build it is not known which branch is compiled. Never run a tool inside another project folder to get a PROJECT
(AES run 2026-12-08: 13 calls borrowed the forbidden application project this way).

## func_disasm.py scope (Claude 2026-12-08)

Cortex-M33 (ARM v8-M Mainline) images built by TI Arm LLVM only: it reads `CPU_arch` with `tiarmreadelf -A` and refuses any other core
(exit 2; M0+ GCC and R5F need their own tools). objdump runs with `--mattr=+fp-armv8d16,+dsp`, so FPU/DSP instructions are decoded
(E63 Debug: 5259 `<unknown>` lines without it, 0 with it). Register tracking forgets r0-r3/r12/lr after a call, every register a
pop/ldm/ldrd writes, a written-back base, and all values at a branch target; a failing readelf/nm/objdump stops the tool (exit 2).
