#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""test_recon_verify.py -- regression suite for recon_verify.py, mainly the --sweep-opt option.

  uv run test_recon_verify.py [-v]

--sweep-opt compiles the reconstructed source once per -O level and compares every result against the
original listing, then names the level whose memory-op multisets match. What has to be verified is not
"does it run" but "does the table say what the levels actually did", so the fake-tool half here drives
the real code path with three shell scripts:

  fake_cc        records the -O level it was handed into the .o it writes (and fails one chosen level)
  fake_objdump   prints, for such an .o, the canned disassembly stored for that level
  fake_readelf   answers -A with ARM v8-M Mainline + ARMv8-a FP-D16 for every file it is asked about

The listings are written so that exactly one level (-Og) reproduces the original's ldr/str/strb
offsets; the others shift an offset or drop an access. Checks: the per-level table rows (including the
level that failed to compile, which must be reported and not hidden), the named best level, exit 0 only
when a level reproduces every in-scope function, exit 2 with a named closest level when none does, the
derived-from-.ARM.attributes flag set and its round-trip check, the guard that a scope must be stated,
the guard that a level must be an -O flag, and that two objects defining the same function are refused
instead of silently merged.

Real half (skipped when tiarmclang is absent): the AES-CCM campaign -- sweep -Og and -O2 for its four
reconstructed functions and check that both levels compile, that the attributes round-trip, and that a
closest level is named.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
VERBOSE = "-v" in sys.argv[1:]
n_checks = n_pass = n_skip = 0
fails: list[str] = []

AES = Path("/tmp/loop_20261208T054724Z_am13_aes_ccm_recon_medium")
SDK_REAL = Path("/home/andre/ti/am13e230x_sdk_26_01_00_03")

# The original listing: two functions, memory ops at fixed register offsets.
ORIG = """app.out:     file format elf32-littlearm


Disassembly of section .text:

00000400 <Fn_A>:
 400:	b510      	push	{r4, r5, lr}
 402:	6818      	ldr	r0, [r3, #0]
 404:	f8c3 0008 	str.w	r0, [r3, #8]
 408:	f8d3 100c 	ldr.w	r1, [r3, #12]
 40c:	bd10      	pop	{r4, r5, pc}

00000420 <Fn_B>:
 420:	4b04      	ldr	r3, [pc, #16]
 422:	f813 2010 	strb.w	r2, [r3, #16]
 426:	4770      	bx	lr
"""

# A level that matches the original exactly.
MATCH = """recon.o:     file format elf32-littlearm


Disassembly of section .text:

00000000 <Fn_A>:
   0:	b510      	push	{r4, r5, lr}
   2:	6818      	ldr	r0, [r3, #0]
   4:	f8c3 0008 	str.w	r0, [r3, #8]
   8:	f8d3 100c 	ldr.w	r1, [r3, #12]
   c:	bd10      	pop	{r4, r5, pc}

00000020 <Fn_B>:
  20:	4b04      	ldr	r3, [pc, #16]
  22:	f813 2010 	strb.w	r2, [r3, #16]
  26:	4770      	bx	lr
"""

# A level that moves one store and loses one load (Fn_A differs, Fn_B matches).
SHIFT = MATCH.replace("str.w\tr0, [r3, #8]", "str.w\tr0, [r3, #4]").replace(
    "   8:	f8d3 100c \tldr.w\tr1, [r3, #12]\n", "")

# A level that reorders into different offsets everywhere.
WORSE = MATCH.replace("str.w\tr0, [r3, #8]", "str.w\tr0, [r3, #16]").replace(
    "ldr.w\tr1, [r3, #12]", "ldr.w\tr1, [r3, #20]").replace(
    "strb.w\tr2, [r3, #16]", "strb.w\tr2, [r3, #24]")

ATTRS = """BuildAttributes {
  Section 3 {
    FileAttributes {
      Attribute {
        TagName: CPU_arch
        Description: ARM v8-M Mainline
      }
      Attribute {
        TagName: CPU_name
        Description: cortex-m33
      }
      Attribute {
        TagName: THUMB_ISA_use
        Description: Permitted
      }
      Attribute {
        TagName: FP_arch
        Description: ARMv8-a FP-D16
      }
      Attribute {
        TagName: ABI_VFP_args
        Description: AAPCS VFP
      }
    }
  }
}
"""

FAKE_SDK_HEADER = """/* trimmed fixture of the AM13E230x fastrts_tmu.h shape (only what header_line_table reads) */
#define __STATIC_FORCEINLINE static inline
__STATIC_FORCEINLINE float vaddf_tmu(float a, float b)
{
    return __arm_vcx2_u32(0x01, a, b);
}
__STATIC_FORCEINLINE float vmulf_tmu(float a, float b)
{
    return __arm_vcx2_u32(0x03, a, b);
}
"""


def check(ok: bool, label: str, detail: str = ""):
    global n_checks, n_pass
    n_checks += 1
    if ok:
        n_pass += 1
        print(f"  ok    {label}" + (f"\n{detail}" if VERBOSE and detail else ""))
    else:
        fails.append(f"{label}: {detail[:2500]}")
        print(f"  FAIL  {label}")


def skip(label: str, why: str):
    global n_skip
    n_skip += 1
    print(f"  skip  {label} ({why})")


def build(root: Path) -> dict:
    """The fixture tree; returns the paths to hand to recon_verify."""
    (root / "sdk/source/mathlib/fastrts").mkdir(parents=True, exist_ok=True)
    (root / "sdk/source/mathlib/fastrts/fastrts_tmu.h").write_text(FAKE_SDK_HEADER)
    (root / "orig.s").write_text(ORIG)
    (root / "recon.c").write_text("int Fn_A(void); int Fn_B(void);\n")
    lists = root / "listings"
    lists.mkdir()
    ALL = ("-O0", "-Og", "-O1", "-O2", "-O3", "-Os", "-Oz")                     # every sweep compiles all seven levels
    for lvl in ALL:
        (lists / f"{lvl}.txt").write_text(MATCH if lvl == "-Og" else SHIFT if lvl == "-O1" else WORSE)
    nomatch = root / "nomatch"
    nomatch.mkdir()
    for lvl in ALL:
        (nomatch / f"{lvl}.txt").write_text(SHIFT if lvl == "-Og" else WORSE)
    near = root / "near"            # best level 1 offset off (E=2), the other levels far (D=6)
    near.mkdir()
    for lvl in ALL:
        (near / f"{lvl}.txt").write_text(MATCH.replace("strb.w\tr2, [r3, #16]", "strb.w\tr2, [r3, #17]") if lvl == "-Og" else WORSE)
    tie = root / "tie"              # 8th AES run: the scope compiles the same at two levels
    tie.mkdir()
    for lvl in ALL:
        (tie / f"{lvl}.txt").write_text(MATCH if lvl in ("-Og", "-O1") else WORSE)
    # both .o define Fn_A: the merge must refuse rather than drop one
    (root / "dup1.o").write_text("dup")
    (root / "dup2.o").write_text("dup")
    (lists / "dup.txt").write_text(MATCH)

    (root / "fake_readelf").write_text(f"""#!/bin/sh
case "$1" in -A) cat {root}/attrs.txt; exit 0;; esac
echo "fake_readelf: unhandled args: $*" >&2
exit 1
""")
    (root / "fake_cc").write_text("""#!/bin/sh
out=""; lvl=""
prev=""
for a in "$@"; do
  [ "$prev" = "-o" ] && out="$a"
  case "$a" in -O*) lvl="$a";; esac
  prev="$a"
done
if [ -n "$RV_FAIL_LEVEL" ] && [ "$lvl" = "$RV_FAIL_LEVEL" ]; then
  echo "fake_cc: error: $lvl is not supported for this target" >&2
  exit 1
fi
[ -n "$out" ] || { echo "fake_cc: no -o given" >&2; exit 1; }
printf '%s' "$lvl" > "$out"
exit 0
""")
    (root / "fake_objdump").write_text("""#!/bin/sh
obj=""
for a in "$@"; do obj="$a"; done
lvl=$(cat "$obj")
cat "$RV_LISTINGS/$lvl.txt"
exit 0
""")
    (root / "attrs.txt").write_text(ATTRS)
    for f in ("fake_readelf", "fake_cc", "fake_objdump"):
        os.chmod(root / f, 0o755)
    return {"sdk": root / "sdk", "orig": root / "orig.s", "src": root / "recon.c",
            "readelf": root / "fake_readelf", "objdump": root / "fake_objdump", "cc": root / "fake_cc",
            "listings": lists, "nomatch": nomatch, "near": near, "tie": tie, "root": root}


def run(fx: dict, *args, listings=None, fail_level=None, env_extra=None):
    env = dict(os.environ)
    env["RV_LISTINGS"] = str(listings or fx.get("listings"))
    if fail_level:
        env["RV_FAIL_LEVEL"] = fail_level
    if env_extra:
        env.update(env_extra)
    cmd = [sys.executable, str(HERE / "recon_verify.py"),
           "--objdump", str(fx["objdump"]), "--readelf", str(fx["readelf"]), "--sdk", str(fx["sdk"]), *args]
    p = subprocess.run(cmd, capture_output=True, text=True, env=env)
    return p.returncode, p.stdout + p.stderr


def sweep_args(fx: dict, *extra, cflags="-Wall -mcpu=cortex-m33 -mthumb"):
    a = ["--sweep-opt", "--orig", str(fx["orig"]), "--recon-src", str(fx["src"]),
         "--cc", str(fx["cc"]), "--functions", "Fn_A,Fn_B", *extra]
    if cflags is not None:
        a += [f"--cflags={cflags}"]        # '=' form: a value starting with '-' is otherwise read as an option
    return a


def fake_cases():
    print("== --sweep-opt against fake cc/objdump/readelf ==")
    tmp = Path(tempfile.mkdtemp(prefix="sweep-test-"))
    fx = build(tmp)

    rc, out = run(fx, *sweep_args(fx))
    check(rc == 0, "exactly one level reproduces the original and the others are far -> exit 0", out)
    for pat, why in [
        (r"level\s+compile  functions OK/compared  field-op diffs", "the table header"),
        (r"^-Og +ok +2/2 +0 +0 +0 +0", "the matching level: 2/2 functions, 0 differences"),
        (r"^-O1 +ok +1/2 +[1-9]", "the level with a shifted offset differs"),
        (r"^-Oz +ok", "all seven levels are swept"),
        (r"exact match at -Og only", "the single exact level is stated"),
        (r"SWEEP PASS: LEVEL -Og \(recon error 0, distance to -O1 [1-9]", "the PASS names the level with the distance rule"),
    ]:
        check(re.search(pat, out, re.M) is not None, f"output matches {why}", f"pattern {pat!r} not in\n{out}")
    logs = re.findall(r"/tmp/\S*recon-sweep-\S+/level_-Og\.log", out)
    check(logs and Path(logs[0]).is_file() and "Fn_A" in Path(logs[0]).read_text(),
          "the per-level log path printed is real and holds that level's comparison", out)
    check(re.search(r"NOTE --cflags carries no -mcpu", out) is None,
          "explicit --cflags containing -mcpu raises no warning", out)

    # 8th AES run 2026-12-08: every level failed to compile, only '1 error generated.' was shown, the model compiled -O2 by hand
    rc, out = run(fx, *sweep_args(fx), fail_level="-O0")
    check(rc == 2 and "SWEEP INCOMPLETE: -O0 did not compile" in out and "No level is named" in out
          and "SWEEP PASS" not in out and "LEVEL -Og" not in out,
          "a level that did not compile -> SWEEP INCOMPLETE, exit 2, no level named even though -Og matches", out)
    check(re.search(r"^-O0 +FAILED(\s+-){5}\s+\S+/level_-O0\.log$", out, re.M) is not None
          and "fake_cc: error: -O0 is not supported" in out, "the failed row and the compiler's first error line are shown", out)
    log0 = re.findall(r"\S+/level_-O0\.log", out)
    check(log0 and "fake_cc: error" in Path(log0[0]).read_text(), "the level's log holds the full compiler output", out)

    rc, out = run(fx, *sweep_args(fx), listings=fx["tie"])
    check(rc == 2 and "LEVEL NOT DETERMINED: the in-scope functions match exactly at -Og, -O1" in out and "SWEEP PASS" not in out,
          "an exact match at two levels names neither (8th AES run: tiny scope matched -Og..-Oz, PASS named -O2)", out)

    rc, out = run(fx, *sweep_args(fx, "--levels=-O0,-O2"))
    check(rc == 2 and "--levels was removed" in out, "--levels is refused with the reason (AES runs 6 and 8)", out)
    rc, out = run(fx, *sweep_args(fx, "--allow", "str.w:#8"))
    check(rc == 2 and "refused with --sweep-opt" in out, "waivers are refused on a sweep (6th AES run: 37 waivers)", out)

    rc, out = run(fx, *sweep_args(fx), listings=fx["nomatch"])
    check(rc == 2 and "no level matches exactly; fewest differences at -Og" in out and "SWEEP FAIL" in out,
          "no matching level -> exit 2 and the level with the fewest differences is shown", out)
    # AES-CCM 2026-12-08: -Og and -O1 differ less than the recon's own error, the sweep ranked -O1 first and the
    # answer named -O1 (the original is -Og). Here E=3 (SHIFT vs orig) and D=5 (SHIFT vs WORSE): no level is named.
    check("LEVEL NOT DETERMINED: -Og or -O0" in out and "do not name one" in out and "LEVEL -Og:" not in out,
          "recon error not under half the distance between the two best levels -> no level is named", out)
    rc, out = run(fx, *sweep_args(fx), listings=fx["near"])
    check(rc == 2 and "LEVEL -Og: recon error 2 is under half the distance between -Og and -O0 (6)" in out,
          "recon error well under the distance between the levels -> the best level is named with both numbers", out)
    check(out.count("level    compile") == 1, "one table, not one per level", out)

    rc, out = run(fx, "--sweep-opt", "--orig", str(fx["orig"]), "--recon-src", str(fx["src"]),
                  "--cc", str(fx["cc"]), "--cflags", "-Wall")
    check(rc == 2 and "--functions" in out, "--sweep-opt without --functions is refused (the scope must be stated)", out)

    rc, out = run(fx, *sweep_args(fx, cflags="-Wall"))
    check(rc == 0 and "NOTE --cflags carries no -mcpu" in out,
          "--cflags without -mcpu proceeds but says the core flags were not derived", out)

    rc, out = run(fx, "--sweep-opt", "--orig", str(fx["orig"]), "--recon-src", str(fx["src"]),
                  "--cc", str(fx["cc"]), "--functions", "Fn_A,Fn_B",
                  "--elf", str(fx["orig"]))
    for pat, why in [
        (r"DERIVED flag -mcpu=cortex-m33  <- CPU_name 'cortex-m33', CPU_arch 'ARM v8-M Mainline'",
         "the derived -mcpu states the attribute it came from"),
        (r"DERIVED flag -mfpu=fpv5-sp-d16  <- FP_arch 'ARMv8-a FP-D16'", "the derived -mfpu states its FP_arch"),
        (r"DERIVED flag -mfloat-abi=hard  <- ABI_VFP_args 'AAPCS VFP'", "the derived -mfloat-abi states its ABI attribute"),
        (r"round-trip CPU_arch: image 'ARM v8-M Mainline' vs object compiled with the derived flags "
         r"'ARM v8-M Mainline' -> MATCH", "the round-trip checks CPU_arch against the compiled object"),
        (r"round-trip FP_arch: .* -> MATCH", "the round-trip checks FP_arch too"),
    ]:
        check(re.search(pat, out) is not None, f"output matches {why}", f"pattern {pat!r} not in\n{out}")

    rc, out = run(fx, "--orig", str(fx["orig"]), "--recon", f"{fx['root']}/dup1.o,{fx['root']}/dup2.o",
                  "--functions", "Fn_A")
    check(rc == 2 and "defined by two --recon objects" in out,
          "two objects defining Fn_A are refused instead of silently merged", out)

    rc, out = run(fx, "--orig", str(fx["orig"]), "--recon", f"{fx['root']}/dup1.o", "--functions", "Fn_A")
    check(rc == 0 and "Fn_A" in out and "PASS" in out, "the unchanged single-object path still works", out)
    (fx["root"] / "o1b.o").write_text("-O1")
    rc, out = run(fx, "--orig", str(fx["orig"]), "--recon", f"{fx['root']}/o1b.o", "--functions", "Fn_B",
                  "--allow-missing", "Fn_A")
    check(rc == 0 and "PASS WITH WAIVERS (not a level proof)" in out and ("NO SWEEP" in out or "sweep on record" in out),
          "a PASS with waivers is labelled and quotes the sweep on record (6th AES run: 37 waivers quoted as proof)", out)

    # 4th AES run 2026-12-08: a plain comparison that FAILs says whether a sweep was run for this ORIG (records kept per --orig)
    tmpd = {"TMPDIR": str(fx["root"] / "tmpdir")}
    (fx["root"] / "tmpdir").mkdir(exist_ok=True)
    (fx["root"] / "o1.o").write_text("-O1")            # the fake objdump shows the SHIFT listing for it: Fn_A differs
    rc, out = run(fx, "--orig", str(fx["orig"]), "--recon", f"{fx['root']}/o1.o", "--functions", "Fn_A,Fn_B", env_extra=tmpd)
    check(rc == 2 and "NO SWEEP for this ORIG yet" in out and "can NOT be explained as optimization" in out,
          "a failing comparison with no sweep on record says the differences cannot be called optimization differences", out)
    rc, out = run(fx, *sweep_args(fx), listings=fx["nomatch"], env_extra=tmpd)
    rc, out = run(fx, "--orig", str(fx["orig"]), "--recon", f"{fx['root']}/o1.o", "--functions", "Fn_A,Fn_B", env_extra=tmpd)
    check(rc == 2 and "sweep on record for this ORIG" in out and "LEVEL NOT DETERMINED: -Og or -O0" in out,
          "after a sweep the failing comparison quotes the sweep's verdict", out)

    rc, out = run(fx, *sweep_args(fx, "--keep-detail", cflags="-mcpu=cortex-m33"))
    check(rc == 0 and re.search(r"recon_verify: scope=2 function", out) is not None
          and re.search(r"^Fn_A +tmu=0v0 memops=3v3  OK", out, re.M) is not None,
          "--keep-detail prints each level's full comparison as well as the table", out)
    rc2, out2 = run(fx, *sweep_args(fx))
    check(rc2 == 0 and "recon_verify: scope=" not in out2,
          "without --keep-detail only the table is printed", out2)


def real_cases():
    print("== real image and compiler (skipped when absent) ==")
    cc = None
    for d in os.environ.get("FUNC_DISASM_TOOLS", "").split(os.pathsep) + []:
        if d and (Path(d) / "tiarmclang").is_file():
            cc = str(Path(d) / "tiarmclang")
            break
    if cc is None:
        for p in sorted(Path.home().glob("ti/ccs*/ccs/tools/compiler/ti-cgt-armllvm_*/bin/tiarmclang"), reverse=True):
            cc = str(p)
            break
    ccs = "/home/andre/ti/ccs2101/ccs/tools/compiler/ti-cgt-armllvm_5.1.1.LTS/bin"
    od = Path(ccs) / "tiarmobjdump"
    re_ = Path(ccs) / "tiarmreadelf"
    if not cc or not od.is_file() or not re_.is_file():
        skip("AES-CCM sweep", "tiarmclang/tiarmobjdump/tiarmreadelf not found")
        return
    if not (AES / "input/app.out").is_file() or not (AES / "recon/aes_ccm_common.c").is_file():
        skip("AES-CCM sweep", f"{AES} absent")
        return
    tmp = Path(tempfile.mkdtemp(prefix="sweep-real-"))
    fx = build(tmp)     # the fake tools are unused here; only the fixture SDK header is (it exists for real too)
    sdk = SDK_REAL if SDK_REAL.is_dir() else fx["sdk"]
    fns = "App_Aes_ProcessCcmDma,App_Aes_ProcessCcmPolling,App_Aes_CCM_EncDec_DMA,App_Aes_CCM_EncDec_Polling"
    cflags = (f"-Wall -mcpu=cortex-m33 -mthumb -I{AES}/recon -I{AES}/recon/stub "
              f"-I{sdk}/source/driverlib/am13e230x -I{sdk}/source/device/am13e230x/include "
              f"-I{sdk}/source/device/am13e230x/include/hw -I{sdk}/source/cmsis/Core/Include -I{sdk}/source")
    env_extra = {"FUNC_DISASM_TOOLS": ccs}
    rc, out = run({"sdk": sdk, "objdump": str(od), "readelf": str(re_), "root": tmp},
                  "--sweep-opt", "--orig", str(AES / "app_raw.s"),
                  "--recon-src", str(AES / "recon/aes_ccm_common.c"), "--cc", cc,
                  "--cflags", cflags, "--elf", str(AES / "input/app.out"),
                  "--functions", fns, env_extra=env_extra)
    check(rc in (0, 2), "AES sweep returns a verdict (0 a level matched, 2 none did)", out[:400])
    check(out.count(" ok        ") >= 2 or re.search(r"^-Og +ok", out, re.M) is not None,
          "both real levels compiled (rows are not FAILED)", out[:600])
    check(re.search(r"round-trip CPU_arch: .*MATCH", out) is not None,
          "the flags round-trip: the compiled object carries the image's CPU_arch", out[:600])
    # the original is -Og: the verdict may name -Og or leave -Og among the undetermined levels, never name another level
    named = re.search(r"LEVEL (-O[0-3gsz])[: ]", out)
    check(named is None or named.group(1) == "-Og" or re.search(r"LEVEL NOT DETERMINED[^\n]*-Og", out) is not None,
          "the verdict never names a level other than the original's -Og", out[-900:])
    check(re.search(r"^-O[gs]\s+ok\s+\d/\d", out, re.M) is not None, "each level's row counts its functions", out[:600])


def main() -> int:
    fake_cases()
    real_cases()
    print(f"\ntest_recon_verify: {n_pass}/{n_checks} checks passed, {len(fails)} FAILED, {n_skip} skipped")
    for f in fails:
        print("  FAIL " + f)
    return 0 if not fails else 2


if __name__ == "__main__":
    sys.exit(main())
