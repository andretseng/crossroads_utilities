# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""tmu_annotate.py -- annotate ldc/stc/cdp p0 (TI AM13E230x TMU / CDE) sites in objdump output.

Run with uv:
  uv run tmu_annotate.py --map tmu_map.json [--trm trm_tmu.json] [--sdk SDKROOT] IN.s [-o OUT.s]

Two independent evidence channels, merged per site:

1. DWARF channel (primary when present): objdump -l output carries the
   fastrts_tmu.h file:line attribution above each inlined instruction; the
   cited line is matched to the fastrts helper whose body contains the
   __arm_vcx*/__arm_cx3 call on that line (read from the SDK header).

2. Signature channel (works on stripped listings): the full 32-bit encoding is
   looked up in tmu_map.json (compiler-probed signatures). A site whose exact
   (Sn,Sm,Sd) register variant was not covered by the map's sweep shows
   UNMAPPED plus the raw signature; widen the sweep with tmu_map.py --sweep.

Sites named by both channels print both; a disagreement prints
`TMU-CONFLICT`. TRM cycles/equivalent (Table 5-1) are appended via a
fastrts-helper -> TRM-instruction mapping declared in this file (see README).

Self-check (exit 5): before returning, every appended `; TMU ...` note is
re-read from the OUTPUT and compared with the internal classification of that
site. The note text is what downstream humans/`lineage_check.py` read, so a
note that disagrees with the classification is fatal, not cosmetic. (Bug
fixed 2026-12: every resolved note was being overwritten with
"unresolved ... (lead only)" while the stderr summary and exit code stayed
correct -- the artifact text lied and no tool noticed.)

Exit: 0 all sites named; 4 some site unresolved; 3 channels disagree
(3 wins over 4: a conflict is worse than a gap); 5 output self-check failed;
2 bad input.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

COP_LINE_TMPL = r"^(\s+[0-9a-f]+:\s+)([0-9a-f]{4})\s+([0-9a-f]{4})(\s+(ldc|ldcl|stc|stcl|cdp)\s+p{COP},.*)$"

COP_LINE = re.compile(r"^(\s+[0-9a-f]+:\s+)([0-9a-f]{4})\s+([0-9a-f]{4})(\s+(ldc|ldcl|stc|stcl|cdp)\s+p0,.*)$")
# objdump -l source annotation line: "; /abs/path/fastrts_tmu.h:119"
SRC_LINE = re.compile(r";\s*(\S*/)?fastrts_tmu\.h:(\d+)")

# fastrts helper -> TRM Table 5-1 instruction. Established by matching each
# wrapper's pre/post scaling against the TRM "Equivalent Operation" column
# (README, "Cross-checks"). expf_tmu maps by elimination (arg 4 in header).
NAME2TRM = {
    "sinf_tmu": "SINPUF32", "cosf_tmu": "COSPUF32", "atanf_tmu": "ATANPUF32",
    "atan2f_tmu": "ATANPUF32", "sqrtf_tmu": "SQRTF32", "expf_tmu": "IEXP2F32",
    "logf_tmu": "LOG2F32", "divf_tmu": "DIVF32",
    "FASTRTS_TMU_getFlags": "RSCTFLG", "FASTRTS_TMU_setFlags": "RSCTFLG",
    "FASTRTS_TMU_clearFlags": "RSCTFLG",
    "acosf_tmu": None, "asinf_tmu": None,  # composite sqrt+atan2, no single op
}

VCX_CALL = re.compile(r"__arm_(?:vcx2_u32|vcx3_u32|cx3)\(")

# Composite fastrts helpers: their bodies are inlined combinations of other
# TMU calls (acosf_tmu = sqrt + inlined atan2, likewise asinf_tmu). A probe
# signature for such a helper is therefore a *constituent* encoding, so the
# signature channel legitimately reports sqrtf_tmu where DWARF reports
# acosf_tmu. That overlap is documented agreement, not a channel conflict --
# collapsing it into CONFLICT would mask every composite site in a real image.
COMPOSITE_OF = {
    "acosf_tmu": ("sqrtf_tmu", "atan2f_tmu"),
    "asinf_tmu": ("sqrtf_tmu", "atan2f_tmu"),
}


def expand(names) -> set[str]:
    out = set(names)
    for n in names:
        out.update(COMPOSITE_OF.get(n, ()))
    return out


def die(code: int, msg: str):
    sys.stderr.write(f"tmu_annotate: {msg}\n")
    sys.exit(code)


def header_line_table(sdk: str) -> dict[int, list[str]]:
    """line number of each helper's single __arm_vcx*/_cx3 call -> helper names"""
    header = Path(sdk) / "source/mathlib/fastrts/fastrts_tmu.h"
    if not header.is_file():
        return {}
    src = header.read_text(encoding="utf-8", errors="replace").splitlines()
    table: dict[int, list[str]] = {}
    cur = None
    for i, line in enumerate(src, 1):
        mf = re.search(r"__STATIC_FORCEINLINE\s+\w+\s+(\w+)\(", line)
        if mf:
            cur = mf.group(1)
        elif cur and re.match(r"^\}", line):
            cur = None  # only a column-0 } closes the helper (if/else braces stay inside)
        elif cur and VCX_CALL.search(line):
            table.setdefault(i, []).append(cur)
    return table


def header_sha16(sdk: str) -> str | None:
    """sha256[:16] of the LOCAL fastrts_tmu.h, or None if absent.

    The DWARF channel maps objdump's `fastrts_tmu.h:LINE` through this local
    header, so its line numbering must be the numbering of the header that
    actually built the object. The hash recorded by tmu_map.py is the only
    evidence of that; comparing them is a gate, not a nicety."""
    header = Path(sdk) / "source/mathlib/fastrts/fastrts_tmu.h"
    if not header.is_file():
        return None
    return hashlib.sha256(header.read_bytes()).hexdigest()[:16]


OBJ_HDR = re.compile(r"^(\S+):\s+file format (\S+)\s*$")
MEMBER_OF = re.compile(r"^(.*?)\(([^()]*)\):$")

# FP_arch attribute description -> the objdump feature set it implies. Only
# mappings observed on this toolchain; anything else is refused, never guessed.
MATTR_BY_FP_ARCH = {
    "armv8-a fp-d16": "+fp-armv8,+d16,-fp64",
    "armv8-a fp-d32": "+fp-armv8,+d32,-fp64",
}
# A whole linked image holds far more than one object's instruction mix: the
# FPU-derived base can still leave `uadd8`-class or VFP-double instructions
# undecoded. These are tried cumulatively, in this order, and every attempt's
# '<unknown>' count is reported -- the answer is measured, not assumed.
MATTR_WIDENINGS = ["+simd", "+dsp", "+fp64", "+mve.int16"]


def mattr_candidates(fp_arch: str | None, extra: str | None = None) -> list[str]:
    base = MATTR_BY_FP_ARCH.get((fp_arch or "").lower())
    if base is None:
        return []
    if extra:
        base = base + "," + extra.lstrip(",")
    out, acc = [base], base
    for w in MATTR_WIDENINGS:
        acc = acc + "," + w
        out.append(acc)
    return out


def discover_mattr(objdump: str, obj: str, candidates: list[str]) -> tuple[str | None, list[tuple[str, int]]]:
    """Pick the first candidate whose disassembly of `obj` has zero '<unknown>'.
    Returns (mattr|None, [(mattr, unknown_count), ...]) -- the table is printed
    by callers so the choice is auditable."""
    table = []
    for m in candidates:
        r = subprocess.run([objdump, "-d", f"--mattr={m}", obj],
                           capture_output=True, text=True, errors="replace")
        if r.returncode != 0:
            table.append((m, -1))
            continue
        n = r.stdout.count("<unknown>")
        table.append((m, n))
        if n == 0:
            return m, table
    return None, table


def decode_gate(lines: list[str], label: str, objdump_hint: str):
    """An undecoded instruction is worse than a wrong name: a TMU instruction
    shown as `<unknown>` is not counted as a site at all, so a site can vanish
    without any tool noticing. Never annotate such a listing."""
    bad = [l for l in lines if "<unknown>" in l]
    if bad:
        die(2, f"{label}: {len(bad)} '<unknown>' decode(s) (first: {bad[0].strip()[:60]}) -- the "
               f"--mattr/features used for objdump do not cover this artifact, so coprocessor "
               f"instructions may be missing from it entirely. Find a feature set that decodes "
               f"everything: {objdump_hint}")



OTHER_SRC = re.compile(r"^;\s*\S*/[^:/]+:\d+\s*$")      # objdump line for a NON-fastrts source file
SEC_LINE_RE = re.compile(r"^Disassembly of section \S+:\s*$")
FUNC_LINE_RE = re.compile(r"^[0-9a-f]{8} <[^>]+>:\s*$")


def cop_site_context(lines: list[str], cop_line=None) -> dict[int, tuple[int, bool]]:
    """index of each coprocessor line -> (fastrts_tmu.h line number, was it
    printed immediately above?).

    `objdump -l` prints a source line only when the line CHANGES, so one header
    line can cover several instructions -- a `__arm_cx3`-style call emits two
    coprocessor loads under a single `fastrts_tmu.h:242`, and the second one
    has no annotation of its own. Inheriting the header line is therefore
    right, but only until something else invalidates it:
      * a source line from any other file            -> reset
      * a new section header or function header      -> reset
      * a coprocessor line does NOT reset (that is the case above)
    Sites named through inheritance are reported as such in their note, so the
    reader can see which attributions rest on a shared source line."""
    rx = cop_line or COP_LINE
    ctx: dict[int, tuple[int, bool]] = {}
    prev: int | None = None
    last_was_src = False
    for i, l in enumerate(lines):
        if rx.match(l):
            if prev is not None:
                ctx[i] = (prev, last_was_src)
            last_was_src = False
            continue
        m = SRC_LINE.search(l)
        if m:
            prev, last_was_src = int(m.group(2)), True
            continue
        last_was_src = False
        if OTHER_SRC.match(l) or SEC_LINE_RE.match(l) or FUNC_LINE_RE.match(l):
            prev = None
    return ctx


def input_kind(lines: list[str]) -> tuple[str, list[str]]:
    """'archive' = objdump of an unlinked .a: every offset is section-relative
    (VMA 0), so link addresses must come from the map layer.
    'elf' = objdump of one linked (.out) or relocatable (.o) file: objdump
    prints real (.out) or per-section (.o) addresses, so stamping map bases on
    top of them would double-count.
    This keys on the *object header line shape*, not the words after 'file
    format': a .a listing prints `lib.a(member.obj): file format
    elf32-littlearm` per member, so matching the format word alone
    misclassifies every archive as a linked ELF."""
    kinds, probs = set(), []
    for l in lines:
        m = OBJ_HDR.match(l)
        if not m:
            continue
        name = m.group(1)
        mm = MEMBER_OF.match(name + ":")
        if (mm and mm.group(1).endswith(".a")) or ("(" in name and name.endswith("):")):
            kinds.add("archive")
        else:
            kinds.add("elf")
    if not kinds:
        probs.append("no '...: file format ...' object header -- is this an objdump -d listing?")
        return "unknown", probs
    if len(kinds) > 1:
        probs.append(f"listing mixes object kinds {sorted(kinds)} -- one artifact per listing")
        return "mixed", probs
    return kinds.pop(), probs


# note grammar: `; TMU [channel] field | TRM ... [   @abs 0x...]` -- the trailing
# `@abs` stamp of the address layer must not leak into the field.
NOTE = re.compile(r";\s*TMU \[([^\]]+)\]\s*([^|]*?)(?:\s*\|[^@]*)?(?:\s+@abs 0x[0-9a-f]+)?$")


def verify_notes(out: list[str], sites: list[tuple[int, str, str]]) -> list[str]:
    """The note text is the only part of this tool's output that survives into
    the artifact humans read, so it must agree with the internal classification.
    Note grammar: `; TMU [channel] field | TRM ...` -- the channel is bracketed
    precisely so it can contain a colon (`dwarf@fastrts_tmu.h:232`) without
    making the field unparseable. Returns problems; empty means every written
    note matches the site that produced it."""
    probs = []
    for oi, how, field in sites:
        written = out[oi]
        m = NOTE.search(written)
        if not m:
            probs.append(f"site at output line {oi+1}: no parseable TMU note: {written.strip()[:100]}")
            continue
        chan = m.group(1).strip()
        got_field = (m.group(2) or "").strip()
        if chan != how:
            probs.append(f"site at output line {oi+1}: classified channel {how!r} but note says "
                         f"{chan!r}: {written.strip()[:110]}")
        if got_field != field:
            probs.append(f"site at output line {oi+1}: classified field {field!r} but note says "
                         f"{got_field!r}: {written.strip()[:110]}")
    written_notes = sum(1 for l in out if re.search(r";\s*TMU ", l))
    if written_notes != len(sites):
        probs.append(f"{written_notes} TMU note(s) in the output but {len(sites)} classified site(s)")
    return probs


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--map", required=True)
    ap.add_argument("--trm", default=None)
    ap.add_argument("--sdk", default="/home/andre/ti/am13e230x_sdk_26_01_00_03",
                    help="SDK whose fastrts_tmu.h line numbers match the object's build")
    ap.add_argument("--cop", type=int, default=0, metavar="N",
                    help="CDE coprocessor number (TMU is p0)")
    ap.add_argument("--allow-header-mismatch", action="store_true",
                    help="accept a local fastrts_tmu.h whose sha256 differs from the one "
                         "recorded in the map (DWARF attribution then rests on nothing)")
    ap.add_argument("infile")
    ap.add_argument("-o", "--out", default=None, help="default: stdout")
    a = ap.parse_args()
    if not 0 <= a.cop <= 15:
        die(2, f"--cop {a.cop} out of range 0..15")
    global COP_LINE
    COP_LINE = re.compile(COP_LINE_TMPL.replace("{COP}", str(a.cop)))

    mp = json.loads(Path(a.map).read_text(encoding="utf-8"))
    lut: dict[str, list[tuple]] = {}
    for op, info in mp["ops"].items():
        for sig in info["signatures"]:
            lut.setdefault(sig, []).append((op, info.get("intrinsic"), info.get("hdr_arg")))
    trm = {}
    if a.trm:
        tj = json.loads(Path(a.trm).read_text(encoding="utf-8"))
        trm = {r["instruction"]: r for r in tj["instructions"]}
    lines_by_hdr = header_line_table(a.sdk)
    sha_local, sha_map = header_sha16(a.sdk), (mp.get("meta") or {}).get("header_sha256_16")
    print(f"tmu_annotate: sdk={a.sdk} header_sha256[:16]={sha_local or 'ABSENT'} "
          f"map_sha256[:16]={sha_map or 'unrecorded'} cop=p{a.cop}", file=sys.stderr)
    if not lines_by_hdr:
        print("tmu_annotate: WARNING no __arm_vcx/cx3 call lines found -- DWARF channel disabled, "
              "every site falls back to probe signatures", file=sys.stderr)
    if sha_local and sha_map and sha_local != sha_map and not a.allow_header_mismatch:
        die(2, f"local fastrts_tmu.h {sha_local} != map meta {sha_map}: the header line numbers "
               f"behind the DWARF channel are from a different SDK revision. Point --sdk at the "
               f"SDK that built the library (and rebuild the map with tmu_map.py), or pass "
               f"--allow-header-mismatch to accept a probe-signature-only attribution.")
    if sha_local and sha_map and sha_local != sha_map:
        print("tmu_annotate: WARNING DWARF line numbers NOT anchored (header hash differs) -- "
              "treat dwarf names as unverified leads", file=sys.stderr)

    lines = Path(a.infile).read_text(encoding="utf-8", errors="replace").splitlines()
    decode_gate(lines, f"input listing {Path(a.infile).name}",
                "uv run recon_verify.py --discover-mattr --objdump TIARMOBJDUMP "
                "--readelf TIARMREADELF --obj ARTIFACT  (prints the '<unknown>' count per feature set)")
    kind, kind_probs = input_kind(lines)
    for p in kind_probs:
        print(f"tmu_annotate: NOTE {p}", file=sys.stderr)
    print(f"tmu_annotate: input artifact kind = {kind}" + ("" if kind == "archive" else
          " -> addr layer: objdump already prints non-archive addresses; "
          "use addr_annotate.py --elf-verify, do NOT stamp map bases"), file=sys.stderr)
    # single-layer discipline: this tool may only run on a RAW objdump listing.
    stale = [n for n, l in enumerate(lines, 1) if COP_LINE.match(l) and re.search(r";\s*TMU ", l)]
    if stale:
        die(2, f"input already carries TMU notes at line(s) {stale[:5]} -- layers must be built "
               f"RAW -> tmu -> addr once; regenerate from the .a instead of re-annotating")
    out, counts = [], {}
    n_unresolved = n_conflict = n_no_dwarf = 0
    sites: list[tuple[int, str, str]] = []   # (out index, channel, field) for the self-check
    ctx_map = cop_site_context(lines, COP_LINE)

    def trm_note(names):
        ops = {NAME2TRM.get(n) for n in names} - {None}
        if len(ops) != 1:
            return ""
        t = trm.get(next(iter(ops)))
        if not t:
            return ""
        bits = [t["instruction"]]
        if t.get("cycles_m33") is not None:
            bits.append(f"{t['cycles_m33']} cyc")
        if t.get("equivalent"):
            bits.append(t["equivalent"])
        bits.append(f"TRM p.{t['page']}")
        return " | " + ", ".join(bits)

    for idx, line in enumerate(lines, 1):
        m = COP_LINE.match(line)
        if not m:
            out.append(line)
            continue
        hdr = ctx_map.get(idx - 1)
        hdr_ln = hdr[0] if hdr else None
        inherit = bool(hdr and not hdr[1])
        ctx_names = lines_by_hdr.get(hdr_ln) if hdr_ln else None
        dw_ch = f"dwarf{'-inherited' if inherit else ''}@fastrts_tmu.h:{hdr_ln}"
        sig = f"{int(m.group(2), 16):04x}{int(m.group(3), 16):04x}"
        sig_names = sorted({h[0] for h in lut.get(sig, [])})
        trm_names = names = []
        if ctx_names and sig_names and set(ctx_names) & set(sig_names):
            names, how = sorted(ctx_names) + sorted(set(sig_names) - set(ctx_names)), f"{dw_ch}+probe"
            trm_names = names
        elif ctx_names and sig_names and (
                set(sig_names) <= expand(ctx_names) or set(ctx_names) <= expand(sig_names)):
            # composite helper: DWARF names the enclosing helper, the encoding
            # belongs to one of its inlined constituents -- both are true
            names = sorted(ctx_names) + sorted(set(sig_names) - set(ctx_names))
            how = f"{dw_ch}+composite"
            trm_names = [n for n in names if n not in COMPOSITE_OF] or names
        elif ctx_names and sig_names:
            names, how = sorted(set(ctx_names) | set(sig_names)), "CONFLICT"
            trm_names = names
            n_conflict += 1
        elif ctx_names:
            names, how = ctx_names, dw_ch
            trm_names = names
        elif sig_names:
            names, how = sig_names, "probe-sig"
            trm_names = sig_names
        else:
            names, how = [], "unresolved"
            n_unresolved += 1
        if not ctx_names:
            n_no_dwarf += 1
        # exactly one note per site; nothing rewrites it afterwards
        if names:
            field = '/'.join(names)
            note = f"  ; TMU [{how}] {field}{trm_note(trm_names)}"
        else:
            field = (f"sig={sig} "
                     f"op-nibble=0x{(int(m.group(3), 16) & 0xF0) >> 4:X} (lead only)")
            note = f"  ; TMU [{how}] {field}"
        if how == "CONFLICT":
            print(f"  CONFLICT at input line {idx}: dwarf@fastrts_tmu.h:{hdr_ln}="
                  f"{ctx_names} vs sig={sig} sig_names={sig_names}", file=sys.stderr)
        counts["/".join(names) or "unresolved"] = counts.get("/".join(names) or "unresolved", 0) + 1
        sites.append((len(out), how, field))
        out.append(line + note)

    # -- self-check: the note text in the OUTPUT must match the classification --
    selfcheck = verify_notes(out, sites)

    body = "\n".join(out) + "\n"
    if a.out:
        Path(a.out).write_text(body, encoding="utf-8")
    else:
        sys.stdout.write(body)

    total = len(counts) and sum(counts.values())
    print(f"tmu_annotate: {total} coprocessor-p0 sites", file=sys.stderr)
    for k, v in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(f"  {v:>3}  {k}", file=sys.stderr)
    if n_no_dwarf:
        print(f"tmu_annotate: NOTE {n_no_dwarf}/{len(sites)} site(s) have no fastrts_tmu.h line "
              f"immediately above -> probe-signature channel only, or unresolved. Normal for a "
              f"stripped/release image; investigate if this listing came from objdump -l.",
              file=sys.stderr)
    if selfcheck:
        for s in selfcheck[:20]:
            print(f"  SELF-CHECK FAIL: {s}", file=sys.stderr)
        print(f"tmu_annotate: {len(selfcheck)} note(s) disagree with the classification "
              f"-> do NOT use this output", file=sys.stderr)
        return 5
    if n_conflict:
        print(f"  conflicts: {n_conflict}", file=sys.stderr)
        return 3
    if n_unresolved:
        print(f"  unresolved: {n_unresolved} (widen sweep or fix DWARF path)", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
