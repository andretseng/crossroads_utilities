#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""image_data.py ELF [--json] [--strings] [--at ADDR] [--section NAME] : the initial bytes of every data object of a linked Cortex-M33 image, and its .rodata strings (2026-12-08).

Why: when a linked `.out` is being reconstructed, two questions come up for every global -- *what are this object's initial bytes* and *what string does this
literal address point at* -- and people answer them with throw-away scripts over `objdump -s` output. In a TI Arm Clang image the answer is not in the file bytes:
the linker emits a **copy table**, `.data` and `.bss` are NOBITS (no bytes in the file at all), and the values are produced at boot by `__TI_decompress_lzss`,
`__TI_decompress_none` or `__TI_zero_init*`. This tool decodes that table and prints, per OBJECT symbol, the bytes the program actually starts with.

Read from the image itself (no source, no map needed):
  1. `tiarmreadelf -A ELF` -> `TagName: CPU_arch`; anything but `ARM v8-M Mainline` is refused (exit 2) -- the toolchain/copy-table format is family-specific.
  2. `tiarmreadelf -S -W ELF` -> sections (name, type, address, size, flags); `tiarmreadelf -s -W ELF` -> symbols (value, size, type, section index).
  3. `tiarmobjdump -s ELF` -> the bytes of every section the file carries; rows are attributed to the `Contents of section NAME:` header above them, and only
     ALLOCATED sections are accepted (a debug section's rows restart at address 0 and would collide with real addresses).
  4. the handler copy table `__TI_CINIT_Base .. __TI_CINIT_Limit`: records of two words (hdr, run address), stride 8 -- the shape the image's own
     `__TI_auto_init_nopinit` walks (`ldrd r0, r1, [r5], #8`). The byte at `hdr` is an index into `__TI_Handler_Table_Base .. +Limit` (stride 4);
     the handler is named by the symbol at that address. Handled with hdr+1 = the handler's first argument and the run address its second, exactly as
     `copy_in` / `__TI_auto_init_nopinit` call them (`ldrb r0, [r1], #1; ldr r2,[r7,r0,lsl #2]; mov r0,r1; mov r1,r3; blx r2`).
  5. the binit table at `__TI_table_binit` (a.u16 count at +2, 12-byte entries at +4, the shape `copy_in` walks: `ldrh r0,[r4,#2]`, `ldrd r3,r2,[r5]`,
     `ldr r1,[r5,#-4]`, stride 0xc): an entry whose third word is non-zero is a raw copy (src, dst, length); a zero third word dispatches through the
     handler table like item 4. Applied before the handler records, because `__TI_auto_init_nopinit` calls `copy_in` before its own loop.
  6. initial bytes per OBJECT symbol (size > 0) in an allocated section: the decoded copy-table bytes for a NOBITS run section (.data/.bss), the file bytes
     otherwise; .bss/zero_init is zero-filled. `--strings` lists the NUL-terminated printable strings of the read-only allocated sections with their
     addresses; `--at ADDR` prints the string at one address, or its bytes plus the symbol containing it (for `ldr rX, =0x...` literals into .rodata).

Handlers this tool decodes (anything else stops with exit 2 and names the handler -- no guessing about a format it has not verified):
  __TI_decompress_lzss   LZSS stream at hdr+1, self-terminating. Transcribed from the handler's own instructions: control byte reloaded every 8 bits,
                         bit0=1 -> one literal byte; bit0=0 -> token (b1,b2) with length=(b2&0xf)+3 and offset=(b1<<4)|(b2>>4); offset 0xfff ends the
                         stream; length 0x12 -> extended: signed byte b3 at p+2, if b3 >= 0 length = b3+0x12 (3 bytes consumed) else
                         length = ((b3&0x7f)|(b4<<7))+0x12 with b4 at p+3 (4 bytes consumed); the copy reads dest[len(dest)-offset-1] and repeats per
                         byte, so an overlapping reference replicates one byte.
  __TI_decompress_none   u32 length at hdr+4, raw bytes at hdr+8  (`ldr.w r2,[r0,#3]`, `adds r1,r0,#7`, memcpy).
  __TI_zero_init*        u32 length at hdr+4, destination zero-filled (`ldr.w r0,[r0,#3]`, `strb r2,[r1],#1`).

CHECKS, each fatal with exit 2 (a wrong byte is worse than no byte): the decoded length of each record fits its run section; the records that cover a
section's start sum to that section's size; a handler index outside the handler table; a run address inside no allocated section; a back-reference that reads
before the start of the destination; an objdump row that is not in the shape objdump prints; an address that is written by two different sections' rows.

Scope: bytes as the image INITIALIZES them -- what a copy table produces at boot, before any code runs. It is not what a running program holds, and it is not
what a `.noinit`/`.persistent` object holds (those get no record at all, and are printed as "no bytes"). Sections the file carries no bytes for (NOBITS, and no
record covers them) are reported per object as unknown, never as zero. Every printed line ends with a source tag [S1], [S2]... defined in the header: the image
path and the exact command that produced it.
Standard library only. Exit: 0 ok; 2 not Cortex-M33, tools missing, not an ELF, no such symbol/section/address, unknown handler, any check above failing."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from func_disasm import parse_hexdump, parse_sections, parse_symbols   # one set of readelf/objdump parsers, no fork

SELF = Path(__file__).name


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


def die(msg: str) -> None:
    print(f"{SELF}: {msg}", file=sys.stderr)
    sys.exit(2)


def run(cmd) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=300)
    if p.returncode != 0:      # a failed tool must not look like an empty dump
        die(f"{' '.join(map(str, cmd))} failed (exit {p.returncode}): {p.stderr.strip()[:400]}")
    return p.stdout


def check_core(readelf: str, elf: Path, src: "Sources" | None = None) -> str:
    """Cortex-M33 (Armv8-M Mainline) images only (family rule, same gate as func_disasm.py)."""
    attrs = run([readelf, "-A", str(elf)])
    if src is not None:
        src.add(readelf, ["-A", str(elf)])
    m = re.search(r"TagName: CPU_arch\s*\n\s*Description: ([^\n]+)", attrs)
    core = m.group(1).strip() if m else "unknown (no CPU_arch attribute)"
    if core != "ARM v8-M Mainline":
        die(f"{elf.name} is built for {core}; this tool reads Cortex-M33 (ARM v8-M Mainline) images built by TI Arm Clang. "
            "M0+ (Armv6-M) and R5F (Armv7-R) have their own copy-table formats and need their own tool.")
    return core


class Sources:
    """Tag every command the tool ran; each printed line carries its tag so the line names its own source."""

    def __init__(self, elf: Path):
        self.elf = elf
        self.list = []

    def add(self, exe: str, args: list[str]) -> str:
        tag = f"S{len(self.list) + 1}"
        self.list.append({"tag": tag, "out": str(self.elf), "cmd": f"{os.path.basename(exe)} {' '.join(args)}"})
        return tag

    def header(self):
        return [f"# {s['tag']} = {self.elf}  via  {s['cmd']}" for s in self.list]


# ---------------------------------------------------------------- the image's bytes


class ImageBytes:
    """Address -> byte, for the ALLOCATED sections the file carries bytes for.

    Rows are attributed to the `Contents of section NAME:` header that precedes them, so a debug section (whose rows restart at address 0) can never be
    mistaken for run memory. Two allocated sections printing the same address is an ambiguity, not a tie: it is reported and fatal."""

    def __init__(self):
        self.b: dict[int, int] = {}
        self.owner: dict[int, str] = {}
        self.rows = 0
        self.conflicts: list[str] = []
        self.problems: list[str] = []

    def load(self, text: str, alloc: dict[str, dict]):
        parts = re.split(r"^Contents of section ([^:\n]+):", text, flags=re.M)
        seen_any = False
        for i in range(1, len(parts), 2):
            name = parts[i].strip()
            seen_any = True
            if name not in alloc:
                continue                      # debug/notes section: its addresses are not memory
            rows, problems = parse_hexdump(parts[i + 1])
            self.problems += [f"{name}: {p}" for p in problems]
            self.rows += len(rows)
            for ad, data in rows.items():
                for k, v in enumerate(data):
                    a = ad + k
                    if a in self.b and self.b[a] != v:
                        self.conflicts.append(f"{a:#x}: {self.owner[a]} prints {self.b[a]:#04x}, {name} prints {v:#04x}")
                    elif a in self.b:
                        self.owner.setdefault(a, name)
                    else:
                        self.b[a] = v
                        self.owner[a] = name
        if not seen_any:
            self.problems.append("objdump printed no 'Contents of section' header at all")

    def get(self, addr: int, n: int) -> bytes | None:
        if any(addr + i not in self.b for i in range(n)):
            return None
        return bytes(self.b[addr + i] for i in range(n))

    def word(self, addr: int) -> int | None:
        b = self.get(addr, 4)
        return None if b is None else int.from_bytes(b, "little")

    def section_at(self, addr: int, secs: list[dict]) -> dict | None:
        hits = [s for s in secs if s["flags"] and "A" in s["flags"] and s["size"]
                and s["address"] <= addr < s["address"] + s["size"]]
        if not hits:
            return None
        hits.sort(key=lambda s: (s["size"], s["address"]))
        return hits[0]


# ---------------------------------------------------------------- LZSS (transcribed from __TI_decompress_lzss)


def lzss_decode(rd, start: int, dest_cap: int) -> tuple[bytes, int] | tuple[None, str]:
    """Decode the stream whose first byte is `start`; `rd(addr)` -> int or None. Returns (bytes, source_bytes_consumed) or (None, why).

    Transcribed instruction by instruction from the handler (see the docstring): r0 = source pointer, r1 = destination pointer, r4 = control-bit counter,
    r3 = control byte, r12 = 0xfff (the end marker)."""
    dest = bytearray()
    i, control, bits = start, 0, 8
    while True:
        if bits == 8:                       # cmp r4,#8 / beq  -> reload the control byte
            c = rd(i)
            if c is None:
                return None, f"control byte at {i:#x} is outside the bytes the image carries"
            control, bits, i = c, 0, i + 1
        p = i                               # r0 at the token start (r6 = r0+1)
        b1 = rd(p)                          # ldrb r5, [r6], #1
        if b1 is None:
            return None, f"token byte at {p:#x} is outside the bytes the image carries"
        if control & 1:                     # lsls r7,r3,#31 / bne -> literal
            dest.append(b1)
            i = p + 1
        else:
            b2 = rd(p + 1)                  # ldrb r7, [r0, #1]
            if b2 is None:
                return None, f"token byte at {p + 1:#x} is outside the bytes the image carries"
            length = (b2 & 0xF) + 3         # and r6,r7,#0xf / adds r6,#3
            if length == 0x12:
                b3s = rd(p + 2)
                if b3s is None:
                    return None, f"extended-length byte at {p + 2:#x} is outside the bytes the image carries"
                sb3 = b3s - 256 if b3s >= 128 else b3s      # ldrsb.w
                if sb3 > -1:                                # cmp r2,#-1 / ble
                    length = b3s + 0x12
                    i = p + 3                               # adds r0,#3
                else:
                    b4 = rd(p + 3)
                    if b4 is None:
                        return None, f"second extended-length byte at {p + 3:#x} is outside the bytes the image carries"
                    length = ((b3s & 0x7F) | (b4 << 7)) + 0x12
                    i = p + 4                               # adds r0,#4 / orr r6,r6,r2,lsl #7
            else:
                i = p + 2                                   # adds r0,#2
            offset = (b1 << 4) | (b2 >> 4)                  # lsrs r7,r7,#4 / orr r2,r7,r5,lsl #4
            if offset == 0xFFF:                             # cmp r2,r12 / popeq -> end of stream
                return bytes(dest), i - start
            pos = len(dest) - offset - 1                    # mvns r5,r2 / ldrb r2,[r1,r5]
            if pos < 0:
                return None, (f"back-reference at {p:#x}: offset {offset:#x} reads {-(pos)} byte(s) before the start of the destination "
                              f"({len(dest)} byte(s) decoded so far)")
            if len(dest) + length > dest_cap:
                return None, (f"back-reference at {p:#x} would write {len(dest) + length:#x} bytes, past the destination "
                              f"({dest_cap:#x} bytes)")
            for _ in range(length):
                dest.append(dest[pos])
                pos += 1
        bits += 1
        control >>= 1


# ---------------------------------------------------------------- copy tables


HANDLER_SETS = [
    (re.compile(r"^__TI_decompress_lzss"), "lzss"),
    (re.compile(r"^__TI_decompress_none"), "none"),
    (re.compile(r"^__TI_zero_init"), "zero"),
]


def handler_kind(name: str) -> str | None:
    for pat, kind in HANDLER_SETS:
        if pat.search(name):
            return kind
    return None


MAPPING_SYM = re.compile(r"^\$")   # Arm mapping symbols ($t thumb code, $d data, $x ARM, with .N suffixes): they occupy addresses,
                                   # they are not names -- 0xdc1d of the drv8300 image is both `$t.0` and __TI_decompress_lzss.


class Tables:
    """The handler copy table, the binit table, and what each record wrote."""

    def __init__(self, img: ImageBytes, secs: list[dict], syms: list[dict]):
        self.img, self.secs, self.syms = img, secs, syms
        self.by_addr: dict[int, str] = {}
        for s in syms:
            if s["type"] in ("FUNC", "IFUNC", "NOTYPE", "OBJECT") and s["ndx"] != "UND" and not MAPPING_SYM.match(s["name"]):
                self.by_addr.setdefault(s["value"] & ~1, s["name"])
        self.records: list[dict] = []
        self.binit: list[dict] = []
        self.overlays: list[tuple[int, bytes, str]] = []   # (run addr, bytes, label) in boot order
        self.notes: list[str] = []

    def sym(self, name: str) -> int | None:
        vals = {s["value"] for s in self.syms if s["name"] == name and s["ndx"] != "UND"}
        if len(vals) > 1:
            die(f"symbol {name} has more than one value in the symbol table: {sorted(hex(v) for v in vals)}")
        return next(iter(vals)) if vals else None

    def handler_name(self, addr: int) -> str:
        return self.by_addr.get(addr & ~1, f"<no symbol at {addr:#x}>")

    def handler_table(self) -> tuple[int, list[int]]:
        base = self.sym("__TI_Handler_Table_Base")
        limit = self.sym("__TI_Handler_Table_Limit")
        if base is None or limit is None:
            die("__TI_Handler_Table_Base / __TI_Handler_Table_Limit not found: this image has no handler table, "
                "so a handler index cannot be named (the tool refuses to guess one)")
        if limit < base or (limit - base) % 4:
            die(f"handler table {base:#x}..{limit:#x} is not a whole number of 4-byte entries")
        ent = []
        for k in range((limit - base) // 4):
            w = self.img.word(base + 4 * k)
            if w is None:
                die(f"handler table entry {k} at {base + 4 * k:#x}: the image carries no bytes there")
            ent.append(w)
        return base, ent

    def decode_record(self, hdr: int, run_addr: int, table: list[int], label: str) -> dict:
        """One (hdr, run address) pair: name the handler from the byte at hdr, run it, check the length."""
        rec: dict = {"label": label, "hdr": hdr, "run": run_addr}
        idx = self.img.get(hdr, 1)
        if idx is None:
            die(f"{label}: handler-index byte at {hdr:#x}: the image carries no bytes there "
                f"(a load address outside every section the file holds)")
        i = idx[0]
        rec["handler_index"] = i
        if i >= len(table):
            die(f"{label}: handler index {i} at {hdr:#x} is past the handler table "
                f"({len(table)} entries at {self.sym('__TI_Handler_Table_Base'):#x})")
        haddr = table[i]
        rec["handler_addr"] = haddr
        rec["handler"] = self.handler_name(haddr)
        kind = handler_kind(rec["handler"])
        rec["handler_kind"] = kind
        if kind is None:
            die(f"{label}: handler {rec['handler']} at {haddr:#x} is not one this tool decodes "
                f"(__TI_decompress_lzss, __TI_decompress_none, __TI_zero_init*). Refusing to guess what it writes.")
        sec = self.img.section_at(run_addr, self.secs)
        if sec is None:
            die(f"{label}: run address {run_addr:#x} is inside no allocated section of the section headers")
        rec["section"] = sec["name"]
        if kind == "lzss":
            out, info = lzss_decode(lambda a: (self.img.get(a, 1) or b"\x00")[0] if self.img.get(a, 1) else None,
                                    hdr + 1, sec["size"])
            if out is None:
                die(f"{label}: LZSS stream at {hdr + 1:#x} (handler {rec['handler']}): {info}")
            data, consumed = out, info
            rec["src"] = hdr + 1
            rec["src_len"] = consumed
        elif kind == "none":
            ln = self.img.word(hdr + 4)
            if ln is None:
                die(f"{label}: length word at {hdr + 4:#x}: the image carries no bytes there")
            data = self.img.get(hdr + 8, ln)
            if data is None:
                die(f"{label}: {ln:#x} raw bytes at {hdr + 8:#x}: the image carries no bytes there")
            consumed = 8 + ln
            rec["src"] = hdr + 8
            rec["src_len"] = ln
        else:                                   # zero_init
            ln = self.img.word(hdr + 4)
            if ln is None:
                die(f"{label}: length word at {hdr + 4:#x}: the image carries no bytes there")
            data, consumed = bytes(ln), 8
        rec["decoded"] = len(data)
        rec["data"] = data
        if run_addr + rec["decoded"] > sec["address"] + sec["size"]:
            die(f"{label}: {rec['decoded']:#x} decoded bytes at run address {run_addr:#x} run past {sec['name']} "
                f"({sec['address']:#x}+{sec['size']:#x} = {sec['address'] + sec['size']:#x})")
        self.overlays.append((run_addr, data, label))
        rec["offset_in_section"] = run_addr - sec["address"]
        return rec

    def walk(self) -> None:
        """Both tables, in boot order: copy_in(binit) first, then the handler records."""
        # --- binit table (copy_in) -------------------------------------------------
        bt = self.sym("__TI_table_binit")
        if bt is None:
            bt = self.sym("binit")
        if bt is None:
            self.notes.append("no __TI_table_binit / binit symbol: no binit (raw-copy) table walked")
        else:
            cnt = self.img.get(bt + 2, 2)
            if cnt is None:
                die(f"binit table at {bt:#x}: the image carries no bytes there")
            n = int.from_bytes(cnt, "little")
            self.binit_header = {"addr": bt, "count": n}
            table = self.handler_table() if n else None
            for k in range(n):
                e = bt + 4 + 12 * k
                words = [self.img.word(e + 4 * j) for j in range(3)]
                if any(w is None for w in words):
                    die(f"binit entry {k} at {e:#x}: the image carries no bytes there")
                w0, w1, w2 = words
                ent = {"label": f"binit entry {k}", "w0": w0, "w1": w1, "w2": w2,
                       "kind": "raw_copy" if w2 else "handler"}
                if w2:
                    sec = self.img.section_at(w1, self.secs)
                    ent["dst"] = w1
                    ent["dst_section"] = sec["name"] if sec else None
                    src = self.img.get(w0, w2)
                    ent["src_len"] = w2
                    if src is None:
                        ent["note"] = (f"source bytes {w0:#x}..{w0 + w2:#x} are not carried by any section of the file "
                                       "(a load address outside every section header)")
                    else:
                        self.overlays.append((w1, src, ent["label"]))
                        ent["dst_section"] = sec["name"] if sec else ent.get("dst_section")
                else:
                    self.records.append(self.decode_record(w0, w1, table[1], ent["label"]))
                    ent["handler"] = self.records[-1]["handler"]
                self.binit.append(ent)
        # --- handler copy table ---------------------------------------------------
        base, limit = self.sym("__TI_CINIT_Base"), self.sym("__TI_CINIT_Limit")
        if base is None or limit is None:
            self.notes.append("no __TI_CINIT_Base / __TI_CINIT_Limit symbol: this image carries no handler copy table "
                              "(a NOBITS .data then has no initial bytes in the image at all)")
            return
        if limit < base or (limit - base) % 8:
            die(f"copy table __TI_CINIT_Base..Limit = {base:#x}..{limit:#x} is not a whole number of 8-byte records")
        hbase, table = self.handler_table()
        self.cinit = {"base": base, "limit": limit, "records": (limit - base) // 8, "handler_base": hbase,
                      "handler_table": [{"index": i, "addr": h, "name": self.handler_name(h)}
                                        for i, h in enumerate(table)]}
        for k in range((limit - base) // 8):
            w0, w1 = self.img.word(base + 8 * k), self.img.word(base + 8 * k + 4)
            if w0 is None or w1 is None:
                die(f"copy record {k} at {base + 8 * k:#x}: the image carries no bytes there")
            self.records.append(self.decode_record(w0, w1, table, f"copy record {k}"))

    def size_checks(self) -> list[dict]:
        """Records that start a section must fill it exactly."""
        by_sec: dict[str, dict] = {}
        for a, data, label in self.overlays:
            sec = self.img.section_at(a, self.secs)
            if sec is None:
                continue
            st = by_sec.setdefault(sec["name"], {"section": sec["name"], "size": sec["size"], "address": sec["address"],
                                                 "start": a, "total": 0, "labels": [], "starts_at_beginning": a == sec["address"]})
            st["total"] += len(data)
            st["labels"].append(label)
            st["start"] = min(st["start"], a)
        out = []
        for st in by_sec.values():
            st["expected"] = st["size"] if st["starts_at_beginning"] else None
            if st["starts_at_beginning"] and st["total"] != st["size"]:
                die(f"size check: {', '.join(st['labels'])} write {st['total']:#x} bytes to {st['section']} "
                    f"starting at its first byte, but the section headers say {st['size']:#x}")
            out.append(st)
        return sorted(out, key=lambda s: s["section"])


# ---------------------------------------------------------------- printing


def hexline(data: bytes, base: int, per = 16) -> list[str]:
    return [f"  {base + i:08x}  {' '.join(f'{b:02x}' for b in data[i:i + per])}" for i in range(0, len(data), per)]


PRINTABLE = {0x09, 0x0A, 0x0D} | set(range(0x20, 0x7F))   # printable text plus the three escapes a C string constant commonly holds (\t \n \r)


def esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r").replace('"', '\\"')


def printable_run(img: ImageBytes, addr: int) -> tuple[str, int] | None:
    """The NUL-terminated run at addr if it is printable (PRINTABLE) and non-empty."""
    out, a = [], addr
    while True:
        b = img.get(a, 1)
        if b is None:
            return None
        v = b[0]
        if v == 0:
            return ("".join(out), a - addr) if out else None
        if v not in PRINTABLE:
            return None
        out.append(chr(v))
        a += 1
        if a - addr > 4096:
            return None


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("elf")
    ap.add_argument("--json", action="store_true", help="one machine-readable object instead of text")
    ap.add_argument("--strings", action="store_true", help="list the NUL-terminated printable strings of the read-only allocated sections")
    ap.add_argument("--at", default=None, metavar="ADDR", help="print the string (or bytes) at one address, e.g. an ldr rX, =0x... literal")
    ap.add_argument("--section", action="append", default=[], metavar="NAME",
                    help="restrict the object / string listing to this section (repeatable)")
    ap.add_argument("--max-bytes", type=int, default=64, metavar="N",
                    help="bytes printed per object before '...' (0 = every byte; default 64)")
    ap.add_argument("--min-string", type=int, default=4, metavar="N", help="shortest string --strings prints (default 4)")
    ap.add_argument("--dump-run", nargs=2, default=None, metavar=("IDX", "FILE"),
                    help="write copy record IDX's decoded bytes (the whole run, not one symbol) to FILE -- what a "
                         "reconstruction's expected .data image is built from; --json carries the same bytes as bytes_hex")
    ap.add_argument("--objdump", default=None, help="path to tiarmobjdump (default: FUNC_DISASM_TOOLS, then the CCS installs)")
    ap.add_argument("--readelf", default=None, help="path to tiarmreadelf (same lookup)")
    a = ap.parse_args()

    elf = Path(a.elf)
    if not elf.is_file():
        die(f"no such file: {elf}")
    objdump = a.objdump or tool("tiarmobjdump")
    readelf = a.readelf or tool("tiarmreadelf")
    if not objdump or not readelf:
        die("tiarmobjdump / tiarmreadelf not found (set FUNC_DISASM_TOOLS to the TI Arm LLVM bin directory, "
            "or pass --objdump and --readelf)")
    src = Sources(elf)
    core = check_core(readelf, elf, src)
    core_tag = "S1"                    # check_core tagged the readelf -A call it just ran

    sec_text = run([readelf, "-S", "-W", str(elf)])
    sec_tag = src.add(readelf, ["-S", "-W", str(elf)])
    sym_text = run([readelf, "-s", "-W", str(elf)])
    sym_tag = src.add(readelf, ["-s", "-W", str(elf)])
    dump_text = run([objdump, "-s", str(elf)])
    dump_tag = src.add(objdump, ["-s", str(elf)])

    secs_by_i = parse_sections(sec_text)
    secs = sorted(secs_by_i.values(), key=lambda s: s["address"])
    alloc = {s["name"]: s for s in secs if "A" in s["flags"] and s["name"]}
    syms = parse_symbols(sym_text)

    img = ImageBytes()
    img.load(dump_text, alloc)
    if img.problems:
        die("objdump -s rows not readable:\n  " + "\n  ".join(img.problems[:10]))
    if img.conflicts:
        die("two allocated sections print different bytes for the same address (the byte source is ambiguous, "
            "so nothing is printed):\n  " + "\n  ".join(img.conflicts[:10]))

    T = Tables(img, secs, syms)
    T.walk()
    checks = T.size_checks()

    # ---- objects -----------------------------------------------------------------
    by_ndx = {i: s for i, s in secs_by_i.items()}
    objects = []
    for s in syms:
        if s["type"] != "OBJECT" or s["size"] == 0 or s["ndx"] == "UND" or MAPPING_SYM.match(s["name"]):
            continue
        try:
            sec = by_ndx.get(int(s["ndx"]))
        except ValueError:
            sec = None
        if sec is None or "A" not in sec["flags"]:
            continue
        if a.section and sec["name"] not in a.section:
            continue
        addr = s["value"]
        data = None
        origin = None
        for run_addr, blob, label in reversed(T.overlays):      # last write wins (boot order)
            if run_addr <= addr < run_addr + len(blob):
                off = addr - run_addr
                data = blob[off:off + s["size"]]
                origin = f"copy table ({label})"
                break
        if data is None:
            data = img.get(addr, s["size"])
            origin = f"image bytes ({sec['name']})" if data is not None else None
        if data is None and sec["type"] == "NOBITS":
            data = bytes(s["size"])
            origin = "zero (NOBITS section the copy table zero-fills or leaves alone)"
        if data is None and "W" in sec["flags"]:
            data = bytes(s["size"])
            origin = "zero (writeable section with no copy-table bytes: .noinit/.persistent are not initialised)"
        objects.append({"name": s["name"], "address": addr, "size": s["size"], "section": sec["name"],
                        "section_type": sec["type"], "bind": s["bind"], "origin": origin or "NOT ESTABLISHED",
                        "bytes": data, "linkage": "global" if s["bind"] == "GLOBAL" else s["bind"].lower()})
    objects.sort(key=lambda o: (o["address"], o["name"]))
    n_unknown = sum(1 for o in objects if o["bytes"] is None)

    # ---- strings -----------------------------------------------------------------
    ro_secs = [s for s in secs if "A" in s["flags"] and "W" not in s["flags"] and s["size"]
               and s["type"] == "PROGBITS" and not s["name"].startswith(".debug")]
    strings = []
    if a.strings:
        for s in ro_secs:
            if a.section and s["name"] not in a.section:
                continue
            blob = img.get(s["address"], s["size"])
            if blob is None:
                continue
            start = None
            for i, b in enumerate(blob + b"\x00"):
                printable = b in PRINTABLE
                if printable and start is None:
                    start = i
                elif not printable:
                    if start is not None and i - start >= a.min_string and b == 0:
                        strings.append({"address": s["address"] + start, "section": s["name"],
                                        "text": blob[start:i].decode("latin-1"), "bytes": i - start + 1})
                    start = None

    at = None
    if a.at is not None:
        try:
            at = int(a.at, 0)
        except ValueError:
            die(f"--at {a.at!r} is not a number (0x... or decimal)")
        contain = [o for o in objects if o["address"] <= at < o["address"] + o["size"]]
        run_str = printable_run(img, at)
        at = {"address": at, "symbols": [o["name"] for o in contain],
              "section": img.section_at(at, secs)["name"] if img.section_at(at, secs) else None,
              "string": run_str[0] if run_str else None,
              "string_bytes": run_str[1] if run_str else None,
              "bytes": img.get(at, 64)}
        if at["bytes"] is None:
            die(f"--at {at['address']:#x}: the image carries no bytes there (NOBITS section, or no section covers it). "
                f"Covering symbol: {', '.join(at['symbols']) or 'none'}")

    rotxt = ", ".join(f"{s['name']} ({s['size']:#x} B)" for s in ro_secs) or "none"

    if a.dump_run:
        idx_s, dest = a.dump_run
        if not idx_s.isdigit():
            die(f"--dump-run: the record index must be a decimal number, got {idx_s!r}")
        idx = int(idx_s)
        if idx >= len(T.records):
            die(f"--dump-run: this image has {len(T.records)} copy record(s) (indices "
                f"0..{len(T.records) - 1 if T.records else -1})")
        r = T.records[idx]
        if r.get("data") is None:
            die(f"--dump-run {idx}: record {r['label']} was not decoded (handler {r.get('handler')})")
        Path(dest).write_bytes(r["data"])
        print(f"image_data: copy record {idx} ({r['label']}, handler {r['handler']}): wrote {len(r['data']):#x} "
              f"decoded bytes to {dest} [{sec_tag}] [{sym_tag}] [{dump_tag}]")
        print(f"  those bytes land at run address {r['run']:#x} ({r.get('section')}); the file holds the whole run, "
              f"not one symbol [{sec_tag}]")
        return 0

    # ---------------------------------------------------------------- output
    if a.json:
        print(json.dumps({
            "elf": str(elf), "cpu_arch": core,
            "sources": src.list,
            "copy_records": [{k: (v.hex() if isinstance(v, bytes) else v) for k, v in
                              {"label": r["label"], "hdr": r["hdr"], "handler_index": r.get("handler_index"),
                               "handler": r.get("handler"), "handler_kind": r.get("handler_kind"),
                               "run": r["run"], "section": r.get("section"), "offset_in_section": r.get("offset_in_section"),
                               "decoded": r.get("decoded"), "src": r.get("src"), "src_len": r.get("src_len"),
                               "bytes_hex": r["data"].hex() if r.get("data") is not None else None}.items()}
                             for r in T.records],
            "handler_table": getattr(T, "cinit", {}).get("handler_table"),
            "binit": getattr(T, "binit_header", None), "binit_entries": T.binit,
            "size_checks": checks,
            "objects": [{**{k: v for k, v in o.items() if k != "bytes"},
                         "bytes_hex": None if o["bytes"] is None else o["bytes"].hex()} for o in objects],
            "strings": strings if a.strings else None,
            "at": ({**{k: v for k, v in at.items() if k != "bytes"}, "bytes_hex": at["bytes"].hex()} if at else None),
            "scope": {"bytes_are": "the bytes the copy tables write at boot (before any code runs)",
                      "read_only_sections_searched_for_strings": [s["name"] for s in ro_secs] if a.strings else None,
                      "objects_without_bytes": n_unknown,
                      "not_established": "run-time values; .noinit/.persistent contents; a record's meaning beyond its length check"},
        }, indent=1))
        return 0

    for l in src.header():
        print(l)
    print(f"image_data: {elf.name}  CPU_arch {core} [{core_tag}]; "
          f"{len(secs)} sections, {len(alloc)} allocated [{sec_tag}]; {len(syms)} symbols [{sym_tag}]; "
          f"{img.rows} objdump rows read ({len(img.b)} bytes the file carries) [{dump_tag}]")

    ht = getattr(T, "cinit", {}).get("handler_table")
    if ht:
        print("handler table (index -> handler symbol) " +
              " ".join(f"{e['index']}={e['name']} (table word {e['addr']:#x})" for e in ht) +
              f"; the table words carry the Thumb bit, the symbol addresses above have it cleared [{sym_tag}] [{dump_tag}]")
    if T.records:
        base = getattr(T, "cinit", {}).get("base")
        print(f"copy table __TI_CINIT_Base..Limit = {base:#x}..{getattr(T, 'cinit', {}).get('limit'):#x}: "
              f"{len([r for r in T.records if r['label'].startswith('copy record')])} record(s) [{sym_tag}] [{dump_tag}]")
    else:
        print("copy table: none decoded")
    for r in T.records:
        extra = ""
        if r["label"].startswith("copy record"):
            extra = f", consumed {r['src_len']:#x} source byte(s) from {r['src']:#x}" if r.get("src") else ""
        print(f"  {r['label']}: header {r['hdr']:#x} -> run {r['run']:#x} in {r.get('section')}"
              f" (offset {r.get('offset_in_section'):#x} of that section); handler index {r.get('handler_index')} = "
              f"{r.get('handler')} at {r.get('handler_addr') & ~1:#x}; decoded {r.get('decoded'):#x} bytes{extra} "
              f"[{sym_tag}] [{dump_tag}]")
    for n in T.notes:
        print(f"  note: {n} [{sym_tag}]")
    if getattr(T, "binit_header", None):
        print(f"binit table {T.binit_header['addr']:#x}: count {T.binit_header['count']} (copy_in runs before the "
              f"handler records) [{sym_tag}] [{dump_tag}]")
        for e in T.binit:
            if e["kind"] == "raw_copy":
                print(f"  {e['label']}: raw copy {e['w0']:#x} -> {e['w1']:#x} ({e['dst_section'] or 'no section covers it'}), "
                      f"{e['w2']:#x} bytes" + (f"; {e['note']}" if e.get("note") else "") + f" [{sym_tag}] [{dump_tag}]")
            else:
                print(f"  {e['label']}: handler entry -> see copy record output for header {e['w0']:#x} [{sym_tag}] [{dump_tag}]")
    for c in checks:
        print(f"  size check {c['section']}: copy-table bytes {c['total']:#x} vs section size {c['expected'] if c['expected'] is not None else c['size']:#x} "
              f"-> {'OK' if c['total'] == c['size'] else 'partial (does not start at the section start)'}"
              f" [{sec_tag}] [{dump_tag}]")

    print(f"\nOBJECT symbols with initial bytes: {len(objects)} "
          f"({n_unknown} with no bytes in the image) [{sec_tag}] [{sym_tag}] [{dump_tag}]")
    for o in objects:
        print(f"  {o['address']:#010x} {o['size']:6d}  {o['section']:<12} {o['name']}  [{o['linkage']}]  "
              f"origin: {o['origin']} [{sym_tag}] [{dump_tag}]")
        if o["bytes"] is None:
            print(f"      no bytes: {o['section']} is {o['section_type']} and no copy-table record covers this address [{dump_tag}]")
            continue
        shown = o["bytes"] if a.max_bytes in (0, None) or len(o["bytes"]) <= a.max_bytes else o["bytes"][:a.max_bytes]
        for l in hexline(shown, o["address"]):
            print(l + f" [{dump_tag}]")
        if len(shown) < len(o["bytes"]):
            print(f"      ... {len(o['bytes']) - len(shown)} more byte(s) (--max-bytes 0 prints all) [{dump_tag}]")

    if a.strings:
        print(f"\nstrings (>= {a.min_string} chars, NUL-terminated) in the read-only allocated sections: {rotxt} "
              f"[{sec_tag}] [{dump_tag}]")
        for s in strings:
            print(f"  {s['address']:#010x}  {s['section']:<12} {len(s['text']):4d} +NUL  \"{esc(s['text'])}\" [{dump_tag}]")
        print(f"  {len(strings)} string(s); the column counts characters and '+NUL' says the terminator is there; "
              f"a printable run not ended by NUL, or shorter than --min-string, is not listed [{dump_tag}]")
    if at is not None:
        print(f"\n--at {at['address']:#x}: section {at['section']}, "
              f"symbol {'/'.join(at['symbols']) or 'none'} [{sec_tag}] [{sym_tag}] [{dump_tag}]")
        if at["string"] is not None:
            print(f"  string, {at['string_bytes']} byte(s) + NUL: \"{esc(at['string'])}\" [{dump_tag}]")
        for l in hexline(at["bytes"], at["address"]):
            print(l + f" [{dump_tag}]")
    print(f"scope: bytes are what the copy tables write at boot, before any code runs; NOT ESTABLISHED here: values a "
          f"running program holds, and the contents of .noinit/.persistent objects [{dump_tag}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
