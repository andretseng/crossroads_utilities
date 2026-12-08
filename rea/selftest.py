# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""selftest.py -- regression suite for the disassembly-verification flow.

Run with uv (no TI toolchain, no network, no target files needed):
  uv run selftest.py            # or: uv run selftest.py -v

It builds synthetic listings, link maps, SDK headers and FAKE objdump/readelf
scripts in a temp dir, then drives tmu_annotate.py, addr_annotate.py,
lineage_check.py and recon_verify.py over them. Every check is either a
positive (the flow must PASS) or a negative control (the flow must REFUSE).
Negative controls are the point: a gate that never fires proves nothing, and
the bug this suite was written after was exactly that -- tmu_annotate wrote
`unresolved` over every resolved note while its summary and exit code stayed
correct, so a wrong artifact reached the artifact chain unnoticed.

Coverage:
  annotator   note==classification self-check, already-annotated input,
              <unknown> decode gate, header-hash anchor, inherited DWARF line
              (objdump prints a line on change only), attribution reset at
              another file's line, unresolved site (4), channel conflict (3),
              composite-helper overlap (0)
  addr layer  archive stamping, member-name mismatch, ELF listing refused in
              stamping mode, ELF verify mode (+ wrong map symbol)
  lineage     append-only, tampered @abs, hand-edited line, deleted raw line,
              CONFLICT note, ADDR header without stamps, ELF kind rules
  recon       coverage/scope gate, --allow exceptions, <unknown> gate,
              header-hash anchor, TMU-multiset mismatch
Exit 0 = every check behaved as specified.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = {"annot": "tmu_annotate.py", "addr": "addr_annotate.py",
         "lineage": "lineage_check.py", "recon": "recon_verify.py"}
VERBOSE = "-v" in sys.argv[1:]
n_checks = 0
n_pass = 0
fails: list[str] = []

HEADER_HELPERS = [("sinf_tmu", 2), ("cosf_tmu", 3), ("sqrtf_tmu", 4),
                  ("atan2f_tmu", 5), ("acosf_tmu", 6)]


def fake_header():
    """a fastrts_tmu.h look-alike whose helper bodies match what
    tmu_annotate.header_line_table parses (__STATIC_FORCEINLINE header, a
    column-0 '}' closing it, one __arm_vcx* call inside). Returns
    (text, {helper: line number of its call}) -- the listing then cites line
    numbers that actually exist in this header."""
    out = ["/* synthetic fastrts_tmu.h for selftest */", "#define FAKE_INV_2PI 0.1591549f", ""]
    calls = {}
    for name, arg in HEADER_HELPERS:
        out.append(f"__STATIC_FORCEINLINE int {name}(int a)")
        out.append("{")
        out.append("    int r = 0;")
        if name == "acosf_tmu":
            out.append("    r += sqrtf_tmu(a);   /* composite: SQRT + inlined ATAN2 */")
        calls[name] = len(out) + 1
        out.append(f"    r += __arm_vcx2_u32(0, 1, {arg});")
        out.append("    return r;")
        out.append("}")
        out.append("")
    return "\n".join(out) + "\n", calls

# (enc, helper) pairs the probe map "saw"
SIGS = {"ec305005": "sinf_tmu", "ec702017": "cosf_tmu", "ec301091": "sqrtf_tmu",
        "ec301092": "sqrtf_tmu", "ec306086": "atan2f_tmu"}


def write(p: Path, text: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def run(args, expect, *needles, label="", env=None):
    """run a tool; assert exit code and that every needle appears in
    stdout+stderr (or in the last produced artifact when needle starts @file:)."""
    label = label or args[1]
    globals()["n_checks"] = n_checks + 1
    r = subprocess.run([sys.executable, str(HERE / args[0]), *args[1:]],
                       capture_output=True, text=True, env=env)
    blob = r.stdout + r.stderr
    problems = []
    if r.returncode != expect:
        problems.append(f"exit {r.returncode}, expected {expect}")
    for nd in needles:
        if nd.startswith("@file:"):
            _, path, pat = nd.split(":", 2)
            txt = Path(path).read_text()
        else:
            pat, txt = nd, blob
        if not re.search(pat, txt, re.M | re.S):
            problems.append(f"missing pattern {pat!r}")
    if problems:
        fails.append(f"{label}: " + "; ".join(problems) + "\n" + "\n".join(
            f"    | {l}" for l in blob.splitlines()[:12]))
        print(f"  FAIL  {label}")
    else:
        globals()["n_pass"] = n_pass + 1
        print(f"  ok    {label}" + (f"\n{blob}" if VERBOSE else ""))
    return blob


def body_foo(call):
    """one function body, used verbatim for BOTH the original archive listing
    and the reconstruction listing, so 'faithful reconstruction' is the
    baseline and every test introduces exactly one deliberate difference."""
    return ["00000000 <foo_run>:",
            "   0:   b083 4005    \tsub\tsp, sp, #0xc",
            f"; /build/fastrts_tmu.h:{call['sinf_tmu']}",
            "   4:   ec30 5005    \tldc\tp0, c5, [r0], #-20",      # sinf_tmu, both channels
            f"; /build/fastrts_tmu.h:{call['cosf_tmu']}",
            "   8:   ec70 2017    \tldcl\tp0, c2, [r0], #-92",     # cosf_tmu, both channels
            f"; /build/fastrts_tmu.h:{call['acosf_tmu']}",
            "   c:   ec30 1092    \tldc\tp0, c1, [r0], #-580",     # acosf_tmu body, SQRT encoding
            "  10:   ec30 9099    \tldc\tp0, c9, [r0], #-612",     # no DWARF line, unseen encoding
            "  14:   4770         \tbx\tlr"]


def body_bar(call):
    return ["00000000 <bar_init>:",
            f"; /build/fastrts_tmu.h:{call['sinf_tmu']}",
            "   0:   ec30 5005    \tldc\tp0, c5, [r0], #-20",
            "   4:   4770         \tbx\tlr"]


def build_fixture(root: Path):
    """synthetic SDK header, probe map, TRM json, raw archive listing, raw ELF
    listing, link map, fake objdump/readelf."""
    sdk = root / "sdk"
    header, CALL = fake_header()
    write(sdk / "source/mathlib/fastrts/fastrts_tmu.h", header)
    sha = hashlib.sha256(header.encode()).hexdigest()[:16]

    ops = {}
    for enc, h in SIGS.items():
        ops.setdefault(h, {"intrinsic": "__arm_vcx2_u32", "signatures": {}})
        ops[h]["signatures"][enc] = ["ldc p0, c1, [r0], #-4"]
    # acosf_tmu's probe emitted the SQRT encoding: that IS the composite overlap
    ops["acosf_tmu"] = {"intrinsic": "__arm_vcx2_u32", "signatures": {"ec301091": ["ldc ..."]}}
    write(root / "tmu_map.json", json.dumps(
        {"meta": {"header_sha256_16": sha, "sweep_variants": 24}, "ops": ops}))
    write(root / "trm_tmu.json", json.dumps({"meta": {}, "instructions": [
        {"instruction": "SINPUF32", "cycles_m33": 5, "equivalent": "sin(Sm * 2pi rad)", "page": 365},
        {"instruction": "COSPUF32", "cycles_m33": 5, "equivalent": "cos(Sm * 2pi rad)", "page": 365},
        {"instruction": "SQRTF32", "cycles_m33": 6, "equivalent": "sqrt(Sm)", "page": 366},
        {"instruction": "ATANPUF32", "cycles_m33": 5, "equivalent": "atan(Sm)", "page": 366},
    ]}))

    # ---- raw archive listing (offsets section-relative, DWARF lines present) ----
    raw_a = [f"{root}/lib.a(m.obj):  file format elf32-littlearm", "",
             "Disassembly of section .text.foo_run:", "", *body_foo(CALL), "",
             "Disassembly of section .text.bar_init:", "", *body_bar(CALL), ""]
    raw = write(root / "RAW.s", "\n".join(raw_a))

    # ---- link map: input sections, output-section table, symbol table ----
    write(root / "proj.map", "\n".join([
        "  000023a0    000023a0    00000020   00000020    r-x .text.foo_run",
        "  00004000    00004000    00000010   00000010    r-x .text.bar_init",
        "                  000023a0    00000020     lib.a : m.obj (.text.foo_run)",
        "                  00004000    00000010     lib.a : m.obj (.text.bar_init)",
        "                  000023a0    00000014     m.obj (.text.foo_run_body)",
        "000023a1  foo_run",
        "00004001  bar_init",
        "",
    ]))
    write(root / "bad.map", "\n".join([
        "  00002400    00002400    00000020   00000020    r-x .text.foo_run",
        "                  000023a0    00000020     lib.a : m.obj (.text.foo_run)",
        "                  00004000    00000010     lib.a : m.obj (.text.bar_init)",
        "000023a1  foo_run",
        "00004001  bar_init",
        "",
    ]))

    # ---- raw listing of a linked ELF (absolute addresses) ----
    write(root / "app.out", "\x7fELF synthetic\n")
    raw_e = write(root / "RAW_out.s", "\n".join([
        f"{root}/app.out:  file format elf32-littlearm",
        "",
        "Disassembly of section .text.foo_run:",
        "",
        "000023a0 <foo_run>:",
        "    23a0:   b083 4005    \tsub\tsp, sp, #0xc",
        "    23a4:   ec30 5005    \tldc\tp0, c5, [r0], #-20",
        "",
        "Disassembly of section .text.bar_init:",
        "",
        "00004000 <bar_init>:",
        "    4000:   4770         \tbx\tlr",
        "",
    ]))

    # ---- fake readelf / objdump (so ELF + recon modes are testable) ----
    write(root / "fake_readelf", f"""#!/bin/sh
case "$1" in
  -h) echo "  Type:                              EXEC (Executable file)"; exit 0;;
  -A) cat <<'EOF'
      Attribute {{
        TagName: FP_arch
        Description: ARMv8-a FP-D16
      }}
EOF
      exit 0;;
  -S) cat <<'EOF'
Section Headers:
  [Nr] Name              Type            Address  Off    Size   ES Flg Lk Inf Al
  [ 1] .text.foo_run     PROGBITS        000023a0 000140 000020 00  AX  0   0  4
  [ 2] .text.bar_init    PROGBITS        00004000 000200 000010 00  AX  0   0  4
EOF
      exit 0;;
esac
exit 1
""")
    os.chmod(root / "fake_readelf", 0o755)

    # recon listing: the same instruction mix, plus one extra field reload
    # (a real LLVM loop-rotation artifact) that must be waived explicitly
    recon_foo = body_foo(CALL)[:-1] + ["  18:   ed10 7a02    \tvldr\ts7, [r0, #4]",
                                       "  1c:   4770         \tbx\tlr"]
    recon_ok = "\n".join([f"{root}/recon.o:  file format elf32-littlearm", "",
                          "Disassembly of section .text.foo_run:", *recon_foo, "",
                          "Disassembly of section .text.bar_init:", *body_bar(CALL), ""])
    recon_bad = "\n".join([f"{root}/recon.o:  file format elf32-littlearm", "",
                           "Disassembly of section .text.foo_run:", *body_foo(CALL), "",
                           "Disassembly of section .text.bar_init:",
                           "00000000 <bar_init>:", "   0:   4770         \tbx\tlr", "",
                           ""])   # bar_init lost its TMU call
    recon_unk = recon_ok.replace("   0:   b083 4005    \tsub\tsp, sp, #0xc",
                                 "   0:   fbad fbbb    \t<unknown>")
    write(root / "recon_ok.s", recon_ok)
    write(root / "recon_bad.s", recon_bad)
    write(root / "recon_unk.s", recon_unk)
    write(root / "fake_objdump", f"""#!/bin/sh
# canned -d listings selected by object name; last argument = object
obj=""
for x in "$@"; do obj="$x"; done
case "$obj" in
  *unknown*) cat <<'EOF'
{recon_unk}
EOF
    ;;
  *bad*) cat <<'EOF'
{recon_bad}
EOF
    ;;
  *) cat <<'EOF'
{recon_ok}
EOF
    ;;
esac
exit 0
""")
    os.chmod(root / "fake_objdump", 0o755)
    return sdk, raw, raw_e, CALL


def main() -> int:
    global n_checks, n_pass
    tmp = Path(tempfile.mkdtemp(prefix="rea-selftest-"))
    sdk, raw, raw_e, CALL = build_fixture(tmp)
    header, _ = fake_header()
    A, M, T = ["annot", "--map", str(tmp / "tmu_map.json")], str(tmp / "tmu_map.json"), str(tmp / "trm_tmu.json")

    print("== annotator ==")
    b = run(["tmu_annotate.py", "--map", M, "--trm", T, "--sdk", str(sdk), str(raw), "-o", str(tmp / "TMU.s")],
            0, f"@file:{tmp}/TMU.s:TMU \\[dwarf@fastrts_tmu\\.h:{CALL['sinf_tmu']}\\+probe\\] sinf_tmu \\| SINPUF32, 5 cyc",
            f"@file:{tmp}/TMU.s:TMU \\[dwarf@fastrts_tmu\\.h:{CALL['acosf_tmu']}\\+composite\\] "
            f"acosf_tmu/sqrtf_tmu \\| SQRTF32",
            f"@file:{tmp}/TMU.s:TMU \\[dwarf-inherited@fastrts_tmu\\.h:{CALL['acosf_tmu']}\\] acosf_tmu",
            label="annot: DWARF names every site; composite overlap agrees; a second TMU load under "
                  "the same source line is attributed as 'inherited'")
    tmu_txt = (tmp / "TMU.s").read_text()
    if tmu_txt.count("; TMU [") != 5:
        fails.append(f"annot: expected exactly 5 notes (one per classified site), found "
                     f"{tmu_txt.count('; TMU [')}")
    else:
        print("  ok    annot: one note per classified site (5)")
        n_checks += 1
        n_pass += 1
    run(["tmu_annotate.py", "--map", M, "--sdk", str(sdk), str(tmp / "TMU.s"), "-o", "/dev/null"],
        2, r"already carries TMU notes", label="annot: refuses a pre-annotated input (layer discipline)")
    run(["tmu_annotate.py", "--map", M, "--sdk", str(sdk), str(tmp / "recon_unk.s"), "-o", "/dev/null"],
        2, r"'<unknown>' decode", label="annot: refuses a listing with undecoded instructions")
    write(tmp / "other_sdk/source/mathlib/fastrts/fastrts_tmu.h", header + "// extra line\n")
    run(["tmu_annotate.py", "--map", M, "--sdk", str(tmp / "other_sdk"), str(raw), "-o", "/dev/null"],
        2, r"header line numbers", label="annot: refuses an SDK header whose hash != the map's")
    run(["tmu_annotate.py", "--map", M, "--sdk", str(tmp / "other_sdk"), "--allow-header-mismatch",
         str(raw), "-o", "/dev/null"], 0, r"NOT anchored",
         label="annot: --allow-header-mismatch proceeds but warns loudly")
    # conflict: DWARF says cosf_tmu at a line whose encoding the map assigns to sinf_tmu
    write(tmp / "conflict.s", "\n".join([
        f"{tmp}/lib.a(m.obj):  file format elf32-littlearm", "", 
        "Disassembly of section .text.foo:", "", "00000000 <foo>:",
        f"; /build/fastrts_tmu.h:{CALL['cosf_tmu']}",              # cosf_tmu
        "   0:   ec30 5005    \tldc\tp0, c5, [r0], #-20",              # but probe map says sinf_tmu
        "", ""]))
    run(["tmu_annotate.py", "--map", M, "--sdk", str(sdk), str(tmp / "conflict.s"),
         "-o", str(tmp / "CONF.s")],
        3, f"@file:{tmp}/CONF.s:TMU \\[CONFLICT\\] cosf_tmu/sinf_tmu", r"CONFLICT at input line",
        label="annot: genuinely different channels -> exit 3 + CONFLICT note")

    # one source line covering two TMU instructions (objdump prints the line on
    # change only), and a reset when another file's line intervenes
    write(tmp / "inherit.s", "\n".join([
        f"{tmp}/lib.a(m.obj):  file format elf32-littlearm", "",
        "Disassembly of section .text.a:", "", "00000000 <a>:",
        f"; /build/fastrts_tmu.h:{CALL['sqrtf_tmu']}",
        "   0:   ec30 1091    \tldc\tp0, c1, [r0], #-580",
        "   4:   ec30 3093    \tldc\tp0, c3, [r0], #-588",        # same line -> inherited
        f"; /build/fastrts_tmu.h:{CALL['sinf_tmu']}",
        "   8:   ec30 5005    \tldc\tp0, c5, [r0], #-20",
        "; /build/app.c:77",                                       # other file -> reset
        "   c:   ec30 7007    \tldc\tp0, c7, [r0], #-28",        # no ctx, no signature
        "", ""]))
    run(["tmu_annotate.py", "--map", M, "--sdk", str(sdk), str(tmp / "inherit.s"),
         "-o", str(tmp / "INHERIT.s")], 4,
        f"@file:{tmp}/INHERIT.s:TMU \\[dwarf-inherited@fastrts_tmu\\.h:{CALL['sqrtf_tmu']}\\] sqrtf_tmu",
        f"@file:{tmp}/INHERIT.s:TMU \\[dwarf@fastrts_tmu\\.h:{CALL['sinf_tmu']}\\+probe\\] sinf_tmu",
        f"@file:{tmp}/INHERIT.s:TMU \\[unresolved\\] sig=ec307007",
        f"@file:{tmp}/INHERIT.s:sig=ec307007 op-nibble=0x0 \\(lead only\\)",   # bits [7:4] of 0x7007 (agy review #6: was [3:0])
        label="annot: one source line covering 2 TMU loads is inherited and labelled so; "
              "another file's line resets the attribution")

    print("== annotator note self-check (the regression this suite exists for) ==")
    sys.path.insert(0, str(HERE))
    import tmu_annotate as ta
    out = ["  0:  ec305005  ldc p0, c5, [r0], #-20  ; TMU [unresolved] sig=zz (lead only)"]
    sites = [(0, "dwarf@fastrts_tmu.h:11", "sinf_tmu")]
    probs = ta.verify_notes(out, sites)
    if probs:
        print(f"  ok    verify_notes catches a note rewritten to 'unresolved' ({probs[0][:60]}...)")
        n_checks += 1
        n_pass += 1
    else:
        fails.append("verify_notes accepted a note that contradicts the classification")
    good = ["  0:  ec305005  ldc p0, c5, [r0], #-20  ; TMU [dwarf@fastrts_tmu.h:11] sinf_tmu | SINPUF32"]
    if ta.verify_notes(good, sites):
        fails.append(f"verify_notes rejected a correct note: {ta.verify_notes(good, sites)}")
    else:
        print("  ok    verify_notes accepts a matching note")
        n_checks += 1
        n_pass += 1

    print("== addr layer ==")
    run(["addr_annotate.py", "--mapfile", str(tmp / "proj.map"), str(tmp / "TMU.s"), "-o", str(tmp / "ABS.s")],
        0, f"@file:{tmp}/ABS.s:@abs 0x000023a4", f"@file:{tmp}/ABS.s:@abs 0x00004000",
        f"@file:{tmp}/ABS.s:; TMU \\[dwarf@fastrts_tmu\\.h:\\d+\\+probe\\] sinf_tmu.*@abs",
        r"listing kind = archive",
        label="addr: archive listing stamped from the map (TMU notes kept, offsets become addresses)")
    write(tmp / "lib_mismatch.s", (tmp / "TMU.s").read_text().replace("/lib.a(m.obj)", "/lib.a(other.obj)"))
    run(["addr_annotate.py", "--mapfile", str(tmp / "proj.map"), str(tmp / "lib_mismatch.s"), "-o", "/dev/null"],
        2, r"member-name mismatch", label="addr: archive-member name mismatch is fatal")
    run(["addr_annotate.py", "--mapfile", str(tmp / "proj.map"), str(raw_e), "-o", "/dev/null"],
        2, r"came from a single ELF", label="addr: refuses to stamp map bases onto a linked-ELF listing")
    run(["addr_annotate.py", "--elf-verify", "--elf", str(tmp / "app.out"), "--readelf", str(tmp / "fake_readelf"),
         "--mapfile", str(tmp / "proj.map"), str(raw_e), "-o", str(tmp / "OUT_abs.s")],
        0, f"@file:{tmp}/OUT_abs.s:; ADDR VERIFIED section=\\.text\\.foo_run addr=0x000023a0",
        r"map symbol\(s\)",
        label="addr: ELF listing verified against section headers + map symbols (nothing stamped)")
    if "@abs" in (tmp / "OUT_abs.s").read_text():
        fails.append("addr: ELF mode wrote @abs stamps -- it must verify, never stamp")
    else:
        print("  ok    addr: ELF mode stamps nothing (@abs absent from its output)")
        n_checks += 1
        n_pass += 1
    run(["addr_annotate.py", "--elf-verify", "--elf", str(tmp / "app.out"), "--readelf", str(tmp / "fake_readelf"),
         "--mapfile", str(tmp / "bad.map"), str(raw_e), "-o", "/dev/null"],
        2, r"FATAL", label="addr: ELF mode catches a listing from a different build than the map")

    run(["addr_annotate.py", "--elf-verify", "--elf", str(tmp / "app.out"), "--readelf", str(tmp / "fake_readelf"),
         str(raw), "-o", "/dev/null"],
        2, r"--elf-verify given but the listing is an archive",
        label="addr: --elf-verify on an archive listing is refused (agy review #9: it ran ELF mode)")

    print("== lineage ==")
    run(["lineage_check.py", str(raw), str(tmp / "ABS.s"), "--mapfile", str(tmp / "proj.map")],
        0, r"PASS -- kind=archive", r"'sinf_tmu': 2", r"'acosf_tmu/sqrtf_tmu': 1", r"'acosf_tmu': 1",
        label="lineage: append-only + every @abs re-derived + note summary")

    bad = (tmp / "ABS.s").read_text().replace("@abs 0x000023a4", "@abs 0x000023a5", 1)
    run(["lineage_check.py", str(raw), write(tmp / "ABS_tamper.s", bad), "--mapfile", str(tmp / "proj.map")],
        2, r"!= recomputed", label="lineage: one tampered @abs -> FAIL")
    run(["lineage_check.py", str(raw),
         write(tmp / "ABS_edit.s", (tmp / "ABS.s").read_text().replace("sub\tsp, sp, #0xc", "sub\tsp, sp, #0xd", 1)),
         "--mapfile", str(tmp / "proj.map")], 2, r"line modified or unexpected",
        label="lineage: hand-edited instruction line -> FAIL")
    run(["lineage_check.py", str(raw),
         write(tmp / "ABS_drop.s", "\n".join(l for l in (tmp / "ABS.s").read_text().splitlines()
                                             if "bx\tlr" not in l)),
         "--mapfile", str(tmp / "proj.map")], 2, r"RAW lines missing|extra content",
        label="lineage: dropped raw line -> FAIL")
    run(["lineage_check.py", str(raw),
         write(tmp / "ABS_conflict.s", (tmp / "ABS.s").read_text().replace(
             f"; TMU [dwarf@fastrts_tmu.h:{CALL['sinf_tmu']}+probe] sinf_tmu",
             "; TMU [CONFLICT] sinf_tmu/cosf_tmu", 1)),
         "--mapfile", str(tmp / "proj.map")], 2, r"CONFLICT\] note",
        label="lineage: a CONFLICT note means the layer is not verified -> FAIL")
    run(["lineage_check.py", str(raw), str(tmp / "ABS.s"), "--kind", "elf"], 2,
        r"need --mapfile and/or --project|@abs stamp", label="lineage: archive listing is not silently treated as ELF")
    run(["lineage_check.py", str(raw_e), str(tmp / "OUT_abs.s"), "--kind", "elf"], 0,
        r"PASS -- kind=elf", label="lineage: ELF layer passes with --kind elf")
    run(["lineage_check.py", str(raw_e), str(tmp / "ABS.s"), "--kind", "elf"], 2,
        r"RAW is|@abs stamp in a linked-ELF listing",
        label="lineage: an archive layer is not accepted as an ELF layer")

    print("== recon ==")
    R = ["recon_verify.py", "--orig", str(raw), "--recon", str(tmp / "recon.o"),
         "--objdump", str(tmp / "fake_objdump"), "--readelf", str(tmp / "fake_readelf"),
         "--tmu-map", M, "--sdk", str(sdk), "--mattr", "+fp-armv8,+d16,-fp64",
         "--allow-recon", "vldr:#4"]
    run(R + ["--functions", "foo_run,bar_init"], 0, r"PASS \(",
        label="recon: multisets match after an explicit field-op waiver -> PASS")
    run(R[:-2] + ["--functions", "foo_run,bar_init"], 2, r"field-ops only in RECON",
        label="recon: the same extra field op without the waiver -> FAIL")
    wide = (raw.read_text() + "\n".join(
        f"{i:08x} <other_fn_{i}>:\n   0:   4770         \tbx\tlr" for i in range(1, 12)))
    write(tmp / "wide.s", wide)
    run(R + ["--orig", str(tmp / "wide.s"), "--functions", "foo_run,bar_init"], 0,
        r"PASS \(", label="recon: scope stated explicitly over a large original listing")
    run(R + ["--functions", "foo_run,bar_init,missing_fn"], 2,
        r"absent from the original listing", label="recon: --functions naming an unknown function -> FAIL")
    run(["recon_verify.py", "--orig", str(tmp / "wide.s"), "--recon", str(tmp / "recon.o"),
         "--objdump", str(tmp / "fake_objdump"), "--readelf", str(tmp / "fake_readelf"),
         "--tmu-map", M, "--sdk", str(sdk), "--mattr", "+fp-armv8,+d16,-fp64"], 2,
        r"functions \(a linked .out holds the|State the campaign",
        label="recon: unstated scope over many originals -> FAIL")
    run(R + ["--recon", str(tmp / "bad.o"), "--functions", "foo_run,bar_init"], 2,
        r"TMU missing in recon", label="recon: a missing TMU call is a bug, not a compiler artifact")
    run(["recon_verify.py", "--orig", str(raw), "--recon", str(tmp / "unknown.o"),
         "--objdump", str(tmp / "fake_objdump"), "--readelf", str(tmp / "fake_readelf"),
         "--tmu-map", M, "--sdk", str(sdk), "--mattr", "+fp-armv8,+d16,-fp64",
         "--functions", "foo_run,bar_init"], 2, r"'<unknown>'",
        label="recon: undecoded recon listing -> FAIL (multisets would agree by omission)")
    run(["recon_verify.py", "--orig", str(raw), "--recon", str(tmp / "recon.o"),
         "--objdump", str(tmp / "fake_objdump"), "--readelf", str(tmp / "fake_readelf"),
         "--tmu-map", M, "--sdk", str(tmp / "other_sdk"), "--mattr", "+fp-armv8,+d16,-fp64",
         "--functions", "foo_run,bar_init"], 2, r"DWARF line numbers",
        label="recon: DWARF attribution not hash-anchored -> FAIL")
    run(["recon_verify.py", "--discover-mattr", "--objdump", str(tmp / "fake_objdump"),
         "--readelf", str(tmp / "fake_readelf"), "--obj", str(tmp / "recon.o")], 0,
        r"decodes .* with 0 '<unknown>'", label="recon: --discover-mattr measures a working feature "
                                             "set (needs only --obj)")
    run(["recon_verify.py", "--objdump", str(tmp / "fake_objdump"), "--readelf",
         str(tmp / "fake_readelf"), "--recon", str(tmp / "recon.o")], 2, r"--orig is required",
        label="recon: a comparison without --orig is refused, not skipped")

    print("== shipped data files (skipped when their inputs are absent) ==")
    pdf = Path.home() / "llm-wiki/RAW/sprujf2a.pdf"
    if pdf.is_file() and shutil.which("pdftotext"):
        run(["tmu_trm.py", "--pdf", str(pdf), "-o", str(tmp / "trm_out.json")], 0,
            r"tmu_trm: wrote",
            label="trm: Table 5-1 re-parses from the real PDF")
        rows = json.loads((tmp / "trm_out.json").read_text())["instructions"]
        bad = [r["instruction"] for r in rows if not r.get("raw_lines") or not r.get("page")]
        n_checks += 1
        if bad:
            fails.append(f"trm: rows without verbatim PDF lines or page: {bad}")
        else:
            print(f"  ok    trm: every parsed row ({len(rows)}) cites verbatim PDF lines + a page")
            n_pass += 1
    else:
        print("  skip  trm: SPRUJF2A pdf or pdftotext absent")
    shipped = HERE / "tmu_map.json"
    real_sdk = Path("/home/andre/ti/am13e230x_sdk_26_01_00_03")
    if shipped.is_file() and ta and (real_sdk / "source/mathlib/fastrts/fastrts_tmu.h").is_file():
        n_checks += 1
        d = json.loads(shipped.read_text())
        empty = [h for h, v in d["ops"].items() if not v.get("signatures")]
        anchor = d["meta"].get("header_sha256_16") == ta.header_sha16(str(real_sdk))
        if empty:
            fails.append(f"tmu_map.json: helpers with no signature: {empty}")
        elif not anchor:
            fails.append("tmu_map.json: meta.header_sha256_16 does not match the local "
                         "fastrts_tmu.h -- the DWARF line table is from another SDK revision")
        else:
            print(f"  ok    tmu_map.json: {len(d['ops'])} helpers all with signatures, and its "
                  f"header hash matches {real_sdk.name}")
            n_pass += 1
    else:
        print("  skip  tmu_map.json anchor check (map or SDK header absent)")

    print("== review fixes 2026-12-08 (agy review #7, #8, #10) ==")
    import tmu_map as tm
    import addr_annotate as aa
    import lineage_check as lc
    def direct(ok, label):
        global n_checks, n_pass
        n_checks += 1
        if ok:
            n_pass += 1
            print(f"  ok    {label}")
        else:
            fails.append(label)
    direct(bool(tm.LDC_LINE.match("      aa:\tec70 2017    \tldcl\tp0, c2, [r0], #-92"))
           and bool(tm.LDC_LINE.match("      ae:\ted60 2017    \tstcl\tp0, c2, [r0], #-92"))
           and not tm.LDC_LINE.match("      b2:\ted10 7a02    \tvldr\ts7, [r0, #4]"),
           "tmu_map: probe parser keeps ldcl/stcl sites (cosf_tmu is ldcl) and ignores vldr")
    src = aa.Source.__new__(aa.Source)
    src.map, src.proj = {".text.x": [{"load": 0x100, "size": 4, "member": "a.o", "shared_size": False},
                                     {"load": 0x200, "size": 4, "member": "a.o", "shared_size": False}]}, None
    info, probs = src.lookup(".text.x")
    direct(info is None and probs and probs[0].startswith("FATAL"),
           "addr: a section mapped at two addresses is FATAL (exit 2), not a note with exit 0")
    raw_line = "   0:   4770         \tbx\tlr"
    direct(lc.NOTLINKED_SUFFIX.sub("", raw_line + "   ; addr n/a (not linked)") == raw_line
           and lc.NOTLINKED_SUFFIX.sub("", raw_line + "   ; hand edit") != raw_line,
           "lineage: the 'addr n/a (not linked)' suffix addr_annotate writes is stripped, other edits are not")

    shutil.rmtree(tmp, ignore_errors=True)
    print(f"\nselftest: {n_pass}/{n_checks} checks passed, {len(fails)} FAILED")
    for f in fails:
        print("  " + f)
    return 2 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
