#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""test_func_disasm.py : regression suite for func_disasm.py (no toolchain needed for the synthetic half).

Run:  uv run python test_func_disasm.py     (or uv run pytest test_func_disasm.py)

Synthetic half: fake tiarmreadelf / tiarmnm / tiarmobjdump print canned text (found through FUNC_DISASM_TOOLS), so the resolution paths are exercised without
a compiler: movw/movt -> 32-bit constant, a PC-relative literal load read out of the image, a store through a resolved base into SCB->VTOR, and a function with
no system address. EVERY check has a negative control next to it -- the same case with the thing that establishes the fact removed (the movt, the hexdump row,
the immediate offset) or a listing that never touches a system address. If the resolution is deleted, or made to guess, a positive check fails; if the tool
starts claiming addresses it cannot see, the negative control fails.

Real half (skipped when the build is absent): the linked image of escape32_drv8300_lp-am13e230x, Debug, Arch_Interrupt_Init -- address 0xef5c, size 0x4c,
0xE000E180 (NVIC ICER) resolved from a movw/movt pair, no VTOR address.

--find-address ADDR (TestFindAddress*, whole-image search): one objdump -d of the image split into functions by the symbol table, the same resolution run in every
function, and a word search of the loaded sections; a hit is a resolved constant, a resolved load/store address, or a 4-byte little-endian word in the image.

Review 1 added: the NVIC bank widths are checked against the SDK CMSIS header the builds include (TestNvicWidths), and --out (pick the image of a build folder
holding several) is checked positive, outside-the-build-folder negative, not-a-file negative, with both no-image failures required to name the option."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE / "func_disasm.py"

REAL_PROJECT = Path("/home/andre/workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x")
REAL_OUT = REAL_PROJECT / "Debug" / "escape32_drv8300_lp-am13e230x.out"

# Review 1 real runs: a build folder with one image (no --out needed) and one with two (--out chooses).
BOOT_PROJECT = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_lp-am13e230x")
BOOT_OUT = BOOT_PROJECT / "Release_TIMER" / "escape32_boot_lp-am13e230x.out"
DSHOT_PROJECT = Path("/home/andre/workspace_ccstheia/drone/dshot_am13e230x_ticlang")
DSHOT_OUT = DSHOT_PROJECT / "Debug" / "dshot_am13e230x_ticlang.out"
DSHOT_MAP = DSHOT_PROJECT / "Debug" / "dshot_am13e230x_ticlang.map"
MAIN_ADDR = 0x265c                     # main.o (.text.main) in that .map, 0000265c size 000000ea; nm prints 0000265c T main

READS = """#!/usr/bin/env python3
import os, sys
d = os.environ["FUNC_DISASM_FAKE"]
a = sys.argv[1:]
if "-A" in a:
    cpu = os.environ.get("FUNC_DISASM_FAKE_CPU", "ARM v8-M Mainline")
    sys.stdout.write("Attribute Section: aeabi\\nFile Attributes\\n  Attribute {\\n    Tag: 6\\n    TagName: CPU_arch\\n    Description: " + cpu + "\\n  }\\n")
elif "-S" in a:
    sys.stdout.write(open(os.path.join(d, "sections.txt")).read())
elif "-s" in a:
    sys.stdout.write(open(os.path.join(d, "symbols.txt")).read())
"""
NMS = """#!/usr/bin/env python3
import os, sys
sys.stdout.write(open(os.path.join(os.environ["FUNC_DISASM_FAKE"], "nm.txt")).read())
"""
ODJS = """#!/usr/bin/env python3
import os, sys
d = os.environ["FUNC_DISASM_FAKE"]
a = sys.argv[1:]
if "-d" in a:
    sys.stdout.write(open(os.path.join(d, "disasm.txt")).read())
elif "-s" in a:
    f = os.path.join(d, "dump_" + a[a.index("-j") + 1].replace(".", "_") + ".txt")
    if os.path.isfile(f):
        sys.stdout.write(open(f).read())
"""


def row(addr: int, data: bytes) -> str:
    """One `objdump -s` row: hex groups separated by one space, the ASCII column by two, one character per data byte."""
    hexs = " ".join(data[i:i + 4].hex() for i in range(0, len(data), 4))
    asc = "".join(chr(b) if 32 <= b < 127 else "." for b in data)
    return f" {addr:x} {hexs}  {asc}\n"


def header_rows(base: int, blob: bytes) -> str:
    out = []
    for off in range(0, len(blob), 16):
        out.append(row(base + off, blob[off:off + 16]))
    return "".join(out)


def instr(addr: int, hexs: str, asm: str) -> str:
    """One objdump -d line in the shape tiarmobjdump prints: 2-byte instruction = 4 hex digits, 4-byte = two groups of four, then whitespace, then the text."""
    h = hexs.replace(" ", "")
    col = (h[:4] + " " + h[4:]) if len(h) == 8 else h
    return f"    {addr:x}: {col:<16}\t{asm}\n"


SECTIONS = """Section Headers:
  [Nr] Name              Type            Address  Off    Size   ES Flg Lk Inf Al
  [ 0]                   NULL            00000000 000000 000000 00      0   0  0
  [ 1] .text             PROGBITS        0000f000 000140 000100 00  AX  0   0 32
  [ 2] .rodata           PROGBITS        0000f100 000240 000010 00   A  0   0  8
"""
SYMBOLS = """Symbol table '.symtab' contains 4 entries:
   Num:    Value  Size Type    Bind   Vis       Ndx Name
     0: 00000000     0 NOTYPE  LOCAL  DEFAULT   UND
     1: 0000f001    16 FUNC    GLOBAL HIDDEN      1 Fvtor_Init
     2: 0000f041    16 FUNC    GLOBAL HIDDEN      1 Fvtor_Init_helper
     3: 0000f081     8 FUNC    GLOBAL HIDDEN      1 Flit_Load
"""
NM = "0000f000 T Fvtor_Init\n0000f040 T Fvtor_Init_helper\n0000f080 T Flit_Load\n"


def run_tool(fake: Path, project: Path, func: str, extra=()):
    env = dict(os.environ, FUNC_DISASM_TOOLS=str(fake), FUNC_DISASM_FAKE=str(fake))
    p = subprocess.run([sys.executable, str(TOOL), str(project), "--build", "Debug", func, *extra],
                       capture_output=True, text=True, env=env, timeout=120)
    return p


def run_find(fake: Path, project: Path, addr: str, extra=()):
    """The same tool in whole-image mode: no FUNC, --find-address ADDR instead."""
    env = dict(os.environ, FUNC_DISASM_TOOLS=str(fake), FUNC_DISASM_FAKE=str(fake))
    p = subprocess.run([sys.executable, str(TOOL), str(project), "--build", "Debug", "--find-address", addr, *extra],
                       capture_output=True, text=True, env=env, timeout=120)
    return p


# A symbol table for the whole-image tests: three functions in .text and one OBJECT in .rodata, so a data word can be attributed to a symbol.
SYMS_TABLE = SYMBOLS.replace("Symbol table '.symtab' contains 4 entries:", "Symbol table '.symtab' contains 5 entries:").replace(
    "     3: 0000f081     8 FUNC    GLOBAL HIDDEN      1 Flit_Load\n",
    "     3: 0000f081     8 FUNC    GLOBAL HIDDEN      1 Flit_Load\n"
    "     4: 0000f100     8 OBJECT  GLOBAL HIDDEN      2 Fvtor_table\n")
NM_TABLE = NM + "0000f100 D Fvtor_table\n"
# .text as an objdump -s dump of nothing but zeros: it covers the section, so the data scan can say it looked at every byte of it.
TEXT_ZEROS = header_rows(0xF000, bytes(0x100))


def pool_rows(base: int, words) -> str:
    """One .rodata dump whose first bytes are `words` (32-bit little-endian), zero-filled to 16 bytes per row."""
    blob = b"".join(w.to_bytes(4, "little") for w in words)
    blob += bytes((-len(blob)) % 16)
    return header_rows(base, blob)


class Fake(unittest.TestCase):
    """One temp tree per call: fake toolchain + a build folder with exactly one .out."""

    def make(self, disasm: str, dumps: dict[str, str] | None = None, symbols: str = SYMBOLS,
             sections: str = SECTIONS, nm: str = NM, outs=("fake.out",)):
        d = tempfile.mkdtemp()
        fake = Path(d) / "bin"
        fake.mkdir()
        for name, body in (("tiarmreadelf", READS), ("tiarmnm", NMS), ("tiarmobjdump", ODJS)):
            f = fake / name
            f.write_text(body)
            f.chmod(0o755)
        (fake / "sections.txt").write_text(sections)
        (fake / "symbols.txt").write_text(symbols)
        (fake / "nm.txt").write_text(nm)
        (fake / "disasm.txt").write_text("Disassembly of section .text:\n\n0000f000 <Fvtor_Init>:\n" + disasm)
        for sec, txt in (dumps or {}).items():
            (fake / ("dump_" + sec.replace(".", "_") + ".txt")).write_text(txt)
        project = Path(d) / "proj"
        (project / "Debug").mkdir(parents=True)
        for o in outs:
            (project / "Debug" / o).write_text("")
        return fake, project


class TestMovwMovt(Fake):
    """A movw/movt pair is one 32-bit constant; without the movt there is no 32-bit value."""

    PAIR = (instr(0xF000, "b510", "push\t{r4, lr}")
            + instr(0xF002, "f64e 3000", "movw\tr0, #0xed00")
            + instr(0xF006, "f2ce 0000", "movt\tr0, #0xe000")
            + instr(0xF00A, "6041", "str\tr1, [r0, #0x4]"))
    NO_MOVT = (instr(0xF000, "b510", "push\t{r4, lr}")
               + instr(0xF002, "f64e 3000", "movw\tr0, #0xed00")
               + instr(0xF006, "4608", "mov\tr0, r1")
               + instr(0xF00A, "6041", "str\tr1, [r0, #0x4]"))

    def test_pair_is_resolved_and_named(self):
        fake, project = self.make(self.PAIR)
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("movw\tr0, #0xed00", p.stdout)                       # the listing line itself, verbatim
        self.assertIn("CONST32 r0 = 0xe000ed00", p.stdout)
        self.assertIn("movw #0xed00 at f002 + movt #0xe000 at f006", p.stdout)
        self.assertIn("SCB (system control block) at 0xe000ed00", p.stdout)
        self.assertIn("addresses these system registers: 0xe000ed00 SCB (system control block)", p.stdout)

    def test_pair_negative_movt_removed(self):
        """Without the movt the tool must not invent a 32-bit constant and must not name SCB."""
        fake, project = self.make(self.NO_MOVT)
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("0xe000ed00", p.stdout)
        self.assertNotIn("SCB", p.stdout)
        self.assertIn("no system-register address", p.stdout)
        self.assertIn("the 32-bit value is not established until a movt writes r0", p.stdout)


class TestLiteral(Fake):
    """ldr rX, [pc, #N] is resolved to the word the image holds at Align(PC,4)+N."""

    LOAD = (instr(0xF000, "4f39", "ldr\tr7, [pc, #0xfc]\t@ 0xf100 <pool>")
            + instr(0xF002, "6838", "ldr\tr0, [r7]")
            + instr(0xF004, "4770", "bx\tlr"))

    def test_literal_resolved_to_the_word_in_the_image(self):
        fake, project = self.make(self.LOAD, dumps={".rodata": header_rows(0xF100, (0xE000E100).to_bytes(4, "little") + bytes(12))})
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("LITERAL r7 = 0xe000e100", p.stdout)
        self.assertIn("literal word at 0xf100", p.stdout)
        self.assertIn("ADDRESS ldr 0xe000e100 -> NVIC ISER", p.stdout)
        self.assertIn("NVIC ISER (interrupt enable set)", p.stdout)

    def test_literal_negative_word_not_in_the_image(self):
        """Same listing, but the dump has no row at the literal address: the value must not be printed."""
        fake, project = self.make(self.LOAD, dumps={".rodata": "Contents of section .rodata:\n"})
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("0xe000e100", p.stdout)
        self.assertIn("not read from the image", p.stdout)
        self.assertIn("no system-register address", p.stdout)


class TestVtorStore(Fake):
    """A store through a resolved base + immediate names SCB->VTOR; a register offset does not."""

    STORE = (instr(0xF000, "f64e 3000", "movw\tr0, #0xed00")
             + instr(0xF004, "f2ce 0000", "movt\tr0, #0xe000")
             + instr(0xF008, "6041", "str\tr1, [r0, #0x8]"))
    REG_OFFSET = (instr(0xF000, "f64e 3000", "movw\tr0, #0xed00")
                  + instr(0xF004, "f2ce 0000", "movt\tr0, #0xe000")
                  + instr(0xF008, "5089", "str\tr1, [r1, r2]"))

    def test_store_address_is_vtor(self):
        fake, project = self.make(self.STORE)
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ADDRESS str 0xe000ed08 -> SCB->VTOR (vector table offset)", p.stdout)
        self.assertIn("offset 0x8", p.stdout)
        self.assertIn("0xe000ed08 SCB->VTOR (vector table offset)", p.stdout)
        # the closing line is ONE line naming which of the listed registers the function addresses
        closing = [l for l in p.stdout.splitlines() if l.startswith(("addresses these system registers", "no system-register address"))]
        self.assertEqual(closing, ["addresses these system registers: 0xe000ed00 SCB (system control block) | "
                                   "0xe000ed08 SCB->VTOR (vector table offset) [S4]"])

    def test_store_negative_register_offset(self):
        """A register offset is a run-time value: the store gets no address, so VTOR is never named (the constant itself stays SCB, which is correct)."""
        fake, project = self.make(self.REG_OFFSET)
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ADDRESS not constant: [r1, r2] has a register term", p.stdout)
        self.assertNotIn("VTOR", p.stdout)
        self.assertNotIn("0xe000ed08", p.stdout.lower())
        self.assertIn("address computations that are NOT constants (1)", p.stdout)


class TestReviewFixes(Fake):
    """Claude 2026-12-08 (agy review #11, #12, family rule): each case has its control next to it."""

    BASE = (instr(0xF000, "f64e 3000", "movw\tr0, #0xed00")
            + instr(0xF004, "f2ce 0000", "movt\tr0, #0xe000"))

    def test_call_clobbers_r0(self):
        """bl may change r0 (AAPCS caller-saved): a store through r0 after a call has no known address."""
        fake, project = self.make(self.BASE + instr(0xF008, "f000 f800", "bl\t0xf00c <Fvtor_Init+0xc>")
                                  + instr(0xF00C, "6081", "str\tr1, [r0, #0x8]"))
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("ADDRESS str 0xe000ed08", p.stdout)

    def test_call_keeps_r4(self):
        """control: r4 is callee-saved, so its value survives the call."""
        fake, project = self.make(instr(0xF000, "f64e 3400", "movw\tr4, #0xed00")
                                  + instr(0xF004, "f2ce 0400", "movt\tr4, #0xe000")
                                  + instr(0xF008, "f000 f800", "bl\t0xf100 <other>")
                                  + instr(0xF00C, "60a1", "str\tr1, [r4, #0x8]"))
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertIn("ADDRESS str 0xe000ed08", p.stdout)

    def test_branch_target_forgets(self):
        """a store at a branch target may be reached from a path where r0 holds something else."""
        fake, project = self.make(self.BASE + instr(0xF008, "e7fe", "b\t0xf00a <Fvtor_Init+0xa>")
                                  + instr(0xF00A, "6081", "str\tr1, [r0, #0x8]"))
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertNotIn("ADDRESS str 0xe000ed08", p.stdout)
        self.assertIn("branch target", p.stdout)

    def test_pop_forgets_every_register(self):
        """pop {r1, r0} writes r0 too, not only the first register in the list."""
        fake, project = self.make(self.BASE + instr(0xF008, "bc03", "pop\t{r1, r0}")
                                  + instr(0xF00A, "6081", "str\tr1, [r0, #0x8]"))
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertNotIn("ADDRESS str 0xe000ed08", p.stdout)

    def test_writeback_moves_the_base(self):
        """str r1, [r0], #4 leaves r0 = old + 4: the next store through r0 is not the old address + 8."""
        fake, project = self.make(self.BASE + instr(0xF008, "f840 1b04", "str\tr1, [r0], #4")
                                  + instr(0xF00C, "6081", "str\tr1, [r0, #0x8]"))
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertNotIn("ADDRESS str 0xe000ed08", p.stdout)

    def test_other_core_refused(self):
        fake, project = self.make(self.BASE)
        import os as _os
        env = dict(_os.environ, FUNC_DISASM_FAKE_CPU="ARM v6S-M")
        p = subprocess.run([sys.executable, str(TOOL), str(project), "--build", "Debug", "Fvtor_Init"],
                           capture_output=True, text=True, env={**env, "FUNC_DISASM_TOOLS": str(fake), "FUNC_DISASM_FAKE": str(fake)})
        self.assertEqual(p.returncode, 2, p.stdout)
        self.assertIn("Cortex-M33", p.stderr)


class TestNoSystemAddress(Fake):
    """A function that touches nothing in the system map says so in one line."""

    PLAIN = (instr(0xF000, "f240 1034", "movw\tr0, #0x134")
             + instr(0xF004, "6001", "str\tr1, [r0]")
             + instr(0xF006, "4770", "bx\tlr"))

    def test_says_no_system_register_address(self):
        fake, project = self.make(self.PLAIN)
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("no system-register address", p.stdout)
        self.assertIn("ADDRESS str 0x00000134", p.stdout)          # the plain RAM/flash address is still printed
        self.assertNotIn("SCB", p.stdout)
        self.assertNotIn("NVIC", p.stdout)

    def test_negative_everything_becomes_unknown(self):
        """If the constant resolution stops working the address note disappears too: the same listing with the movw replaced by a nop."""
        fake, project = self.make(instr(0xF000, "bf00", "nop") + instr(0xF004, "6001", "str\tr1, [r0]") + instr(0xF006, "4770", "bx\tlr"))
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("no system-register address", p.stdout)
        self.assertNotIn("ADDRESS str 0x00000134", p.stdout)
        self.assertIn("holds no resolved constant", p.stdout)


class TestSymbolLookup(Fake):
    """The symbol must be found exactly once, with the Thumb bit cleared, and the two symbol tables must agree."""

    BODY = instr(0xF000, "4770", "bx\tlr")

    def test_thumb_bit_cleared_and_both_tables_named(self):
        fake, project = self.make(self.BODY)
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("symbol value 0xf001 -> address 0xf000 (Thumb bit cleared)", p.stdout)
        self.assertNotIn("address 0xf001", p.stdout)
        self.assertIn("cross-check: tiarmnm -n gives 0xf000", p.stdout)
        self.assertIn("--start-address=0xf000 --stop-address=0xf010", p.stdout)     # size 16 bytes

    def test_negative_two_matches_lists_candidates(self):
        fake, project = self.make(self.BODY, symbols=SYMBOLS.replace("HIDDEN      1 Fvtor_Init_helper", "HIDDEN      1 Fvtor_Init"))
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 2)
        self.assertIn("2 symbols with this exact name", p.stderr)
        self.assertIn("0xf001", p.stderr)
        self.assertIn("0xf041", p.stderr)

    def test_negative_substring_ambiguous(self):
        fake, project = self.make(self.BODY)
        p = run_tool(fake, project, "Fvtor")
        self.assertEqual(p.returncode, 2)
        self.assertIn("symbols whose name contains it", p.stderr)
        self.assertIn("Fvtor_Init", p.stderr)
        self.assertIn("Fvtor_Init_helper", p.stderr)

    def test_negative_not_found(self):
        fake, project = self.make(self.BODY)
        p = run_tool(fake, project, "No_Such_Function")
        self.assertEqual(p.returncode, 2)
        self.assertIn("no symbol with that name", p.stderr)

    def test_negative_two_outs_names_the_out_option(self):
        fake, project = self.make(self.BODY, outs=("a.out", "b.out"))
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 2)
        self.assertIn("need exactly one", p.stderr)
        self.assertIn("a.out", p.stderr)
        self.assertIn("b.out", p.stderr)
        self.assertIn("pick one with --out", p.stderr)     # the failure names the option as the remedy, not just in passing

    def test_negative_no_out(self):
        fake, project = self.make(self.BODY, outs=())
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 2)
        self.assertIn("no linked image", p.stderr)
        self.assertIn("--out", p.stderr)

    def test_out_option_picks_one_of_two(self):
        """--out with a file inside the build folder makes a two-image build readable, and says so."""
        fake, project = self.make(self.BODY, outs=("a.out", "b.out"))
        p = run_tool(fake, project, "Fvtor_Init", extra=["--out", str(project / "Debug" / "b.out")])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("--out", p.stdout)
        self.assertIn(str(project / "Debug" / "b.out"), p.stdout)       # every source line names the chosen image
        self.assertNotIn(str(project / "Debug" / "a.out"), p.stdout)    # the other image is not mentioned at all
        j = run_tool(fake, project, "Fvtor_Init", extra=["--out", "b.out", "--json"])
        self.assertEqual(j.returncode, 0, j.stderr)
        res = json.loads(j.stdout)
        self.assertEqual(res["out"], str(project / "Debug" / "b.out"))
        self.assertEqual(res["out_given"], "b.out")                     # relative --out resolved against the build folder

    def test_negative_out_outside_the_build_folder(self):
        """--out may not reach outside PROJECT/B: an image from elsewhere is not this build's."""
        fake, project = self.make(self.BODY, outs=("a.out", "b.out"))
        elsewhere = project / "Release" / "b.out"
        elsewhere.parent.mkdir()
        elsewhere.write_text("")
        p = run_tool(fake, project, "Fvtor_Init", extra=["--out", str(elsewhere)])
        self.assertEqual(p.returncode, 2)
        self.assertIn("--out must be a file inside", p.stderr)
        self.assertIn(str(project / "Debug"), p.stderr)
        # and through a symlink that leaves the build folder
        (project / "makefile").write_text("")
        link = project / "Debug" / "link.out"
        link.symlink_to(project / "makefile")
        p2 = run_tool(fake, project, "Fvtor_Init", extra=["--out", str(link)])
        self.assertEqual(p2.returncode, 2, p2.stdout)
        self.assertIn("--out must be a file inside", p2.stderr)

    def test_negative_out_not_a_file(self):
        fake, project = self.make(self.BODY)
        p = run_tool(fake, project, "Fvtor_Init", extra=["--out", str(project / "Debug" / "nope.out")])
        self.assertEqual(p.returncode, 2)
        self.assertIn("--out is not a file", p.stderr)
        p2 = run_tool(fake, project, "Fvtor_Init", extra=["--out", str(project / "Debug")])
        self.assertEqual(p2.returncode, 2)
        self.assertIn("--out is not a file", p2.stderr)                  # a directory is not an image

    def test_negative_tables_disagree(self):
        """readelf says 0xf001, nm says something else: refuse instead of picking one."""
        fake, project = self.make(self.BODY, nm="0000f020 T Fvtor_Init\n")
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 2)
        self.assertIn("refusing to pick one", p.stderr)


class TestParsers(unittest.TestCase):
    """The two parsers whose sloppiness would produce a wrong constant."""

    def test_hexdump_row_must_line_up(self):
        import func_disasm as F
        good = F.parse_hexdump(row(0x100, bytes(range(16))))
        self.assertEqual(len(good[0]), 1)
        self.assertEqual(good[1], [])
        # 16 data bytes with a 15-character ASCII column: not a row of this format, so it is reported, not read
        bad = F.parse_hexdump(" 100 00112233 44556677 8899aabb ccddeeff  abcdefghijklmno\n")
        self.assertEqual(bad[0], {})
        self.assertEqual(len(bad[1]), 1)

    def test_hexdump_ascii_column_with_spaces_and_hex(self):
        """The ASCII column can contain spaces and can itself look like hex: the row must still be read from the hex groups only."""
        import func_disasm as F
        rows, problems = F.parse_hexdump(row(0x100, b"    deadbeef" + b"\n\n\n\n"))
        self.assertEqual(problems, [])
        self.assertEqual(rows[0x100], b"    deadbeef" + b"\n\n\n\n")

    def test_classify_system_addresses(self):
        import func_disasm as F
        self.assertIn("VTOR", F.classify(0xE000ED08))
        self.assertIn("ICER", F.classify(0xE000E180))
        self.assertIn("ICPR", F.classify(0xE000E29C))
        self.assertIn("IPR", F.classify(0xE000E5EF))
        self.assertIn("SysTick", F.classify(0xE000E014))
        self.assertIsNone(F.classify(0xE000E5F0))            # one past the IPR window
        self.assertIsNone(F.classify(0x20000000))

    def test_nvic_banks_are_16_registers_wide(self):
        """D1: each set/clear bank is 16 registers = 0x40 bytes, so the 10th ICER register is still ICER and 0xE000E1C0 is not."""
        import func_disasm as F
        self.assertIn("ICER", F.classify(0xE000E1A4))       # ICER9 (0xE000E180 + 9*4)
        self.assertIsNone(F.classify(0xE000E1C0))           # one past ICER, in the CMSIS reserved gap
        for name, base in (("ISER", 0xE000E100), ("ICER", 0xE000E180), ("ISPR", 0xE000E200), ("ICPR", 0xE000E280)):
            self.assertIn(name, F.classify(base), name)                    # register 0
            self.assertIn(name, F.classify(base + 0x3C), name)             # register 15, last byte of the bank
            self.assertIsNone(F.classify(base + 0x40), name)               # first byte after the bank
            self.assertIn(name, F.classify(base + 0x04), name)

    def test_literal_target_annotation_must_agree(self):
        """An annotation that contradicts Align(PC,4)+imm is refused, not averaged or trusted blindly."""
        body = instr(0xF000, "4f39", "ldr\tr7, [pc, #0xfc]\t@ 0xf104 <pool>")   # Align(0xf000+4,4)+0xfc = 0xf100, not 0xf104
        fake, project = Fake().make(body, dumps={".rodata": header_rows(0xF100, bytes(16))})
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("disagrees with the annotation", p.stdout)
        self.assertIn("not resolved", p.stdout)


class TestNvicWidths(unittest.TestCase):
    """The widths in SYSTEM_REGIONS against the CMSIS header the builds include: `NVIC_Type` sizes each bank.

    The header is read as text here, which can show a branch a build does not compile; the same lines were read
    through the build's own compiler (`firmware/firmware_facts.py <project> --build Debug <header>:468-485`),
    which marked 468-485 `compiled yes`, so the struct read here is the one that is compiled.
    """

    HEADERS = sorted(Path.home().glob("ti/am13e230x_sdk_*/source/cmsis/Core/Include/core_cm33.h"))

    def nvic_bodies(self):
        for h in self.HEADERS:
            text = h.read_text(errors="replace")
            for m in re.finditer(r"\}\s*NVIC_Type\s*;", text):
                body = text[text.rfind("typedef struct", 0, m.start()):m.start()]
                yield h, dict(re.findall(r"(\w+)\s*\[\s*(\d+)[uU]?\s*\]", body))

    def test_regions_match_the_header_arrays(self):
        import func_disasm as F
        seen = 0
        for h, arrays in self.nvic_bodies():
            seen += 1
            widths = {"NVIC ISER (interrupt enable set)": int(arrays["ISER"]) * 4,
                      "NVIC ICER (interrupt enable clear)": int(arrays["ICER"]) * 4,
                      "NVIC ISPR (interrupt pending set)": int(arrays["ISPR"]) * 4,
                      "NVIC ICPR (interrupt pending clear)": int(arrays["ICPR"]) * 4,
                      "NVIC IPR (interrupt priority)": int(arrays["IPR"])}          # uint8_t IPR[n]
            table = {name: (lo, hi) for name, lo, hi in F.SYSTEM_REGIONS if name in widths}
            self.assertEqual({n: hi - lo for n, (lo, hi) in table.items()}, widths,
                             f"{h}: SYSTEM_REGIONS widths do not match NVIC_Type")
            # and the banks follow the header's member order: ISER, ICER, ISPR, ICPR, 0x80 apart (16 registers + a 16-register gap)
            starts = [table[n][0] for n in ("NVIC ISER (interrupt enable set)", "NVIC ICER (interrupt enable clear)",
                                            "NVIC ISPR (interrupt pending set)", "NVIC ICPR (interrupt pending clear)")]
            self.assertEqual(starts, [starts[0] + 0x80 * i for i in range(4)], f"{h}: bank stride")
        if seen:
            return
        self.skipTest("no am13e230x_sdk CMSIS core_cm33.h found")

    def test_negative_a_0x20_width_would_be_caught(self):
        """Control: put the old 0x20 widths back and the check above must fail, not pass quietly."""
        import func_disasm as F
        if not self.HEADERS:
            self.skipTest("no am13e230x_sdk CMSIS core_cm33.h found")
        original = F.SYSTEM_REGIONS
        try:
            F.SYSTEM_REGIONS = [("NVIC ICER (interrupt enable clear)", 0xE000E180, 0xE000E1A0)] + [
                r for r in original if r[0] != "NVIC ICER (interrupt enable clear)"]
            with self.assertRaises(AssertionError):
                self.test_regions_match_the_header_arrays()
        finally:
            F.SYSTEM_REGIONS = original


class TestDataLines(Fake):
    """A function whose range covers a literal pool: objdump prints `.word` lines inside it. They are data, not instructions, and not a listing failure."""

    BODY = (instr(0xF000, "4f39", "ldr\tr7, [pc, #0xfc]\t@ 0xf100 <pool>")
            + "    f002: 00 10 00 00  \t.word\t0x00001000\n"
            + instr(0xF006, "4770", "bx\tlr"))

    def test_pool_line_is_data_and_the_literal_source_is_named(self):
        fake, project = self.make(self.BODY, dumps={".rodata": header_rows(0xF100, (0x20003B00).to_bytes(4, "little") + bytes(12))})
        p = run_tool(fake, project, "Fvtor_Init", extra=("--json",))
        self.assertEqual(p.returncode, 0, p.stderr)
        import json
        d = json.loads(p.stdout)
        self.assertEqual(d["pooled_data_lines"], 1)
        self.assertEqual(d["disassembled_instructions"], 2)               # ldr + bx: the .word occupies bytes but is not an instruction
        self.assertEqual([c["value"] for c in d["constants"]], [0x20003B00])
        t = run_tool(fake, project, "Fvtor_Init").stdout
        self.assertIn("pooled-data line(s) (.word: literal pool inside this range)", t)
        self.assertIn("    f002: 00 10 00 00  	.word	0x00001000 [S4]", t)
        lit = next(l for l in t.splitlines() if "LITERAL r7" in l)
        self.assertIn("[S4] [S5]", lit)                                   # the listing AND the objdump -s that supplied the word
        self.assertIn("tiarmobjdump -s -j .rodata", t)
        plain = next(l for l in t.splitlines() if "bx\tlr" in l)
        self.assertTrue(plain.endswith("[S4]"), plain)                    # a line that quotes no other source names one

    def test_negative_listing_line_not_recognised(self):
        """A line whose byte column is not in the shape objdump prints is fatal, not silently skipped: the listing would be partial."""
        fake, project = self.make(instr(0xF000, "b510", "push\t{r4, lr}") + "    f002: f64e  3000      \tmovw\tr0, #0xed00\n")
        p = run_tool(fake, project, "Fvtor_Init")
        self.assertEqual(p.returncode, 2)
        self.assertIn("not in the instruction line shape", p.stderr)
        self.assertIn("movw", p.stderr)
        self.assertNotIn("CONST", p.stdout)


@unittest.skipUnless(REAL_OUT.is_file(), f"no linked image at {REAL_OUT}")
class TestRealImage(unittest.TestCase):
    """escape32_drv8300_lp-am13e230x / Debug / Arch_Interrupt_Init, read-only."""

    @classmethod
    def setUpClass(cls):
        cls.p = subprocess.run([sys.executable, str(TOOL), str(REAL_PROJECT), "--build", "Debug", "Arch_Interrupt_Init"],
                               capture_output=True, text=True, timeout=300)
        cls.js = subprocess.run([sys.executable, str(TOOL), str(REAL_PROJECT), "--build", "Debug", "Arch_Interrupt_Init", "--json"],
                                capture_output=True, text=True, timeout=300)

    def test_symbol_range(self):
        self.assertEqual(self.p.returncode, 0, self.p.stderr)
        self.assertIn("address 0xef5c (Thumb bit cleared), size 0x4c", self.p.stdout)
        self.assertIn("--start-address=0xef5c --stop-address=0xefa8", self.p.stdout)

    def test_icer_constant_from_movw_movt(self):
        self.assertIn("CONST32 r0 = 0xe000e180", self.p.stdout)
        self.assertIn("NVIC ICER (interrupt enable clear)", self.p.stdout)
        self.assertIn("0xe000e180 NVIC ICER", self.p.stdout)

    def test_no_vtor_address(self):
        self.assertNotIn("VTOR", self.p.stdout.replace("SCB->VTOR", ""))   # the scope line may name the register, no address must
        self.assertNotIn("0xe000ed08", self.p.stdout.lower())
        self.assertNotIn("0xe000ed00", self.p.stdout.lower())

    def test_run_time_arithmetic_is_not_claimed(self):
        """The loop's ISER/ICPR stores go through register offsets and a register base: they are reported as not constant."""
        self.assertIn("ADDRESS not constant: [r0, r3, lsl #2] has a register term", self.p.stdout)
        self.assertIn("base register r4 of [r4, #0x100] holds no resolved constant", self.p.stdout)
        self.assertIn("base register r2 of [r2, #0x280] holds no resolved constant", self.p.stdout)

    def test_every_line_names_a_source(self):
        first = self.p.stdout.splitlines()[0]
        self.assertTrue(first.startswith("# S1 = "), first)
        self.assertIn(str(REAL_OUT), first)
        self.assertIn("tiarmreadelf -S", first)
        for l in self.p.stdout.splitlines()[5:]:
            if l.strip():
                self.assertRegex(l, r"\[S\d\]$")

    def test_json_agrees_with_text(self):
        import json
        self.assertEqual(self.js.returncode, 0, self.js.stderr)
        d = json.loads(self.js.stdout)
        self.assertEqual(d["address"], 0xEF5C)
        self.assertEqual(d["size"], 0x4C)
        self.assertEqual(d["section"], ".text")
        self.assertEqual(len(d["instructions"]), 25)
        self.assertEqual([c["value"] for c in d["constants"]], [0xE000E180])
        self.assertEqual(len(d["system_addresses"]), 1)


@unittest.skipUnless((BOOT_OUT.exists()), f"no linked image {BOOT_OUT}")
class TestBootImage(unittest.TestCase):
    """Review 1 real run 1: escape32_boot_lp-am13e230x / Release_TIMER, `main`, without --out (that folder holds one image)."""

    @classmethod
    def setUpClass(cls):
        cls.p = subprocess.run([sys.executable, str(TOOL), str(BOOT_PROJECT), "--build", "Release_TIMER", "main"],
                               capture_output=True, text=True, timeout=300)

    def test_main_range(self):
        self.assertEqual(self.p.returncode, 0, self.p.stderr)
        self.assertIn("address 0x40 (Thumb bit cleared), size 0x270", self.p.stdout)
        self.assertIn("--start-address=0x40 --stop-address=0x2b0", self.p.stdout)

    def test_systick_named_from_a_literal(self):
        """A literal-pool word, read out of the image, is the SysTick base -- so the literal path names a system address on a real image."""
        self.assertIn("0xe000e010", self.p.stdout)
        self.assertIn("SysTick at 0xe000e010", self.p.stdout)
        self.assertIn("literal word at 0x290 in section .text", self.p.stdout)
        self.assertIn("addresses these system registers: 0xe000e010 SysTick", self.p.stdout)

    def test_summary_names_each_register_once(self):
        """The same register reached from two instructions is one entry in the closing line, and only one."""
        line = [l for l in self.p.stdout.splitlines() if l.startswith("addresses these system registers:")]
        self.assertEqual(len(line), 1, self.p.stdout)
        self.assertEqual(line[0].count("SysTick"), 1, line[0])


@unittest.skipUnless(DSHOT_OUT.exists(), f"no linked image {DSHOT_OUT}")
class TestOutFlagReal(unittest.TestCase):
    """Review 1 real run 2: dshot_am13e230x_ticlang / Debug holds two images; --out picks the one the build's map names."""

    @classmethod
    def setUpClass(cls):
        cls.p = subprocess.run([sys.executable, str(TOOL), str(DSHOT_PROJECT), "--build", "Debug", "main",
                                "--out", DSHOT_OUT.name], capture_output=True, text=True, timeout=300)
        cls.j = subprocess.run([sys.executable, str(TOOL), str(DSHOT_PROJECT), "--build", "Debug", "main",
                               "--out", DSHOT_OUT.name, "--json"], capture_output=True, text=True, timeout=300)
        cls.n = subprocess.run([sys.executable, str(TOOL), str(DSHOT_PROJECT), "--build", "Debug", "main"],
                               capture_output=True, text=True, timeout=300)

    def test_without_out_it_refuses_and_names_the_option(self):
        self.assertEqual(self.n.returncode, 2)
        self.assertIn("need exactly one -- pick one with --out", self.n.stderr)
        self.assertIn(str(DSHOT_OUT), self.n.stderr)

    def test_out_reads_the_image_the_map_names(self):
        self.assertEqual(self.p.returncode, 0, self.p.stderr)
        self.assertIn(f"# image = {DSHOT_OUT}", self.p.stdout)
        self.assertIn("--out", self.p.stdout)
        # the map of that build names this image, and it puts main at the address the tool prints
        text = DSHOT_MAP.read_text(errors="replace")
        self.assertIn(f"OUTPUT FILE NAME:   <{DSHOT_OUT.name}>", text)
        self.assertIn(f"address {MAIN_ADDR:#x} (Thumb bit cleared)", self.p.stdout)

    def test_json_records_the_choice(self):
        self.assertEqual(self.j.returncode, 0, self.j.stderr)
        d = json.loads(self.j.stdout)
        self.assertEqual(d["out"], str(DSHOT_OUT))
        self.assertEqual(d["out_given"], DSHOT_OUT.name)
        self.assertEqual(d["address"], MAIN_ADDR)

    def test_second_function_through_out_names_vtor(self):
        """--out also works for another function of the same image; this one really does address SCB->VTOR."""
        p = subprocess.run([sys.executable, str(TOOL), str(DSHOT_PROJECT), "--build", "Debug", "Arch_Interrupt_Init",
                            "--out", DSHOT_OUT.name], capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("CONST32 r2 = 0xe000ed08", p.stdout)
        self.assertIn("SCB->VTOR (vector table offset)", p.stdout)
        self.assertIn("addresses these system registers: 0xe000ed08 SCB->VTOR (vector table offset)", p.stdout)

    def test_negative_out_outside_the_build_folder(self):
        p = subprocess.run([sys.executable, str(TOOL), str(DSHOT_PROJECT), "--build", "Debug", "main",
                            "--out", str(REAL_OUT)], capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 2)
        self.assertIn("--out must be a file inside", p.stderr)


class TestFindAddress(Fake):
    """--find-address ADDR: the whole image scanned for one address, code and data, and only the findings printed.

    Each listing is small and stands for one way an image can address an address: a movw/movt pair, a resolved base + #8, a literal-pool word, or a word in
    .rodata no instruction touches. Every positive case has a negative control next to it -- the movt removed, the offset moved into a register, the dump row of
    the literal word removed, the data section turned NOBITS -- and each of those must print no hit rather than a guessed one. The hits are placed in
    Fvtor_Init_helper and Flit_Load, not in the first symbol, so a scan that stopped at the first function symbol would fail.
    """

    # the image's .rodata by default holds no copy of the searched word: a code hit then has exactly one source
    DUMPS = {".rodata": pool_rows(0xF100, [0x11223344, 0x22334455]), ".text": TEXT_ZEROS}
    # ... and this one does, for the cases about a literal-pool word and a table word
    DUMPS_WORD = {".rodata": pool_rows(0xF100, [0xE000ED08, 0x11223344]), ".text": TEXT_ZEROS}
    FLIT = "0000f080 <Flit_Load>:\n"
    # movw/movt builds the target itself, in the range of Fvtor_Init_helper
    PAIR = ("0000f040 <Fvtor_Init_helper>:\n"
            + instr(0xF040, "f24e 3108", "movw\tr1, #0xed08")
            + instr(0xF044, "f2ce 0100", "movt\tr1, #0xe000")
            + instr(0xF048, "4770", "bx\tlr"))
    PAIR_NO_MOVT = ("0000f040 <Fvtor_Init_helper>:\n"
                    + instr(0xF040, "f24e 3108", "movw\tr1, #0xed08")
                    + instr(0xF044, "4608", "mov\tr0, r1")
                    + instr(0xF048, "4770", "bx\tlr"))
    # the target is never one constant anywhere: it is 0xE000ED00 (movw/movt) + #8 in a store
    BASE_OFFSET = (instr(0xF000, "f64e 3000", "movw\tr0, #0xed00")
                   + instr(0xF004, "f2ce 0000", "movt\tr0, #0xe000")
                   + instr(0xF008, "6041", "str\tr1, [r0, #0x8]"))
    BASE_REG_OFFSET = (instr(0xF000, "f64e 3000", "movw\tr0, #0xed00")
                       + instr(0xF004, "f2ce 0000", "movt\tr0, #0xe000")
                       + instr(0xF008, "5088", "str\tr0, [r1, r2]"))
    # the target is a word in the literal pool: the ldr resolves it, the store through r7 addresses it
    LITERAL = (FLIT
               + instr(0xF080, "4f1f", "ldr\tr7, [pc, #0x7c]\t@ 0xf100 <pool>")
               + instr(0xF082, "6038", "str\tr0, [r7]")
               + instr(0xF084, "4770", "bx\tlr"))
    NOTHING = instr(0xF000, "4770", "bx\tlr")
    ALL = PAIR + BASE_OFFSET + LITERAL

    def go(self, body=NOTHING, addr="0xE000ED08", dumps=None, symbols=SYMS_TABLE, nm=NM_TABLE, sections=SECTIONS, extra=()):
        fake, project = self.make(body, dumps=self.DUMPS if dumps is None else dumps,
                                 symbols=symbols, nm=nm, sections=sections)
        return run_find(fake, project, addr, extra=extra)

    def test_hit_by_movw_movt_in_a_later_function(self):
        """The value is built by a movw/movt pair in the SECOND symbol range of the image: a scan that stopped at the first symbol would miss it."""
        p = self.go(body=self.PAIR)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("whole-image search of fake.out for the address 0xe000ed08 = SCB->VTOR (vector table offset)", p.stdout)
        self.assertIn("code hits: 1", p.stdout)
        self.assertIn("Fvtor_Init_helper f044: movt\tr1, #0xe000   <- HIT 0xe000ed08 as a constant in r1 (movw/movt: "
                      "movw #0xed08 at f040 + movt #0xe000 at f044)", p.stdout)
        self.assertNotIn("data hits", p.stdout)

    def test_negative_movt_removed_there_is_no_32_bit_constant(self):
        """Same listing with the movt replaced by a register move: nothing establishes 0xe000ed08, so the answer is zero hits and exit 0."""
        p = self.go(body=self.PAIR_NO_MOVT)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("no occurrence of 0xe000ed08", p.stdout)
        self.assertNotIn("HIT", p.stdout)
        self.assertIn("a hit can", p.stdout)

    def test_hit_by_resolved_base_plus_immediate_offset(self):
        """0xE000ED00 + #8 is a hit for 0xE000ED08: the target value is never built as one constant in this function."""
        p = self.go(body=self.BASE_OFFSET)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Fvtor_Init f008: str\tr1, [r0, #0x8]   <- HIT 0xe000ed08 as a store address (resolved base register + immediate offset: "
                      "base r0 = 0xe000ed00 (movw #0xed00 at f000 + movt #0xe000 at f004), offset 0x8)", p.stdout)

    def test_negative_the_offset_is_a_register_then_there_is_no_hit(self):
        """The same store with a register offset has a run-time address: counted as not resolved, never printed as a hit."""
        p = self.go(body=self.BASE_REG_OFFSET)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("no occurrence of 0xe000ed08", p.stdout)
        self.assertNotIn("HIT", p.stdout)
        self.assertIn("address computations that are NOT constants: 1 (1 by a register offset term", p.stdout)
        self.assertIn("a hit can hide", p.stdout)

    def test_hit_by_literal_load_read_out_of_the_image(self):
        """A literal-pool word is a hit twice: the ldr that resolves it and the store through the register it loaded."""
        p = self.go(dumps=self.DUMPS_WORD, body=self.LITERAL)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("code hits: 2", p.stdout)
        self.assertIn("Flit_Load f080: ldr\tr7, [pc, #0x7c]   <- HIT 0xe000ed08 as a constant in r7 (literal: literal word at 0xf100 in section .rodata", p.stdout)
        self.assertIn("Flit_Load f082: str\tr0, [r7]   <- HIT 0xe000ed08 as a store address", p.stdout)
        lit = [l for l in p.stdout.splitlines() if "Flit_Load f080" in l][0]
        self.assertTrue(lit.endswith("[S4] [S5]"), lit)              # the listing AND the objdump -s that supplied the word

    def test_negative_literal_word_not_in_the_image(self):
        """Same listing, no bytes printed for the literal address: no hit there, and the tool says the word could not be read."""
        p = self.go(body=self.LITERAL, dumps={".rodata": "Contents of section .rodata:\n", ".text": TEXT_ZEROS})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("HIT", p.stdout)
        self.assertIn("no occurrence of 0xe000ed08", p.stdout)
        self.assertIn("literal word at 0xf100: no bytes for 0xf100..0xf103", p.stdout)
        self.assertIn("note: 1 byte range(s) of the searched sections are not printed by tiarmobjdump -s and were NOT searched: 0xf100+0x10", p.stdout)

    def test_data_only_word_names_the_section_and_the_symbol(self):
        """A table holds the word and no instruction builds it: the answer is a data hit with its section and the symbol whose range covers it."""
        p = self.go(dumps=self.DUMPS_WORD, body=self.NOTHING)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("code hits", p.stdout)
        self.assertIn("data hits: 1", p.stdout)
        self.assertIn("f100: word 0xe000ed08 in section .rodata (data, A), symbol Fvtor_table at 0xf100 + 0x0 (symbol range covers)", p.stdout)

    def test_negative_the_same_word_in_a_nobits_section_is_not_in_the_image(self):
        """.rodata turned NOBITS: those bytes are not in the image, so the word cannot be found and the tool says it was not searchable."""
        p = self.go(body=self.NOTHING, dumps=self.DUMPS_WORD,
                    sections=SECTIONS.replace("[ 2] .rodata           PROGBITS", "[ 2] .rodata           NOBITS"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("data hits", p.stdout)
        self.assertIn("no occurrence of 0xe000ed08", p.stdout)
        self.assertIn("data not searchable (NOBITS", p.stdout)

    def test_counts_are_printed_and_every_line_names_its_source(self):
        p = self.go(body=self.ALL, dumps=self.DUMPS_WORD)
        self.assertIn("functions: 3 function-symbol ranges from the symbol table attributed the listing (3 of them received at least one instruction)", p.stdout)
        self.assertIn("code: 9 decoded instructions scanned in one tiarmobjdump -d of the whole image", p.stdout)
        self.assertIn("searched for the 4-byte little-endian word 0xe000ed08 at word-aligned addresses", p.stdout)
        self.assertIn("code hits: 4", p.stdout)
        self.assertIn("data hits: 1", p.stdout)
        for l in p.stdout.splitlines():
            if l.strip() and not l.startswith("# "):
                self.assertRegex(l, r"\[S\d\]$")

    def test_json_carries_the_same_findings(self):
        p = self.go(body=self.ALL, dumps=self.DUMPS_WORD, extra=("--json",))
        self.assertEqual(p.returncode, 0, p.stderr)
        d = json.loads(p.stdout)
        self.assertEqual(d["mode"], "find-address")
        self.assertEqual(d["target"], 0xE000ED08)
        self.assertEqual(d["instructions_scanned"], 9)
        self.assertEqual(d["functions_scanned"], 3)
        self.assertEqual([(h["function"], h["address"], h["type"]) for h in d["code_hits"]],
                         [("Fvtor_Init", 0xF008, "store address"), ("Fvtor_Init_helper", 0xF044, "constant in r1"),
                          ("Flit_Load", 0xF080, "constant in r7"), ("Flit_Load", 0xF082, "store address")])
        self.assertEqual([(h["address"], h["section"], h["symbol"]) for h in d["data_hits"]], [(0xF100, ".rodata", "Fvtor_table")])
        self.assertEqual([s["bytes_read"] for s in d["data_sections"]], [0x100, 0x10])      # every byte of both sections was read

    def test_negative_func_given_with_find_address_is_refused(self):
        """The two modes are different questions: giving both is refused instead of silently picking one."""
        fake, project = self.make(self.ALL)
        p = run_tool(fake, project, "Fvtor_Init", extra=["--find-address", "0xE000ED08"])
        self.assertEqual(p.returncode, 2)
        self.assertIn("--find-address scans the whole image, so FUNC must not be given with it", p.stderr)
        self.assertIn("Fvtor_Init", p.stderr)

    def test_negative_neither_func_nor_find_address(self):
        self.make(self.ALL)
        p = subprocess.run([sys.executable, str(TOOL), "x", "--build", "Debug"], capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 2)
        self.assertIn("give FUNC (one function) or --find-address ADDR", p.stderr)

    def test_negative_find_address_is_not_a_number(self):
        p = self.go(addr="ed08")
        self.assertEqual(p.returncode, 2)
        self.assertIn("--find-address is not a number", p.stderr)

    def test_negative_address_outside_32_bits(self):
        p = self.go(addr="0x1FFFFFFFF")
        self.assertEqual(p.returncode, 2)
        self.assertIn("not a 32-bit address", p.stderr)



@unittest.skipUnless(REAL_OUT.is_file(), f"no linked image at {REAL_OUT}")
class TestFindAddressRealVtor(unittest.TestCase):
    """The run this mode exists for: does escape32_drv8300_lp-am13e230x Debug address SCB->VTOR at all? Zero hits must be a printed, scoped answer."""

    @classmethod
    def setUpClass(cls):
        cls.p = subprocess.run([sys.executable, str(TOOL), str(REAL_PROJECT), "--build", "Debug", "--find-address", "0xE000ED08"],
                               capture_output=True, text=True, timeout=600)
        cls.j = subprocess.run([sys.executable, str(TOOL), str(REAL_PROJECT), "--build", "Debug", "--find-address", "0xE000ED08", "--json"],
                               capture_output=True, text=True, timeout=600)

    def test_zero_code_hits_and_zero_data_hits(self):
        self.assertEqual(self.p.returncode, 0, self.p.stderr)
        self.assertIn("no occurrence of 0xe000ed08 (SCB->VTOR (vector table offset)) in this image", self.p.stdout)
        self.assertNotIn("code hits:", self.p.stdout)
        self.assertNotIn("data hits:", self.p.stdout)
        self.assertIn("= SCB->VTOR (vector table offset)", self.p.stdout)

    def test_json_agrees_and_counts_what_was_not_seen(self):
        d = json.loads(self.j.stdout)
        self.assertEqual(d["code_hits"], [])
        self.assertEqual(d["data_hits"], [])
        self.assertGreater(d["instructions_scanned"], 10000)
        self.assertGreater(d["function_ranges"], 400)
        self.assertGreater(d["unresolved_count"], 0)              # the hiding place is counted, not hidden
        self.assertIn("a hit can hide", d["scope"])

    def test_the_scope_line_says_where_a_hit_could_still_be(self):
        scope = [l for l in self.p.stdout.splitlines() if l.startswith("scope:")]
        self.assertEqual(len(scope), 1)
        self.assertIn("a hit can hide in either", scope[0])
        self.assertIn("register offsets such as [r0, r3, lsl #2]", scope[0])


@unittest.skipUnless(REAL_OUT.is_file(), f"no linked image at {REAL_OUT}")
class TestFindAddressRealIcer(unittest.TestCase):
    """The same image, an address it really does address: 0xE000E180 (NVIC ICER), built in Arch_Interrupt_Init."""

    @classmethod
    def setUpClass(cls):
        cls.p = subprocess.run([sys.executable, str(TOOL), str(REAL_PROJECT), "--build", "Debug", "--find-address", "0xE000E180"],
                               capture_output=True, text=True, timeout=600)

    def test_hit_in_arch_interrupt_init(self):
        self.assertEqual(self.p.returncode, 0, self.p.stderr)
        self.assertIn("code hits:", self.p.stdout)
        hit = [l for l in self.p.stdout.splitlines() if " <- HIT 0xe000e180" in l]
        self.assertTrue(any("Arch_Interrupt_Init" in l for l in hit), self.p.stdout)
        self.assertTrue(all("movw #0xe180 at" in l for l in hit), "\n".join(hit))
        self.assertNotIn("no occurrence", self.p.stdout)


@unittest.skipUnless(DSHOT_OUT.exists(), f"no linked image {DSHOT_OUT}")
class TestFindAddressRealDshot(unittest.TestCase):
    """dshot_am13e230x_ticlang Debug (SDK 26.00, whose Arch_Interrupt_Init writes VTOR), two images in the folder: --out picks the one the map names."""

    @classmethod
    def setUpClass(cls):
        cls.p = subprocess.run([sys.executable, str(TOOL), str(DSHOT_PROJECT), "--build", "Debug", "--find-address", "0xE000ED08",
                                "--out", DSHOT_OUT.name], capture_output=True, text=True, timeout=600)
        cls.n = subprocess.run([sys.executable, str(TOOL), str(DSHOT_PROJECT), "--build", "Debug", "--find-address", "0xE000ED08"],
                               capture_output=True, text=True, timeout=600)

    def test_vtor_is_addressed_in_arch_interrupt_init(self):
        self.assertEqual(self.p.returncode, 0, self.p.stderr)
        self.assertIn(f"# image = {DSHOT_OUT}", self.p.stdout)
        self.assertIn("--out", self.p.stdout)
        hit = [l for l in self.p.stdout.splitlines() if " <- HIT 0xe000ed08" in l]
        self.assertTrue(hit, self.p.stdout)
        self.assertTrue(all("Arch_Interrupt_Init" in l for l in hit), "\n".join(hit))
        self.assertTrue(any("store address" in l for l in hit), "\n".join(hit))     # the STR that writes VTOR, not just the constant

    def test_without_out_it_refuses_and_names_the_option(self):
        self.assertEqual(self.n.returncode, 2)
        self.assertIn("need exactly one -- pick one with --out", self.n.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
