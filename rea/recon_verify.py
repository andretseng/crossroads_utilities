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
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tmu_annotate import (COP_LINE, COP_LINE_TMPL, SRC_LINE, cop_site_context, decode_gate,  # one set of rules, no fork
                          discover_mattr, header_line_table, header_sha16, input_kind,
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
    ctx = cop_site_context(lines)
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


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--orig", help="raw objdump -d -l listing of the original "
                                   "(.a archive or linked .out); not needed for --discover-mattr")
    ap.add_argument("--recon", help="compiled reconstruction .o (the artifact to disassemble)")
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
    a = ap.parse_args()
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

    probe = a.obj or a.recon
    mattr = mattr_for(a.readelf, probe, a.mattr, a.objdump, a.extra_mattr)
    if a.discover_mattr:
        print(f"recon_verify: --mattr={mattr} decodes {Path(probe).name} with 0 '<unknown>' -- "
              f"use exactly this for the raw objdump step too", file=sys.stderr)
        return 0
    mattr = mattr if not a.obj or a.obj == a.recon else mattr_for(a.readelf, a.recon, a.mattr,
                                                                 a.objdump, a.extra_mattr)
    rc = subprocess.run([a.objdump, "-d", "-l", "--symbolize-operands",
                         f"--mattr={mattr}", a.recon],
                        capture_output=True, text=True)
    if rc.returncode != 0:
        die(2, f"objdump on {a.recon} failed: {rc.stderr.strip()[:200]}")
    recon_funcs = split_funcs(rc.stdout.splitlines())
    orig_text = Path(a.orig).read_text(errors="replace")
    orig_funcs = split_funcs(orig_text.splitlines())
    check_decodable(rc.stdout, rc.stderr, f"RECON {Path(a.recon).name}")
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
    for fn in unwaived:
        fails.append(f"{fn}: in the original scope but absent from RECON.o")
    for fn, rlines in sorted(recon_funcs.items()):
        if fn not in orig_funcs:
            fails.append(f"{fn}: present in RECON but not in the original listing")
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
        status = "OK" if not problems else "FAIL"
        print(f"{fn:24} tmu={sum(t_o.values())}v{sum(t_r.values())} "
              f"memops={sum(m_o.values())}v{sum(m_r.values())}  {status}"
              + ("" if not problems else "  <- " + "; ".join(problems)))
        if problems:
            fails.append(fn)
        else:
            n_ok += 1
    if fails:
        for f in sorted(set(fails)):
            print(f"  FAIL: {f}", file=sys.stderr)
        print(f"recon_verify: FAIL ({len(set(fails))} problem(s))", file=sys.stderr)
        return 2
    print(f"recon_verify: PASS ({n_ok} of {len(in_scope)} in-scope functions compared; TMU and "
          f"field-op multisets match; exceptions: {dict(allow) or 'none'} orig-side, "
          f"{dict(allow_r) or 'none'} recon-side; waived-missing: {sorted(waived_missing) or 'none'})",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
