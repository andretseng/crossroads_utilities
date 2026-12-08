#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""test_image_data.py -- regression suite for image_data.py (the .cinit / data-bytes tool).

  uv run test_image_data.py [-v]

Two halves, like the rest of this folder:

1. Synthetic, no TI toolchain. The LZSS decoder is called directly with hand-built byte streams whose
   expected output is written down below (literal run, back-reference, both extended-length cases, the
   0xfff end marker, and the two failure paths). Then the whole tool is run against a FAKE
   tiarmreadelf/tiarmobjdump pair that prints canned readelf/objdump text for a made-up image, so the
   copy-table walk, the handler naming and the size check are exercised end to end -- including the
   three negative controls (unknown handler, decoded size that does not match the section, a non-M33
   core), each of which must exit 2.

2. Real images, skipped (not failed) when absent: app.out of the AES-CCM campaign must decode every
   copy record with the size check passing, and print the bytes of gAes256Key/gCcmNonce/gGoldenTag;
   the MSPM0G3507 GCC image must be refused as ARM v6S-M.

Exit 0 = every check behaved as specified.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import image_data as ID     # noqa: E402  (the decoder is tested directly, no subprocess needed)

VERBOSE = "-v" in sys.argv[1:]
n_checks = 0
n_pass = 0
n_skip = 0
fails: list[str] = []

APP_OUT = Path("/tmp/loop_20261208T054724Z_am13_aes_ccm_recon_medium/input/app.out")
DRIVE_OUT = Path("/home/andre/workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x/Debug/escape32_drv8300_lp-am13e230x.out")
MSPM0_OUT = Path("/home/andre/workspace_ccstheia/drone/escape32_mspm0g3507_gcc/Debug/escape32_mspm0g3507_gcc.out")


def check(ok: bool, label: str, detail: str = ""):
    global n_checks, n_pass
    n_checks += 1
    if ok:
        n_pass += 1
        print(f"  ok    {label}" + (f"\n{detail}" if VERBOSE and detail else ""))
    else:
        fails.append(f"{label}: {detail[:2000]}")
        print(f"  FAIL  {label}")


def skip(label: str, why: str):
    global n_skip
    n_skip += 1
    print(f"  skip  {label} ({why})")


def run_tool(args, cwd=None):
    p = subprocess.run([sys.executable, str(HERE / "image_data.py"), *args],
                       capture_output=True, text=True, cwd=cwd)
    return p.returncode, p.stdout + p.stderr


def rd(data):
    """byte source in the shape lzss_decode expects."""
    return lambda a: data[a] if 0 <= a < len(data) else None


# ---------------------------------------------------------------- 1. LZSS decoder

def lzss_cases():
    print("== LZSS decoder (transcribed from __TI_decompress_lzss) ==")
    # control 0xff = eight literals, then a fresh control byte 0x00 whose first token is the end marker
    stream = bytes([0xFF, 0x41, 0x42, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x00, 0xFF, 0xF0])
    got = ID.lzss_decode(rd(stream), 0, 4096)
    check(got == (b"ABCDEFGH", 12), "literal run of 8 then end marker: 8 bytes out, 12 in",
          f"got {got!r}, want {(b'ABCDEFGH', 12)!r}")

    # control 0x03: literal 'A', literal 'B', then two tokens under the same control byte:
    #   (b1,b2)=(00,00) -> length 3, offset 0 -> pos = len-1 = the last byte; because the destination grows as
    #         the copy proceeds, all three copies are that same byte (this is the RLE case, 0x12-length form aside)
    #   (b1,b2)=(00,40) -> length 3, offset 4 -> pos = 5-4-1 = 0, so it copies dest[0..2] = 'A','B','B'
    stream = bytes([0x03, 0x41, 0x42, 0x00, 0x00, 0x00, 0x40, 0xFF, 0xF0])
    got = ID.lzss_decode(rd(stream), 0, 4096)
    check(got == (b"ABBBBABB", 9), "back-references: offset 0 repeats the last byte, offset 4 copies A B B",
          f"got {got!r}, want {(b'ABBBBABB', 9)!r}")

    # extended length, positive: token (00,0F) has length nibble 0xf -> 0x12 -> b3=0x05 (>=0) -> 0x05+0x12 = 23
    stream = bytes([0x01, 0x58, 0x00, 0x0F, 0x05, 0xFF, 0xF0])
    got = ID.lzss_decode(rd(stream), 0, 4096)
    check(got == (b"X" * 24, 7), "extended length, b3 >= 0: 1 + 23 = 24 bytes, 3 bytes consumed for the token",
          f"got {(len(got[0]), got[1])!r}, want {(24, 7)!r} out={got[0]!r}")

    # extended length, negative: b3=0x80 -> ((0x80&0x7f)|(0x01<<7))+0x12 = 128+18 = 146, token is 4 bytes
    stream = bytes([0x01, 0x59, 0x00, 0x0F, 0x80, 0x01, 0xFF, 0xF0])
    got = ID.lzss_decode(rd(stream), 0, 4096)
    check(len(got[0]) == 147 and got[0] == b"Y" * 147 and got[1] == 8,
          "extended length, b3 < 0: 1 + 146 = 147 bytes, 4 bytes consumed for the token",
          f"got {(len(got[0]), got[1])!r}, want {(147, 8)!r}")

    # an offset past the start of the destination is refused, not read
    stream = bytes([0x00, 0xFF, 0x00])
    got = ID.lzss_decode(rd(stream), 0, 4096)
    check(got[0] is None and "before the start" in got[1], "back-reference before the destination start -> error",
          f"got {got!r}")

    # a stream that would overflow the destination is refused
    stream = bytes([0x01, 0x58, 0x00, 0x0F, 0x05, 0xFF, 0xF0])
    got = ID.lzss_decode(rd(stream), 0, 8)
    check(got[0] is None and "past the destination" in got[1], "decoded length past the destination size -> error",
          f"got {got!r}")


# ---------------------------------------------------------------- fake image

def rows(base: int, data: bytes, per: int = 16) -> str:
    """objdump -s rows: ` ADDR g1 g2 g3 g4  ascii` (one space between hex groups, two before the ASCII column)."""
    out = []
    for i in range(0, len(data), per):
        chunk = data[i:i + per]
        groups = " ".join(chunk[j:j + 4].hex() for j in range(0, len(chunk), 4))
        asc = "".join(chr(c) if 0x20 <= c <= 0x7E else "." for c in chunk)
        out.append(f" {base + i:08x} {groups}  {asc}")
    return "\n".join(out)


# LZSS payload used by the fixture (identical stream to the synthetic test above): "ABBBBAAA"
LZ = [0x00, 0x03, 0x41, 0x42, 0x00, 0x00, 0x00, 0x40, 0xFF, 0xF0]     # first byte = handler index 0
DATA = b"ABBBBABB"


def build_fixture(root: Path, *, data_size: int = len(DATA), handler2: str = "__TI_zero_init_nomemset",
                  handler2_addr: int = 0x1031, core: str = "ARM v8-M Mainline"):
    """A made-up image: .cinit with one LZSS record, one zero-init record, one raw binit copy,
    a fake readelf and a fake objdump that describe it. `data_size` and `handler2_*` bend the fixture
    so the negative controls can fire."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "app.out").write_bytes(b"\x7fELF fake -- the fake readelf/objdump below describe it")
    rodata = b"HELLO\x00" + b"AB\x00\x00" + b"ERROR: bad\r\n\x00" + b"\x00" * 0x20
    cinit = bytearray(0x40)
    cinit[0x00:0x00 + len(LZ)] = bytes(LZ)                      # 0x300: lzss record header + stream
    cinit[0x10:0x18] = (2).to_bytes(1, "little") + b"\x00\x00\x00" + (0x10).to_bytes(4, "little")
    handlers = [0x1011, 0x1021, handler2_addr]                  # thumb-bit-carrying words
    for i, h in enumerate(handlers):
        cinit[0x20 + 4 * i: 0x24 + 4 * i] = h.to_bytes(4, "little")
    records = [0x300, 0x20000000, 0x310, 0x20001000]            # (hdr, run) x2
    for i, w in enumerate(records):
        cinit[0x30 + 4 * i: 0x34 + 4 * i] = w.to_bytes(4, "little")
    binit = bytearray(16)
    binit[0:2] = (0).to_bytes(2, "little")
    binit[2:4] = (1).to_bytes(2, "little")                      # copy_in: count = ldrh [r4,#2]
    binit[4:8] = (0x200).to_bytes(4, "little")                  # W0 src  (.rodata "HELLO\0")
    binit[8:12] = (0x20002000).to_bytes(4, "little")            # W1 dst  (.ramdata)
    binit[12:16] = (6).to_bytes(4, "little")                    # W2 length -> raw copy

    sections = [     # (idx, name, type, address, offset, size, flags)
        (1, ".text", "PROGBITS", 0x100, 0x100, 0x40, "AX"),
        (2, ".rodata", "PROGBITS", 0x200, 0x200, len(rodata), "A"),
        (3, ".cinit", "PROGBITS", 0x300, 0x300, len(cinit), "A"),
        (4, ".binit", "PROGBITS", 0x340, 0x340, len(binit), "A"),
        (5, ".data", "NOBITS", 0x20000000, 0, data_size, "WA"),
        (6, ".bss", "NOBITS", 0x20001000, 0, 0x10, "WA"),
        (7, ".ramdata", "NOBITS", 0x20002000, 0, 6, "WA"),
        (8, ".debug_info", "PROGBITS", 0, 0x1000, 0x10, ""),
    ]
    syms = [
        # value, size, type, bind, ndx, name
        (0x1011, 8, "FUNC", "GLOBAL", "3", "__TI_decompress_lzss"),
        (0x1021, 8, "FUNC", "GLOBAL", "3", "__TI_decompress_none"),
        (handler2_addr, 8, "FUNC", "GLOBAL", "3", handler2),
        (0x1041, 4, "FUNC", "GLOBAL", "3", "$t.7"),               # a mapping symbol must never be a name
        (0x320, 0, "NOTYPE", "GLOBAL", "3", "__TI_Handler_Table_Base"),
        (0x32c, 0, "NOTYPE", "GLOBAL", "3", "__TI_Handler_Table_Limit"),
        (0x330, 0, "NOTYPE", "GLOBAL", "3", "__TI_CINIT_Base"),
        (0x340, 0, "NOTYPE", "GLOBAL", "3", "__TI_CINIT_Limit"),
        (0x340, 0, "NOTYPE", "GLOBAL", "3", "__TI_table_binit"),
        (0x200, 6, "OBJECT", "LOCAL", "2", "gHello"),
        (0x20a, 12, "OBJECT", "GLOBAL", "2", "gError"),
        (0x20000000, 8, "OBJECT", "GLOBAL", "5", "gData"),
        (0x20001000, 0x10, "OBJECT", "GLOBAL", "6", "gZero"),
        (0x20002000, 6, "OBJECT", "GLOBAL", "7", "gRam"),
    ]
    sec_txt = "\n".join(
        f"  [{i:2d}] {n:<14} {t:<10} {a:08x} {o:06x} {s:06x} 00  {f:<3}  0   0  4"
        for (i, n, t, a, o, s, f) in sections)
    sym_txt = "\n".join(f"  {k:4d}: {v:08x} {sz:5d} {ty} {b} DEFAULT {ndx:>2} {n}"
                        for k, (v, sz, ty, b, ndx, n) in enumerate(syms))
    (root / "sec.txt").write_text("Section Headers:\n  [Nr] Name Type Address Off Size ES Flg Lk Inf Al\n" + sec_txt + "\n")
    (root / "syms.txt").write_text("Symbol table '.symtab' contains 15 entries:\n" + sym_txt + "\n")
    (root / "attrs.txt").write_text(
        "BuildAttributes {\n  Section 2 {\n    FileAttributes {\n      Attribute {\n        TagName: CPU_arch\n"
        f"        Description: {core}\n      }}\n  }}\n}}\n")
    dump = [f"{root}/app.out:  file format elf32-littlearm", ""]
    for (i, n, t, a, o, s, f) in sections:
        dump.append(f"Contents of section {n}:")
        if t == "PROGBITS" and a:
            body = {".text": b"\x00" * s, ".rodata": rodata, ".cinit": bytes(cinit), ".binit": bytes(binit)}[n]
            dump.append(rows(a, body))
    dump.append("Contents of section .debug_info:")          # addresses restart at 0: must be ignored
    dump.append(rows(0, b"\xaa" * 0x10))
    (root / "dump.txt").write_text("\n".join(dump) + "\n")

    (root / "fake_readelf").write_text(f"""#!/bin/sh
case "$1 $2" in
  "-A "*|" -A") cat {root}/attrs.txt; exit 0;;
  "-S -W") cat {root}/sec.txt; exit 0;;
  "-s -W") cat {root}/syms.txt; exit 0;;
esac
case "$1" in
  -A) cat {root}/attrs.txt; exit 0;;
esac
echo "fake_readelf: unhandled args: $*" >&2
exit 1
""")
    (root / "fake_objdump").write_text(f"""#!/bin/sh
cat {root}/dump.txt
exit 0
""")
    for f in ("fake_readelf", "fake_objdump"):
        os.chmod(root / f, 0o755)
    return root


def fake_cases():
    print("== copy-table walk against a fake readelf/objdump ==")
    tmp = Path(tempfile.mkdtemp(prefix="ids-test-"))
    build_fixture(tmp / "ok")
    rc, out = run_tool([str(tmp / "ok/app.out"), "--objdump", str(tmp / "ok/fake_objdump"),
                        "--readelf", str(tmp / "ok/fake_readelf"), "--strings", "--max-bytes", "0"])
    check(rc == 0, "happy path: exit 0", out)
    expectations = [
        (r"handler index 0 = __TI_decompress_lzss", "handler named from __TI_Handler_Table_Base[0]"),
        (r"handler index 2 = __TI_zero_init_nomemset", "handler named from the third table entry"),
        (r"copy record 0: header 0x300 -> run 0x20000000 in \.data .* decoded 0x8 bytes", "LZSS record decoded"),
        (r"size check \.data: copy-table bytes 0x8 vs section size 0x8 -> OK", "size check .data"),
        (r"size check \.bss: copy-table bytes 0x10 vs section size 0x10 -> OK", "size check .bss"),
        (r"gData  \[global\].*origin: copy table \(copy record 0\)", "the .data object's bytes come from the record"),
        (r"20000000  41 42 42 42 42 41 42 42", "the decoded bytes are the LZSS output ABBB BABB"),
        (r"gZero .*origin: copy table \(copy record 1\)", "the .bss object is the zero-filled one"),
        (r"20001000  00 00 00 00", "the .bss object's initial bytes are zeros"),
        (r"binit table 0x340: count 1", "binit table found through __TI_table_binit"),
        (r"binit entry 0: raw copy 0x200 -> 0x20002000 \(\.ramdata\), 0x6 bytes", "the binit raw copy is walked"),
        (r"gRam .*origin: copy table \(binit entry 0\)", "the ramdata object's bytes come from the raw copy"),
        (r"20002000  48 45 4c 4c 4f 00", "the raw copy carried 'HELLO' into .ramdata"),
        (r'0x00000200 +\.rodata +5 \+NUL  "HELLO"', "a .rodata string with its address (5 chars + NUL)"),
        (r'0x0000020a +\.rodata +12 \+NUL  "ERROR: bad\\r\\n"', "a string containing CRLF is found (the NUL is counted separately)"),
    ]
    for pat, why in expectations:
        check(re.search(pat, out) is not None, f"output matches {why}", f"pattern {pat!r} not found in\n{out}")
    check("$t.7" not in out, "$t.7 (a mapping symbol) is never used as a name", out)
    check("00000000  aa aa" not in out,
          "a debug section's rows (which restart at address 0) did not enter the byte map", out)

    dfile = tmp / "run0.bin"
    rc, out = run_tool([str(tmp / "ok/app.out"), "--objdump", str(tmp / "ok/fake_objdump"),
                        "--readelf", str(tmp / "ok/fake_readelf"), "--dump-run", "0", str(dfile)])
    check(rc == 0 and dfile.read_bytes() == DATA,
          "--dump-run 0 writes the whole decoded run (8 bytes), not one symbol's slice", out)
    rc, out = run_tool([str(tmp / "ok/app.out"), "--objdump", str(tmp / "ok/fake_objdump"),
                        "--readelf", str(tmp / "ok/fake_readelf"), "--dump-run", "7", str(dfile)])
    check(rc == 2 and "2 copy record(s)" in out, "--dump-run past the last record -> exit 2 with the count", out)

    rc, out = run_tool([str(tmp / "ok/app.out"), "--objdump", str(tmp / "ok/fake_objdump"),
                        "--readelf", str(tmp / "ok/fake_readelf"), "--json"])
    d = json.loads(out)
    check(d["copy_records"][0]["bytes_hex"] == DATA.hex() and d["copy_records"][1]["bytes_hex"] == "00" * 0x10,
          "--json carries each decoded run's bytes (bytes_hex)", out[:200])

    build_fixture(tmp / "badhandler", handler2="__TI_decompress_rle24", handler2_addr=0x1041)
    p = tmp / "badhandler/syms.txt"          # the handler at index 2 is now a handler this tool does not know
    p.write_text(p.read_text().replace("__TI_zero_init_nomemset", "__TI_decompress_rle24"))
    rc, out = run_tool([str(tmp / "badhandler/app.out"), "--objdump", str(tmp / "badhandler/fake_objdump"),
                        "--readelf", str(tmp / "badhandler/fake_readelf")])
    check(rc == 2 and "__TI_decompress_rle24" in out and "not one this tool decodes" in out,
          "unknown handler -> exit 2 and it is named", out)

    build_fixture(tmp / "badsize", data_size=0x20)
    rc, out = run_tool([str(tmp / "badsize/app.out"), "--objdump", str(tmp / "badsize/fake_objdump"),
                        "--readelf", str(tmp / "badsize/fake_readelf")])
    check(rc == 2 and "size check" in out and ".data" in out,
          "decoded length != run section size -> exit 2", out)

    build_fixture(tmp / "v6", core="ARM v6S-M")
    rc, out = run_tool([str(tmp / "v6/app.out"), "--objdump", str(tmp / "v6/fake_objdump"),
                        "--readelf", str(tmp / "v6/fake_readelf")])
    check(rc == 2 and "ARM v6S-M" in out, "non-Cortex-M33 core -> exit 2", out)


# ---------------------------------------------------------------- 2. real images

def real_cases():
    print("== real images (skipped when absent) ==")
    if not APP_OUT.is_file():
        skip("AES-CCM app.out", f"{APP_OUT} absent")
    else:
        rc, out = run_tool([str(APP_OUT), "--json"])
        check(rc == 0, "app.out: exit 0 (every record decoded)", out[:400])
        if rc == 0:
            d = json.loads(out)
            recs = d["copy_records"]
            check([r["handler"] for r in recs] == ["__TI_decompress_lzss", "__TI_zero_init_nomemset"],
                  "app.out: the two records name the two handlers", str(recs))
            check(all(r["decoded"] for r in recs) and
                  {r["section"]: r["decoded"] for r in recs} == {".data": 653, ".bss": 736},
                  "app.out: decoded sizes 653 (.data) and 736 (.bss) -- the size check passed to reach exit 0",
                  str(recs))
            want = {"gAes256Key": (0x200024f0, 32, "705334e30f53dd2f92d190d2c1437c8772f940c55aa35e562214ed45bd458ffe"),
                    "gCcmNonce": (0x20002550, 13, "3e0fe3427eeda80f02dda4fed5"),
                    "gGoldenTag": (0x6d0, 4, "d18fc889")}
            for o in d["objects"]:
                if o["name"] in want:
                    a, s, h = want[o["name"]]
                    check((o["address"], o["size"], o["bytes_hex"]) == (a, s, h),
                          f"app.out: {o['name']} bytes as decoded ({a:#x}, {s}, {h[:16]}...)",
                          f"got {o['address']:#x}, {o['size']}, {o['bytes_hex']}")
            check(d["size_checks"] and all(c["total"] == c["size"] for c in d["size_checks"]),
                  "app.out: every size check total equals the section size", str(d["size_checks"]))
            dfile = Path(tempfile.mkdtemp()) / "run0.bin"
            rc3, out3 = run_tool([str(APP_OUT), "--dump-run", "0", str(dfile)])
            check(rc3 == 0 and dfile.is_file() and dfile.stat().st_size == 653,
                  "app.out: --dump-run 0 writes the 653-byte .data image", out3[:300])
            key = next(o for o in d["objects"] if o["name"] == "gAes256Key")
            off = key["address"] - recs[0]["run"]
            check(dfile.read_bytes()[off:off + 32] == bytes.fromhex(key["bytes_hex"]),
                  "app.out: gAes256Key's bytes sit in that run at the offset its address implies",
                  f"offset {off:#x}")
            prior = Path("/tmp/loop_20261208T054724Z_am13_aes_ccm_recon_medium/data_init.bin")
            if prior.is_file() and dfile.is_file():
                check(dfile.read_bytes() == prior.read_bytes(),
                      "app.out: the decoded run equals the earlier campaign's independent decode "
                      "(data_init.bin, 653 bytes)", "differs")
            else:
                skip("app.out vs data_init.bin", f"{prior} absent")
            rc2, out2 = run_tool([str(APP_OUT), "--at", "0x610"])
            check(rc2 == 0 and '"Polling Encryption TAG"' in out2, "app.out: --at 0x610 prints the .rodata string", out2[:300])
        rc, out = run_tool([str(APP_OUT), "--strings", "--section", ".rodata"])
        check(rc == 0 and "Polling Encryption TAG" in out and "ASSERT: Key load failed" in out,
              "app.out: --strings finds the .rodata strings", out[:300])

    if not DRIVE_OUT.is_file():
        skip("drv8300 image", f"{DRIVE_OUT} absent")
    else:
        rc, out = run_tool([str(DRIVE_OUT), "--json"])
        check(rc == 0, "drv8300: exit 0", out[:300])
        if rc == 0:
            d = json.loads(out)
            h = [r["handler"] for r in d["copy_records"]]
            check("__TI_zero_init" in h and "__TI_decompress_lzss" in h,
                  "drv8300: the __TI_zero_init (memset) variant is decoded too", str(h))
            check(all(c["total"] == c["size"] for c in d["size_checks"]) and len(d["size_checks"]) == 3,
                  "drv8300: .data/.bss/.canard_pool size checks all pass", str(d["size_checks"]))

    if not MSPM0_OUT.is_file():
        skip("MSPM0G3507 refusal", f"{MSPM0_OUT} absent")
    else:
        rc, out = run_tool([str(MSPM0_OUT)])
        check(rc == 2 and "ARM v6S-M" in out, "MSPM0G3507 GCC image refused (not Cortex-M33)", out[:300])


def main() -> int:
    lzss_cases()
    fake_cases()
    real_cases()
    print(f"\ntest_image_data: {n_pass}/{n_checks} checks passed, {len(fails)} FAILED, {n_skip} skipped")
    for f in fails:
        print("  FAIL " + f)
    return 0 if not fails else 2


if __name__ == "__main__":
    sys.exit(main())
