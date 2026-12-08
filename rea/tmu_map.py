# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""tmu_map.py -- build a compiler-verified map of TI AM13E230x TMU (CDE) instruction encodings.

Run with uv:  uv run tmu_map.py [-o tmu_map.json]

For each single-intrinsic TMU helper in the SDK's fastrts_tmu.h this tool
generates sweep wrapper functions, compiles them with the project's tiarmclang
(-march=armv8.1-m.main+cdecp0), disassembles them with tiarmobjdump, and
records every raw (word0 & ~0xF, word1) signature of the emitted ldc/stc/cdp
p0 instructions.  The map states only what the compiler actually emitted; no
hand-decoded bit fields are needed to use it.

Standalone: nothing here is wired into any other flow.

usage:
  uv run tmu_map.py [--sdk DIR] [--ti-cc DIR] [--sweep N] [--keep] [-o tmu_map.json]

  --sdk     SDK root containing source/mathlib/fastrts/fastrts_tmu.h
  --ti-cc   toolchain bin dir with tiarmclang/tiarmobjdump
  --sweep N per-op context variants used to widen the signature set (default 24)
  --keep    keep the generated probe source next to the json

Exit: 0 wrote the map; 2 probe compile/disassemble failed or inputs missing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

DEFAULT_SDK = "/home/andre/ti/am13e230x_sdk_26_01_00_03"
DEFAULT_TI_CC = "/home/andre/ti/ti_cgt_arm_llvm_4.0.4.LTS/bin"

TEMPLATE_FLOAT1 = ("float sw_{name}_{k}(float x, float y) {{ float a = x; "
                   "for (int i = 0; i < {k}; i++) a = a * 1.5f + y; "
                   "float r = {call}; return r + a + y; }}")
TEMPLATE_DIVF = ("float sw_{name}_{k}(float x, float y, float z) {{ float a = x; "
                 "for (int i = 0; i < {k}; i++) a = a * 1.5f + y; "
                 "float r = {call}; return r + a + z; }}")
TEMPLATE_FLAGS = ("uint32_t sw_{name}_{k}(float x, float y, uint32_t f) {{ float a = x; "
                  "for (int i = 0; i < {k}; i++) a = a * 1.5f + y; "
                  "uint32_t r = {call}; return r + (uint32_t)a + f; }}")

LDC_LINE = re.compile(r"^\s+[0-9a-f]+:\s+([0-9a-f]{4})\s+([0-9a-f]{4})\s+(ldc|ldcl|stc|stcl|cdp)\s+(.*)$")
SYM_LINE = re.compile(r"^(?:00000000 <(sw_\w+)>:|Disassembly of section \.text\.(sw_\w+):)$")


def die(code: int, msg: str):
    sys.stderr.write(f"tmu_map: {msg}\n")
    sys.exit(code)


def discover_intrinsics(header_text: str) -> dict:
    """fastrts helpers whose body holds exactly one __arm_vcx2/_vcx3/_cx3 call.

    Composite helpers (atan2f_tmu, acosf_tmu, asinf_tmu) reuse the atomic ops
    and are skipped here; their sites are covered by the atomic signatures."""
    ops = {}
    for m in re.finditer(r"__STATIC_FORCEINLINE\s+\w+\s+(\w+)\([^)]*\)\s*\{(.*?)\n\}",
                         header_text, re.S):
        name, body = m.group(1), m.group(2)
        calls = re.findall(r"__arm_(vcx2_u32|vcx3_u32|cx3)\(\s*0\s*,([^;]*?)\)", body)
        if len(calls) != 1:
            continue
        kind, args = calls[0]
        arg = args.split(",")[-1].strip()
        if not re.fullmatch(r"\d+", arg):
            continue
        tpl = {"vcx3_u32": "div", "cx3": "flags"}.get(kind, "float1")
        # derive call args from the helper's own parameter list, in order:
        # float params get probe vars a, y, z; uint32 params get f.
        sig = re.search(r"\(([^)]*)\)", m.group(0)).group(1).strip()
        vars_, nfloat = [], 0
        for p in ([] if sig in ("", "void") else sig.split(",")):
            if "uint32" in p or "int" in p.replace("float", ""):
                vars_.append("f")
            else:
                vars_.append(["a", "y", "z"][min(nfloat, 2)])
                nfloat += 1
        # float1 wrappers only carry (x, y, f); 3-float helpers use div-style wrapper
        if tpl == "float1" and nfloat >= 3:
            tpl = "div"
        if tpl == "flags" and vars_ and vars_[0] != "f":
            tpl = "float1"
        call = f"{name}({', '.join(vars_)})"
        ops[name] = {"intrinsic": f"__arm_{kind}", "arg": int(arg),
                     "template": tpl, "call": call}
    return ops


def gen_probe(ops: dict, sweep: int) -> str:
    lines = ['#include "fastrts_tmu.h"', ""]
    tpls = {"float1": TEMPLATE_FLOAT1, "div": TEMPLATE_DIVF, "flags": TEMPLATE_FLAGS}
    for name, info in sorted(ops.items()):
        for k in range(sweep):
            lines.append(tpls[info["template"]].format(name=name, call=info["call"], k=k))
    lines.append("")
    return "\n".join(lines)


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--sdk", default=DEFAULT_SDK)
    ap.add_argument("--ti-cc", default=DEFAULT_TI_CC)
    ap.add_argument("--sweep", type=int, default=24)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("-o", "--out", default="tmu_map.json")
    a = ap.parse_args()

    header = Path(a.sdk) / "source/mathlib/fastrts/fastrts_tmu.h"
    if not header.is_file():
        die(2, f"header not found: {header}")
    ti_cc = Path(a.ti_cc)
    tiarmclang, tiarmobjdump = ti_cc / "tiarmclang", ti_cc / "tiarmobjdump"
    if not (tiarmclang.is_file() and tiarmobjdump.is_file()):
        die(2, f"compiler tools not found under {ti_cc}")

    src = header.read_text(encoding="utf-8", errors="replace")
    ops = discover_intrinsics(src)
    if not ops:
        die(2, f"no single-call TMU intrinsics discovered in {header}")

    s = Path(a.sdk) / "source"
    incs = [f"-I{s / d}" for d in (
        "mathlib/fastrts", "cmsis/DSP/Include", "cmsis/Core/Include",
        "compiler/m33_ti_arm_clang", "device/am13e230x/include", "arch/m33/include")]
    arch = ["-mcpu=cortex-m33", "-mfloat-abi=hard", "-mfpu=fpv5-sp-d16",
            "-mlittle-endian", "-mthumb", "-march=armv8.1-m.main+cdecp0", "-O2"]

    tmp = Path(tempfile.mkdtemp(prefix="tmu_map_"))
    probe = tmp / "tmu_probe_src.c"
    probe.write_text(gen_probe(ops, a.sweep), encoding="utf-8")
    obj = tmp / "tmu_probe.o"
    c = run([str(tiarmclang), "-c", *incs, *arch, str(probe), "-o", str(obj)])
    if c.returncode != 0:
        sys.stderr.write(c.stdout + c.stderr)
        die(2, f"probe compile failed (kept {probe})")
    d = run([str(tiarmobjdump), "-d", "--mattr=+fp-armv8,+d16,-fp64", str(obj)])
    if d.returncode != 0:
        sys.stderr.write(d.stderr)
        die(2, "probe disassembly failed")

    per_func: dict[str, set] = {}
    cur = None
    for line in d.stdout.splitlines():
        ms = SYM_LINE.match(line)
        if ms:
            cur = ms.group(1) or ms.group(2)
            continue
        ml = LDC_LINE.match(line)
        if ml and cur:
            w0, w1, mn, asm = int(ml.group(1), 16), int(ml.group(2), 16), ml.group(3), ml.group(4).strip()
            # full 32-bit signature, unmasked: the [rN] nibble was observed to be
            # part of the encoding (sinf ec301001 vs expf ec311001 differ only there).
            sig = f"{w0:04x}{w1:04x}"
            per_func.setdefault(cur, set()).add((mn, sig, asm))

    result: dict = {}
    for fname, sigs in per_func.items():
        m = re.match(r"sw_(.+)_\d+$", fname)
        if not m:
            continue
        op = m.group(1)
        entry = result.setdefault(op, {"intrinsic": ops.get(op, {}).get("intrinsic"),
                                       "hdr_arg": ops.get(op, {}).get("hdr_arg", ops.get(op, {}).get("arg")),
                                       "signatures": {}})
        for mn, sig, asm in sigs:
            entry["signatures"].setdefault(sig, set()).add(f"{mn} {asm}")

    for op in result:
        result[op]["signatures"] = {k: sorted(v) for k, v in sorted(result[op]["signatures"].items())}

    out = {
        "meta": {
            "generated_by": "tmu_map.py",
            "header": str(header),
            "header_sha256_16": hashlib.sha256(src.encode()).hexdigest()[:16],
            "compiler": str(tiarmclang),
            "sweep_variants": a.sweep,
            "signature_rule": ("signature = full 32-bit hex (word0, word1) of ldc/stc/cdp p0 as "
                               "emitted by this compiler, unmasked. Sites whose exact signature was "
                               "not produced by the sweep come out UNMAPPED (widen --sweep); "
                               "FASTRTS_TMU_clearFlags and setFlags intentionally share one "
                               "signature: they differ only in the GPR operands' values, not encoding."),
        },
        "ops": {op: result[op] for op in sorted(result)},
    }
    Path(a.out).write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    n_sig = sum(len(v["signatures"]) for v in result.values())
    print(f"tmu_map: wrote {a.out}: {len(result)} ops, {n_sig} distinct signatures "
          f"(sweep={a.sweep}, header sha256[:16]={out['meta']['header_sha256_16']})")
    if a.keep:
        keep = Path(str(a.out) + ".probe.c")
        keep.write_text(probe.read_text(), encoding="utf-8")
        print(f"tmu_map: kept probe source {keep}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
