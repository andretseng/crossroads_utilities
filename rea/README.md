# rea — TMU (CDE) encoding-map and disassembly-verification tools

Standalone tools, **not connected to any build flow**. All scripts run with
`uv` (PEP 723 inline metadata, no dependencies). Purpose: identify every
`ldc / ldcl / stc / stcl / cdp p0` instruction in ARM Cortex-M33 disassembly of
TI AM13E230x firmware as a concrete TMU operation, cross-check that against the
TRM (SPRUJF2A, Table 5-1 "M33 CDE TMU Instructions"), anchor listing offsets to
real link addresses, and **prove each of those steps** instead of asserting
them. `SKILL.md` holds the gate-by-gate flow; `selftest.py` proves the gates
still fire.

## Files

| file | role |
|---|---|
| `tmu_map.py` | builds `tmu_map.json`: fastrts helper name -> exact instruction encoding(s), by *compiling probes* with the project toolchain |
| `tmu_trm.py` | builds `trm_tmu.json`: TRM Table 5-1 rows (instruction, cycles, equivalent operation, PDF page) parsed from the SPRUJF2A PDF |
| `tmu_annotate.py` | names every `pN` coprocessor site in an objdump `.s` (TMU op, fastrts source line, TRM row) and **self-checks the notes it wrote** before exiting |
| `addr_annotate.py` | archive listings: stamps real link addresses (`@abs`) from `--mapfile PROJ.map` and/or `--project P --build B` (`link_facts.py` cross-check), refusing member-name/size mismatch, `NOT LINKED` for absent sections. Linked-ELF listings: `--elf-verify` proves the anchoring against `readelf -S` and (with `--mapfile`) against the map's section/symbol tables, and stamps nothing |
| `recon_verify.py` | decides whether a reconstructed .c (compiled .o) matches the original: per-function TMU-helper multiset + field memory-op multiset, explicit `--allow/--allow-recon/--allow-missing` exception lists, stated `--functions` scope, `<unknown>` decode gate, `--discover-mattr` helper, `--recon a.o,b.o` to merge several objects (a name defined twice is refused), and `--sweep-opt SRC_DIR` which compiles the reconstruction at `-O0,-Og,-O1,-O2,-O3,-Os,-Oz` and prints one table row per level -- functions OK/compared, field-op differences, functions present on only one side -- then names the best level (or the closest one, with its difference count). Its `--cflags` default is **derived** from the image's own `.ARM.attributes` (`CPU_name`→`-mcpu`, `THUMB_ISA_use`→`-mthumb`, `FP_arch`→`-mfpu`, `ABI_VFP_args`→`-mfloat-abi`, each printed with the attribute it came from) and round-trip checked against the object it compiles |
| `lineage_check.py` | proves RAW.s -> FINAL.s is append-only, re-derives every `@abs` from the map independently (archive kind), checks ELF anchoring (elf kind), and refuses a layer containing `CONFLICT` notes or an ADDR header without stamps |
| `func_disasm.py` | ONE function of the linked `.out`: looks the symbol up (`readelf -s -W`, Thumb bit cleared, cross-checked against `nm -n`, its range checked against the section headers), disassembles only `--start-address=A --stop-address=A+SIZE`, folds `movw`/`movt` pairs into one 32-bit constant, resolves `ldr rX, [pc, #N]` to the word read out of the image (`objdump -s -j SECTION`), names the Arm v8-M system addresses it addresses (SCB incl. VTOR at 0xE000ED08, NVIC ISER/ICER/ISPR/ICPR — each bank 16 registers = 0x40 bytes, per the CMSIS `NVIC_Type` the builds include — and IPR, SysTick) and ends with what it could not see; `--out FILE` names the image when the build folder holds several (it must lie in `PROJECT/B`); `test_func_disasm.py` is its suite (fake-toolchain half + the real `.out`) |
| `image_data.py` | the image's **data side**: walks the TI `.cinit` handler/copy table (`__TI_Handler_Table_Base..Limit`, `__TI_CINIT_Base..Limit`, stride 8 = header word + run word) and the raw-copy `__TI_table_binit` table, decodes the handlers it knows (`__TI_decompress_lzss`, `__TI_decompress_none`, `__TI_zero_init`/`__TI_zero_init_nomemset`) and **refuses by name** any handler it does not; the LZSS decoder is transcribed from `__TI_decompress_lzss` itself (control bit per token, 12-bit offset, `0xfff` end marker, the 3-/4-byte extended-length forms), every decoded run is checked against the section size, then it prints the initial bytes of every `OBJECT` symbol with the origin of those bytes (copy record, or file-backed section), `--strings` for the NUL-terminated strings of the read-only sections, `--at ADDR` to resolve a `ldr rX, =0x…` literal. Same core gate as the rest of the family |
| `dwarf_facts.py` | the image's **DWARF side**, read with GNU `readelf` only (TI's readelf does not decode DWARF; every line says which readelf produced it): `--cu` (compile-unit producer/language/comp_dir, `.debug_line` directory and file tables, every `DW_TAG_subprogram` with its range, parameters, locals, block-local statics, inlined copies with their call lines), `--func` (a function's line-table rows in **address order**, rows outside the range excluded; a function that exists only as inlined copies has no line table and exits 2 saying so), `--type` (struct/union/enum layout reached through the typedef chain, member offsets, sizes, bitfields, enumerator values), `--producer` (per-CU `DW_AT_producer` and the compile-flag attributes the image actually records; `DW_AT_HP_opt_level` is printed as recorded and deliberately **not** decoded into an `-O` name) |
| `selftest.py` | toolchain-free regression suite over synthetic listings/maps plus fake objdump/readelf: ~37 checks (count printed; two checks skip when the TRM PDF or SDK header is absent), half of them negative controls. Run after any change here |
| `test_image_data.py` | suite for `image_data.py`: the LZSS decoder called directly on hand-built streams (literal run, both back-reference cases, both extended-length forms, both failure paths) + a made-up image behind a fake readelf/objdump (copy table, binit table, size checks, unknown handler, size mismatch, wrong core) + the real `.out` files when present |
| `test_dwarf_facts.py` | suite for `dwarf_facts.py`: a fixture CU in binutils-readelf's own text layout (function with a body, inline-only function, clone, static in a lexical block, nameless variable DIE, `DW_AT_ranges` pair recorded begin > end, struct/enum through typedefs, a CU whose line table is missing) behind a fake readelf pair, its negative controls, and the real `.out` when present |
| `test_recon_verify.py` | suite for `recon_verify.py --sweep-opt`: fake `cc`/`objdump`/`readelf` so each `-O` level has a known disassembly; checks the per-level table, the level that fails to compile being reported rather than hidden, the named best/closest level, exit codes, the flag derivation from `.ARM.attributes` and its round-trip, and the real AES-CCM sweep when the compiler is present |

The chain is `artifact -> objdump -> tmu_annotate -> addr_annotate`, with
`lineage_check.py` gating cleanup and `recon_verify.py` gating source
reconstruction. Two artifact kinds, two address steps: a `.a` is unlinked
(offsets are section-relative and must be stamped from the map), a linked
`.out` already carries absolute addresses (verify, never stamp). Never
hand-edit addresses or names into a generated listing.

## Quick start

```sh
cd /home/andre/utilities/rea
uv run tmu_map.py  -o tmu_map.json                 # needs TI clang + SDK header
uv run tmu_trm.py  -o trm_tmu.json                 # needs pdftotext + SPRUJF2A pdf

# 1. which artifact kind, and which objdump features actually decode it
ar t LIB.a                                          # archive  -> offsets are section-relative
tiarmreadelf -h APP.out | grep Type                 # EXEC/DYN -> offsets are absolute
uv run recon_verify.py --discover-mattr --objdump tiarmobjdump --readelf tiarmreadelf \
    --obj ARTIFACT --orig x.s --recon ARTIFACT      # prints a --mattr with 0 '<unknown>'

# 2. the one raw artifact (objdump -l for the DWARF channel) and the decode gate
tiarmobjdump -d -h -r -t -l --symbolize-operands --mattr=<from step 1> ARTIFACT > ART_raw.s
grep -c '<unknown>' ART_raw.s                       # must be 0

# 3. name the TMU sites
uv run tmu_annotate.py --map tmu_map.json --trm trm_tmu.json ART_raw.s -o ART_tmu.s

# 4. addresses: archive listing ...
uv run addr_annotate.py --mapfile PROJ.map --project P --build Debug ART_tmu.s -o ART_abs.s
#    ... or linked-ELF listing
uv run addr_annotate.py --elf-verify --elf APP.out --readelf tiarmreadelf \
    --mapfile PROJ.map ART_tmu.s -o ART_abs.s

# 5. prove the layering (before deleting anything), then the flow itself
uv run lineage_check.py ART_raw.s ART_abs.s --mapfile PROJ.map      # or --kind elf
uv run selftest.py
```

### Which optimization level was the original built at? `--sweep-opt`

A reconstruction compared at one *guessed* level can pass while the original was
built at another, because the level -- not the source -- decides how many
`ldr`/`str` field accesses survive into the listing. `--sweep-opt` compiles the
reconstruction once per level and runs the same comparison on each result:

```sh
uv run recon_verify.py --sweep-opt --orig APP_raw.s --recon-src recon/aes_ccm_common.c \
    --cflags "-Wall -mcpu=cortex-m33 -mthumb -Irecon -I<SDK>/source" \
    --objdump tiarmobjdump --readelf tiarmreadelf --elf APP.out \
    --functions App_Aes_CCM_EncDec_DMA,App_Aes_CCM_EncDec_Polling
#   --cflags may omit -O: the sweep adds one level at a time. Without --cflags the core
#   flags are DERIVED from --elf's .ARM.attributes and round-trip checked against the
#   object it compiles (both lines printed). Write --levels=-Og,-O2 (the value starts
#   with '-', so '=' is the safe form).

level    compile  functions OK/compared  field-op diffs  TMU diffs  only-in-ORIG  only-in-RECON  log
-O0      ok        0/4                          321         0             0            25  /tmp/recon-sweep-…/level_-O0.log
-Og      ok        1/4                           62         0             0             1  /tmp/recon-sweep-…/level_-Og.log
-O1      ok        0/4                           67         0             0             0  …
…
recon_verify: no level matches exactly; closest is -Og (1/4 OK, 62 field-op difference(s), …)
```

(That table is this tool measured on the AES-CCM campaign's `recon/aes_ccm_common.c`
against `app_raw.s`, 4 functions: no level reproduced the original, `-Og` was
closest. The 25 extra functions at `-O0` are the ones the shipped build had
inlined away -- visible in the `only-in-RECON` column.)

- A level whose compile fails is a row of dashes plus the compiler's last error
  line, printed and kept in `level_-Ox.log`; it is never dropped from the table.
- `SWEEP PASS` (exit 0) requires a level that compares **every** in-scope
  function with no difference and nothing on one side; otherwise exit 2 names
  the closest level and its counts. Ties are printed as ties.
- `--keep-detail` prints each level's full per-function comparison as well.

### Data side and DWARF side of a linked image

```sh
uv run image_data.py APP.out                       # copy tables decoded, every OBJECT's initial bytes
uv run image_data.py APP.out --strings --section .rodata
uv run image_data.py APP.out --at 0x610            # what a `ldr rX, =0x610` literal points at
uv run image_data.py APP.out --json                # records (each run's bytes as bytes_hex), size checks, objects
uv run image_data.py APP.out --dump-run 0 data_init.bin   # write copy record 0's whole decoded run to a file

uv run dwarf_facts.py APP.out --index              # (default) CU / function / inlined / producer counts
uv run dwarf_facts.py APP.out --cu aes_ccm_common  # file table, signatures, locals, inlined copies
uv run dwarf_facts.py APP.out --func App_Aes_CCM_EncDec_Polling   # its line rows in address order
uv run dwarf_facts.py APP.out --type DL_AES_Config # struct reached through its typedef chain
uv run dwarf_facts.py APP.out --producer           # producer + the flag attributes recorded
uv run python test_image_data.py && uv run python test_dwarf_facts.py && uv run python test_recon_verify.py
```

Measured on `app.out` of the AES-CCM campaign: `image_data.py` decodes 2 copy
records (`__TI_decompress_lzss` → 653 bytes into `.data`, `__TI_zero_init_nomemset`
→ 736 bytes into `.bss`), 1 `__TI_table_binit` raw copy, and prints the initial bytes of 71 `OBJECT` symbols
(36 read from the file, 33 written by a copy record, 2 zero-filled; sections `.rodata` 35, `.data` 19, `.bss` 14,
`.intvecs`/`.stack`/`.sysmem` 1 each); the reconstructed `.data` is byte-identical (`cmp`, 0 differing bytes) to the hand-decoded `data_init.bin` from the prior campaign. `dwarf_facts.py` reads 79
compile units, 6247 DIEs, 3821 line rows (42 view-marker rows carry no address
and are counted, not parsed). On `escape32_drv8300_lp-am13e230x.out` the same
tool decodes 3 records and 2 binit entries including the `__TI_zero_init`
(memset) variant and a `.canard_pool` section, so the walk does not depend on
one linker script.

To read what a single function of an already linked image does -- without a
listing file at all -- use `func_disasm.py`: it disassembles that function's
symbol range only, prints each resolved constant next to the instruction that
built it, and names on every line the `.out` and the command the line came
from.

```sh
uv run func_disasm.py ~/workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x --build Debug Arch_Interrupt_Init
uv run func_disasm.py <PROJECT> --build Debug <FUNC> --json   # the same facts as one machine-readable object
uv run func_disasm.py ~/workspace_ccstheia/drone/dshot_am13e230x_ticlang --build Debug main --out dshot_am13e230x_ticlang.out   # a build folder holding several images: pick one (it must lie in PROJECT/B)
uv run func_disasm.py <PROJECT> --build Debug --find-address 0xE000ED08        # whole image, one address, no FUNC given (FUNC + --find-address is refused)
uv run func_disasm.py <PROJECT> --build Debug --find-address 0xE000ED08 --json # the same findings as one machine-readable object
uv run python test_func_disasm.py                            # its suite (synthetic half needs no toolchain)
```

**`--find-address ADDR` is the absence/presence question: does anything in this
image address that address, or hold it as a word?** It replaces
`tiarmobjdump -d APP.out > dis.txt` plus a hand-written count of the hex string:
one `objdump -d` of the image is split into functions by the symbol table, the
same constant resolution runs in every function (a hit is a resolved constant,
or a resolved load/store address, so `movw r0, #0xed00` + `movt r0, #0xe000` +
`str r1, [r0, #8]` is a hit for `0xE000ED08` although that value is never built
as one constant), and every allocated section that
carries bytes is searched for the 4-byte little-endian word (a table or
initialised pointer holds it without any instruction building it). It prints
functions scanned, instructions scanned, every hit with how the value was
built and whether it is a load, a store or a constant, every data word with its
section and covering symbol, and the counts it could not resolve — unresolved
address computations and lines objdump printed as `<unknown>` — because that is
where a hit can still be; the scope line says so. Zero hits is a normal answer:
one line, exit 0. Measured with this tool on
`escape32_drv8300_lp-am13e230x/Debug`: 19418 decoded instructions in 509
functions and 0x13df0 loaded bytes searched in 0.27 s wall (the scan is one
`-d` plus one `-s` per searchable section, so cost does not grow with the
number of addresses you ask about the way a per-function loop would).

### Exit codes

| tool | 0 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|
| `tmu_annotate.py` | every site named, notes self-checked | bad input, undecodable listing, pre-annotated input, header hash not anchored | channels disagree | some site unresolved (3 wins over 4) | written note disagrees with the classification |
| `addr_annotate.py` | all sections linked/verified | fatal mismatch (member, size, ambiguous, ELF/archive mode mixup) | | some section `NOT LINKED` | |
| `lineage_check.py` | layer faithful | any fidelity or address failure | | | |
| `recon_verify.py` | in-scope functions match after explicit waivers; with `--sweep-opt`, one level reproduces every in-scope function | mismatch, missing function, unstated scope, undecodable listing; with `--sweep-opt`, no level matches (the closest is named) | | | |
| `image_data.py` | every copy/binit record decoded, size checks pass | core is not ARM v8-M Mainline, an undecodable handler, a decoded run whose length does not match its section | | | |
| `dwarf_facts.py` | requested DWARF facts printed | core is not ARM v8-M Mainline, no `.debug_info`, a name that matches no CU/DIE, `--func` of an inline-only function (exit 2 from that mode alone) | | | |
| `selftest.py` | all checks behave | a gate stopped working | | | |
| `test_image_data.py` / `test_dwarf_facts.py` / `test_recon_verify.py` | every check behaved (real-image checks skip, not fail, when the image or compiler is absent) | a check stopped firing | | | |

Key defaults (all overridable): toolchain
`/home/andre/ti/ti_cgt_arm_llvm_4.0.4.LTS/bin/tiarmclang` with
`-mcpu=cortex-m33 -mfloat-abi=hard -mfpu=fpv5-sp-d16
-march=armv8.1-m.main+cdecp0 -O2` (the flags the escape32 project builds with);
SDK `/home/andre/ti/am13e230x_sdk_26_01_00_03`
(header `source/mathlib/fastrts/fastrts_tmu.h`); PDF
`~/llm-wiki/RAW/sprujf2a.pdf`.

## How identification works (three channels)

1. **DWARF (primary, when the `.s` was made with `objdump -l` and the library
   is not stripped).** TMU instructions sit under a line like
   `; .../fastrts_tmu.h:119`. `tmu_annotate.py` re-reads the *local* SDK header
   and attributes each header line to the helper whose body contains the
   `__arm_vcx2_u32 / __arm_vcx3_u32 / __arm_cx3` call on that line (119
   `sinf_tmu`, 129 `cosf_tmu`, 138 `atanf_tmu`, 169 `atan2f_tmu`, 194
   `acosf_tmu`, 207 `asinf_tmu`, 218 `expf_tmu`, 232 `logf_tmu`, 242
   `sqrtf_tmu`, 252 `divf_tmu`, 265/277/285 flags get/set/clear). This works
   because the TMU call line is unique per helper.
   objdump prints a source line only **when it changes**, so a second TMU load
   under one line inherits it; those sites are labelled
   `dwarf-inherited@fastrts_tmu.h:LINE`, and the attribution resets at any
   other file's line, at a new section header or at a new function.
   The mapping is only valid while the local header is bit-identical to the one
   that built the artifact: the annotator prints
   `header_sha256[:16]` (local) against the hash recorded by `tmu_map.py` and
   **refuses a mismatch** unless `--allow-header-mismatch` is passed, which
   downgrades the DWARF names to unverified leads.

2. **Probe signatures (fallback for stripped listings).** `tmu_map.py`
   generates one wrapper per helper (all names matching `*_tmu` +
   `FASTRTS_TMU_*Flags`, found in the header), compiles each with 24 different
   preceding-FPU-work variants, disassembles with `tiarmobjdump` and records
   the full 32-bit encodings observed for each helper. The map stores **all**
   observed encodings; it does not pretend to know how LLVM packs the operand
   registers into the fields (see caveats).

3. **TRM verification (`--trm`).** Table 5-1 rows are extracted from the PDF
   with verbatim source lines kept in the JSON. The annotator appends the TRM
   instruction name, M33 cycle count, equivalent operation and PDF page. The
   fastrts-helper -> TRM-instruction mapping is declared in `NAME2TRM`
   (annotator source) and was established by matching each wrapper's
   pre/post-scaling against the TRM "Equivalent Operation" column
   (e.g. `sinf_tmu` multiplies by `FASTRTS_TMU_INV_2PI` before the call =
   `sin(Sm * 2pi rad)`). `expf_tmu` -> IEXP2F32 is by elimination (header arg
   4) plus the `FASTRTS_TMU_LOGF_SCALE = ln 2` pairing with LOG2F32 —
   the weakest link; flagged here rather than hidden.

**Note grammar** (what downstream tools and humans read):

```
; TMU [channel] helper[/helper…] | TRM-instruction, N cyc, equivalent, TRM p.NNN
```

channel ∈ `dwarf@fastrts_tmu.h:LINE`, `dwarf-inherited@…`, `probe-sig`,
`dwarf@…+probe`, `dwarf@…+composite`, `CONFLICT`, `unresolved`. A `+composite`
channel is agreement, not a clash: `acosf_tmu`/`asinf_tmu` inline SQRT+ATAN2,
so their probe encodings *are* constituent encodings (`COMPOSITE_OF` in the
annotator). `CONFLICT` means the two channels genuinely name different
helpers — that site is not verified, and `lineage_check.py` fails a layer that
contains one.

## Verified examples (real targets)

**Unlinked library (`titune_lib_am13e230x_m33_ti_arm_clang.a`, the copy
`escape32_drv7167_lp-am13e230x` links — `cmp` byte-identical to the SDK copy).**
12/12 sites named, every `@abs` re-derived from the project map:

```
 4c4: ec31 1011   ldc  p0, c1, [r1], #-68   ; TMU [dwarf@fastrts_tmu.h:232] logf_tmu | LOG2F32, 6 cyc, Log2(Sm), TRM p.366   @abs 0x00004938
  aa: ec70 2017   ldcl p0, c2, [r0], #-92   ; TMU [dwarf@fastrts_tmu.h:129] cosf_tmu | COSPUF32, 5 cyc, cos(Sm * 2pi rad), TRM p.365   @abs 0x0000244a
  ae: ec30 7007   ldc  p0, c7, [r0], #-28   ; TMU [dwarf@fastrts_tmu.h:119] sinf_tmu | SINPUF32, 5 cyc, sin(Sm * 2pi rad), TRM p.365   @abs 0x0000244e
```

`lineage_check`: `PASS -- kind=archive; 2155 raw lines preserved in order; all
1258 @abs stamps match map-recomputed addresses (9 section headers); TMU notes:
{'logf_tmu': 1, 'cosf_tmu': 3, 'sinf_tmu': 2, 'sqrtf_tmu': 4, 'atan2f_tmu': 2}`

**Linked image (`escape32_drv7167_lp-am13e230x.out`)** — 56/56 sites named, 3
sections anchored to `readelf -S`, 449 map symbols + 15 local symbols matched
(with the ramfunc run→load translation), `lineage_check --kind elf` PASS:

```
    bc12: ec30 1091   ldc p0, c1, [r0], #-580  ; TMU [dwarf@fastrts_tmu.h:242] sqrtf_tmu | SQRTF32, 6 cyc, sqrt(Sm), TRM p.366
    bc16: ec30 3093   ldc p0, c3, [r0], #-588  ; TMU [dwarf-inherited@fastrts_tmu.h:242] sqrtf_tmu | SQRTF32, 6 cyc, sqrt(Sm), TRM p.366
  c1919c: ec30 1090   ldc p0, c1, [r0], #-576  ; TMU [dwarf@fastrts_tmu.h:194+composite] acosf_tmu/sqrtf_tmu | SQRTF32, 6 cyc, sqrt(Sm), TRM p.366
```

The second line is why inheritance is labelled: objdump printed the
`fastrts_tmu.h:242` line once for two TMU loads that one `__arm_cx3` call
emits.

## Caveats / known limits (measured, not assumed)

- **`--mattr` must be measured per artifact.** With
  `--mattr=+fp-armv8,+d16,-fp64` the library objects decode cleanly but the
  linked image leaves 33 `<unknown>`; `+simd,+dsp` brings it to 0. An
  undecoded instruction can be a *missing TMU site*, so `tmu_annotate.py` and
  `recon_verify.py` refuse listings containing `<unknown>`. Note that this
  objdump also prints `'+d16' is not a recognized feature` on every run: a
  warning to read, not a failure — the `<unknown>` count is the gate.
- **Encodings depend on register allocation.** The same helper assembles to
  different `(Rn, CRn, imm8)` bit patterns depending on which S registers
  LLVM assigns (e.g. `sinf_tmu`: `ec30 1001` / `ec30 7007` / `ec30 5005`).
  Neither the TRM TMU chapter nor the header documents the field packing, so
  the probe map only recognises encodings it actually saw; unseen (Sn,Sm,Sd)
  combinations show as `[unresolved]` with the raw signature. Widen with
  `--sweep N`. In the titune library the DWARF channel covers every site, and
  no false positives were produced by the signature channel.
- **`ldcl` is real.** `cosf_tmu` and one `sqrtf_tmu` site disassemble as
  `ldcl` (load-two). Earlier drafts of these tools matched only `ldc` and
  silently missed sites; the regexes now cover `ldc/ldcl/stc/stcl/cdp`.
- **`FASTRTS_TMU_setFlags` and `clearFlags` share one encoding**
  (`ee800001`): RSCTFLG read-modify-write direction lives in the GPR operand
  *values* (`__arm_cx3(0, ~flags, flags, 0)` vs `(0, flags, flags, 0)`), not
  the instruction word. `getFlags` has its own word (`ee821001`).
- **`acosf_tmu` / `asinf_tmu` are composites** (SQRT call + inlined
  `atan2f_tmu`); their probe signatures overlap. That overlap is resolved as a
  `+composite` channel (both names printed, TRM row taken from the constituent
  that the encoding actually is); DWARF still decides which composite the site
  belongs to (header lines 194 / 207).
- **Masking the pool-base nibble is wrong.** An earlier design masked
  `[r0]/[r1]`; that merges `logf_tmu` (`ec31 1011`) with `cosf_tmu`
  (`ec30 1011`) and produced a real false positive during development. Maps
  therefore use the full 32-bit word.
- **Map lookups differ by artifact kind.** Archive mode reads input-section
  lines (`.text.Name`); ELF mode must instead read the map's *output-section*
  table (run address, which is what objdump prints) and its *symbol* table,
  because ramfunc input lines carry LOAD addresses while the listing shows RUN
  addresses, and because static/local functions appear only as section names or
  not at all (they are then checked for containment in a mapped range).
- The TRM parser locates "Table 5-1" textually and keeps raw lines in the
  output JSON so every parsed field can be checked against the PDF page it
  cites (pages found for the table: 365-366). Rows without a parseable integer
  cycle count are kept with `cycles_m33: null` plus a warning — never guessed.

## Bug record: 2026-12-07, "the note said unresolved"

`tmu_annotate.py` assigned the note text and then, in an `if how == "CONFLICT":
... else:`, **overwrote every resolved note** with
`; TMU unresolved sig=... (lead only)`. The stderr summary and exit code stayed
correct, so the tool reported 12/12 while the artifact it wrote claimed every
site was unresolved — and the previous layer check passed because TMU notes are
exactly the text it is allowed to append. Fixed, and guarded three ways now:

- the annotator re-reads its own **output** notes and compares them with the
  classification before exiting (exit 5 on disagreement);
- note channels are bracketed (`[dwarf@fastrts_tmu.h:232]`) so the field can be
  parsed unambiguously, and the classification now feeds the note in exactly
  one place;
- `lineage_check.py` prints the note summary in its PASS line and fails a layer
  containing a `CONFLICT` note; `selftest.py` keeps a check that a
  contradicted note is caught.

The superseded artifact is kept as `titune_lib_abs.s.broken-note-text`; the
regenerated `titune_lib_abs.s` differs from it only in that note text (`diff`
of both files after stripping `; TMU ...` = 0 lines).

## Inputs / outputs

- `tmu_map.json`: `meta` (toolchain, flags, header sha256, sweep size) +
  `ops: {helper: {intrinsic, hdr_arg, signatures: {enc: [asm, ...]}}}`.
- `trm_tmu.json`: `meta` (PDF path, table pages, warnings) + `instructions`
  (one entry per Table 5-1 row with `raw_lines` verbatim).
- Annotator output: input `.s` with one `; TMU [...] ...` note per coprocessor
  line. Address output: `; ADDR ...` headers plus `@abs 0x...` suffixes
  (archive mode) or `; ADDR VERIFIED ...` headers (linked-ELF mode).
- Reference outputs for the titune library sit next to the reconstructions in
  `~/Downloads/ti_tune/`: `titune_lib_raw.s` (objdump), `titune_lib_tmu.s`,
  `titune_lib_abs.s` (final, verified), `titune_lib_abs.s.broken-note-text`
  (superseded), `VERIFICATION.md`.

## func_disasm.py scope (Claude 2026-12-08)

Cortex-M33 (ARM v8-M Mainline) images built by TI Arm LLVM only: it reads `CPU_arch` with `tiarmreadelf -A` and refuses any other core
(exit 2; M0+ GCC and R5F need their own tools). objdump runs with `--mattr=+fp-armv8d16,+dsp`, so FPU/DSP instructions are decoded
(E63 Debug: 5259 `<unknown>` lines without it, 0 with it). Register tracking forgets r0-r3/r12/lr after a call, every register a
pop/ldm/ldrd writes, a written-back base, and all values at a branch target; a failing readelf/nm/objdump stops the tool (exit 2).
