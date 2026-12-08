# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""recon_verify.py -- decide whether a reconstructed .c (compiled .o) matches the original library object.

Run with uv:
  uv run recon_verify.py --orig RAW_LIB.s --recon RECON.o --objdump TIARMOBJDUMP \
      [--allow 'vstr:#24:1'] ...  [--tmu-map tmu_map.json]

For EVERY function found in RECON.o, two deterministic comparisons against the
same-named function inside RAW_LIB.s (objdump -d -l of the original archive):

1. TMU op multiset -- which fastrts helpers each p0 instruction belongs to.
   Attribution is by the `fastrts_tmu.h:LINE` line that objdump -l prints
   above the instruction, mapped through the LOCAL SDK header (same rules as
   tmu_annotate.py). Multisets must be identical. Assumption checked, not
   assumed: original build-machine header line numbers match the local header
   only when the header sha256 recorded by tmu_map.py matches (printed; a
   mismatch is fatal unless --allow-header-mismatch).

2. Field memory-op multiset -- every instruction whose operands touch
   [rN,#off] (vldr/vstr/ldr/str/strb/ldrb/...), as (mnemonic, offset) pairs.
   `orig - recon` must be empty; `recon - orig` must be empty; exceptions only
   via explicit --allow 'mnem:#off:count' (count default 1) -- a reviewable
   expectation list, not a silent tolerance.

Coverage and decode-quality gates (without these, PASS is hollow):
  * coverage: every function in the ORIGINAL listing must be compared or
    waived with --allow-missing 'fn' -- and the scope must be stated. A
    listing from a linked .out holds the whole application, so >N original
    functions with no --functions scope is refused rather than quietly
    reduced to the two functions the recon .o happens to contain.
  * decodability: neither listing may contain `<unknown>`. A wrong/missing
    --mattr decodes FPU instructions as `<unknown>`, which makes both
    multisets agree by omitting the instructions being compared. mattr comes
    from --mattr, else from the ORIGINAL/RECON object's own .ARM.attributes
    (it refuses to guess one).

The --orig side may be a listing of an unlinked .a (section-relative offsets)
or of a linked .out (absolute addresses): both comparisons use only
immediate field offsets and DWARF attribution, so either is valid -- but
offsets quoted from a .a listing must never be called memory addresses
(that is what addr_annotate/lineage_check are for).

Exit: 0 all in-scope functions match and nothing is missing; 2 any mismatch,
missing function, unstated scope, undecoded instructions, or bad input.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tmu_annotate import (COP_LINE, COP_LINE_TMPL, SRC_LINE, cop_site_context, discover_mattr, header_line_table, header_sha16, input_kind,
                          mattr_candidates)

FUNC_HDR = re.compile(r"^([0-9a-f]{8}) <([^>]+)>:\s*$")
MEMOP = re.compile(
    r"^\s+[0-9a-f]+:\s+[0-9a-f ]{5,}\s+([a-z][a-z0-9.]*)\s.*\[(r\d+|sp), #(0x[0-9a-f]+|\d+)\]")
SCOPE_UNSTATED_LIMIT = 8


def die(code: int, msg: str):
    sys.stderr.write(f"recon_verify: {msg}\n")
    sys.exit(code)


def split_funcs(lines):
    funcs, cur = {}, None
    for line in lines:
        m = FUNC_HDR.match(line)
        if m:
            cur = m.group(2)
            funcs[cur] = []
        elif cur is not None:
            funcs[cur].append(line)
    return funcs


def analyze(lines, hdr_table):
    """TMU-helper multiset + field memory-op multiset for one function.
    TMU attribution uses the fastrts_tmu.h line covering each coprocessor
    instruction (same rule as tmu_annotate.cop_site_context, inheritance
    included), so both tools always agree on which helper a site belongs to."""
    tmu, memops = Counter(), Counter()
    ctx = cop_site_context(lines, COP_LINE)   # the --cop N pattern, not tmu_annotate's p0 default (agy review #13)
    for i, line in enumerate(lines):
        if COP_LINE.match(line):
            hdr = ctx.get(i)
            ops = hdr_table.get(hdr[0]) if hdr else None
            tmu["/".join(ops) if ops else f"UNATTRIBUTED@h:{hdr[0] if hdr else None}"] += 1
            continue
        m = MEMOP.match(line)
        if m:
            memops[f"{m.group(1)}:#{int(m.group(3), 0)}"] += 1
    return tmu, memops


def fp_arch(readelf: str, obj: str) -> str | None:
    """FP_arch description from the object's .ARM.attributes (None if absent)."""
    r = subprocess.run([readelf, "-A", obj], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    return fp_arch_from(r.stdout)


def fp_arch_from(attrs_text: str) -> str | None:
    lines = attrs_text.splitlines()
    for i, line in enumerate(lines):
        if "FP_arch" in line:
            for nxt in lines[i + 1:i + 3]:
                if "Description" in nxt or ":" in nxt:
                    return nxt.split(":", 1)[-1].strip().lower()
    return None


def mattr_for(readelf: str | None, obj: str, explicit: str | None, objdump: str | None = None,
              extra: str | None = None) -> str:
    """Explicit --mattr wins; otherwise derive the base from the object's own
    .ARM.attributes and MEASURE which candidate actually decodes it. Refuses to
    return a feature set that leaves '<unknown>' behind."""
    if explicit:
        print(f"recon_verify: --mattr={explicit} (given explicitly)", file=sys.stderr)
        return explicit
    if not readelf:
        die(2, "need --readelf (to read .ARM.attributes) or an explicit --mattr")
    fp = fp_arch(readelf, obj)
    if fp is None:
        die(2, f"{obj}: no FP_arch in .ARM.attributes -> pass --mattr explicitly "
               f"(the objdump feature set must be stated, not assumed)")
    cands = mattr_candidates(fp, extra)
    if not cands:
        die(2, f"{obj}: FP_arch {fp!r} has no recorded base mapping; pass --mattr explicitly")
    if not objdump:
        die(2, "need --objdump to measure which candidate decodes the object")
    chosen, table = discover_mattr(objdump, obj, cands)
    print(f"recon_verify: FP_arch {fp!r}, '<unknown>' count per feature set "
          f"(measured on {Path(obj).name}):", file=sys.stderr)
    for m, n in table:
        print(f"    {n if n >= 0 else 'objdump error':>6}  --mattr={m}", file=sys.stderr)
    if not chosen:
        die(2, f"no candidate decoded {Path(obj).name} completely; pass --mattr (or --extra-mattr) "
               f"for a feature set that yields 0 '<unknown>'")
    print(f"recon_verify: using --mattr={chosen} (0 '<unknown>')", file=sys.stderr)
    return chosen


def check_decodable(text: str, stderr_text: str, label: str):
    """A wrong mattr shows up as <unknown> -- and then both multisets agree by
    omitting exactly the instructions under comparison. Never accept that."""
    n_unk = text.count("<unknown>")
    if n_unk:
        die(2, f"{label}: {n_unk} '<unknown>' decode(s) -- features/mattr do not match this "
               f"object, so its multisets are meaningless")
    for w in sorted({l.strip() for l in stderr_text.splitlines()
                     if "not a recognized feature" in l or "ignoring feature" in l})[:5]:
        print(f"recon_verify: NOTE objdump feature warning ({label}): {w} -- inspected; "
              f"'<unknown>' count is 0, decode unaffected", file=sys.stderr)


def parse_args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--orig", help="raw objdump -d -l listing of the original "
                                   "(.a archive or linked .out); not needed for --discover-mattr")
    ap.add_argument("--recon", help="compiled reconstruction .o (the artifact to disassemble); "
                                    "a comma-separated list of .o is allowed -- their functions are merged, "
                                    "and a name defined twice is refused")
    ap.add_argument("--objdump", required=True)
    ap.add_argument("--readelf", default=None,
                    help="readelf for .ARM.attributes (used to derive --mattr)")
    ap.add_argument("--mattr", default=None,
                    help="explicit objdump feature set; without it the base comes from "
                         ".ARM.attributes and the winning candidate is chosen by measuring "
                         "'<unknown>' counts")
    ap.add_argument("--extra-mattr", default=None, metavar="FEATS",
                    help="extra features appended to the derived base (e.g. '+simd')")
    ap.add_argument("--discover-mattr", action="store_true",
                    help="utility mode: measure which feature set decodes --obj (default --recon) "
                         "completely, then exit")
    ap.add_argument("--obj", default=None, help="artifact for --discover-mattr (default: --recon)")
    ap.add_argument("--sdk", default="/home/andre/ti/am13e230x_sdk_26_01_00_03")
    ap.add_argument("--cop", type=int, default=0, metavar="N", help="CDE coprocessor number (TMU is p0)")
    ap.add_argument("--allow-header-mismatch", action="store_true",
                    help="accept DWARF line attribution whose header hash does not match the map meta")
    ap.add_argument("--functions", default=None, metavar="a,b,c",
                    help="scope: only these original functions are in this campaign")
    ap.add_argument("--allow-missing", action="append", default=[], metavar="FN",
                    help="waive one ORIGINAL function that this recon .o does not cover "
                         "(record the reason in your review notes)")
    ap.add_argument("--tmu-map", default=None, help="tmu_map.json: header sha256 anchor for the DWARF channel")
    ap.add_argument("--allow", action="append", default=[], metavar="mnem:#off[:count]",
                    help="except N copies of this ORIG-only access (justified in your review notes)")
    ap.add_argument("--allow-recon", action="append", default=[], metavar="mnem:#off[:count]",
                    help="except N copies of this RECON-only access (e.g. ldrd packing two ldr)")
    ap.add_argument("--recon-src", default=None, metavar="a.c[,b.c]",
                    help="--sweep-opt only: the reconstructed C sources to compile at each level")
    ap.add_argument("--sweep-opt", action="store_true",
                    help="compile --recon-src once per -O level and compare each result; prints one row per level")
    ap.add_argument("--cflags", default=None, metavar="FLAGS",
                    help='--sweep-opt: flags without the -O flag (e.g. "-Wall -mcpu=cortex-m33 -Iinc"); '
                         "without it the core flags are derived from --elf .ARM.attributes")
    ap.add_argument("--levels", default=None, help=argparse.SUPPRESS)   # removed: refused with a reason in sweep()
    ap.add_argument("--cc", default=None, metavar="tiarmclang",
                    help="--sweep-opt compiler (default: FUNC_DISASM_TOOLS, then the CCS installs)")
    ap.add_argument("--elf", default=None, metavar="APP.out",
                    help="linked image whose .ARM.attributes the --cflags default is derived from")
    ap.add_argument("--keep-detail", action="store_true",
                    help="--sweep-opt: print each level's full comparison output as well as its table row")
    # a value that begins with '-' ("-Og,-O2") is read as an option by argparse; join the two tokens
    av = list(sys.argv[1:]) if argv is None else list(argv)
    for i in range(len(av) - 1, -1, -1):
        if av[i] == "--cflags" and i + 1 < len(av) and av[i + 1].startswith("-O"):
            av[i] = f"{av[i]}={av[i + 1]}"
            del av[i + 1]
    return ap.parse_args(av)


def tool(name: str, extra_dirs=()):
    """The TI Arm LLVM binary `name`: FUNC_DISASM_TOOLS dirs first, then the CCS installs (as func_disasm.py does)."""
    dirs = [d for d in str(os.environ.get("FUNC_DISASM_TOOLS", "")).split(os.pathsep) if d]
    dirs += list(extra_dirs)
    dirs += [str(p) for p in sorted(Path.home().glob("ti/ccs*/ccs/tools/compiler/ti-cgt-armllvm_*/bin"), reverse=True)]
    dirs += [str(p) for p in sorted(Path.home().glob("ti/ti_cgt_arm_llvm_*/bin"), reverse=True)]
    for d in dirs:
        f = Path(d) / name
        if f.is_file():
            return str(f)
    return None


def compare(a: argparse.Namespace) -> tuple[int, dict]:
    """The comparison itself (unchanged behaviour); returns (exit code, machine-readable summary)."""
    summary: dict = {"compared": 0, "ok": 0, "tmu_diff": 0, "fieldop_diff": 0,
                     "only_in_recon": [], "only_in_orig": [], "exit": 2}
    if not a.recon and not (a.discover_mattr and a.obj):
        die(2, "--recon is required (for --discover-mattr, --obj alone is enough)")
    if not a.discover_mattr and not a.orig:
        die(2, "--orig is required unless --discover-mattr is used")
    global COP_LINE
    COP_LINE = re.compile(COP_LINE_TMPL.replace("{COP}", str(a.cop)))

    def parse_specs(specs, dest):
        for spec in specs:
            parts = spec.split(":")
            if len(parts) not in (2, 3) or not parts[1].startswith("#"):
                die(2, f"bad spec {spec!r} (want mnem:#off[:count])")
            dest[f"{parts[0]}:#{int(parts[1][1:], 0)}"] = int(parts[2]) if len(parts) == 3 else 1
    allow = Counter()
    parse_specs(a.allow, allow)
    allow_r = Counter()
    parse_specs(a.allow_recon, allow_r)
    scope = [f.strip() for f in a.functions.split(",")] if a.functions else None
    waived_missing = set(a.allow_missing)

    hdr_table = header_line_table(a.sdk)
    if not hdr_table:
        die(2, f"no __arm_vcx/cx3 call lines found in SDK header under {a.sdk} -- TMU attribution "
               f"would be UNATTRIBUTED for every site; point --sdk at the SDK that built the original")
    sha_local, sha_map = header_sha16(a.sdk), None
    if a.tmu_map:
        sha_map = (json.loads(Path(a.tmu_map).read_text()).get("meta") or {}).get("header_sha256_16")
    print(f"recon_verify: sdk={a.sdk} local header sha256[:16]={sha_local or 'ABSENT'} "
          f"map meta sha256[:16]={sha_map or 'unrecorded'}")
    if sha_local and sha_map and sha_local != sha_map:
        if not a.allow_header_mismatch:
            die(2, f"local fastrts_tmu.h {sha_local} != map meta {sha_map}: the DWARF line numbers "
                   f"attributing the TMU sites come from a different SDK revision. Fix --sdk or rebuild "
                   f"the map with tmu_map.py; --allow-header-mismatch only if you have re-derived the "
                   f"line table against this exact header yourself.")
        print("recon_verify: WARNING TMU attribution is NOT hash-anchored (header mismatch accepted)",
              file=sys.stderr)

    recons = [p.strip() for p in str(a.recon or "").split(",") if p.strip()]
    probe = a.obj or recons[0]
    mattr = mattr_for(a.readelf, probe, a.mattr, a.objdump, a.extra_mattr)
    if a.discover_mattr:
        print(f"recon_verify: --mattr={mattr} decodes {Path(probe).name} with 0 '<unknown>' -- "
              f"use exactly this for the raw objdump step too", file=sys.stderr)
        summary["mode"] = "discover-mattr"
        summary["exit"] = 0
        return 0, summary
    mattr = mattr if not a.obj or a.obj in recons else mattr_for(a.readelf, recons[0], a.mattr,
                                                                a.objdump, a.extra_mattr)
    recon_out, recon_err = [], []
    recon_funcs: dict[str, list[str]] = {}
    for o in recons:
        rc = subprocess.run([a.objdump, "-d", "-l", "--symbolize-operands",
                             f"--mattr={mattr}", o],
                            capture_output=True, text=True)
        if rc.returncode != 0:
            die(2, f"objdump on {o} failed: {rc.stderr.strip()[:200]}")
        recon_out.append(rc.stdout)
        recon_err.append(rc.stderr)
        for k, v in split_funcs(rc.stdout.splitlines()).items():
            if k in recon_funcs:
                die(2, f"{k}: defined by two --recon objects ({Path(k).name} and {Path(o).name}); the merge would "
                       f"silently drop one of them")
            recon_funcs[k] = v
    recon_out, recon_err = "\n".join(recon_out), "\n".join(recon_err)
    orig_text = Path(a.orig).read_text(errors="replace")
    orig_funcs = split_funcs(orig_text.splitlines())
    check_decodable(recon_out, recon_err, "RECON " + ",".join(Path(o).name for o in recons))
    check_decodable(orig_text, "", f"ORIG {Path(a.orig).name}")
    # the original listing was produced by a separate objdump run -- its own
    # decode quality is checked above; its artifact kind is reported because it
    # decides whether offsets are section-relative (.a) or absolute (.out)
    kind_o, _ = input_kind(orig_text.splitlines())
    print(f"recon_verify: original listing artifact kind = {kind_o}"
          + ("  (offsets are section-relative; never quote them as addresses)" if kind_o == "archive"
             else "  (offsets are absolute addresses)"))

    n_cop = sum(1 for fl in orig_funcs.values() for l in fl if COP_LINE.match(l))
    n_dwarf = len(SRC_LINE.findall(orig_text))
    print(f"recon_verify: original listing: {len(orig_funcs)} function(s), {n_cop} coprocessor-p{a.cop} "
          f"site(s), {n_dwarf} fastrts_tmu.h DWARF line(s)")
    if n_cop and not n_dwarf:
        print("recon_verify: NOTE the original listing carries no fastrts_tmu.h DWARF lines (stripped "
              "release .out?) -> every TMU site compares as UNATTRIBUTED and the TMU multiset "
              "degrades to 'same count of p0 encodings'. Name sites with tmu_annotate.py's signature "
              "channel or re-disassemble with -l if the object has DWARF.", file=sys.stderr)

    # -- coverage: state the scope, or the whole original must be covered ----
    orig_fns = sorted(orig_funcs)
    if scope:
        bogus = [f for f in scope if f not in orig_funcs]
        if bogus:
            die(2, f"--functions names absent from the original listing: {bogus}")
        in_scope = list(scope)
    else:
        if len(orig_fns) > SCOPE_UNSTATED_LIMIT and not waived_missing:
            die(2, f"the original listing holds {len(orig_fns)} functions (a linked .out holds the "
                   f"whole application). State the campaign with --functions a,b,c, or waive each "
                   f"uncovered function with --allow-missing FN; comparing only what RECON.o happens "
                   f"to contain is not a PASS.")
        in_scope = orig_fns
    missing = [f for f in in_scope if f not in recon_funcs]
    unwaived = [f for f in missing if f not in waived_missing]
    print(f"recon_verify: scope={len(in_scope)} function(s); recon covers {len(in_scope)-len(missing)}, "
          f"missing {len(missing)} (waived: {sorted(waived_missing) or 'none'})")

    fails, n_ok = list(unwaived), 0
    summary["compared"] = len(in_scope)
    summary["only_in_orig"] = list(unwaived)
    for fn in unwaived:
        fails.append(f"{fn}: in the original scope but absent from RECON.o")
    for fn, rlines in sorted(recon_funcs.items()):
        if fn not in orig_funcs:
            fails.append(f"{fn}: present in RECON but not in the original listing")
            summary["only_in_recon"].append(fn)
            continue
        if fn not in in_scope:
            print(f"{fn:24} -- RECON function outside the stated scope, not compared", file=sys.stderr)
            continue
        t_o, m_o = analyze(orig_funcs[fn], hdr_table)
        t_r, m_r = analyze(rlines, hdr_table)
        dt, dm = t_o - t_r, t_r - t_o
        dmo, dmr = m_o - m_r, m_r - m_o
        for k, v in list(allow.items()):   # explicit ORIG-side exceptions
            if k in dmo:
                dmo[k] -= min(v, dmo[k])
                if dmo[k] == 0:
                    del dmo[k]
        for k, v in list(allow_r.items()):  # explicit RECON-side exceptions
            if k in dmr:
                dmr[k] -= min(v, dmr[k])
                if dmr[k] == 0:
                    del dmr[k]
        problems = []
        if dt: problems.append(f"TMU missing in recon {dict(dt)}")
        if dm: problems.append(f"TMU extra in recon {dict(dm)}")
        if dmo: problems.append(f"field-ops only in ORIG {dict(dmo)}")
        if dmr: problems.append(f"field-ops only in RECON {dict(dmr)}")
        summary["tmu_diff"] += sum(dt.values()) + sum(dm.values())
        summary["fieldop_diff"] += sum(dmo.values()) + sum(dmr.values())
        status = "OK" if not problems else "FAIL"
        print(f"{fn:24} tmu={sum(t_o.values())}v{sum(t_r.values())} "
              f"memops={sum(m_o.values())}v{sum(m_r.values())}  {status}"
              + ("" if not problems else "  <- " + "; ".join(problems)))
        if problems:
            fails.append(fn)
        else:
            n_ok += 1
    summary["ok"] = n_ok
    if fails:
        for f in sorted(set(fails)):
            print(f"  FAIL: {f}", file=sys.stderr)
        print(f"recon_verify: FAIL ({len(set(fails))} problem(s))", file=sys.stderr)
        if not getattr(a, "_in_sweep", False):
            print(sweep_note(a.orig))
        summary["exit"] = 2
        return 2, summary
    waived = bool(allow or allow_r or waived_missing)
    if not getattr(a, "_in_sweep", False):
        # 6th AES run 2026-12-08: ~37 --allow/--allow-recon turned every difference into a bare PASS that was quoted as the
        # level's proof. A PASS with exceptions is labelled, and the sweep on record (or NO SWEEP) is printed with it.
        print(sweep_note(a.orig))
    print(f"recon_verify: {'PASS WITH WAIVERS (not a level proof)' if waived else 'PASS'} ({n_ok} of {len(in_scope)} in-scope functions compared; TMU and "
          f"field-op multisets match; exceptions: {dict(allow) or 'none'} orig-side, "
          f"{dict(allow_r) or 'none'} recon-side; waived-missing: {sorted(waived_missing) or 'none'})",
          file=sys.stderr)
    summary["exit"] = 0
    return 0, summary


# ---------------------------------------------------------------- --sweep-opt

# .ARM.attributes -> compiler flags. Each entry states the attribute it was derived from, and the
# whole set is round-trip checked (compile, read the object's own attributes back) before the sweep runs.
FP_ARCH_TO_FPU = {
    "armv8-a fp-d16": "fpv5-sp-d16",     # 16 D registers, single precision (same reading as MATTR_BY_FP_ARCH's "+fp-armv8,+d16,-fp64")
    "armv8-a fp-d32": "fpv5-d16",
    "armv7 fpv4-sp-d16": "fpv4-sp-d16",
    "none": None,
}


def attributes_of(readelf: str, artifact: str) -> dict[str, str]:
    """{TagName: Description-or-Value} from tiarmreadelf -A."""
    txt = subprocess.run([readelf, "-A", artifact], capture_output=True, text=True).stdout
    out: dict[str, str] = {}
    tag = None
    for l in txt.splitlines():
        m = re.search(r"TagName: (\S+)", l)
        if m:
            tag = m.group(1)
            continue
        m = re.search(r"(?:Description|Value): (.+)", l)
        if m and tag:
            out.setdefault(tag, m.group(1).strip())
            tag = None
    return out


def derive_cflags(readelf: str, elf: str) -> tuple[list[str], list[str]]:
    """Core arch flags from the image's own .ARM.attributes, plus the lines saying where each came from."""
    at = attributes_of(readelf, elf)
    flags, notes = [], []
    if "CPU_name" not in at:
        die(2, f"{Path(elf).name}: .ARM.attributes has no CPU_name, so -mcpu cannot be derived; pass --cflags")
    flags.append(f"-mcpu={at['CPU_name'].lower()}")
    notes.append(f"-mcpu={at['CPU_name'].lower()}  <- CPU_name {at['CPU_name']!r}"
                 + (f", CPU_arch {at['CPU_arch']!r}" if "CPU_arch" in at else ""))
    flags.append("-mthumb")
    notes.append("-mthumb  <- THUMB_ISA_use " + repr(at.get("THUMB_ISA_use", "absent (v8-M has no ARM state)")))
    fp = at.get("FP_arch")
    if fp is None:
        notes.append("no FP_arch in .ARM.attributes -> no -mfpu/-mfloat-abi added (the image has no FPU use recorded)")
    elif fp.lower() not in FP_ARCH_TO_FPU:
        die(2, f"{Path(elf).name}: FP_arch {fp!r} has no recorded -mfpu mapping in recon_verify.py "
               f"(known: {', '.join(sorted(FP_ARCH_TO_FPU))}); pass --cflags explicitly")
    else:
        fpu = FP_ARCH_TO_FPU[fp.lower()]
        if fpu:
            flags += [f"-mfpu={fpu}", "-mfloat-abi=hard"]
            notes.append(f"-mfpu={fpu}  <- FP_arch {fp!r}")
            notes.append("-mfloat-abi=hard  <- ABI_VFP_args " + repr(at.get("ABI_VFP_args", "absent"))
                         + " (if that attribute is absent, check this flag yourself)")
    return flags, notes


# The sweep on record per original listing (4th AES run 2026-12-08: the model compiled its recon at -O2 without a sweep, got FAIL on
# two functions and called the differences "expected -O2 inlining/unrolling"; the original was -Og). A plain comparison that fails
# says whether a sweep was run for the same --orig, and what it found. Kept under the temp dir, never in the work or project tree.
SWEEP_RECORDS = Path(tempfile.gettempdir()) / "recon_verify_sweeps"


def _sweep_record_path(orig: str) -> Path:
    import hashlib
    return SWEEP_RECORDS / (hashlib.sha1(str(Path(orig).resolve()).encode()).hexdigest()[:16] + ".json")


def save_sweep_record(orig: str, levels: list[str], result: str) -> None:
    try:
        SWEEP_RECORDS.mkdir(parents=True, exist_ok=True)
        _sweep_record_path(orig).write_text(json.dumps({"orig": str(Path(orig).resolve()), "levels": levels, "result": result}))
    except OSError:
        pass


def sweep_note(orig: str) -> str:
    p = _sweep_record_path(orig)
    if not p.is_file():
        return ("recon_verify: NO SWEEP for this ORIG yet: the original's -O level is not known, so these differences can NOT be "
                "explained as optimization, inlining or unrolling differences. Run --sweep-opt (lib-inspect step 7b) "
                "first, then compare at the level it gives; until then report the failing functions as not matching")
    r = json.loads(p.read_text())
    return (f"recon_verify: sweep on record for this ORIG (levels {', '.join(r['levels'])}): {r['result']}. Explain the "
            f"differences only at that result; a level the sweep did not name is not the original's level")


def level_distance(a: argparse.Namespace, tmp: Path, x: dict, y: dict) -> int | None:
    """Differences between the recon compiled at level x and at level y, with the same comparison as against the
    original: how far apart the two levels are for this source. None when the comparison cannot be run."""
    mattr = mattr_for(a.readelf, y["objs"][0], a.mattr, a.objdump, a.extra_mattr)
    listing = tmp / f"listing_{y['level']}.s"
    parts = []
    for o in y["objs"]:
        r = subprocess.run([a.objdump, "-d", "-l", "--symbolize-operands", f"--mattr={mattr}", o],
                           capture_output=True, text=True)
        if r.returncode != 0:
            return None
        parts.append(r.stdout)
    listing.write_text("\n".join(parts))
    b = argparse.Namespace(**vars(a))
    b.orig, b.recon = str(listing), ",".join(x["objs"])
    b.sweep_opt, b.recon_src = False, None
    b._in_sweep = True
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        try:
            _, summ = compare(b)
        except SystemExit:
            return None
    return summ["fieldop_diff"] + summ["tmu_diff"] + len(summ["only_in_orig"]) + len(summ["only_in_recon"])


def level_verdict(a: argparse.Namespace, tmp: Path, best: dict, second: dict) -> None:
    """Name a level only when the recon is closer to the original than the two best levels are to each other.
    AES-CCM 2026-12-08: TI clang -Og and -O1 differ by a few percent of the code of aes_ccm_common.c; a recon whose
    own error is larger than that ranked -O1 first although the original was built -Og (reference recompiled at
    -Og: 0 differing lines). Rule: the error E of the best level must be under half the distance D between the two
    best levels, otherwise the ranking can flip on recon error alone."""
    e = best["diffs"] + best.get("tmu", 0) + len(best["only_orig"]) + len(best["only_recon"])
    d = level_distance(a, tmp, best, second)
    if d is None:
        a._verdict = f"LEVEL NOT DETERMINED ({best['level']} or {second['level']}; distance not measured)"
        print(f"recon_verify: LEVEL NOT DETERMINED: the distance between {best['level']} and {second['level']} could "
              f"not be measured, so the ranking above does not name a level")
    elif 2 * e < d:
        a._verdict = f"LEVEL {best['level']} (recon error {e}, distance to {second['level']} {d})"
        print(f"recon_verify: LEVEL {best['level']}: recon error {e} is under half the distance between "
              f"{best['level']} and {second['level']} ({d}), so the ranking holds")
    else:
        a._verdict = f"LEVEL NOT DETERMINED: {best['level']} or {second['level']} (recon error {e}, distance {d})"
        print(f"recon_verify: LEVEL NOT DETERMINED: {best['level']} or {second['level']}. The recon differs from the "
              f"original by {e}, the two levels differ from each other by only {d} for this source, so recon error "
              f"alone can decide the ranking. Report the level as '{best['level']} or {second['level']}, not determined "
              f"from the image'; do not name one")


def sweep(a: argparse.Namespace) -> int:
    """Compile --recon-src at each -O level and run compare() on every result; print one row per level."""
    if not a.recon_src or not a.orig:
        die(2, "--sweep-opt needs --recon-src a.c[,b.c] and --orig ORIG.s")
    if not a.functions:
        die(2, "--sweep-opt needs --functions f,g: the scope is what makes a level's row mean something")
    cc = a.cc or tool("tiarmclang")
    if not cc:
        die(2, "tiarmclang not found (set FUNC_DISASM_TOOLS, or pass --cc)")
    srcs = [Path(s.strip()) for s in a.recon_src.split(",") if s.strip()]
    for s in srcs:
        if not s.is_file():
            die(2, f"--recon-src: no such file: {s}")
    # AES runs 6 and 8 (2026-12-08): --levels let the model sweep only the levels it guessed (-Og, the original's level,
    # left out both times) and the verdict named a level. Every sweep now tries all seven levels.
    if a.levels is not None:
        die(2, "--levels was removed: --sweep-opt always compiles and compares all seven levels -O0, -Og, -O1, -O2, -O3, "
               "-Os, -Oz (a partial sweep cannot name the original's level)")
    if a.allow or a.allow_recon or a.allow_missing:
        die(2, "--allow, --allow-recon and --allow-missing are refused with --sweep-opt: a level is identified from the "
               "unwaived comparison only")
    levels = ["-O0", "-Og", "-O1", "-O2", "-O3", "-Os", "-Oz"]
    base = [f for f in str(a.cflags or "").split() if f]
    derived = []
    if base and "-mcpu" not in " ".join(base):
        print("recon_verify: NOTE --cflags carries no -mcpu: the core flags were NOT derived from the image "
              "(nothing is added behind your back) -- if the object must match the original's "
              ".ARM.attributes, add -mcpu yourself", file=sys.stderr)
    if not base:
        if not a.elf:
            die(2, "--cflags is empty and no --elf was given: the core flags cannot be derived from nothing "
                   "(pass --elf APP.out to derive them from .ARM.attributes, or --cflags yourself)")
        base, derived = derive_cflags(a.readelf, a.elf)
    tmp = Path(tempfile.mkdtemp(prefix="recon-sweep-"))
    print(f"recon_verify: --sweep-opt: compiler {cc}; {len(srcs)} source(s); levels {', '.join(levels)}; "
          f"per-level logs in {tmp}")
    for l in derived:
        print(f"recon_verify: DERIVED flag {l}")
    print(f"recon_verify: flags per level = {' '.join(base)} <level> (the level is the only difference between runs)")
    if a.elf:
        # round-trip: do these flags actually reproduce the image's own attributes?
        probe = tmp / "probe.o"
        r = subprocess.run([cc, "-c", *base, "-O1", "-o", str(probe), str(srcs[0])],
                           capture_output=True, text=True)
        if r.returncode == 0:
            orig, got = attributes_of(a.readelf, a.elf), attributes_of(a.readelf, str(probe))
            for k in ("CPU_arch", "FP_arch"):
                if k in orig or k in got:
                    same = orig.get(k) == got.get(k)
                    print(f"recon_verify: round-trip {k}: image {orig.get(k)!r} vs object compiled with the "
                          f"derived flags {got.get(k)!r} -> {'MATCH' if same else 'DIFFERS (fix --cflags)'}")
        elif r.returncode != 0:
            print(f"recon_verify: round-trip probe did not compile ({r.stderr.strip()[:120]}); "
                  f"the derived flags are unverified", file=sys.stderr)
    rows = []
    for lvl in levels:
        log = tmp / f"level_{lvl}.log"
        objs, err = [], None
        for s in srcs:
            o = tmp / f"{lvl.strip('-')}.o" if len(srcs) == 1 else tmp / f"{lvl.strip('-')}.{s.stem}.o"
            r = subprocess.run([cc, "-c", *base, lvl, "-o", str(o), str(s)],
                               capture_output=True, text=True)
            if r.returncode != 0:
                # 8th AES run 2026-12-08: only '1 error generated.' was kept, and the model left the sweep to compile by hand
                diag = (r.stderr or r.stdout).strip()
                first = next((l for l in diag.splitlines() if "error" in l.lower()), diag.splitlines()[-1] if diag else "no output")
                err = f"compile {lvl} {s.name}: exit {r.returncode}: {first[:300]}"
                log.write_text(err + "\n\n" + diag + "\n")
                break
            objs.append(str(o))
        if err:
            rows.append({"level": lvl, "compile": "FAILED", "ok": None, "compared": None, "diffs": None,
                         "only_orig": [], "only_recon": [], "note": err})
            print(f"  {lvl}: {err} (full output: {log})", file=sys.stderr)
            continue
        b = argparse.Namespace(**vars(a))
        b.recon = ",".join(objs)
        b.sweep_opt, b.recon_src = False, None
        b._in_sweep = True
        buf_out, buf_err = io.StringIO(), io.StringIO()
        with redirect_stdout(buf_out), redirect_stderr(buf_err):
            try:
                _, summ = compare(b)
            except SystemExit as e:          # a fatal input error is the same at every level -- report and stop
                print(buf_out.getvalue(), end="")
                print(buf_err.getvalue(), end="", file=sys.stderr)
                die(2, f"{lvl}: the comparison itself failed (exit {e.code}); the message above is the reason, "
                       f"it applies to every level")
        log.write_text(buf_out.getvalue() + "\n--- stderr ---\n" + buf_err.getvalue())
        note = ""
        for line in buf_err.getvalue().splitlines():
            if "FAIL:" in line:
                note += line.strip() + "; "
        rows.append({"level": lvl, "compile": "ok", "objs": objs, "ok": summ["ok"], "compared": summ["compared"],
                     "diffs": summ["fieldop_diff"], "tmu": summ["tmu_diff"],
                     "only_orig": summ["only_in_orig"], "only_recon": summ["only_in_recon"],
                     "exit": summ["exit"], "note": note[:300]})
        if a.keep_detail:
            print(buf_out.getvalue(), end="")
    print("\nlevel    compile  functions OK/compared  field-op diffs  TMU diffs  only-in-ORIG  only-in-RECON  log")
    for r in rows:
        print(f"{r['level']:8} {r['compile']:8} "
              + (f"{r['ok']:>2}/{r['compared']:<18}" if r["compared"] is not None else f"{'-':>21}")
              + (f"{r['diffs']:>13} {r['tmu']:>9}  {len(r['only_orig']):>12}  {len(r['only_recon']):>13}  "
                 if r["diffs"] is not None else f"{'-':>14} {'-':>9} {'-':>12} {'-':>13}  ")
              + f"{tmp}/level_{r['level']}.log")
    failed = [r["level"] for r in rows if r["compile"] == "FAILED"]
    if failed:
        # a level that did not compile was not compared: no level can be named (8th AES run 2026-12-08)
        save_sweep_record(a.orig, levels, f"SWEEP INCOMPLETE: {', '.join(failed)} did not compile; no level named")
        print(f"recon_verify: SWEEP INCOMPLETE: {', '.join(failed)} did not compile (first error above; full compiler output "
              f"in each level's log). No level is named. Fix --cflags or the source and rerun --sweep-opt; do not compile "
              f"single levels by hand to name a level", file=sys.stderr)
        return 2
    good = [r for r in rows if r["compared"] and r["exit"] == 0 and r["ok"] == r["compared"]
            and not r["only_orig"] and not r["only_recon"]]
    if len(good) > 1:
        # 8th AES run 2026-12-08: three tiny functions matched at every level from -Og to -Oz and the PASS named -O2
        tie = ", ".join(r["level"] for r in good)
        save_sweep_record(a.orig, levels, f"LEVEL NOT DETERMINED: exact match at {tie}")
        print(f"recon_verify: LEVEL NOT DETERMINED: the in-scope functions match exactly at {tie}, so this scope cannot "
              f"tell these levels apart. Report the level as not determined; add functions with more code to --functions "
              f"and rerun", file=sys.stderr)
        return 2
    done = [r for r in rows if r["compared"] is not None]
    if not done:
        print("recon_verify: no level compiled -- nothing to compare")
        print("recon_verify: SWEEP FAIL", file=sys.stderr)
        return 2
    ranked = sorted(done, key=lambda r: (r["diffs"] + r.get("tmu", 0), len(r["only_orig"]) + len(r["only_recon"]), -r["ok"]))
    best = ranked[0]
    if good:
        print(f"recon_verify: exact match at {best['level']} only ({best['ok']} of {best['compared']} in-scope functions; "
              f"field-op differences 0)")
    else:
        print(f"recon_verify: no level matches exactly; fewest differences at {best['level']} "
              f"({best['ok']}/{best['compared']} OK, {best['diffs']} field-op difference(s), "
              f"{len(best['only_orig'])} only-in-ORIG, {len(best['only_recon'])} only-in-RECON)")
    level_verdict(a, tmp, best, ranked[1])
    verdict = getattr(a, "_verdict", "LEVEL NOT DETERMINED")
    save_sweep_record(a.orig, levels, ("SWEEP PASS, " if good else "") + verdict)
    if good and verdict.startswith("LEVEL -"):
        print(f"recon_verify: SWEEP PASS: {verdict}", file=sys.stderr)
        return 0
    print("recon_verify: SWEEP FAIL (no level is named: see the LEVEL line; the per-level logs hold each comparison)",
          file=sys.stderr)
    return 2


def main() -> int:
    a = parse_args()
    if a.sweep_opt:
        return sweep(a)
    rc, _ = compare(a)
    return rc


if __name__ == "__main__":
    sys.exit(main())
