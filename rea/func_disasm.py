#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""func_disasm.py PROJECT --build B FUNC [--out FILE] [--json] : the disassembly of ONE function of the LINKED image, with its constants resolved (2026-12-08).

Why: to see what one linked function does, people run `tiarmobjdump -d APP.out > dis.txt` and read slices back with sed/awk. The numbers in those slices are
right but no tool output carries them, so nobody can trace them. This prints the disassembly of exactly one function of the linked image and appends the
resolved constant to the instruction that built it:
  1. the build's linked image PROJECT/B/*.out -- exactly one, or it fails naming what it found and names --out;
     `--out FILE` picks the image explicitly (it must be a file inside PROJECT/B, else the tool refuses; a relative name is taken relative to PROJECT/B)
  2. FUNC in the symbol table: value (Thumb bit cleared), size, section  (tiarmreadelf -s -W, cross-checked against tiarmnm -n)
  3. the instructions in that range only  (tiarmobjdump -d --start-address=A --stop-address=A+SIZE)
  4. constants: movw/movt pairs combined into one 32-bit value; PC-relative literal loads resolved to the word they load
     (the word is read out of the image, not guessed: tiarmobjdump -s -j SECTION -- that objdump's -s ignores --start-address, so the section is dumped and the row picked)
  5. which Arm v8-M system addresses the function addresses: SCB 0xE000ED00-0xE000ED8F (VTOR at 0xE000ED08), NVIC ISER 0xE000E100, ICER 0xE000E180, ISPR 0xE000E200,
     ICPR 0xE000E280, IPR 0xE000E400-0xE000E5EF, SysTick 0xE000E010-0xE000E01F. ISER/ICER/ISPR/ICPR are 0x40 bytes each (16 registers per bank: CMSIS
     `NVIC_Type` declares ISER[16U], ICER[16U], ISPR[16U], ICPR[16U] -- see the comment at SYSTEM_REGIONS); IPR is 496 bytes.
Every printed line ends with a source tag [S1], [S2]... defined in the header: the .out path and the exact command that produced it.

WHOLE-IMAGE ADDRESS SEARCH -- `func_disasm.py PROJECT --build B --find-address ADDR [--out FILE] [--json]` (FUNC is not given in this mode; giving both is an error):
to answer "does any code in this image address 0x..., or does any table hold it?" without writing a script and without `objdump -d > file` + grep. A text search
counts the hex string and misses a value the compiler split into `movw`/`movt` halves or reached as `base + #offset`; this mode runs one `tiarmobjdump -d` of the
whole image, splits it into functions by the symbol table, runs the same resolution as the single-function mode in every function, and reports every instruction
whose resolved constant OR resolved load/store address equals ADDR (base 0xE000ED00 + #8 is a hit for 0xE000ED08). It then searches the loaded bytes of every
allocated section of the image (objdump -s) for the 4-byte little-endian word ADDR -- a table or initialised pointer holds it without any instruction building it
-- and names the section and the symbol containing each such word. It prints functions scanned, instructions scanned, every hit with how the value was built, every
data hit, and the count of address computations it could NOT resolve plus the count of lines objdump printed as <unknown>: a hit can hide in either, and its scope
line says so. Zero hits is a normal result (exit 0), printed as one line carrying that scope.

Scope (read this before quoting the summary): only constants the compiler built with movw/movt pairs or PC-relative literal loads are resolved, plus a base
register + immediate offset derived from them. A constant built by other arithmetic at run time is not seen: a store like `str.w r2, [r0, r3, lsl #2]` (register
offset) and a base register written by a register-register add are reported as NOT CONSTANT, never named. MSR/MRS system registers (basepri, primask, ...) are
register accesses, not memory addresses, and are listed separately, never as an address. In --find-address the same limit applies to the whole image, and a data
word is only found where the image carries bytes for it (a NOBITS section such as .bss holds no bytes) and at a word-aligned address.
Standard library only. Exit: 0 ok (including zero hits in --find-address); 2 bad input, no/ambiguous .out, --out outside PROJECT/B or not a file, tools missing,
symbol not found or ambiguous, symbol range not disassembled, FUNC given together with --find-address or neither given, --find-address not a number."""
from __future__ import annotations

import argparse
import bisect
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# (name, first address, one past last address) -- Arm v8-M (Cortex-M33) system-level addresses.
#
# The four NVIC set/clear banks are 0x40 bytes (16 registers), NOT 0x20. Evidence: the build's own compiler,
# reading the SDK CMSIS header, prints (`firmware_facts.py PROJECT --build Debug <header>:468-485`, every line
# marked `compiled yes`, header
# /home/andre/ti/am13e230x_sdk_26_01_00_03/source/cmsis/Core/Include/core_cm33.h):
#   468 typedef struct {
#   470   __IOM uint32_t ISER[16U];     471 uint32_t RESERVED0[16U];
#   472   __IOM uint32_t ICER[16U];     473 uint32_t RSERVED1[16U];
#   474   __IOM uint32_t ISPR[16U];     475 uint32_t RESERVED2[16U];
#   476   __IOM uint32_t ICPR[16U];     477 uint32_t RESERVED3[16U];
#   478   __IOM uint32_t IABR[16U];     ...   482 __IOM uint8_t IPR[496U];
# All members are whole uint32 arrays (no bit-fields, natural alignment), so the offsets inside NVIC_Type are
# exact arithmetic: ISER 0x000-0x03F, ICER 0x080-0x0BF, ISPR 0x100-0x13F, ICPR 0x180-0x1BF, IPR 0x300-0x4EF.
# The NVIC base 0xE000E100 is the architecture's fixed system peripheral address (taken from the task's address list,
# not re-derived here); adding it to those offsets gives the windows below, and the two are consistent with
# each other.  The image confirms the ICER base on its own:
# Arch_Interrupt_Init in escape32_drv8300_lp-am13e230x/Debug builds 0xE000E180 with movw/movt and indexes it
# `[r0, r3, lsl #2]` (a per-interrupt word), i.e. base + 0x80 = the second bank.
# IPR: 496 bytes (IPR[496U] uint8 above) from 0xE000E400 (base + 0x300) = 0xE000E5EF.
SYSTEM_REGIONS = [
    ("SysTick", 0xE000E010, 0xE000E020),
    ("NVIC ISER (interrupt enable set)", 0xE000E100, 0xE000E140),
    ("NVIC ICER (interrupt enable clear)", 0xE000E180, 0xE000E1C0),
    ("NVIC ISPR (interrupt pending set)", 0xE000E200, 0xE000E240),
    ("NVIC ICPR (interrupt pending clear)", 0xE000E280, 0xE000E2C0),
    ("NVIC IPR (interrupt priority)", 0xE000E400, 0xE000E5F0),
    ("SCB (system control block)", 0xE000ED00, 0xE000ED90),
]
VTOR = 0xE000ED08

REG = r"(?:r\d+|r1[0-5]|ip|sp|lr|pc|sb|sl|fp)"
# instructions that write their first register operand from an immediate or another register
MOV_MNEM = {"mov", "mov.w", "movs", "movs.w", "movt", "movw"}


def tool(name: str, extra_dirs=()):
    """The TI Arm LLVM binary `name`: FUNC_DISASM_TOOLS dirs first, then the CCS installs (as firmware/vector_table.py does)."""
    dirs = [d for d in str(os.environ.get("FUNC_DISASM_TOOLS", "")).split(os.pathsep) if d]
    dirs += list(extra_dirs)
    dirs += [str(p) for p in sorted(Path.home().glob("ti/ccs*/ccs/tools/compiler/ti-cgt-armllvm_*/bin"), reverse=True)]
    dirs += [str(p) for p in sorted(Path.home().glob("ti/ti_cgt_arm_llvm_*/bin"), reverse=True)]
    for d in dirs:
        f = Path(d) / name
        if f.is_file():
            return str(f)
    return None


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if p.returncode != 0:      # a failed tool must not look like an empty listing (agy review #11)
        print(f"func_disasm: {' '.join(map(str, cmd))} failed (exit {p.returncode}): {p.stderr.strip()[:400]}", file=sys.stderr)
        sys.exit(2)
    return p.stdout


# The instruction set objdump decodes. Without it the TI LLVM objdump prints every FPU/DSP instruction of a
# Cortex-M33 image as <unknown> (E63 Debug: 5259 lines; with these features: 0). Claude 2026-12-08.
M33_MATTR = "--mattr=+fp-armv8d16,+dsp"


def check_core(readelf: str, elf: Path) -> str:
    """This tool is written for Cortex-M33 (Armv8-M Mainline) images only; refuse any other core (rule: tools per family)."""
    attrs = run([readelf, "-A", str(elf)])
    m = re.search(r"TagName: CPU_arch\s*\n\s*Description: ([^\n]+)", attrs)
    core = m.group(1).strip() if m else "unknown (no CPU_arch attribute)"
    if core != "ARM v8-M Mainline":
        print(f"func_disasm: {elf.name} is built for {core}; this tool decodes Cortex-M33 (ARM v8-M Mainline) images only. "
              "M0+ (Armv6-M) and R5F (Armv7-R) need their own tool.", file=sys.stderr)
        sys.exit(2)
    return core


class Sources:
    """Tag every command the tool ran; each printed line carries its tag so the line names its own source."""

    def __init__(self):
        self.list = []

    def add(self, elf: Path, exe: str, args: list[str]) -> str:
        tag = f"S{len(self.list) + 1}"
        self.list.append({"tag": tag, "out": str(elf), "cmd": f"{exe} {' '.join(args)}"})
        return tag


# ---------------------------------------------------------------- symbol table


def parse_sections(text: str) -> dict[int, dict]:
    """readelf -S -> {section index: {name, type, address, size, flags}}.

    `flags` is readelf's Flg column (AX, WA, empty): the whole-image search needs it to tell the allocated sections (whose bytes are in the image and can hold a
    pointer) from the debug sections (which carry no run address and must never be searched as memory), and `type` to tell PROGBITS (bytes in the file) from NOBITS
    (.bss: bytes exist at run time, not in the image, so a word cannot be found there)."""
    secs = {}
    for l in text.splitlines():
        m = re.match(r"\s*\[\s*(\d+)\]\s+(\S*)\s+(\S+)\s+([0-9a-fA-F]{8})\s+([0-9a-fA-F]{6})\s+([0-9a-fA-F]{6})\s*\S*\s*(\S*)", l)
        if m:
            flg = m.group(7) if re.fullmatch(r"[A-Za-z]+", m.group(7) or "") else ""   # a section with an empty Flg column would otherwise pick up the Link field
            secs[int(m.group(1))] = {"name": m.group(2), "type": m.group(3), "address": int(m.group(4), 16),
                                     "size": int(m.group(6), 16), "flags": flg}
    return secs


def parse_symbols(text: str) -> list[dict]:
    """readelf -s -W -> [{value, size, type, bind, ndx, name}] (raw values, Thumb bit still set)."""
    out = []
    for l in text.splitlines():
        m = re.match(r"\s*\d+:\s+([0-9a-fA-F]+)\s+(\d+)\s+(\S+)\s+(\S+)\s+\S+\s+(\S+)\s+(\S+)", l)
        if m:
            out.append({"value": int(m.group(1), 16), "size": int(m.group(2)), "type": m.group(3), "bind": m.group(4),
                        "ndx": m.group(5), "name": m.group(6)})
    return out


def parse_nm(text: str) -> dict[str, int]:
    """nm -n -> {name: value} (defined symbols only)."""
    out = {}
    for l in text.splitlines():
        m = re.match(r"([0-9a-fA-F]+)\s+([A-Za-z])\s+(\S+)", l)
        if m and m.group(2) not in "uUwWvV":
            out.setdefault(m.group(3), int(m.group(1), 16))
    return out


def parse_nm_all(text: str) -> dict[str, list[int]]:
    """nm -n -> {name: [every value printed for it]}. The whole-image scan cross-checks function addresses against nm only where the name is printed once:
    two local symbols called `strlen` make a name-keyed cross-check meaningless, and reporting that as a disagreement would be a false alarm."""
    out: dict[str, list[int]] = {}
    for l in text.splitlines():
        m = re.match(r"([0-9a-fA-F]+)\s+([A-Za-z])\s+(\S+)", l)
        if m and m.group(2) not in "uUwWvV":
            out.setdefault(m.group(3), []).append(int(m.group(1), 16))
    return out


def find_symbol(syms: list[dict], want: str) -> tuple[list[dict], str]:
    """Exact name matches win; otherwise substring matches. Returns (candidates, how). Raises ValueError with the candidate list."""
    exact = [s for s in syms if s["name"] == want and s["ndx"] != "UND"]
    if exact:
        uniq = {(s["value"], s["name"]) for s in exact}
        if len(uniq) > 1:
            raise ValueError(f"{want}: {len(uniq)} symbols with this exact name:\n" + "\n".join(
                f"  {a:#x} size {z} {t} {n} in section {x}" for a, z, t, n, x in sorted({(s['value'], s['size'], s['type'], s['name'], s['ndx']) for s in exact})))
        return exact, "exact name"
    part = [s for s in syms if want in s["name"] and s["ndx"] != "UND" and s["type"] in ("FUNC", "IFUNC")]
    uniq = {(s["value"], s["name"]) for s in part}
    if not uniq:
        near = sorted({s["name"] for s in syms if want.split("_")[0] in s["name"]})[:15]
        raise ValueError(f"{want}: no symbol with that name in the symbol table" +
                         (f"; names containing {want.split('_')[0]!r}: {', '.join(near)}" if near else ""))
    if len(uniq) > 1:
        raise ValueError(f"{want}: {len(uniq)} symbols whose name contains it (give the exact name):\n" +
                         "\n".join(f"  {s['value']:#x} size {s['size']} {s['name']}" for s in sorted(part, key=lambda s: s['name'])))
    return part, f"substring of {part[0]['name']}"


# ---------------------------------------------------------------- disassembly


INSROW = re.compile(r"^\s*([0-9a-fA-F]+):\s+((?:[0-9a-fA-F]{2,4})(?: [0-9a-fA-F]{2,4})*)\s+(\S.*)$")


def parse_disasm(text: str, allow_unknown: bool = False) -> tuple[list[dict], list[str]]:
    """objdump -d -> ([{addr, bytes, mnem, ops, line, symbol, kind}], [lines that look like instructions but were not read]).

    A line is `ADDR:` then the byte column (one or two groups of four hex digits for an instruction; one to four groups of two for pooled data) then the text.
    The byte column is matched with single spaces and what follows must read as a mnemonic (`push`, `str.w`) or as a data pseudo-op (`.word`), so a line only
    almost in this shape is reported instead of being mis-read as something else. `.word` lines are literal pools: objdump prints them inside a function whose
    range covers them, they occupy bytes but execute nothing, so they are kept as kind="data" and never walked as instructions.

    With allow_unknown (the whole-image scan) a line objdump itself could not decode -- the text is `<unknown>`, e.g. a CDE/TMU coprocessor instruction without
    the matching --mattr -- is kept as kind="unknown": its bytes and address are counted and it is reported as NOT DECODED, because an operand the listing does
    not print can hold the address being searched for. Without it (single-function mode) such a line stays a listing failure: one function is small enough to
    decode properly.
    """
    ins, unparsed, sym = [], [], None
    for l in text.splitlines():
        m = re.match(r"^([0-9a-fA-F]+)\s<(.+)>:\s*$", l.strip())
        if m:
            sym = m.group(2)
            continue
        m = INSROW.match(l)
        if not m:
            if re.match(r"^\s*[0-9a-fA-F]+:\s+[0-9a-fA-F]{2}", l):
                unparsed.append(l.strip())
            continue
        hexs = m.group(2).replace(" ", "")
        rest = m.group(3)
        asm = re.split(r"\s+@\s", rest, maxsplit=1)[0]          # `@ ...` is objdump's own annotation (branch target, literal address)
        note = rest[len(asm):].strip().lstrip("@").strip()
        parts = asm.split(None, 1)
        if not parts or not re.fullmatch(r"[a-z][a-z0-9._]*|\.[a-z]+", parts[0]):
            if allow_unknown and parts and parts[0] == "<unknown>":
                ins.append({"addr": int(m.group(1), 16), "bytes": hexs, "n": len(hexs) // 2, "mnem": "<unknown>", "kind": "unknown",
                            "ops": "", "asm": asm, "anno": note, "line": l.rstrip(), "symbol": sym})
                continue
            unparsed.append(l.strip())
            continue
        ins.append({"addr": int(m.group(1), 16), "bytes": hexs, "n": len(hexs) // 2, "mnem": parts[0], "kind": "data" if parts[0][0] == "." else "code",
                    "ops": parts[1] if len(parts) > 1 else "", "asm": asm, "anno": note, "line": l.rstrip(), "symbol": sym})
    return ins, unparsed


HEXROW = re.compile(r"^ *([0-9a-fA-F]{1,16})((?: [0-9a-fA-F]{2,8})+)")


def parse_hexdump(text: str) -> tuple[dict[int, bytes], list[str]]:
    """objdump -s -> ({address: bytes of that row}, [rows that could not be read unambiguously]).

    A row is `ADDR g1 g2 …  ASCII`: the hex groups are separated by ONE space (4 bytes each, the last one shorter on the final row), the ASCII column by TWO or
    more, and it prints one character per data byte (a 0x20 byte prints as a space, so the ASCII column is not a token). Both facts are required for a row to be
    accepted; a row that fails either is reported, never guessed at.
    """
    rows, problems = {}, []
    for l in text.splitlines():
        m = HEXROW.match(l)
        if not m:
            if re.match(r"^ *[0-9a-fA-F]{1,16} +[0-9a-fA-F]{2,8}", l):
                problems.append(f"row not separated as ADDR + hex groups + ASCII column: {l.strip()!r}")
            continue
        ad = int(m.group(1), 16)
        data = bytes.fromhex("".join(m.group(2).split()))
        rest = l[m.end():]
        if len(data) > 16 or len(rest) < len(data) + 2 or not re.fullmatch(r" {2,}", rest[: len(rest) - len(data)]):
            problems.append(f"row at {ad:x}: {len(data)} data bytes do not line up with the rest of the row: {l!r}")
            continue
        rows[ad] = data
    return rows, problems


def split_bracket(inner: str) -> list[str]:
    return [p.strip() for p in inner.split(",")]


def mem_operand(ops: str):
    """The address operand of a load/store: (base, immediate or None, extra terms). None if the instruction has no [ ] address."""
    m = re.search(r"\[([^\]]*)\]", ops)
    if not m:
        return None
    parts = split_bracket(m.group(1))
    base = parts[0]
    imm, extra = None, []
    for p in parts[1:]:
        mi = re.fullmatch(r"#(-?0[xX][0-9a-fA-F]+|-?\d+)", p)
        if mi:
            imm = int(mi.group(1), 0)
        else:
            extra.append(p)
    return base, imm, extra, m.group(1)


def classify(addr: int) -> str | None:
    if addr == VTOR:
        return "SCB->VTOR (vector table offset)"
    for name, lo, hi in SYSTEM_REGIONS:
        if lo <= addr < hi:
            return f"{name} at {addr:#010x} ({lo:#010x}-{hi - 1:#010x})"
    return None


# `st`/`ld` prefix covers the Arm load/store family (str/strb/strh/strd/stm/stt, ldr/ldrb/ldrh/ldrd/ldm/ldcl, ...);
# push and pop are the two that do not start with those letters (push stores, pop loads).
def mem_kind(mnem: str) -> str:
    if mnem.startswith("st") or mnem == "push" or mnem == "push.w":
        return "store"
    if mnem.startswith("ld") or mnem == "pop" or mnem == "pop.w":
        return "load"
    return "memory access"


# ---------------------------------------------------------------- resolution


def resolve(ins, read_word):
    """Walk the instructions once; return (notes per instruction, resolved constants, addresses, unresolved notes, sysreg ops).

    A register's value is tracked only through movw/movt pairs, moves of immediates/registers and `add <reg>, <const reg>, #imm`.
    Anything else writes UNKNOWN into it, so a value built by other arithmetic is never claimed.
    """
    regs: dict[str, dict] = {}          # reg -> {"value": int, "how": str}  (absent = unknown)
    notes: dict[int, list[str]] = {}
    constants: list[dict] = []
    addresses: list[dict] = []
    unresolved: list[dict] = []
    sysregs: list[dict] = []

    def put(addr, text):
        notes.setdefault(addr, []).append(text)

    def forget(reg):
        regs.pop(reg, None)

    def address_note(i):
        """The ADDRESS note for a load/store, plus the record to keep ('' and None when there is no address operand)."""
        mo = mem_operand(i["ops"])
        if not mo:
            return "", None, None
        base, imm, extra, raw = mo
        mn = i["mnem"]
        if base == "pc":
            return "", None, None
        if extra:
            why = f"[{raw}]: register offset term {' '.join(extra)}"
            return (f"ADDRESS not constant: [{raw}] has a register term (the offset depends on a run-time value)",
                    {"address": i["addr"], "asm": i["asm"], "why": why}, None)
        if base in regs:
            addr = (regs[base]["value"] + (imm or 0)) & 0xFFFFFFFF
            how = f"base {base} = {regs[base]['value']:#010x} ({regs[base]['how']}), offset {imm if imm is not None else 0:#x}"
            sys = classify(addr)
            e = {"address": i["addr"], "asm": i["asm"], "addr": addr, "how": how, "base": base}
            if sys:
                e["system"] = sys
                return f"ADDRESS {mn} {addr:#010x} -> {sys}; {how}", None, e
            return f"ADDRESS {mn} {addr:#010x}; {how}", None, e
        why = f"base register {base} of [{raw}] holds no resolved constant"
        return (f"ADDRESS not established: {why} at {i['addr']:x}", {"address": i["addr"], "asm": i["asm"], "why": why}, None)

    # A value tracked down one path is not known where another path joins (agy review #12): forget all at a branch target.
    targets = set()
    for i in ins:
        if re.fullmatch(r"(b|cbn?z)(\.[nw]|eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le|al)?(\.[nw])?", i["mnem"]):
            t = re.search(r"(?:^|[\s,#])(?:0x)?([0-9a-fA-F]+)\s*(?:<|$)", i["ops"])
            if t:
                targets.add(int(t.group(1), 16))
    for i in ins:
        ad, mn, ops = i["addr"], i["mnem"], i["ops"]
        if ad in targets and regs:
            regs.clear()
            put(ad, "branch target: register values tracked so far are forgotten (another path joins here)")
        # ---- movw / movt: the two halves of one 32-bit constant
        if mn == "movw":
            m = re.fullmatch(rf"({REG}),\s*#(0[xX][0-9a-fA-F]+|\d+)", ops)
            if m:
                reg, imm = m.group(1), int(m.group(2), 0)
                regs[reg] = {"value": imm, "how": f"movw #{imm:#x} at {ad:x} (low half only)", "lo": imm, "lo_addr": ad, "hi": None}
                put(ad, f"CONST {reg} = {imm:#x} (movw: low half; the 32-bit value is not established until a movt writes {reg})")
                continue
        if mn == "movt":
            m = re.fullmatch(rf"({REG}),\s*#(0[xX][0-9a-fA-F]+|\d+)", ops)
            if m:
                reg, imm = m.group(1), int(m.group(2), 0)
                prev = regs.get(reg)
                if prev and prev.get("lo") is not None and prev.get("hi") is None:
                    val = (imm << 16) | prev["lo"]
                    how = f"movw #{prev['lo']:#x} at {prev['lo_addr']:x} + movt #{imm:#x} at {ad:x}"
                    regs[reg] = {"value": val, "how": how}
                    entry = {"address": ad, "asm": i["asm"], "reg": reg, "value": val, "how": how, "kind": "movw/movt"}
                    constants.append(entry)
                    sys = classify(val)
                    txt = f"CONST32 {reg} = {val:#010x} ({how})"
                    if sys:
                        txt += f" -> {sys}"
                        entry["system"] = sys
                    put(ad, txt)
                else:
                    regs.pop(reg, None)
                    put(ad, f"CONST32 {reg}: movt #{imm:#x} with no earlier unmatched movw for {reg}: the 32-bit value is not established")
                continue
        # ---- PC-relative literal load
        m = re.fullmatch(rf"({REG}),\s*\[pc,\s*#(0[xX][0-9a-fA-F]+|-?\d+)\]", ops)
        if mn.startswith("ldr") and m:
            reg, imm = m.group(1), int(m.group(2), 0)
            lit = ((ad + 4) & ~3) + imm                      # Arm: address = Align(PC,4) + imm, PC = instruction address + 4
            anno = re.search(r"0[xX]?([0-9a-fA-F]{4,})\s*<", i["anno"])
            shown = int(anno.group(1), 16) if anno else None
            if shown is not None and shown != lit:
                put(ad, f"LITERAL {reg}: computed target {lit:#x} disagrees with the annotation {shown:#x} in the listing: not resolved")
                unresolved.append({"address": ad, "asm": i["asm"], "why": f"literal target: computed {lit:#x} != annotated {shown:#x}"})
                continue
            word, why, sec_name = read_word(lit)
            if word is None:
                put(ad, f"LITERAL {reg}: word at {lit:#x} not read from the image ({why}): not resolved")
                unresolved.append({"address": ad, "asm": i["asm"], "why": f"literal word at {lit:#x}: {why}"})
                continue
            how = (f"literal word at {lit:#x} in section {sec_name}, loaded by ldr [pc, #{imm:#x}]"
                   + ("" if shown is None else " (target printed by objdump)"))
            regs[reg] = {"value": word, "how": how, "section": sec_name}
            entry = {"address": ad, "asm": i["asm"], "reg": reg, "value": word, "how": how, "kind": "literal",
                     "literal_address": lit, "literal_section": sec_name}
            constants.append(entry)
            txt = f"LITERAL {reg} = {word:#010x} ({how})"
            sys = classify(word)
            if sys:
                txt += f" -> {sys}"
                entry["system"] = sys
            put(ad, txt)
            continue
        # ---- immediate move / register move
        m = re.fullmatch(rf"({REG}),\s*#(0[xX][0-9a-fA-F]+|-?\d+)", ops)
        if mn in MOV_MNEM and m:
            reg, imm = m.group(1), int(m.group(2), 0)
            regs[reg] = {"value": imm, "how": f"{mn} #{imm:#x} at {ad:x}"}
            put(ad, f"CONST {reg} = {imm:#x} ({mn})")
            continue
        m = re.fullmatch(rf"({REG}),\s*({REG})", ops)
        if mn in ("mov", "mov.w") and m:
            dst, src = m.group(1), m.group(2)
            if src in regs:
                regs[dst] = {"value": regs[src]["value"], "how": f"{mn} {src} at {ad:x}, {src} from {regs[src]['how']}"}
                put(ad, f"CONST {dst} = {regs[dst]['value']:#010x} (copy of {src}, {regs[src]['how']})")
            else:
                regs.pop(dst, None)
            continue
        # ---- constant register + immediate (constant arithmetic the compiler kept as one add)
        m = re.fullmatch(rf"({REG}),\s*({REG}),\s*#(0[xX][0-9a-fA-F]+|-?\d+)", ops)
        if mn in ("add", "add.w", "adds", "adds.w") and m and m.group(2) in regs:
            dst, src, imm = m.group(1), m.group(2), int(m.group(3), 0)
            val = (regs[src]["value"] + imm) & 0xFFFFFFFF
            how = f"{regs[src]['how']} + {imm:#x} ({mn} at {ad:x})"
            regs[dst] = {"value": val, "how": how}
            entry = {"address": ad, "asm": i["asm"], "reg": dst, "value": val, "how": how, "kind": "add"}
            constants.append(entry)
            txt = f"CONST {dst} = {val:#010x} ({how})"
            sys = classify(val)
            if sys:
                txt += f" -> {sys}"
                entry["system"] = sys
            put(ad, txt)
            continue
        # ---- memory access: name the address only if the base register holds a resolved constant and the offset is an immediate
        note, unres, e = address_note(i)
        if note:
            put(ad, note)
        if unres:
            unresolved.append(unres)
        if e:
            addresses.append(e)
        # ---- any other write to a register: the value is not established (done after the address note, whose base may be this register)
        for reg in re.findall(rf"\b({REG})\b", ops.split(",")[0] if ops else ""):
            forget(reg)
        if mn.startswith(("bl", "blx")) and not mn.startswith(("ble", "bls", "blt", "blo")):
            for reg in ("r0", "r1", "r2", "r3", "r12", "ip", "lr"):   # AAPCS: a call clobbers the caller-saved registers
                forget(reg)
        if mn.startswith(("pop", "ldm", "ldrd", "ldaexd", "ldrexd")):
            for reg in re.findall(rf"\b({REG})\b", ops.split("[")[0]):   # every register the load writes, not only the first
                forget(reg)
        wb = re.search(rf"\[({REG})[^\]]*\]!|\[({REG})\],|^({REG})!", ops)   # pre/post-index writeback changes the base
        if wb:
            forget(next(g for g in wb.groups() if g))
        # ---- MSR/MRS: system registers are register accesses, not addresses
        if mn in ("msr", "mrs"):
            name = ops.split(",")[0].strip() if mn == "msr" else ops.split(",")[-1].strip()
            if not re.fullmatch(rf"{REG}", name):
                sysregs.append({"address": ad, "asm": i["asm"], "register": name})
    return notes, constants, addresses, unresolved, sysregs


# ---------------------------------------------------------------- image bytes


class ImageBytes:
    """The loaded bytes of the image, read one section at a time with `objdump -s -j SECTION` (that objdump's -s ignores --start-address, so a section is dumped whole).

    Each section is dumped once and cached; the dump adds one source tag, so every printed word names the command that produced it. A section whose rows do not
    cover every byte of it is reported with the uncovered ranges: a hole in the dump is a blind spot, and the whole-image search has to say where it could not look.
    """

    def __init__(self, elf: Path, secs: dict, objdump: str, readelf: str, src: "Sources"):
        self.elf, self.secs, self.objdump, self.readelf, self.src = elf, secs, objdump, readelf, src
        self.cache: dict[str, dict] = {}
        self.tags: dict[str, str] = {}

    def section(self, name: str) -> dict:
        if name in self.cache:
            return self.cache[name]
        tag = self.src.add(self.elf, self.objdump, ["-s", "-j", name])
        self.tags[name] = tag
        sec = next((c for c in self.secs.values() if c["name"] == name and c["size"]), None)
        if not sec:
            d = {"blob": b"", "have": b"", "missing": [], "problems": [f"no allocated section {name} in the section headers"], "tag": tag}
            self.cache[name] = d
            return d
        size = sec["size"]
        blob, have = bytearray(size), bytearray(size)
        rows, problems = parse_hexdump(run([self.objdump, "-s", "-j", name, str(self.elf)]))
        for r_ad, data in sorted(rows.items()):
            off = r_ad - sec["address"]
            if off < 0 or off + len(data) > size:
                problems.append(f"row at {r_ad:x} lies outside {name} ({sec['address']:#x}+{size:#x})")
                continue
            blob[off:off + len(data)] = data
            have[off:off + len(data)] = b"\x01" * len(data)
        missing, start = [], None
        for i, b in enumerate(have):
            if b and start is not None:
                missing.append((sec["address"] + start, i - start))
                start = None
            elif not b and start is None:
                start = i
        if start is not None:
            missing.append((sec["address"] + start, size - start))
        d = {"blob": bytes(blob), "have": bytes(have), "missing": missing, "problems": problems, "tag": tag, "address": sec["address"]}
        self.cache[name] = d
        return d

    def read_word(self, ad: int):
        """The 32-bit word at `ad`, read out of the image: (value or None, why not / where it came from, section it was read from)."""
        sec = next((c for c in self.secs.values() if c["size"] and c["address"] <= ad < c["address"] + c["size"]), None)
        if not sec:
            return None, f"{ad:#x} is inside no section of {self.elf.name} (section headers read with {os.path.basename(self.readelf)} -S)", None
        name = sec["name"]
        d = self.section(name)
        off = ad - sec["address"]
        if off + 4 <= len(d["blob"]) and all(d["have"][off:off + 4]):
            return int.from_bytes(d["blob"][off:off + 4], "little"), f"word at {ad:#x} ({name}, {os.path.basename(self.objdump)} -s -j {name})", name
        why = f"no bytes for {ad:#x}..{ad + 3:#x} in {os.path.basename(self.objdump)} -s -j {name}"
        if d["missing"]:
            why += f" ({len(d['missing'])} range(s) of that section are not printed by it, first {d['missing'][0][0]:#x}+{d['missing'][0][1]:#x})"
        if d["problems"]:
            why += f"; {len(d['problems'])} row(s) of that dump could not be read unambiguously (first: {d['problems'][0]})"
        return None, why, name


# ---------------------------------------------------------------- whole-image search


def function_ranges(syms: list[dict], nm_all: dict[str, list[int]]) -> tuple[list[dict], dict]:
    """The function ranges the whole-image scan attributes instructions to, from the symbol table, plus what the cross-checks could not establish.

    A range needs a FUNC/IFUNC symbol with a non-zero size and a defined section: a size-0 symbol names an address but has no extent, so instructions cannot be
    put inside it. `nm -n` is a cross-check only, never a source of addresses (the addresses come from the symbol table, which is also what objdump labels from):
    it is applied where the name is printed once by both tables, and where it disagrees the symbol is still kept -- the scan is about addresses, which nm cannot
    contradict here -- but the count is printed, because the NAME of such a range is not established by two tables. The same applies to names printed more than
    once (two local `strlen`): the cross-check is unavailable, the range is not wrong, and dropping it would leave its instructions unnamed for nothing.
    """
    seen: dict[str, int] = {}
    for s in syms:
        if s["ndx"] != "UND":
            seen[s["name"]] = seen.get(s["name"], 0) + 1
    funcs, notes = [], {"size 0 (names an address, has no extent, so no range)": 0, "undefined section": 0,
                        "printed more than once by nm or the symbol table, so nm cannot cross-check its address": 0,
                        "nm places that name at another address, so the name is not cross-checked": 0}
    for s in syms:
        if s["type"] not in ("FUNC", "IFUNC"):
            continue
        if s["ndx"] == "UND":
            notes["undefined section"] += 1
            continue
        if s["size"] == 0:
            notes["size 0 (names an address, has no extent, so no range)"] += 1
            continue
        ad = s["value"] & ~1                                       # linker symbol values carry the Thumb bit
        nmv = nm_all.get(s["name"])
        if nmv and (len(nmv) > 1 or seen.get(s["name"], 0) > 1):
            notes["printed more than once by nm or the symbol table, so nm cannot cross-check its address"] += 1
        elif nmv and (nmv[0] & ~1) != ad:
            notes["nm places that name at another address, so the name is not cross-checked"] += 1
        funcs.append({"name": s["name"], "addr": ad, "end": ad + s["size"], "size": s["size"], "section": s["ndx"]})
    funcs.sort(key=lambda f: (f["addr"], f["end"]))
    return funcs, notes


def attribute_func(funcs: list[dict], starts: list[int], maxend: list[int], ad: int):
    """The function range containing `ad` whose start is closest below it (in the usual case, the innermost one), or None.

    Walks back from the last symbol that starts at or below `ad`, and stops as soon as no earlier symbol can reach `ad` (maxend is the running maximum of the
    range ends), so it stays O(log n) even where the table has gaps and size-0 aliases."""
    k = bisect.bisect_right(starts, ad) - 1
    while k >= 0:
        if funcs[k]["addr"] <= ad < funcs[k]["end"]:
            return funcs[k]
        if ad >= maxend[k]:
            return None
        k -= 1
    return None


def data_sections(secs: dict) -> tuple[list[dict], list[str], list[str]]:
    """(the sections whose bytes are in the image and can therefore hold a pointer, the allocated NOBITS names, the allocated names of no searchable type).

    Only SHF_ALLOC sections are memory at run time; of those, only the types that carry bytes in the file (PROGBITS) have contents to search -- .bss, .noinit and
    friends are NOBITS: their bytes exist at run time but not in the image, so no constant can be found there. Symbol/string tables and the like describe the
    file, not memory: searching them for a run address would invent hits, so they are named as skipped, not searched.
    """
    with_bytes, nobits, other = [], [], []
    for i in sorted(secs):
        c = dict(secs[i])
        if not c["name"] or "A" not in c["flags"] or c["size"] == 0:
            continue
        c["index"] = i
        if c["type"] == "NOBITS":
            nobits.append(c["name"])
        elif c["type"] == "PROGBITS":
            with_bytes.append(c)
        else:
            other.append(f"{c['name']} ({c['type']})")
    return with_bytes, nobits, other


def find_data_word(reader: ImageBytes, syms: list[dict], secs: dict, target: int) -> dict:
    """Every word-aligned 4-byte little-endian occurrence of `target` in the loaded bytes of the image, each with the section and the symbol it sits in."""
    with_bytes, nobits, other = data_sections(secs)
    syms_by_sec: dict[int, list[dict]] = {}
    for s in syms:
        # SECTION and FILE symbols name the container, not an object, and Arm mapping symbols ($a/$d/$x) mark instruction/data encoding: attributing a word to
        # one of those would restate the section name or print noise where a real symbol name is expected
        if s["ndx"].isdigit() and int(s["ndx"]) in secs and s["type"] not in ("SECTION", "FILE") and not s["name"].startswith("$"):
            syms_by_sec.setdefault(int(s["ndx"]), []).append(
                {"value": s["value"] & ~1, "size": s["size"], "name": s["name"], "type": s["type"]})
    for v in syms_by_sec.values():
        v.sort(key=lambda s: (s["value"], s["size"]))
    hits, scanned, uncovered, problems, total = [], [], [], [], 0
    for c in with_bytes:
        d = reader.section(c["name"])
        read = sum(1 for b in d["have"] if b)
        scanned.append({"index": c["index"], "name": c["name"], "address": c["address"], "size": c["size"],
                        "flags": c["flags"], "bytes_read": read, "tag": d["tag"], "missing": d["missing"]})
        total += read
        uncovered += d["missing"]
        problems += d["problems"]
        blob = d["blob"]
        start = (-c["address"]) % 4                                 # word-aligned absolute addresses only
        for off in range(start, len(blob) - 3, 4):
            if not all(d["have"][off:off + 4]):
                continue
            if int.from_bytes(blob[off:off + 4], "little") == target:
                h = {"address": c["address"] + off, "section": c["name"], "section_flags": c["flags"],
                     "executable": "X" in c["flags"], "tag": d["tag"]}
                h.update(symbol_in(syms_by_sec.get(c["index"], []), h["address"]))
                hits.append(h)
    return {"hits": hits, "scanned": scanned, "nobits": nobits, "other": other, "uncovered": uncovered,
            "problems": problems, "bytes": total}

def symbol_in(cands: list[dict], ad: int) -> dict:
    """How a data word is attributed to a symbol: the entry whose range covers it, else the nearest one below it in the same section (labelled as a lead, not a fact)."""
    covering = [s for s in cands if s["size"] and s["value"] <= ad < s["value"] + s["size"]]
    if covering:
        s = min(covering, key=lambda s: s["size"])
        return {"symbol": s["name"], "symbol_at": s["value"], "symbol_size": s["size"], "offset": ad - s["value"], "symbol_how": "symbol range covers"}
    below = [s for s in cands if s["value"] <= ad]
    if below:
        s = max(below, key=lambda s: s["value"])
        return {"symbol": s["name"], "symbol_at": s["value"], "symbol_size": s["size"], "offset": ad - s["value"],
                "symbol_how": "nearest object symbol below (no symbol range covers this word)"}
    return {"symbol": None, "symbol_how": "no object symbol in that section starts at or below this word"}


# ---------------------------------------------------------------- whole-image mode


def scan_code(ins: list[dict], funcs: list[dict], target: int, read_word) -> dict:
    """Run the single-function resolution in every function of the whole-image listing and collect the hits for `target`.

    Register state is tracked per function range, never across one: a value a function leaves in r0 says nothing about the next function, and carrying it over
    would attribute addresses the code does not contain. A hit is an instruction whose RESOLVED CONSTANT equals the target (`movw`/`movt`, literal load,
    constant + immediate) or whose RESOLVED LOAD/STORE ADDRESS equals it (resolved base + immediate offset), so 0xE000ED00 + #8 is a hit for 0xE000ED08.
    Instructions no function range covers are still scanned, under a name saying so.
    """
    starts = [f["addr"] for f in funcs]
    maxend, best = [], 0
    for f in funcs:
        best = max(best, f["end"])
        maxend.append(best)
    groups: dict[tuple, list] = {}
    unattributed = 0
    for i in ins:
        f = attribute_func(funcs, starts, maxend, i["addr"])
        key = (f["addr"], f["name"]) if f else (None, "<not covered by a function symbol: objdump prints it under "
                                                 + (i["symbol"] or "no symbol") + ">")
        if not f:
            unattributed += 1
        groups.setdefault(key, []).append(i)
    code_hits, unresolved, label_pairs = [], [], {}
    for key, group in sorted(groups.items(), key=lambda kv: kv[1][0]["addr"]):
        name = key[1]
        notes, constants, addresses, unres, sysregs = resolve(group, read_word)
        unresolved += unres
        for c in constants:
            if c["value"] == target:
                code_hits.append({"function": name, "function_at": key[0], "address": c["address"], "asm": c["asm"],
                                  "type": f"constant in {c.get('reg', '?')}", "built": c["kind"], "how": c["how"],
                                  "value": c["value"]})
        for x in addresses:
            if x["addr"] == target:
                code_hits.append({"function": name, "function_at": key[0], "address": x["address"], "asm": x["asm"],
                                  "type": f"{mem_kind(x['asm'].split()[0])} address", "built": "resolved base register + immediate offset",
                                  "how": x["how"], "value": x["addr"]})
        for i in group:
            if key[0] is not None and i["symbol"] and i["symbol"] != name:
                p = f"objdump label {i['symbol']} inside the range of {name}"
                label_pairs[p] = label_pairs.get(p, 0) + 1
    code_hits.sort(key=lambda h: h["address"])
    return {"hits": code_hits, "unresolved": unresolved, "groups": len(groups), "unattributed": unattributed,
            "label_pairs": label_pairs}


def mode_find_address(a, elf, out_given, secs, syms, nm_text, sec_tag, sym_tag, nm_tag,
                      readelf, objdump, nm, src, target) -> int:
    """`--find-address ADDR`: the whole image scanned once for one address, code and data, and only the findings printed.

    The point is that the answer comes from the tool, not from `tiarmobjdump -d > file` plus a hand-written count: one `-d` of the image, split into functions by
    the symbol table, the same resolution as the single-function mode in every function, plus a word search of the loaded bytes. What the tool could not resolve is
    counted and named on the scope line, because that is exactly where a hit can still sit. Zero hits is a normal answer, not a failure: exit 0.
    """
    t0 = time.perf_counter()
    reader = ImageBytes(elf, secs, objdump, readelf, src)
    dis_tag = src.add(elf, objdump, ["-d", M33_MATTR])
    all_ins, unparsed = parse_disasm(run([objdump, "-d", M33_MATTR, str(elf)]), allow_unknown=True)
    if unparsed:
        print(f"func_disasm: {len(unparsed)} line(s) of {os.path.basename(objdump)} -d are not in the instruction line shape it prints "
              f"(byte column or mnemonic not recognised) -- refusing to scan a listing it cannot read:\n" +
              "\n".join(f"  {u}" for u in unparsed[:10]), file=sys.stderr)
        return 2
    funcs, fn_notes = function_ranges(syms, parse_nm_all(nm_text))
    code = [i for i in all_ins if i["kind"] == "code"]
    pool = [i for i in all_ins if i["kind"] == "data"]
    undec = [i for i in all_ins if i["kind"] == "unknown"]
    if not code:
        print(f"func_disasm: {os.path.basename(objdump)} -d decoded no instruction in {elf.name}: nothing was scanned", file=sys.stderr)
        return 2
    scan = scan_code(code, funcs, target, reader.read_word)
    data = find_data_word(reader, syms, secs, target)
    elapsed = time.perf_counter() - t0
    tname = classify(target) or "not one of the system addresses this tool names"
    data_tags = list(dict.fromkeys(s["tag"] for s in data["scanned"]))
    sec_list = ", ".join(f"{s['name']}[{s['tag']}]({s['flags'] or '-'}, {s['bytes_read']:#x} of {s['size']:#x} bytes read)"
                         for s in data["scanned"])
    words = data["bytes"] // 4
    n_unres = len(scan["unresolved"])
    blind = (f"the {n_unres} address computation(s) reported as not resolved and the {len(undec)} line(s) {os.path.basename(objdump)} printed as <unknown> "
             f"were NOT read: a hit can hide in either"
             if n_unres or undec else
             f"every memory access in those instructions had its address established and no line was printed as <unknown>, so nothing was skipped; "
             f"a hit can still hide in an address the image holds in no instruction and no word")
    scope = (f"scope: an instruction counts as a hit only where the value was resolved -- movw/movt pairs, PC-relative literal loads, `add` of a resolved "
             f"register with an immediate, and a load/store through a resolved base with an immediate offset. A constant built by other arithmetic at run time "
             f"(loop counters, register offsets such as [r0, r3, lsl #2]) is not seen, MSR/MRS system registers are not addresses, and a data word is found only "
             f"at a word-aligned address in a section the image carries bytes for (a NOBITS section such as .bss holds none). {blind} [{dis_tag}]")
    res = {"mode": "find-address", "out": str(elf), "out_given": out_given, "target": target, "target_name": tname,
           "function_ranges": len(funcs), "function_range_notes": fn_notes, "functions_scanned": scan["groups"],
           "instructions_scanned": len(code), "pooled_data_lines": len(pool), "undecoded_lines": len(undec),
           "unattributed_instructions": scan["unattributed"], "objdump_label_pairs": scan["label_pairs"],
           "code_hits": scan["hits"], "data_hits": data["hits"],
           "data_sections": [{k: v for k, v in s.items() if k != "missing"} | {"missing": [list(m) for m in s["missing"]]}
                             for s in data["scanned"]],
           "data_sections_nobits": data["nobits"], "data_sections_skipped": data["other"],
           "data_bytes_scanned": data["bytes"], "data_uncovered": [list(u) for u in data["uncovered"]],
           "data_row_problems": data["problems"], "unresolved": scan["unresolved"], "unresolved_count": n_unres,
           "wall_seconds": round(elapsed, 3), "sources": src.list, "scope": scope}
    if a.json:
        print(json.dumps(res, indent=1))
        return 0
    for srec in src.list:
        print(f"# {srec['tag']} = {srec['out']}  via  {srec['cmd']}")
    if out_given:
        print(f"# image = {elf} (this run was told which image to read: --out {out_given})")
    print(f"whole-image search of {elf.name} for the address {target:#010x} = {tname} [{sec_tag}] [{sym_tag}]")
    note_txt = ", ".join(f"{v} {k}" for k, v in fn_notes.items() if v) or "every FUNC symbol with a size gave a range"
    print(f"functions: {len(funcs)} function-symbol ranges from the symbol table attributed the listing ({scan['groups']} of them received at least one "
          f"instruction); {note_txt}; instructions outside every range, still scanned: {scan['unattributed']} [{sym_tag}] [{nm_tag}] [{dis_tag}]")
    if scan["label_pairs"]:
        n = sum(scan["label_pairs"].values())
        print(f"note: {n} instruction(s) fall in a symbol-table range whose name is not the label {os.path.basename(objdump)} -d printed above them "
              f"(that tool labels a block by the symbol at its start, which can be a size-0 symbol with no range); the range names them. "
              f"{len(scan['label_pairs'])} distinct pairs, first: "
              + "; ".join(f"{k} ({v} instruction(s))" for k, v in list(scan["label_pairs"].items())[:3]) + f" [{dis_tag}]")
    print(f"code: {len(code)} decoded instructions scanned in one {os.path.basename(objdump)} -d of the whole image"
          + (f", plus {len(pool)} pooled .word line(s) (data inside a function range, searched with the section bytes below)" if pool else "")
          + (f"; {len(undec)} line(s) printed as <unknown> were NOT decoded, so their operands were not seen" if undec else "") + f" [{dis_tag}]")
    print(f"data: {len(data['scanned'])} allocated sections with bytes in the image searched for the 4-byte little-endian word {target:#010x} at word-aligned "
          f"addresses ({data['bytes']:#x} bytes read = {words:#x} words); {sec_list} [{sec_tag}] " + " ".join(f"[{t}]" for t in data_tags))
    if data["nobits"]:
        print(f"data not searchable (NOBITS: bytes exist at run time, not in the image): {', '.join(data['nobits'])} [{sec_tag}]")
    if data["other"]:
        print(f"allocated but not searched (not PROGBITS: they describe the file, not memory): {', '.join(data['other'])} [{sec_tag}]")
    if data["uncovered"]:
        print(f"note: {len(data['uncovered'])} byte range(s) of the searched sections are not printed by {os.path.basename(objdump)} -s and were NOT searched: "
              + ", ".join(f"{ad:#x}+{n:#x}" for ad, n in data["uncovered"][:10]) + f" {' '.join('[' + t + ']' for t in data_tags)}")
    if data["problems"]:
        print(f"note: {len(data['problems'])} row(s) of those dumps could not be read unambiguously (first: {data['problems'][0]}) "
              f"{' '.join('[' + t + ']' for t in data_tags)}")
    print("")
    if scan["hits"]:
        print(f"code hits: {len(scan['hits'])} [{dis_tag}]")
        for h in scan["hits"]:
            extra = [t for name, t in reader.tags.items() if t != dis_tag and (f"section {name}" in h["how"] or f"({name}, " in h["how"])]
            print(f"  {h['function']} {h['address']:x}: {h['asm']}   <- HIT {h['value']:#010x} as a {h['type']} "
                  f"({h['built']}: {h['how']})" + "".join(f" [{t}]" for t in [dis_tag] + extra))
    if data["hits"]:
        print(f"data hits: {len(data['hits'])} " + " ".join(f"[{t}]" for t in dict.fromkeys(h["tag"] for h in data["hits"])))
        for h in data["hits"]:
            sy = (f", symbol {h['symbol']} at {h['symbol_at']:#x} + {h['offset']:#x} ({h['symbol_how']})"
                  if h.get("symbol") else f", {h['symbol_how']}")
            print(f"  {h['address']:x}: word {target:#010x} in section {h['section']} ({'executable' if h['executable'] else 'data'}, "
                  f"{h['section_flags'] or 'no flags'}){sy} [{h['tag']}]")
    if not scan["hits"] and not data["hits"]:
        print(f"no occurrence of {target:#010x} ({tname}) in this image: none of the {len(code)} decoded instructions in {scan['groups']} functions resolves "
              f"that constant or that load/store address, and none of the {words:#x} words in {data['bytes']:#x} loaded bytes holds it -- while "
              f"{n_unres} address computation(s) were not resolved and {len(undec)} line(s) were not decoded, where a hit can hide [{dis_tag}] "
              + " ".join(f"[{t}]" for t in data_tags))
    print("")
    if scan["unresolved"]:
        kinds = {"a base register holding no resolved constant": 0, "a register offset term (the offset is a run-time value)": 0, "another reason": 0}
        for u in scan["unresolved"]:
            if "holds no resolved constant" in u["why"]:
                kinds["a base register holding no resolved constant"] += 1
            elif "register offset term" in u["why"]:
                kinds["a register offset term (the offset is a run-time value)"] += 1
            else:
                kinds["another reason"] += 1
        print(f"address computations that are NOT constants: {n_unres} ({', '.join(f'{v} by {k}' for k, v in kinds.items() if v)}) "
              f"-- a hit for {target:#010x} can be built by one of these"
              + (", so the zero result above says only that nothing resolvable holds it" if not scan["hits"] and not data["hits"] else "")
              + f". First 10 listed, all of them are in the --json output: [{dis_tag}]")
        for u in scan["unresolved"][:10]:
            print(f"  {u['address']:x}: {u['asm']}  <- {u['why']} [{dis_tag}]")
        if n_unres > 10:
            print(f"  ... {n_unres - 10} more counted, not printed [{dis_tag}]")
        print("")
    print(scope)
    print(f"scan took {elapsed:.2f} s wall: one {os.path.basename(objdump)} -d of the image, {len(data['scanned'])} {os.path.basename(objdump)} -s section "
          f"dumps, {os.path.basename(readelf)} -S, {os.path.basename(readelf)} -s -W, {os.path.basename(nm)} -n [{dis_tag}]")
    return 0


# ---------------------------------------------------------------- main


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="func_disasm.py",
                                description="disassembly of ONE function of the linked image (constants resolved), "
                                            "or a whole-image search for one address with --find-address")
    p.add_argument("project"); p.add_argument("--build", required=True)
    p.add_argument("func", nargs="?", help="the function to disassemble; omit it with --find-address")
    p.add_argument("--find-address", metavar="ADDR",
                   help="scan the WHOLE image instead of one function: report every instruction whose resolved constant or resolved "
                        "load/store address equals ADDR (movw/movt, literal load, base + #offset), and every word-aligned 4-byte "
                        "little-endian word equal to ADDR in the loaded sections. Takes a number (0x... or decimal); FUNC must be omitted")
    p.add_argument("--out", metavar="FILE", help="the linked image to read: a file inside PROJECT/B "
                                                "(default: the only *.out in PROJECT/B); a relative name is taken "
                                                "relative to PROJECT/B")
    p.add_argument("--json", action="store_true")
    # parse_intermixed_args, not parse_args: `PROJECT --build B FUNC` puts an optional positional after an option, which plain parse_args only accepts on
    # Python 3.12+; this parses the same on every version the script can run on.
    a = p.parse_intermixed_args(sys.argv[1:] if argv is None else argv)
    target = None
    if a.find_address is not None:
        if a.func:
            print("func_disasm: --find-address scans the whole image, so FUNC must not be given with it "
                  f"(got FUNC {a.func!r} and --find-address {a.find_address!r})", file=sys.stderr)
            return 2
        try:
            target = int(a.find_address, 0)
        except ValueError:
            print(f"func_disasm: --find-address is not a number: {a.find_address!r} (use 0xE000ED08 or a decimal value)", file=sys.stderr)
            return 2
        if not 0 <= target <= 0xFFFFFFFF:
            print(f"func_disasm: --find-address {a.find_address} is not a 32-bit address", file=sys.stderr)
            return 2
    elif not a.func:
        print("func_disasm: give FUNC (one function) or --find-address ADDR (the whole image)", file=sys.stderr)
        return 2
    project = Path(a.project).expanduser().resolve()
    bdir = project / a.build
    out_given = None
    if a.out:
        # --out chooses the image, but it still has to be this build's: a file inside PROJECT/B, so the
        # address/section facts cannot be read out of an unrelated or stale image elsewhere on disk.
        given = Path(a.out).expanduser()
        elf = (given if given.is_absolute() else bdir / given).resolve()
        if not elf.is_file():
            print(f"func_disasm: --out is not a file: {elf}", file=sys.stderr)
            return 2
        if not elf.is_relative_to(bdir.resolve()):
            print(f"func_disasm: --out must be a file inside {bdir} (the build folder this run reads), got {elf}",
                  file=sys.stderr)
            return 2
        out_given = a.out
    else:
        outs = sorted(bdir.glob("*.out"))
        if not outs:
            print(f"func_disasm: no linked image: no *.out in {bdir} "
                  f"(pass --out FILE with an image inside {bdir})", file=sys.stderr)
            return 2
        if len(outs) > 1:
            print("func_disasm: the build folder holds {} linked images, need exactly one -- pick one with --out:\n"
                  .format(len(outs)) + "\n".join(f"  {o}" for o in outs) +
                  f"\nfor example: --out {outs[0]}", file=sys.stderr)
            return 2
        elf = outs[0]
    readelf, objdump, nm = tool("tiarmreadelf"), tool("tiarmobjdump"), tool("tiarmnm")
    missing = [n for n, t in (("tiarmreadelf", readelf), ("tiarmobjdump", objdump), ("tiarmnm", nm)) if not t]
    if missing:
        print(f"func_disasm: not found: {', '.join(missing)} (TI Arm LLVM; set FUNC_DISASM_TOOLS to the bin directory)", file=sys.stderr)
        return 2
    src = Sources()

    check_core(readelf, elf)
    sec_tag = src.add(elf, readelf, ["-S", "-W"])
    secs = parse_sections(run([readelf, "-S", "-W", str(elf)]))
    sym_tag = src.add(elf, readelf, ["-s", "-W"])
    syms = parse_symbols(run([readelf, "-s", "-W", str(elf)]))
    nm_tag = src.add(elf, nm, ["-n"])
    nm_text = run([nm, "-n", str(elf)])
    nmv = parse_nm(nm_text)
    if target is not None:
        return mode_find_address(a, elf, out_given, secs, syms, nm_text, sec_tag, sym_tag, nm_tag,
                                 readelf, objdump, nm, src, target)
    try:
        cands, how = find_symbol(syms, a.func)
    except ValueError as e:
        print(f"func_disasm: {e}", file=sys.stderr)
        return 2
    s = cands[0]
    addr = s["value"] & ~1                                    # linker symbol values carry the Thumb bit
    if s["size"] == 0:
        print(f"func_disasm: {s['name']} has size 0 in the symbol table ({elf.name}): no range to disassemble", file=sys.stderr)
        return 2
    if s["ndx"].isdigit() and int(s["ndx"]) in secs:
        sec = secs[int(s["ndx"])]
        sec_name, sec_addr, sec_size = sec["name"], sec["address"], sec["size"]
    else:
        sec_name, sec_addr, sec_size = s["ndx"], None, None
    nm_addr = nmv.get(s["name"])
    if nm_addr is not None and (nm_addr & ~1) != addr:
        print(f"func_disasm: symbol table says {s['name']} = {s['value']:#x}, {nm} says {nm_addr:#x}: refusing to pick one", file=sys.stderr)
        return 2
    if sec_addr is not None and not (sec_addr <= addr and addr + s["size"] <= sec_addr + sec_size):
        print(f"func_disasm: {s['name']} at {addr:#x} size {s['size']:#x} is outside section {sec_name} "
              f"({sec_addr:#x}+{sec_size:#x}) of {elf.name}: the symbol table and section headers disagree", file=sys.stderr)
        return 2

    dis_tag = src.add(elf, objdump, ["-d", M33_MATTR, f"--start-address=0x{addr:x}", f"--stop-address=0x{addr + s['size']:x}"])
    all_ins, unparsed = parse_disasm(run([objdump, "-d", M33_MATTR, f"--start-address=0x{addr:x}", f"--stop-address=0x{addr + s['size']:x}", str(elf)]))
    if unparsed:
        print(f"func_disasm: {len(unparsed)} line(s) of {os.path.basename(objdump)} -d are not in the instruction line shape it prints "
              f"(byte column or mnemonic not recognised) -- refusing to print a partial listing:\n" +
              "\n".join(f"  {u}" for u in unparsed[:10]), file=sys.stderr)
        return 2
    ins = [i for i in all_ins if addr <= i["addr"] < addr + s["size"]]
    code = [i for i in ins if i["kind"] == "code"]
    pool = [i for i in ins if i["kind"] == "data"]
    if not code:
        print(f"func_disasm: objdump printed no instruction in {addr:#x}..{addr + s['size']:#x} of {elf.name}", file=sys.stderr)
        return 2
    if code[0]["addr"] != addr:
        print(f"func_disasm: objdump starts at {code[0]['addr']:#x}, not the symbol address {addr:#x} of {s['name']}", file=sys.stderr)
        return 2
    end = max(i["addr"] + i["n"] for i in ins)
    listed = {i["symbol"] for i in ins if i["symbol"]}

    # literal words: read them out of the image with objdump -s of the containing section
    reader = ImageBytes(elf, secs, objdump, readelf, src)
    read_word, dump_tag = reader.read_word, reader.tags

    notes, constants, addresses, unresolved, sysregs = resolve(code, read_word)
    sys_const = [c for c in constants if c.get("system")]
    sys_addr = [x for x in addresses if x.get("system")]
    seen, sys_lines = set(), []
    for e in sys_const + sys_addr:
        v = e.get("value", e.get("addr"))
        key = (v, e["address"])
        if key in seen:
            continue
        seen.add(key)
        sys_lines.append({"value": v, "name": e["system"].split(" at ")[0],
                          "text": f"{v:#010x} {e['system']}: {e['how']} (at {e['address']:x}: {e['asm']})",
                          "tags": [t for name, t in dump_tag.items() if name and (f"section {name}" in e["how"] or f"({name}, " in e["how"])]})

    covered = end - addr
    res = {"out": str(elf), "out_given": out_given, "func": s["name"], "matched": how, "symbol_value": s["value"], "address": addr, "size": s["size"],
           "section": sec_name, "type": s["type"], "bind": s["bind"], "nm_value": nm_addr,
           "disassembled_instructions": len(code), "pooled_data_lines": len(pool), "bytes_covered": covered,
           "listed_symbols": sorted(listed),
           "sources": src.list, "instructions": [dict(i, notes=notes.get(i["addr"], [])) for i in ins],
           "unparsed_listing_lines": unparsed,
           "constants": constants, "addresses": addresses, "unresolved": unresolved, "sysregs": sysregs,
           "system_addresses": sys_lines}
    if a.json:
        print(json.dumps(res, indent=1))
        return 0

    for srec in src.list:
        print(f"# {srec['tag']} = {srec['out']}  via  {srec['cmd']}")
    if out_given:
        print(f"# image = {elf} (this run was told which image to read: --out {out_given})")
    sec_txt = (f"section {sec_name} at {sec_addr:#x}, {sec_size:#x} bytes (readelf -S), which contains the symbol range"
               if sec_addr is not None else f"section index {sec_name} (not resolved to a section header)")
    print(f"function {s['name']} ({s['type']} {s['bind']}, matched by {how}): symbol value {s['value']:#x} "
          f"-> address {addr:#x} (Thumb bit cleared), size {s['size']:#x}, {sec_txt} [{sym_tag}] [{sec_tag}]")
    if nm_addr is None:
        print(f"cross-check: {os.path.basename(nm)} -n does not list {s['name']} (or lists it more than once): address from the symbol table only [{nm_tag}]")
    else:
        print(f"cross-check: {os.path.basename(nm)} -n gives {nm_addr:#x} for {s['name']} [{nm_tag}]")
    print(f"objdump -d emitted {len(code)} instructions" + (f" and {len(pool)} pooled-data line(s) (.word: literal pool inside this range)" if pool else "")
          + f" covering {covered:#x} of {s['size']:#x} bytes "
          f"(range {addr:#x}..{end:#x}); listed under: {', '.join(sorted(listed))} [{dis_tag}]")
    if covered < s["size"]:
        print(f"note: {s['size'] - covered:#x} byte(s) at the end of the symbol are not decoded by objdump (padding or data) [{dis_tag}]")
    print("")
    for i in ins:
        note = notes.get(i["addr"], [])
        line = i["line"] + (f"   ; {' | '.join(note)}" if note else "")
        txt = " ".join(note)
        tags = [dis_tag]                                                      # the listing line itself comes from objdump -d ...
        tags += [t for name, t in dump_tag.items() if t != dis_tag and (f"section {name}" in txt or f"({name}, " in txt)]   # ... and any quoted word from objdump -s
        print(f"{line} {' '.join('[' + t + ']' for t in dict.fromkeys(tags))}")
    print("")
    if unresolved:
        print(f"address computations that are NOT constants ({len(unresolved)}): [{dis_tag}]")
        for u in unresolved:
            print(f"  {u['address']:x}: {u['asm']}  <- {u['why']} [{dis_tag}]")
        print("")
    if sysregs:
        print(f"system registers written/read through MSR/MRS (register accesses, not memory addresses, not counted below): [{dis_tag}]")
        for x in sysregs:
            print(f"  {x['address']:x}: {x['asm']}  (register {x['register']}) [{dis_tag}]")
        print("")
    print(f"constants resolved: {len(constants)} (movw/movt pairs, literal loads, constant+immediate), "
          f"addresses computed from a resolved base: {len(addresses)} [{dis_tag}]")
    if sys_lines:
        print(f"how each of those values was built: [{dis_tag}]")
        for l in sys_lines:
            print(f"  {l['text']} {' '.join('[' + t + ']' for t in dict.fromkeys([dis_tag] + l['tags']))}")
    # one entry per distinct address the function addresses: the same register reached from two instructions is one fact
    summary = ("addresses these system registers: " + " | ".join(dict.fromkeys(
        f"{l['value']:#010x} {l['name']}" for l in sys_lines))) if sys_lines \
        else "no system-register address"
    print(f"{summary} [{dis_tag}]")
    print(f"scope: a constant is only resolved from movw/movt pairs, PC-relative literal loads and `add` of a resolved register with an immediate; "
          f"a constant built by other arithmetic at run time (loop counters, register offsets such as [r0, r3, lsl #2]) is not seen, "
          f"and MSR/MRS system registers are not addresses [{dis_tag}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
