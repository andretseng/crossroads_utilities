#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""test_dwarf_facts.py -- regression suite for dwarf_facts.py (the DWARF reader).

  uv run test_dwarf_facts.py [-v]

Fake-tool half (no TI toolchain needed): a shell-script GNU readelf and a shell-script TI readelf print
canned `--debug-dump=info / Ranges / rawline / decodedline` text written in binutils readelf's own layout
(the attribute indentation, `DW_AT_location : 5 byte block: 3 40 25 0 0 	(DW_OP_addr: 2540)`, the
`file.c:[++]` view-marker row and the `Offset Begin End` range rows are all copied from real readelf
output). That fixture holds one CU with everything the tool claims to read -- a function with a body,
parameters, a local, a block-local static, two inlined copies (one a clone), a nameless
DW_TAG_variable, an out-of-line `DW_AT_ranges` list whose recorded pair is begin > end, a function that
exists only as an inline, a struct reached through a typedef chain, an enum reached through a typedef,
two CU-level variables (one with DW_OP_addr, one only DW_AT_const_value) -- plus a second CU whose
DW_AT_stmt_list points at a line-table offset that is not there.

The negative controls: a core that is not ARM v8-M Mainline, an image with no .debug_info, a --func that
only ever got inlined, and a --type name that does not exist. Each must exit 2 and say why.

Real half (skipped when the image is absent): app.out of the AES-CCM campaign -- line-table order of
App_Aes_CCM_EncDec_Polling, App_Aes_LoadAad refused as inlined-only, DL_AESConfig_t's 13 members reached
through three typedefs, and the producer string.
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
VERBOSE = "-v" in sys.argv[1:]
n_checks = n_pass = n_skip = 0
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


# ---------------------------------------------------------------- the fixture

INFO = """Contents of the .debug_info section:

  Compilation Unit @ offset 0x0:
   Length:        0x400 (32-bit)
   Version:       3
   Abbrev Offset: 0x0
   Pointer Size:  4
 <0><b>: Abbrev Number: 1 (DW_TAG_compile_unit)
    <c>   DW_AT_name        : fake.c
    <20>   DW_AT_comp_dir    : /tmp/fake-build
    <30>   DW_AT_producer    : TI Arm Clang (fixture, not a real producer string)
    <40>   DW_AT_language    : 29	(C11)
    <44>   DW_AT_stmt_list   : 0x0
    <48>   DW_AT_ranges      : 0x0
 <1><50>: Abbrev Number: 2 (DW_TAG_base_type)
    <51>   DW_AT_byte_size   : 4
    <55>   DW_AT_name        : int
 <1><60>: Abbrev Number: 2 (DW_TAG_base_type)
    <61>   DW_AT_byte_size   : 1
    <65>   DW_AT_name        : unsigned char
 <1><70>: Abbrev Number: 3 (DW_TAG_pointer_type)
    <71>   DW_AT_type        : <0x60>
 <1><80>: Abbrev Number: 3 (DW_TAG_const_type)
    <81>   DW_AT_type        : <0x50>
 <1><90>: Abbrev Number: 4 (DW_TAG_typedef)
    <91>   DW_AT_name        : my_size_t
    <98>   DW_AT_type        : <0x80>
 <1><a0>: Abbrev Number: 4 (DW_TAG_typedef)
    <a1>   DW_AT_name        : aes_key_t
    <a8>   DW_AT_type        : <0xa00>
 <1><a00>: Abbrev Number: 5 (DW_TAG_structure_type)
    <a01>   DW_AT_sibling     : <0xb00>
    <a05>   DW_AT_name        : AesKey
    <a10>   DW_AT_byte_size   : 40
    <a14>   DW_AT_decl_file   : 1
    <a15>   DW_AT_decl_line   : 8
 <2><a20>: Abbrev Number: 6 (DW_TAG_member)
    <a21>   DW_AT_name        : key
    <a28>   DW_AT_type        : <0x70>
    <a2c>   DW_AT_data_member_location: 0
 <2><a30>: Abbrev Number: 6 (DW_TAG_member)
    <a31>   DW_AT_name        : len
    <a38>   DW_AT_type        : <0x90>
    <a3c>   DW_AT_data_member_location: 4
 <2><a40>: Abbrev Number: 6 (DW_TAG_member)
    <a41>   DW_AT_name        : tags
    <a48>   DW_AT_type        : <0xa80>
    <a4c>   DW_AT_data_member_location: 8
 <2><a50>: Abbrev Number: 7 (DW_TAG_member)
    <a51>   DW_AT_name        : wide
    <a58>   DW_AT_bit_size    : 12
    <a5c>   DW_AT_bit_offset  : 4
    <a60>   DW_AT_type        : <0x50>
    <a64>   DW_AT_data_member_location: 12
 <1><a80>: Abbrev Number: 8 (DW_TAG_array_type)
    <a81>   DW_AT_type        : <0x60>
 <2><a85>: Abbrev Number: 9 (DW_TAG_subrange_type)
    <a86>   DW_AT_upper_bound : 3
 <1><b00>: Abbrev Number: 10 (DW_TAG_enumeration_type)
    <b01>   DW_AT_name        : AesMode
    <b08>   DW_AT_byte_size   : 4
    <b0c>   DW_AT_decl_file   : 1
    <b0d>   DW_AT_decl_line   : 4
 <2><b10>: Abbrev Number: 11 (DW_TAG_enumerator)
    <b11>   DW_AT_name        : AES_MODE_CCM
    <b18>   DW_AT_const_value : 1
 <2><b20>: Abbrev Number: 11 (DW_TAG_enumerator)
    <b21>   DW_AT_name        : AES_MODE_GCM
    <b28>   DW_AT_const_value : 2
 <1><b30>: Abbrev Number: 4 (DW_TAG_typedef)
    <b31>   DW_AT_name        : mode_t
    <b38>   DW_AT_type        : <0xb00>
 <1><c00>: Abbrev Number: 12 (DW_TAG_subroutine_type)
    <c01>   DW_AT_type        : <0x50>
 <2><c05>: Abbrev Number: 13 (DW_TAG_formal_parameter)
    <c06>   DW_AT_type        : <0xa0>
 <1><150>: Abbrev Number: 14 (DW_TAG_variable)
    <151>   DW_AT_location    : 5 byte block: 3 40 25 0 0 	(DW_OP_addr: 2540)
    <15c>   DW_AT_name        : gKey
    <163>   DW_AT_decl_file   : 1
    <164>   DW_AT_decl_line   : 12
    <168>   DW_AT_type        : <0xa0>
    <16c>   DW_AT_external    : 1
 <1><170>: Abbrev Number: 15 (DW_TAG_variable)
    <171>   DW_AT_name        : kTable
    <178>   DW_AT_decl_file   : 1
    <179>   DW_AT_decl_line   : 20
    <17c>   DW_AT_type        : <0x80>
    <180>   DW_AT_const_value : 7
 <1><200>: Abbrev Number: 16 (DW_TAG_subprogram)
    <201>   DW_AT_name        : Fake_Run
    <208>   DW_AT_decl_file   : 1
    <209>   DW_AT_decl_line   : 30
    <20c>   DW_AT_type        : <0xc00>
    <210>   DW_AT_low_pc      : 0x400
    <214>   DW_AT_high_pc     : 0x440
    <218>   DW_AT_external    : 1
    <21c>   DW_AT_HP_opt_level: 2
 <2><230>: Abbrev Number: 17 (DW_TAG_formal_parameter)
    <231>   DW_AT_name        : key
    <238>   DW_AT_decl_line   : 30
    <23c>   DW_AT_type        : <0xa0>
    <240>   DW_AT_location    : 2 byte block: 91 e8 	(DW_OP_fbreg: -24)
 <2><250>: Abbrev Number: 17 (DW_TAG_formal_parameter)
    <251>   DW_AT_name        : mode
    <258>   DW_AT_decl_line   : 30
    <25c>   DW_AT_type        : <0xb30>
    <260>   DW_AT_location    : 1 byte block: 53 	(DW_OP_reg3)
 <2><270>: Abbrev Number: 18 (DW_TAG_variable)
    <271>   DW_AT_name        : i
    <278>   DW_AT_decl_line   : 32
    <27c>   DW_AT_type        : <0x50>
    <280>   DW_AT_location    : 1 byte block: 53 	(DW_OP_reg3)
 <2><290>: Abbrev Number: 19 (DW_TAG_lexical_block)
    <291>   DW_AT_low_pc      : 0x404
    <295>   DW_AT_high_pc     : 0x430
 <3><2a0>: Abbrev Number: 20 (DW_TAG_variable)
    <2a1>   DW_AT_name        : sCalls
    <2a8>   DW_AT_decl_line   : 34
    <2ac>   DW_AT_type        : <0x50>
    <2b0>   DW_AT_location    : 5 byte block: 3 00 10 00 20 	(DW_OP_addr: 20001000)
    <2bc>   DW_AT_external    : 1
 <2><2c0>: Abbrev Number: 21 (DW_TAG_inlined_subroutine)
    <2c1>   DW_AT_low_pc      : 0x410
    <2c5>   DW_AT_high_pc     : 0x420
    <2c9>   DW_AT_abstract_origin: <0x300>
    <2cd>   DW_AT_call_file   : 1
    <2ce>   DW_AT_call_line   : 36
 <2><2d0>: Abbrev Number: 22 (DW_TAG_inlined_subroutine)
    <2d1>   DW_AT_low_pc      : 0x430
    <2d5>   DW_AT_high_pc     : 0x438
    <2d9>   DW_AT_abstract_origin: <0x300>
    <2dd>   DW_AT_MIPS_clone_origin: <0x300>
    <2e1>   DW_AT_call_file   : 2
    <2e2>   DW_AT_call_line   : 38
 <2><2e8>: Abbrev Number: 23 (DW_TAG_variable)
    <2e9>   DW_AT_location    : 1 byte block: 53 	(DW_OP_reg3)
 <1><300>: Abbrev Number: 24 (DW_TAG_subprogram)
    <301>   DW_AT_name        : Fake_Helper
    <30e>   DW_AT_decl_file   : 1
    <30f>   DW_AT_decl_line   : 10
    <310>   DW_AT_inline      : 1	(only inline)
    <314>   DW_AT_type        : <0xc00>
 <1><320>: Abbrev Number: 25 (DW_TAG_subprogram)
    <321>   DW_AT_name        : Fake_Shared
    <32c>   DW_AT_abstract_origin: <0x300>
 <1><340>: Abbrev Number: 16 (DW_TAG_subprogram)
    <341>   DW_AT_name        : Fake_Ranged
    <348>   DW_AT_decl_file   : 1
    <349>   DW_AT_decl_line   : 44
    <34c>   DW_AT_ranges      : 0x18
 <1><360>: Abbrev Number: 2 (DW_TAG_base_type)
    <361>   DW_AT_name        : char
    <368>   DW_AT_byte_size   : 1
  Compilation Unit @ offset 0x2000:
   Length:        0x40 (32-bit)
   Version:       3
   Abbrev Offset: 0x0
   Pointer Size:  4
 <0><200b>: Abbrev Number: 1 (DW_TAG_compile_unit)
    <200c>   DW_AT_name        : other.c
    <2020>   DW_AT_comp_dir    : /tmp/fake-build
    <2030>   DW_AT_language    : 29	(C11)
    <2034>   DW_AT_stmt_list   : 0x80
"""

RANGES = """Contents of the .debug_ranges section:

    Offset   Begin    End
    00000000 00000400 00000440 
    00000000 00000500 00000510 
    00000000 <End of list>
    00000018 00000600 00000500 
    00000018 <End of list>
"""

RAWLINE = """Raw dump of debug contents of section .debug_line:

  Offset:                      0x0
  Length:                      300
  DWARF Version:               3
  Prologue Length:             100
  Minimum Instruction Length:  2
  Initial value of 'is_stmt':  1
  Line Base:                   0
  Line Range:                  134
  Opcode Base:                 13

 Opcodes:
  Opcode 1 has 0 args

 The Directory Table (offset 0x1b):
  1	..
  2	/tmp

 The File Name Table (offset 0x2b):
  Entry	Dir	Time	Size	Name
  1	1	0	0	fake.c
  2	2	0	0	other.c

 Line Number Statements:
  [0x0000029d]  Extended opcode 2: set Address to 0x400
"""

DECODEDLINE = """Contents of the .debug_line section:

fake.c:
File name                            Line number    Starting address    View    Stmt
fake.c                                     30               0x420               x
other.c                                     7               0x408               x
fake.c                                     31               0x410               x
fake.c                                     30               0x400               x
fake.c:[++]
fake.c                                      -               0x438
fake.c                                     99               0x900               x

other.c:
File name                            Line number    Starting address    View    Stmt
other.c                                    12              0x500               x
"""

ATTRS_V8M = """BuildAttributes {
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
    }
  }
}
"""

SECS = """  [Nr] Name              Type      Addr     Off    Size   ES Flg Lk Inf Al
  [ 0] <null>            NULL      00000000 000000 000000 00      0   0  0
  [ 1] .text             PROGBITS  00000400 000400 000200 00  AX  0   0  4
  [ 2] .debug_info       PROGBITS  00000000 001000 000400 00      0   0  1
  [ 3] .debug_line       PROGBITS  00000000 002000 000100 00      0   0  1
"""


def build(root: Path, *, core: str = "ARM v8-M Mainline", with_debug_info: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "app.out").write_bytes(b"\x7fELF fake image")
    (root / "info.txt").write_text(INFO)
    (root / "ranges.txt").write_text(RANGES)
    (root / "rawline.txt").write_text(RAWLINE)
    (root / "decodedline.txt").write_text(DECODEDLINE)
    (root / "attrs.txt").write_text(ATTRS_V8M.replace("ARM v8-M Mainline", core))
    (root / "secs.txt").write_text(SECS if with_debug_info else SECS.replace(".debug_info", ".text_extra"))
    (root / "fake_readelf").write_text(f"""#!/bin/sh
case "$1" in
  -A) cat {root}/attrs.txt; exit 0;;
esac
echo "fake_readelf: unhandled args: $*" >&2
exit 1
""")
    (root / "fake_gnu_readelf").write_text(f"""#!/bin/sh
case "$1" in
  --section-headers)      cat {root}/secs.txt; exit 0;;
  --debug-dump=info)      cat {root}/info.txt; exit 0;;
  --debug-dump=Ranges)    cat {root}/ranges.txt; exit 0;;
  --debug-dump=rawline)   cat {root}/rawline.txt; exit 0;;
  --debug-dump=decodedline) cat {root}/decodedline.txt; exit 0;;
esac
echo "fake_gnu_readelf: unhandled args: $*" >&2
exit 1
""")
    for f in ("fake_readelf", "fake_gnu_readelf"):
        os.chmod(root / f, 0o755)
    return root


def run_tool(root: Path, *args):
    cmd = [sys.executable, str(HERE / "dwarf_facts.py"), str(root / "app.out"),
           "--readelf", str(root / "fake_readelf"), "--gnu-readelf", str(root / "fake_gnu_readelf"), *args]
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def expect(out: str, pats: list[tuple[str, str]]):
    for pat, why in pats:
        check(re.search(pat, out) is not None, f"output matches {why}", f"pattern {pat!r} not found in\n{out}")


def fake_cases():
    print("== fixture CU (fake readelf pair) ==")
    tmp = Path(tempfile.mkdtemp(prefix="dwarftest-"))
    root = build(tmp / "ok")

    rc, out = run_tool(root)
    check(rc == 0, "index mode exits 0", out)
    expect(out, [
        (r"CPU_arch ARM v8-M Mainline \[S\d+\]", "the core gate reports CPU_arch from the TI readelf"),
        (r"DWARF: GNU readelf, used for nothing else", "the DWARF source is said to be GNU readelf"),
        (r"2 compile units, \d+ DIEs, 7 line-table rows", "CU/DIE/row counts"),
        (r"1 view-marker row\(s\) with no address", "the `fake.c:[++]` row is counted as unusable, not parsed"),
        (r"CU fake\.c \(DIE 0xb\): 4 subprogram DIE\(s\), 2 inlined subroutine\(s\), 2 CU-level variable\(s\), DW_AT_producer present",
         "index line for the fixture CU"),
        (r"CU other\.c \(DIE 0x200b\).*DW_AT_producer ABSENT", "the second CU has no DW_AT_producer"),
    ])

    rc, out = run_tool(root, "--cu", "fake")
    check(rc == 0, "--cu exits 0", out)
    expect(out, [
        (r"== CU fake\.c \(DIE 0xb\) ==", "CU header"),
        (r"DW_AT_comp_dir = /tmp/fake-build, DW_AT_language = 29\s*\(C11\)", "comp_dir and language as readelf printed them"),
        (r"\.debug_line at DW_AT_stmt_list 0x0: DWARF version 3, directories 1=\.\., 2=/tmp", "directory table"),
        (r"file\[1\] dir=1 fake\.c", "file table entry 1"),
        (r"file\[2\] dir=2 other\.c", "file table entry 2"),
        (r"4 DW_TAG_subprogram DIE\(s\) in this CU", "subprogram count"),
        (r"FUNC Fake_Run  fake\.c:30  0x400\.\.0x440  \[DW_AT_external present \(external linkage\)\]  DW_AT_HP_opt_level=2",
         "the function line: range from low_pc/high_pc, linkage, opt-level attribute"),
        (r"arg0 aes_key_t \(= structure AesKey\) key  decl_line=30  location=2 byte block: 91 e8 \t\(DW_OP_fbreg: -24\)",
         "parameter 0: the typedef, the struct it names, and the raw DW_OP_fbreg"),
        (r"arg1 mode_t \(= enumeration AesMode\) mode", "parameter 1 resolved through the typedef to the enum"),
        (r"local int i  decl_line=32  location=1 byte block: 53 \t\(DW_OP_reg3\)", "the local variable"),
        (r"block-local int sCalls  decl_line=34 .*DW_OP_addr: 20001000.*  \[static: DW_OP_addr\]",
         "the block-local static is separated from the function's own locals"),
        (r"inlined Fake_Helper  called at file\[1\] line 36  0x410\.\.0x420", "inlined copy with its call line and range"),
        (r"inlined Fake_Helper  called at file\[2\] line 38  0x430\.\.0x438  \(clone: DW_AT_MIPS_clone_origin\)",
         "the clone is said to be a clone"),
        (r"1 DW_TAG_variable DIE\(s\) with no DW_AT_name \(compiler-generated, not printed as locals\)",
         "the nameless compiler-generated DIE is counted, not printed as a local"),
        (r"FUNC Fake_Helper  fake\.c:10  no out-of-line body \(inlined only\)  \[no DW_AT_external \(static/local linkage when it has a body\)\]  DW_AT_inline=1\s*\(only inline\)",
         "the inline-only function is labelled as having no body"),
        (r"\(this DIE refers to a DW_AT_abstract_origin: the description is shared\)", "the abstract-origin DIE is labelled"),
        (r"FUNC Fake_Ranged  fake\.c:44  0x600\.\.0x500 \(begin > end as recorded\)",
         "the out-of-line range list is printed as recorded, never reordered"),
        (r"GLOBAL gKey  fake\.c:12  aes_key_t \(= structure AesKey\)  address 0x2540  DW_AT_external", "CU variable with DW_OP_addr"),
        (r"GLOBAL kTable  fake\.c:20  const int  address no DW_OP_addr in DW_AT_location  no DW_AT_external \(static\)",
         "CU variable with only DW_AT_const_value says so"),
    ])

    rc, out = run_tool(root, "--func", "Fake_Run")
    check(rc == 0, "--func of a function with a body exits 0", out)
    expect(out, [
        (r"== func Fake_Run \(CU fake\.c, fake\.c:30\) ranges 0x400\.\.0x440", "the function header line"),
        (r"0x400  fake\.c:30", "the first row in address order (the fixture file lists it third)"),
        (r"other\.c:7", "a row from another file inside the range is kept"),
        (r"0x410  fake\.c:31", "the second distinct file:line"),
        (r"no line number recorded", "the end-of-sequence row is said to carry no line"),
        (r"5 line-table row\(s\) in range \(1 carry no line number\)", "rows counted inside the range"),
    ])
    check("0x900" not in out, "a line row outside the function's range is excluded", out)
    check(out.index("0x400") < out.index("0x410") < out.index("0x420"),
          "rows are printed in address order", out)

    rc, out = run_tool(root, "--func", "Fake_Helper")
    check(rc == 2 and "no out-of-line body: the function exists only as inlined copies" in out,
          "--func of an inline-only function exits 2 and says why", out)
    expect(out, [
        (r"inlined copy in Fake_Run \(CU fake\.c, 0x400\.\.0x440, called at fake\.c:36\) own range 0x410\.\.0x420 "
         r"\[matched by DW_AT_abstract_origin\]", "where the copies of the inline-only function actually live"),
        (r"inlined copy in Fake_Run .* called at other\.c:38\) own range 0x430\.\.0x438", "the second (cloned) copy too"),
    ])
    check("line-table row(s) in range" not in out,
          "no line-row count is printed for a function that has no range", out)

    rc, out = run_tool(root, "--type", "aes_key_t")
    check(rc == 0, "--type of a typedef reaches the struct", out)
    expect(out, [
        (r"== type aes_key_t: layout is on DW_TAG_structure_type at DIE 0xa00 named AesKey byte_size 40, declared at fake\.c:8",
         "the layout DIE, its byte_size and declaration site"),
        (r"typedef chain: typedef aes_key_t -> structure_type AesKey \(byte_size 40\)", "the typedef chain is printed"),
        (r"\+0  key  unsigned char\*  size not recorded on the type DIE", "pointer member: no size on the type DIE, said so"),
        (r"\+4  len  my_size_t \(= const int\)  size 4", "member through a typedef, size from the base type"),
        (r"\+8  tags  unsigned char\[3\]  size not recorded on the type DIE", "array member keeps its dimension as recorded"),
        (r"\+12  wide  int  size 4  bitfield DW_AT_bit_size,DW_AT_bit_offset", "bitfield attributes are named"),
    ])

    rc, out = run_tool(root, "--type", "mode_t")
    check(rc == 0, "--type of a typedef to an enum works", out)
    expect(out, [
        (r"layout is on DW_TAG_enumeration_type at DIE 0xb00 named AesMode byte_size 4", "the enum DIE is reached"),
        (r"AES_MODE_CCM = 1", "enumerator 1"),
        (r"AES_MODE_GCM = 2", "enumerator 2"),
    ])

    rc, out = run_tool(root, "--producer")
    check(rc == 0, "--producer exits 0", out)
    expect(out, [
        (r"DW_AT_producer = TI Arm Clang \(fixture, not a real producer string\)", "the producer string"),
        (r"DW_AT_HP_opt_level on 1 function\(s\), values recorded: 2", "the per-function vendor opt-level attribute is grouped"),
        (r"does not decode that vendor attribute", "the tool says it does not decode DW_AT_HP_opt_level"),
        (r"2 compile unit\(s\) listed, 1 without DW_AT_producer", "the CU without a producer is counted"),
    ])
    rc, out = run_tool(root, "--producer", "--json")
    check(rc == 0, "--producer --json exits 0", out)
    try:
        d = json.loads(out)
        check(len(d["producer"]) == 2 and d["producer"][0]["producer"].startswith("TI Arm Clang"),
              "--json carries the producer records", out[:300])
    except json.JSONDecodeError as e:
        check(False, "--json output parses", str(e))

    print("== negative controls ==")
    rc, out = run_tool(build(tmp / "v6", core="ARM v6S-M"))
    check(rc == 2 and "ARM v6S-M" in out, "core that is not ARM v8-M Mainline -> exit 2", out)

    rc, out = run_tool(build(tmp / "noinfo", with_debug_info=False))
    check(rc == 2 and ".debug_info" in out, "image without .debug_info -> exit 2", out)

    rc, out = run_tool(root, "--type", "NoSuchType")
    check(rc == 2 and "NoSuchType" in out, "--type of an unknown name -> exit 2 and names it", out)

    rc, out = run_tool(root, "--cu", "other")
    check(rc == 0, "--cu of the CU whose DW_AT_stmt_list points at a missing table exits 0", out)
    expect(out, [(r"no \.debug_line table found for this CU \(no DW_AT_stmt_list, or no table at that offset\)",
                  "the missing line table is said to be missing")])

    rc, out = run_tool(root, "--func", "Fake_Ran")     # a prefix is not a name
    check(rc == 2 and "no DW_TAG_subprogram named" in out, "--func needs the exact DW_AT_name", out)

    rc, out = run_tool(build(tmp / "badgnu") , "--cu", "nope")
    check(rc == 2, "a CU name that matches nothing -> exit 2", out)


def real_cases():
    print("== real image (skipped when absent) ==")
    if not APP_OUT.is_file():
        skip("AES-CCM app.out", f"{APP_OUT} absent")
        return
    tmp = Path(tempfile.mkdtemp(prefix="dwarftest-real-"))
    args = [sys.executable, str(HERE / "dwarf_facts.py"), str(APP_OUT)]

    def rt(*extra):
        p = subprocess.run(args + list(extra), capture_output=True, text=True)
        return p.returncode, p.stdout + p.stderr

    rc, out = rt("--func", "App_Aes_CCM_EncDec_Polling")
    check(rc == 0, "app.out --func App_Aes_CCM_EncDec_Polling exits 0", out[:400])
    expect(out, [(r"== func App_Aes_CCM_EncDec_Polling .* ranges 0x2014\.\.0x21d6", "the recorded range"),
                 (r"\d+ line-table row\(s\) in range", "line rows were found in that range")])
    rc, out = rt("--func", "App_Aes_LoadAad")
    check(rc == 2 and "only as inlined copies" in out, "app.out --func App_Aes_LoadAad: inlined-only, exit 2", out[:300])
    expect(out, [(r"inlined copy in App_Aes_ProcessCcmPolling .* called at aes_ccm_common\.c:197",
                  "its copies are named with the caller and the call line")])
    rc, out = rt("--type", "DL_AES_Config")
    check(rc == 0 and "byte_size 48" in out and out.count("\n   +") >= 13,
          "app.out --type DL_AES_Config reaches the struct through its typedefs and prints its members", out[:400])
    expect(out, [(r"typedef chain: typedef DL_AES_Config", "the typedef chain line exists")])
    rc, out = rt("--producer")
    check(rc == 0 and "TI clang version" in out, "app.out --producer prints the compiler string", out[:300])
    rc, out = rt("--cu", "aes_ccm_common")
    check(rc == 0 and "FUNC App_Aes_ProcessCcmPolling" in out, "app.out --cu lists the CU's functions", out[:300])


def other_images():
    """The two images the task names besides app.out."""
    print("== other real images (skipped when absent) ==")
    if DRIVE_OUT.is_file():
        args = [sys.executable, str(HERE / "dwarf_facts.py"), str(DRIVE_OUT)]
        p = subprocess.run(args + ["--producer"], capture_output=True, text=True)
        check(p.returncode == 0 and "DW_AT_producer =" in (p.stdout + p.stderr),
              "drv8300 image: --producer runs (that image's DWARF is readable by the same code path)",
              (p.stdout + p.stderr)[:300])
        p2 = subprocess.run(args + [], capture_output=True, text=True)
        check(p2.returncode == 0 and re.search(r"\d+ compile units, \d+ DIEs", p2.stdout + p2.stderr) is not None,
              "drv8300 image: index mode counts its CUs", (p2.stdout + p2.stderr)[:300])
    else:
        skip("drv8300 --producer", f"{DRIVE_OUT} absent")
    if MSPM0_OUT.is_file():
        p = subprocess.run([sys.executable, str(HERE / "dwarf_facts.py"), str(MSPM0_OUT)],
                           capture_output=True, text=True)
        check(p.returncode == 2 and "v6S-M" in (p.stdout + p.stderr),
              "MSPM0G3507 GCC image refused (not ARM v8-M Mainline)", (p.stdout + p.stderr)[:300])
    else:
        skip("MSPM0G3507 refusal", f"{MSPM0_OUT} absent")


def main() -> int:
    fake_cases()
    other_images()
    real_cases()
    print(f"\ntest_dwarf_facts: {n_pass}/{n_checks} checks passed, {len(fails)} FAILED, {n_skip} skipped")
    for f in fails:
        print("  FAIL " + f)
    return 0 if not fails else 2


if __name__ == "__main__":
    sys.exit(main())
