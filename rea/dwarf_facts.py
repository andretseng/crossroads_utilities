#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""dwarf_facts.py ELF [--cu NAME] [--func NAME] [--type NAME] [--producer] [--json] : what the image's own DWARF says about a compile unit, a function, a type (2026-12-08).

Why: when a linked image's C is being reconstructed, the questions are asked over and over -- what were this function's parameters, which locals did it have,
is this symbol a real function or only an inlined copy, what are this struct's member offsets, which source line does this address belong to -- and people
answer them by dumping `readelf --debug-dump=info` into a file and reading it with grep. Every value here is copied out of the image's DWARF by this tool and
printed with the tag of the command that produced it, so a claim can be re-derived later.

Tool split (deliberate): the core check runs the image's own `tiarmreadelf -A` and refuses anything but `ARM v8-M Mainline` (exit 2 -- family rule, same gate
as func_disasm.py). DWARF is read with **GNU readelf** (`--debug-dump=info|Ranges|rawline|decodedline`), because TI's readelf does not decode DWARF; every
DWARF line therefore names the GNU readelf command, and nothing else about the image is taken from it.

What each mode prints (all values are attributes in the image's DWARF; this tool computes only type-name strings from DW_AT_type references and reads range
lists out of the .debug_ranges dump):
  --cu NAME     the matching compile unit(s): their functions (name, decl_file:decl_line, low_pc..high_pc or the .debug_ranges list, or "no out-of-line body
                (inlined only)"; whether DW_AT_external is present), parameters with resolved types, locals with types and decl_line (lexical-block locals
                included), static locals (DW_OP_addr), the CU's global variables (decl_line, type, DW_OP_addr address), the file table (DW_AT_stmt_list ->
                the raw .debug_line File Name Table), and for every function each DW_TAG_inlined_subroutine inside it: callee name (DW_AT_name, or the name
                of its DW_AT_abstract_origin), call_line/call_file, and its address ranges.
  --type NAME   struct/union members (name, DW_AT_data_member_location, resolved type, size), enum enumerators with DW_AT_const_value, and the typedef chain
                from the name down to the type it denotes.
  --func NAME   that function's line-table entries in address order (address -> file:line), which is how the C statement order is followed. A function with
                no out-of-line body has no line table: the tool says so and exits 2 (there is nothing to print).
  --producer    DW_AT_producer, DW_AT_language, DW_AT_comp_dir and DW_AT_name per CU, plus any compile flags the image recorded: DW_AT_HP_opt_level per
                function (printed with its raw value -- this tool does not decode that vendor attribute), DW_AT_MIPS_has_inlines, and
                "no compile flags recorded" when a CU carries none.
  (no mode)     a one-line-per-CU index (name, producer presence, function/variable/inlined counts) -- what the image has, before choosing a CU.

Scope: DWARF describes the source as the compiler saw it at the recorded optimization level. Names of inlined-away functions are present as
DW_TAG_inlined_subroutine / DW_TAG_abstract_origin only; a static function the linker discarded has no DIE at all; a DW_AT_name in a DWARF 3 file table may be
relative to DW_AT_comp_dir. Nothing here establishes what the code does -- only what the image's debug info says.
Standard library only. Exit: 0 ok; 2 not Cortex-M33, GNU readelf/TI readelf missing, no .debug_info, no CU/type/function matching NAME, --func on a function
with no out-of-line body, or a DWARF dump readelf reported an error on."""
from __future__ import annotations

import argparse
import bisect
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SELF = Path(__file__).name
DEFAULT_GNU_READELF = "/usr/bin/readelf"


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


def run(cmd, tag_stream=None) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=600)
    if p.returncode != 0:
        die(f"{' '.join(map(str, cmd))} failed (exit {p.returncode}): {p.stderr.strip()[:400]}")
    if p.stderr.strip():
        die(f"{' '.join(map(str, cmd))} printed warnings and may have read the debug sections only partly: "
            f"{p.stderr.strip()[:400]}")
    return p.stdout


def check_core(readelf: str, elf: Path, src=None) -> str:
    """Cortex-M33 (Armv8-M Mainline) images only (family rule, same gate as func_disasm.py)."""
    attrs = run([readelf, "-A", str(elf)])
    if src is not None:
        src.add(readelf, ["-A", str(elf)])
    m = re.search(r"TagName: CPU_arch\s*\n\s*Description: ([^\n]+)", attrs)
    core = m.group(1).strip() if m else "unknown (no CPU_arch attribute)"
    if core != "ARM v8-M Mainline":
        die(f"{elf.name} is built for {core}; this tool reads the DWARF of Cortex-M33 (ARM v8-M Mainline) images built by "
            "TI Arm Clang. M0+ (Armv6-M) and R5F (Armv7-R) images need their own tool.")
    return core


class Sources:
    """Tag every command the tool ran; each printed line carries its tag so the line names its own source."""

    def __init__(self, elf: Path):
        self.elf = elf
        self.list = []

    def add(self, exe: str, args: list[str]) -> str:
        tag = f"S{len(self.list) + 1}"
        self.list.append({"tag": tag, "out": str(self.elf), "cmd": f"{exe} {' '.join(args)}"})
        return tag

    def header(self):
        return [f"# {s['tag']} = {self.elf}  via  {s['cmd']}" for s in self.list]


# ---------------------------------------------------------------- .debug_info

DIE_RE = re.compile(r"^ <(\d+)><([0-9a-f]+)>: Abbrev Number: \d+ \((DW_TAG_\w+)\)")
ATTR_RE = re.compile(r"^ +<([0-9a-f]+)> +(DW_AT_[\w$]+) *: *(.*)$")


class Die:
    __slots__ = ("off", "depth", "tag", "attrs", "children")

    def __init__(self, off, depth, tag):
        self.off, self.depth, self.tag = off, depth, tag
        self.attrs, self.children = {}, []


def parse_info(text: str) -> tuple[list[Die], list[Die]]:
    """readelf --debug-dump=info -> (all DIEs by offset, the DW_TAG_compile_unit roots).

    Only what readelf printed is kept: a DIE line carries depth and offset, an attribute line its name and the rest of the line; an indented line that is
    neither is appended to the previous attribute (readelf wraps long strings). An abbreviation number is not printed with the tag name, so it is not needed."""
    by_off: dict[int, Die] = {}
    cus: list[Die] = []
    stack: list[Die] = []
    last: Die | None = None
    last_attr: str | None = None
    for line in text.splitlines():
        m = DIE_RE.match(line)
        if m:
            depth, off, tag = int(m.group(1)), int(m.group(2), 16), m.group(3)
            d = Die(off, depth, tag)
            while stack and stack[-1].depth >= depth:
                stack.pop()
            if stack:
                stack[-1].children.append(d)
            elif tag == "DW_TAG_compile_unit":
                cus.append(d)
            elif tag != "DW_TAG_partial_unit":
                die(f".debug_info has a top-level DW_TAG {tag} at {off:#x} (expected only compile units)")
            by_off[off] = d
            stack.append(d)
            last, last_attr = d, None
            continue
        m = ATTR_RE.match(line)
        if m and last is not None:
            last.attrs[m.group(2)] = m.group(3)
            last_attr = m.group(2)
            continue
        if last is not None and last_attr is not None and line.startswith("      ") and line.strip():
            last.attrs[last_attr] += "\n" + line.strip()      # wrapped string value
    return [by_off[o] for o in sorted(by_off)], cus


# ---------------------------------------------------------------- .debug_ranges / .debug_line


def parse_ranges(text: str) -> dict[int, list[tuple[int, int]]]:
    """readelf --debug-dump=Ranges -> {list offset: [(begin, end), ...]} (values as readelf printed them)."""
    out: dict[int, list[tuple[int, int]]] = {}
    for l in text.splitlines():
        p = l.split()
        if len(p) >= 2 and re.fullmatch(r"[0-9a-f]{8}", p[0]):
            off = int(p[0], 16)
            if p[1] == "<End":
                out.setdefault(off, [])
                continue
            if len(p) >= 3 and re.fullmatch(r"(0[xX])?[0-9a-fA-F]+", p[1]) and re.fullmatch(r"(0[xX])?[0-9a-fA-F]+", p[2]):
                out.setdefault(off, []).append((int(p[1], 16), int(p[2], 16)))
    return out


FILE_ROW = re.compile(r"^ +(\d+)\t(\d+)\t(\d+)\t(\d+)\t(.*)$")


def parse_file_tables(text: str) -> dict[int, dict]:
    """readelf --debug-dump=rawline -> {stmt_list offset: {version, dirs, files}}."""
    tables: dict[int, dict] = {}
    cur: dict | None = None
    mode = None
    for l in text.splitlines():
        m = re.match(r"^ +Offset: +0x([0-9a-f]+)", l)
        if m:
            cur = {"offset": int(m.group(1), 16), "version": None, "comp_dir": None, "dirs": {}, "files": {}}
            tables[cur["offset"]] = cur
            continue
        if cur is None:
            continue
        m = re.match(r"^ +DWARF Version: +(\d+)", l)
        if m:
            cur["version"] = int(m.group(1))
            continue
        m = re.match(r"^ +Comp dir: (.*)$", l)
        if m:
            cur["comp_dir"] = m.group(1).strip()
            continue
        if re.match(r"^ +The Directory Table", l):
            mode = "dir"
            continue
        if re.match(r"^ +The File Name Table", l):
            mode = "file"
            continue
        if re.match(r"^ +(Opcodes:|The Line Number Statements| +Offset: +0x[0-9a-f]+ +extends to)", l):
            mode = None
            continue
        m = FILE_ROW.match(l)
        if m and mode == "file":
            cur["files"][int(m.group(1))] = {"dir": int(m.group(2)), "size": int(m.group(4)), "name": m.group(5)}
        elif mode == "dir" and re.match(r"^ +\d+\t\S", l):
            k, _, v = l.strip().partition("\t")
            cur["dirs"][int(k)] = v
    return tables


LINE_ROW = re.compile(r"^(?P<file>.*?)\s+(?P<line>-|\d+)\s+(?P<addr>0[xX][0-9a-fA-F]+|0)\s*(?P<rest>.*)$")
VIEW_ROW = re.compile(r"^\s*\S.*:(\[\+\+\]|\[-\]|\[=\])+$")   # readelf's basic-block view marker: no address, no line


def parse_decodedline(text: str) -> tuple[list[dict], list[str]]:
    """readelf --debug-dump=decodedline -> ([{cu, file, line, addr}], [lines that did not parse]).

    Rows are read back-to-front (address token, then the line number before it, then everything before that is the file name) so a path containing spaces
    cannot shift the fields. A row is attributed to the sequence header printed above it (readelf prints one block per CU)."""
    rows, bad, cu, skipped = [], [], None, 0
    for l in text.splitlines():
        if not l.strip() or "Contents of the" in l or l.strip().startswith(("File name", "Entry", "Line Number", "Offset:")):
            continue
        if l.endswith(":") and not l.startswith(" "):
            cu = l[:-1]
            continue
        if VIEW_ROW.match(l):
            skipped += 1
            continue                      # no address on these rows: nothing to attribute
        m = LINE_ROW.match(l.rstrip())
        if m:
            rows.append({"cu": cu, "file": m.group("file").strip(),
                         "line": None if m.group("line") == "-" else int(m.group("line")),
                         "addr": int(m.group("addr"), 16 if m.group("addr").startswith("0x") else 16),
                         "rest": m.group("rest").strip()})
        elif l[:1].strip():
            bad.append(l)
    return rows, bad, skipped


# ---------------------------------------------------------------- type resolution

NUM = re.compile(r"(0[xX][0-9a-fA-F]+|\d+)")


class Dwarf:
    def __init__(self, elf: Path, gnu: str, readelf_ti: str, src: Sources):
        if not Path(gnu).is_file():
            die(f"GNU readelf not found at {gnu} (pass --gnu-readelf); TI's readelf does not decode DWARF")
        self.elf, self.gnu = elf, gnu
        self.core = check_core(readelf_ti, elf, src)
        self.core_tag = "S1"
        if ".debug_info" not in run([gnu, "--section-headers", str(elf)]):
            die(f"{elf.name} has no .debug_info section: nothing to print (a stripped image carries no DWARF)")
        info = run([gnu, "--debug-dump=info", str(elf)])
        self.info_tag = src.add(gnu, ["--debug-dump=info", str(elf)])
        self.dies, self.cus = parse_info(info)
        if not self.cus:
            die(f"{elf.name}: --debug-dump=info produced no DW_TAG_compile_unit")
        self.index = {d.off: d for d in self.dies}
        ranges = run([gnu, "--debug-dump=Ranges", str(elf)])
        self.ranges_tag = src.add(gnu, ["--debug-dump=Ranges", str(elf)])
        self.ranges = parse_ranges(ranges)
        rawline = run([gnu, "--debug-dump=rawline", str(elf)])
        self.rawline_tag = src.add(gnu, ["--debug-dump=rawline", str(elf)])
        self.file_tables = parse_file_tables(rawline)
        dline = run([gnu, "--debug-dump=decodedline", str(elf)])
        self.dline_tag = src.add(gnu, ["--debug-dump=decodedline", str(elf)])
        self.lines, self.bad_lines, self.view_rows = parse_decodedline(dline)
        self.ranges_by_cu: dict[int, list[int]] = {}

    # ---- attribute helpers -------------------------------------------------------
    def get(self, off) -> Die | None:
        if isinstance(off, str):
            m = re.search(r"<0x([0-9a-f]+)>", off)
            if not m:
                return None
            off = int(m.group(1), 16)
        return self.index.get(off)

    def num(self, d: Die, attr: str) -> int | None:
        v = d.attrs.get(attr)
        if v is None:
            return None
        m = NUM.match(v.strip())
        return int(m.group(1), 0) if m else None

    def ranges_of(self, d: Die) -> list[tuple[int, int]] | None:
        """(begin, end) pairs from DW_AT_low_pc/high_pc, or from the DW_AT_ranges list; None if the DIE has no code range."""
        lo = self.num(d, "DW_AT_low_pc")
        hi = d.attrs.get("DW_AT_high_pc")
        if lo is not None and hi is not None:
            hv = self.num(d, "DW_AT_high_pc")
            if "(offset" in hi or "DW_FORM_data" in hi:
                return [(lo, lo + hv)] if hv is not None else None
            return [(lo, hv)]
        r = self.num(d, "DW_AT_ranges")
        if r is not None:
            return self.ranges.get(r, [])
        if lo is not None:
            return [(lo, None)]
        return None

    def typename(self, ref, depth: int = 0) -> str:
        d = self.get(ref)
        if d is None or depth > 24:
            return "??(no DW_AT_type)"
        t = d.tag
        if t == "DW_TAG_pointer_type":
            return self.typename(d.attrs.get("DW_AT_type"), depth + 1) + "*"
        if t == "DW_TAG_const_type":
            return "const " + self.typename(d.attrs.get("DW_AT_type"), depth + 1)
        if t == "DW_TAG_volatile_type":
            return "volatile " + self.typename(d.attrs.get("DW_AT_type"), depth + 1)
        if t == "DW_TAG_restrict_type":
            return "restrict " + self.typename(d.attrs.get("DW_AT_type"), depth + 1)
        if t == "DW_TAG_typedef":
            inner = self.typename(d.attrs.get("DW_AT_type"), depth + 1)
            nm = d.attrs.get("DW_AT_name", "??")
            # an alias whose own name equals the target's name (TI's `typedef struct X {..} X`) prints as one name;
            # otherwise the reader sees both, because the alias alone hides what the type actually is
            return nm if inner in ("??", nm) else f"{nm} (= {inner})"
        if t == "DW_TAG_array_type":
            dims = ""
            for c in d.children:
                if c.tag == "DW_TAG_subrange_type":
                    cnt = c.attrs.get("DW_AT_count") or c.attrs.get("DW_AT_upper_bound")
                    dims += "[" + (cnt or "?") + "]"
            return self.typename(d.attrs.get("DW_AT_type"), depth + 1) + dims
        if t == "DW_TAG_subroutine_type":
            args = ", ".join(self.typename(c.attrs.get("DW_AT_type"), depth + 1)
                             for c in d.children if c.tag == "DW_TAG_formal_parameter")
            return "function(" + args + ")"
        if t in ("DW_TAG_structure_type", "DW_TAG_union_type", "DW_TAG_enumeration_type"):
            return f"{t[7:].replace('_type', '')} {d.attrs.get('DW_AT_name', '(anonymous)')}"
        return d.attrs.get("DW_AT_name", t)

    def size_of(self, ref, depth: int = 0):
        """DW_AT_byte_size of the type itself, following only name aliases (typedef/const/volatile).

        It deliberately does NOT answer with the pointee's size when a pointer DIE carries no DW_AT_byte_size: that would print 1 for a 4-byte pointer."""
        d = self.get(ref)
        if d is None or depth > 12:
            return None
        n = self.num(d, "DW_AT_byte_size")
        if n is not None:
            return n
        if d.tag in ("DW_TAG_typedef", "DW_TAG_const_type", "DW_TAG_volatile_type", "DW_TAG_restrict_type"):
            return self.size_of(d.attrs.get("DW_AT_type"), depth + 1)
        return None

    def resolve_target(self, d: Die) -> Die:
        """Follow DW_AT_type through typedef/const/volatile/restrict to the DIE that carries the layout."""
        seen = set()
        while ("DW_AT_type" in d.attrs and d.tag in ("DW_TAG_typedef", "DW_TAG_const_type", "DW_TAG_volatile_type",
                                                     "DW_TAG_restrict_type") and d.off not in seen):
            seen.add(d.off)
            nxt = self.get(d.attrs["DW_AT_type"])
            if nxt is None:
                break
            d = nxt
        return d

    def typedef_chain(self, d: Die) -> list[str]:
        chain, seen = [], set()
        while d is not None and d.off not in seen:
            seen.add(d.off)
            chain.append(f"{d.tag[7:]} {d.attrs.get('DW_AT_name', '(anonymous)')}"
                         + (f" (byte_size {self.num(d, 'DW_AT_byte_size')})" if "DW_AT_byte_size" in d.attrs else ""))
            if "DW_AT_type" not in d.attrs:
                break
            d = self.get(d.attrs["DW_AT_type"])
        return chain

    def cu_of(self, d: Die) -> Die | None:
        """The compile unit a DIE belongs to: readelf prints CUs in offset order, so the owner is the last CU whose offset is <= the DIE's."""
        offs = sorted(c.off for c in self.cus)
        if d.off < offs[0]:
            return None
        k = bisect.bisect_right(offs, d.off) - 1
        return self.get(offs[k])

    # ---- CU helpers --------------------------------------------------------------
    def cu_files(self, cu: Die) -> dict | None:
        off = self.num(cu, "DW_AT_stmt_list")
        return self.file_tables.get(off) if off is not None else None

    def file_name(self, cu: Die, idx: int | None) -> str | None:
        if idx is None:
            return None
        t = self.cu_files(cu)
        if not t or idx not in t["files"]:
            return f"file#{idx}"
        f = t["files"][idx]
        return f["name"]

    def descendant_tags(self, d: Die, tags: tuple[str, ...]):
        out = []
        st = list(d.children)
        while st:
            x = st.pop(0)
            if x.tag in tags:
                out.append(x)
            st = x.children + st
        return out

    def functions(self, cu: Die):
        """DW_TAG_subprogram entries of this CU (any depth below the CU root)."""
        return self.descendant_tags(cu, ("DW_TAG_subprogram",))

    def inlined_copies(self, fn: Die) -> list[dict]:
        """Every DW_TAG_inlined_subroutine that is a copy of this DIE: where an always-inlined function actually lives.

        The copy's DW_AT_abstract_origin may name this DIE directly, or an intermediate abstract DIE that carries the same
        DW_AT_name; both are matched, and a name-match is labelled as such rather than passed off as a DIE reference."""
        out = []
        for cu in self.cus:
            for top in self.functions(cu):
                for i in self.inlines_of(top):
                    o = self.get(i.attrs.get("DW_AT_abstract_origin"))
                    if o is not None and o.off == fn.off:
                        how = "DW_AT_abstract_origin"
                    elif (o.attrs.get("DW_AT_name") if o else None) == fn.attrs.get("DW_AT_name") and fn.attrs.get("DW_AT_name"):
                        how = "name match (its abstract_origin names another DIE with the same DW_AT_name)"
                    else:
                        continue
                    out.append({"caller": top.attrs.get("DW_AT_name"), "caller_cu": cu.attrs.get("DW_AT_name"),
                                "caller_ranges": self.ranges_of(top),
                                "call_file": self.file_name(cu, self.num(i, "DW_AT_call_file")),
                                "call_line": i.attrs.get("DW_AT_call_line"), "ranges": self.ranges_of(i),
                                "how": how})
        return out

    def inlines_of(self, fn: Die):
        return self.descendant_tags(fn, ("DW_TAG_inlined_subroutine",))


# ---------------------------------------------------------------- records


def func_record(D: Dwarf, cu: Die, fn: Die) -> dict:
    rng = D.ranges_of(fn)
    params = [c for c in fn.children if c.tag == "DW_TAG_formal_parameter"]
    locs, blocks, unnamed = [], [], 0
    for c in D.descendant_tags(fn, ("DW_TAG_variable",)):
        if "DW_AT_name" not in c.attrs:
            unnamed += 1            # compiler-generated DIE (no source name): counted, never printed as a local
            continue
        rec = {"name": c.attrs.get("DW_AT_name"), "type": D.typename(c.attrs.get("DW_AT_type")),
               "decl_line": c.attrs.get("DW_AT_decl_line"), "location": c.attrs.get("DW_AT_location"),
               "static": "DW_OP_addr" in c.attrs.get("DW_AT_location", "") or "DW_AT_external" in c.attrs,
               "abstract_origin": "DW_AT_abstract_origin" in c.attrs}
        (locs if c.depth == fn.depth + 1 else blocks).append(rec)
    inl = []
    for i in D.inlines_of(fn):
        origin = D.get(i.attrs.get("DW_AT_abstract_origin"))
        inl.append({"name": i.attrs.get("DW_AT_name") or (origin.attrs.get("DW_AT_name") if origin else None),
                    "call_line": i.attrs.get("DW_AT_call_line"), "call_file": i.attrs.get("DW_AT_call_file"),
                    "origin_tag": origin.tag if origin else None, "ranges": D.ranges_of(i),
                    "cloned": "DW_AT_MIPS_clone_origin" in i.attrs})
    return {"name": fn.attrs.get("DW_AT_name", "(no DW_AT_name)"), "off": fn.off,
            "decl_file": D.file_name(cu, D.num(fn, "DW_AT_decl_file")), "decl_line": fn.attrs.get("DW_AT_decl_line"),
            "external": "DW_AT_external" in fn.attrs, "abstract": "DW_AT_abstract_origin" in fn.attrs,
            "inline_attr": fn.attrs.get("DW_AT_inline"), "ranges": rng,
            "linkage": "DW_AT_external present (external linkage)" if "DW_AT_external" in fn.attrs
                       else "no DW_AT_external (static/local linkage when it has a body)",
            "opt_level": fn.attrs.get("DW_AT_HP_opt_level"),
            "return_type": D.typename(fn.attrs.get("DW_AT_type")),
            "params": [{"i": k, "name": p.attrs.get("DW_AT_name"), "type": D.typename(p.attrs.get("DW_AT_type")),
                        "decl_line": p.attrs.get("DW_AT_decl_line"), "location": p.attrs.get("DW_AT_location")}
                       for k, p in enumerate(params)],
            "locals": locs, "block_locals": blocks, "inlined": inl, "unnamed_variable_dies": unnamed,
            "inlined_only": rng is None and fn.attrs.get("DW_AT_inline") is not None,
            "no_body": rng is None}


def var_record(D: Dwarf, cu: Die, v: Die) -> dict:
    loc = v.attrs.get("DW_AT_location", "")
    m = re.search(r"DW_OP_addr: ([0-9a-f]+)", loc)
    return {"name": v.attrs.get("DW_AT_name", "(no DW_AT_name)"), "decl_file": D.file_name(cu, D.num(v, "DW_AT_decl_file")),
            "decl_line": v.attrs.get("DW_AT_decl_line"), "type": D.typename(v.attrs.get("DW_AT_type")),
            "address": int(m.group(1), 16) if m else None, "location": loc,
            "external": "DW_AT_external" in v.attrs, "const_value": v.attrs.get("DW_AT_const_value"),
            "abstract_origin": "DW_AT_abstract_origin" in v.attrs}


def match_cus(D: Dwarf, name: str) -> list[Die]:
    exact = [c for c in D.cus if c.attrs.get("DW_AT_name", "").split("/")[-1] == name]
    if exact:
        return exact
    return [c for c in D.cus if name in c.attrs.get("DW_AT_name", "")]


# ---------------------------------------------------------------- printing


NO_LOC = "no DW_AT_location on this DIE"


def rng_txt(rng) -> str:
    """Ranges exactly as readelf printed them; a pair printed with begin > end is said so, never reordered."""
    if rng is None:
        return "no range recorded"
    return " ".join(f"{a:#x}..{b:#x}" + (" (begin > end as recorded)" if b is not None and b < a else "")
                    for a, b in rng) or "empty range list"


def pr(tag: str, *lines: str):
    for l in lines:
        print(f"{l} [{tag}]")


def print_cu(D: Dwarf, cu: Die, want_funcs: bool = True):
    t = D.cu_files(cu)
    pr(D.info_tag, f"== CU {cu.attrs.get('DW_AT_name')} (DIE {cu.off:#x}) ==")
    pr(D.info_tag, f"   DW_AT_comp_dir = {cu.attrs.get('DW_AT_comp_dir')}, DW_AT_language = {cu.attrs.get('DW_AT_language')}, "
                   f"DW_AT_producer = {cu.attrs.get('DW_AT_producer')}", )
    if t:
        dirs = ", ".join(f"{k}={v}" for k, v in sorted(t["dirs"].items())) or "none"
        pr(D.rawline_tag, f"   .debug_line at DW_AT_stmt_list {D.num(cu, 'DW_AT_stmt_list'):#x}: DWARF version {t['version']}, "
                          f"directories {dirs}")
        for k, f in sorted(t["files"].items()):
            pr(D.rawline_tag, f"     file[{k}] dir={f['dir']} {f['name']}")
    else:
        pr(D.rawline_tag, "   no .debug_line table found for this CU (no DW_AT_stmt_list, or no table at that offset)")
    fns = [func_record(D, cu, f) for f in D.functions(cu)]
    if want_funcs:
        pr(D.info_tag, f"   {len(fns)} DW_TAG_subprogram DIE(s) in this CU:")
        for f in fns:
            rng = ("no out-of-line body (inlined only)" if f["inlined_only"]
                   else "no address range recorded" if f["no_body"] else rng_txt(f["ranges"]))
            pr(D.info_tag, f"   FUNC {f['name']}  {f['decl_file']}:{f['decl_line']}  {rng}  [{f['linkage']}]"
                           + (f"  DW_AT_inline={f['inline_attr']}" if f["inline_attr"] else "")
                           + (f"  DW_AT_HP_opt_level={f['opt_level']}" if f["opt_level"] else ""))
            if f["abstract"]:
                pr(D.info_tag, "        (this DIE refers to a DW_AT_abstract_origin: the description is shared)")
            if f["inlined_only"]:
                pr(D.info_tag, f"        this DIE is the shared description of an always-inlined function: no DW_AT_low_pc, and its "
                               f"parameters/locals carry no DW_AT_location here -- the registers are on the "
                               f"DW_TAG_inlined_subroutine copies in the calling functions (--cu lists them as 'inlined {f['name']}')")
            for p in f["params"]:
                pr(D.info_tag, f"        arg{p['i']} {p['type']} {p['name']}  decl_line={p['decl_line']}  "
                               f"location={p['location'] or NO_LOC}")
            if not f["params"]:
                pr(D.info_tag, f"        no DW_TAG_formal_parameter; return type {f['return_type']}")
            for v in f["locals"]:
                pr(D.info_tag, f"        local {v['type']} {v['name']}  decl_line={v['decl_line']}  location={v['location'] or NO_LOC}"
                               + ("  [static: DW_OP_addr]" if v["static"] else ""))
            for v in f["block_locals"]:
                pr(D.info_tag, f"        block-local {v['type']} {v['name']}  decl_line={v['decl_line']}  "
                               f"location={v['location'] or NO_LOC}"
                               + ("  [static: DW_OP_addr]" if v["static"] else ""))
            for i in f["inlined"]:
                rng2 = rng_txt(i["ranges"])
                pr(D.info_tag, f"        inlined {i['name']}  called at file[{i['call_file']}] line {i['call_line']}  {rng2}"
                               + ("  (clone: DW_AT_MIPS_clone_origin)" if i["cloned"] else ""))
            if not f["inlined"]:
                pr(D.info_tag, "        no DW_TAG_inlined_subroutine under this DIE")
            if f["unnamed_variable_dies"]:
                pr(D.info_tag, f"        {f['unnamed_variable_dies']} DW_TAG_variable DIE(s) with no DW_AT_name "
                               f"(compiler-generated, not printed as locals)")
    globs = [var_record(D, cu, v) for v in cu.children if v.tag == "DW_TAG_variable"]
    pr(D.info_tag, f"   {len(globs)} DW_TAG_variable DIE(s) at the CU level:")
    for v in globs:
        pr(D.info_tag, f"   GLOBAL {v['name']}  {v['decl_file']}:{v['decl_line']}  {v['type']}  "
                       f"address {hex(v['address']) if v['address'] is not None else 'no DW_OP_addr in DW_AT_location'}  "
                       f"{'DW_AT_external' if v['external'] else 'no DW_AT_external (static)'}")


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("elf")
    ap.add_argument("--cu", default=None, metavar="NAME", help="compile unit whose DW_AT_name is (or contains) NAME")
    ap.add_argument("--func", default=None, metavar="NAME", help="line-table order of one function")
    ap.add_argument("--type", default=None, metavar="NAME", help="struct/union/enum/typedef layout")
    ap.add_argument("--producer", action="store_true", help="DW_AT_producer and recorded compile flags per CU")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--gnu-readelf", default=None, help=f"GNU readelf for the DWARF dump (default {DEFAULT_GNU_READELF})")
    ap.add_argument("--readelf", default=None, help="tiarmreadelf for the CPU_arch gate")
    a = ap.parse_args()

    elf = Path(a.elf)
    if not elf.is_file():
        die(f"no such file: {elf}")
    readelf_ti = a.readelf or tool("tiarmreadelf")
    if not readelf_ti:
        die("tiarmreadelf not found (needed for the CPU_arch gate; set FUNC_DISASM_TOOLS or pass --readelf)")
    gnu = a.gnu_readelf or (tool("readelf") or DEFAULT_GNU_READELF)
    src = Sources(elf)
    D = Dwarf(elf, gnu, readelf_ti, src)

    out: dict = {"elf": str(elf), "cpu_arch": D.core, "sources": src.list}
    text: list[str] = []
    rc = 0

    if a.producer:
        cus = match_cus(D, a.cu) if a.cu else D.cus
        if a.cu and not cus:
            die(f"no compile unit name matches {a.cu!r} ({len(D.cus)} CUs in the image)")
        prod = []
        for cu in cus:
            per_fn = {}
            for fn in D.functions(cu):
                for k in ("DW_AT_HP_opt_level", "DW_AT_MIPS_clone_origin"):
                    if k in fn.attrs:
                        e = per_fn.setdefault(k, {"functions": 0, "values": []})
                        e["functions"] += 1
                        if k == "DW_AT_HP_opt_level":
                            e["values"].append(fn.attrs[k].split("\t")[0].split(" ")[0])
            flags = {**per_fn}
            for k in ("DW_AT_MIPS_has_inlines",):
                if k in cu.attrs:
                    flags[k] = cu.attrs[k]
            prod.append({"cu": cu.attrs.get("DW_AT_name"), "off": cu.off, "producer": cu.attrs.get("DW_AT_producer"),
                         "language": cu.attrs.get("DW_AT_language"), "comp_dir": cu.attrs.get("DW_AT_comp_dir"),
                         "flags": flags})
        out["producer"] = prod
        if not a.json:
            n_noprod = sum(1 for p in prod if not p["producer"])
            text.append(f"{len(prod)} compile unit(s) listed, {n_noprod} without DW_AT_producer; flags below are what "
                        f"the image's DWARF actually records")
            for p in prod:
                text.append(f"CU {p['cu']} (DIE {p['off']:#x}):")
                text.append(f"  DW_AT_producer = {p['producer'] if p['producer'] else 'ABSENT'}")
                text.append(f"  DW_AT_language = {p['language']}, DW_AT_comp_dir = {p['comp_dir']}")
                parts = []
                for k, v in sorted(p["flags"].items()):
                    if isinstance(v, dict):
                        vals = ", ".join(sorted(set(v["values"]))) if v["values"] else "-"
                        parts.append(f"{k} on {v['functions']} function(s), values recorded: {vals}")
                    else:
                        parts.append(f"{k}={v} (CU level)")
                text.append("  compile flags recorded in DWARF: " + ("; ".join(parts) if parts else "no compile flags recorded"))
                text.append("  DW_AT_HP_opt_level values are printed exactly as recorded; this tool does not decode that vendor attribute"
                            " (no -O flag string is stored in the image)")
    if a.cu:
        cus = match_cus(D, a.cu)
        if not cus:
            die(f"no compile unit name matches {a.cu!r} ({len(D.cus)} CUs in the image)")
        if len(cus) > 1:
            text.append(f"NOTE --cu {a.cu!r} matches {len(cus)} compile units: " + ", ".join(c.attrs.get("DW_AT_name", "?") for c in cus))
        data = []
        for cu in cus:
            data.append({"cu": cu.attrs.get("DW_AT_name"), "off": cu.off,
                         "files": [dict(index=k, **v) for k, v in sorted((D.cu_files(cu) or {"files": {}})["files"].items())],
                         "line_table_version": (D.cu_files(cu) or {}).get("version"),
                         "functions": [func_record(D, cu, f) for f in D.functions(cu)],
                         "globals": [var_record(D, cu, v) for v in cu.children if v.tag == "DW_TAG_variable"]})
        out["cu"] = data
    if a.type:
        want = [d for d in D.dies if d.attrs.get("DW_AT_name") == a.type and d.tag in
                ("DW_TAG_typedef", "DW_TAG_structure_type", "DW_TAG_union_type", "DW_TAG_enumeration_type")]
        if not want:
            die(f"no DW_TAG_typedef/structure/union/enumeration DIE named {a.type!r} in .debug_info "
                f"({len(D.dies)} DIEs scanned)")
        # follow the typedef chain to the DIE that actually carries the layout: a typedef DIE has no members of its own
        targets: dict[int, dict] = {}
        for d in want:
            tgt = D.resolve_target(d)
            rec = targets.setdefault(tgt.off, {"die": tgt.off, "tag": tgt.tag, "name": tgt.attrs.get("DW_AT_name"),
                                               "byte_size": tgt.attrs.get("DW_AT_byte_size"), "via": [], "decl": None,
                                               "members": [], "enumerators": [],
                                               "type": D.typename(f"<{tgt.off:#x}>")})
            rec["via"].append({"die": d.off, "tag": d.tag, "name": d.attrs.get("DW_AT_name"),
                               "chain": D.typedef_chain(d)})
            if "DW_AT_decl_file" in tgt.attrs and rec["decl"] is None:
                cu = D.cu_of(tgt)
                rec["decl"] = (f"{D.file_name(cu, D.num(tgt, 'DW_AT_decl_file'))}:{D.num(tgt, 'DW_AT_decl_line')}"
                               if cu else "DW_AT_decl_file recorded, CU not determined")
        for m in targets.values():
            tgt = D.index[m["die"]]
            for mem in tgt.children:
                if mem.tag == "DW_TAG_member":
                    off_attr = mem.attrs.get("DW_AT_data_member_location")
                    m["members"].append({"name": mem.attrs.get("DW_AT_name"), "offset_raw": off_attr,
                                         "offset": D.num(mem, "DW_AT_data_member_location"),
                                         "type": D.typename(mem.attrs.get("DW_AT_type")),
                                         "size": D.size_of(mem.attrs.get("DW_AT_type")),
                                         "bitfield": [k for k in mem.attrs if k.startswith("DW_AT_bit_")]})
                elif mem.tag == "DW_TAG_enumerator":
                    m["enumerators"].append({"name": mem.attrs.get("DW_AT_name"), "value": mem.attrs.get("DW_AT_const_value")})
        out["type"] = list(targets.values())
    if a.func:
        hits = []
        for cu in D.cus:
            for fn in D.functions(cu):
                if fn.attrs.get("DW_AT_name") == a.func:
                    hits.append((cu, fn))
        if not hits:
            names = sorted({f.attrs.get("DW_AT_name") or "" for cu in D.cus for f in D.functions(cu)})
            near = [n for n in names if a.func[:6] in n][:10]
            die(f"no DW_TAG_subprogram named {a.func!r} in .debug_info" + (f"; names containing {a.func[:6]!r}: {', '.join(near)}" if near else ""))
        fns = []
        for cu, fn in hits:
            r = func_record(D, cu, fn)
            r["cu"] = cu.attrs.get("DW_AT_name")
            r["lines"] = []
            r["inlined_in"] = D.inlined_copies(fn) if r["ranges"] is None else []
            if r["ranges"] is None:
                r["lines_note"] = ("no out-of-line body: the function exists only as inlined copies, so it has no line table of its own "
                                   "(the addresses are attributed to the enclosing function)")
                rc = 2
            else:
                for a0, b0 in r["ranges"]:
                    lo, hi = (a0, b0) if b0 is not None else (a0, a0 + 1)
                    r["lines"] += [{"addr": row["addr"], "file": row["file"], "line": row["line"], "cu_of_row": row["cu"], "rest": row["rest"]}
                                   for row in D.lines if lo <= row["addr"] < hi]
                r["lines"].sort(key=lambda x: x["addr"])
                if not r["lines"]:
                    r["lines_note"] = "the function has an address range but no line-table row inside it (no .debug_line rows in that range)"
            fns.append(r)
        out["func"] = fns

    if not any([a.producer, a.cu, a.type, a.func]):
        idx = [{"cu": cu.attrs.get("DW_AT_name"), "off": cu.off, "producer": cu.attrs.get("DW_AT_producer") is not None,
                "functions": len(D.functions(cu)), "inlined": len(D.descendant_tags(cu, ("DW_TAG_inlined_subroutine",))),
                "globals": sum(1 for c in cu.children if c.tag == "DW_TAG_variable")} for cu in D.cus]
        out["index"] = idx

    if a.json:
        print(json.dumps(out, indent=1, default=str))
        return rc

    for l in src.header():
        print(l)
    print(f"dwarf_facts: {elf.name}  CPU_arch {D.core} [{D.core_tag}] (core gate: TI readelf; DWARF: GNU readelf, used for nothing else) "
          f"[{D.info_tag}]; {len(D.cus)} compile units, {len(D.dies)} DIEs, {len(D.lines)} line-table rows"
          + f", {D.view_rows} view-marker row(s) with no address (not usable for address->line)"
          + (f", {len(D.bad_lines)} line-table row(s) NOT parsed: " + " | ".join(D.bad_lines[:3]) if D.bad_lines else "")
          + f" [{D.dline_tag}]")
    for l in text:
        print(l)
    if "cu" in out:
        for c in out["cu"]:
            cu = D.index[c["off"]]
            print_cu(D, cu)
    if "type" in out:
        if len(out["type"]) > 1:
            print(f"NOTE {a.type!r} is described by {len(out['type'])} separate DIEs (one per compile unit that includes the "
                  f"header); each is printed as its own DIE [{D.info_tag}]")
        for t2 in out["type"]:
            via = ", ".join(f"{v['tag'][7:]} {v['name']} (DIE {v['die']:#x})" for v in t2["via"])
            print(f"== type {a.type}: layout is on {t2['tag']} at DIE {t2['die']:#x}"
                  + (f" named {t2['name']}" if t2["name"] else " (anonymous)")
                  + (f" byte_size {t2['byte_size']}" if t2["byte_size"] else "")
                  + (f", declared at {t2['decl']}" if t2["decl"] else "") + f"; reached from: {via} [{D.info_tag}]")
            for v in t2["via"]:
                chain = " -> ".join(v["chain"])
                print(("   typedef chain: " if len(v["chain"]) > 1 else "   ") + chain + f" [{D.info_tag}]")
            for m in t2["members"]:
                bf = ("  bitfield " + ",".join(m["bitfield"])) if m["bitfield"] else ""
                print(f"   +{m['offset'] if m['offset'] is not None else m['offset_raw']}  {m['name']}  {m['type']}"
                      + (f"  size {m['size']}" if m["size"] is not None else "  size not recorded on the type DIE")
                      + bf + f" [{D.info_tag}]")
            for e in t2["enumerators"]:
                print(f"   {e['name']} = {e['value']} [{D.info_tag}]")
            if not t2["members"] and not t2["enumerators"]:
                print(f"   no DW_TAG_member / DW_TAG_enumerator children on this DIE: the type is only forward-declared "
                      f"in the compile unit(s) that reached it [{D.info_tag}]")
    if "func" in out:
        for f in out["func"]:
            rng = rng_txt(f["ranges"]) if f["ranges"] else "none"
            print(f"== func {f['name']} (CU {f['cu']}, {f['decl_file']}:{f['decl_line']}) ranges {rng} [{D.info_tag}]")
            if f.get("lines_note"):
                print(f"   {f['lines_note']} [{D.dline_tag}]")
            for c in f.get("inlined_in", []):
                print(f"   inlined copy in {c['caller']} (CU {c['caller_cu']}, {c['caller_ranges'] and rng_txt(c['caller_ranges'])}, "
                      f"called at {c['call_file']}:{c['call_line']}) own range {rng_txt(c['ranges'])} "
                      f"[matched by {c['how']}] [{D.info_tag}]")
            if f.get("inlined_in") == [] and f.get("lines_note"):
                print(f"   no DW_TAG_inlined_subroutine naming this function anywhere in .debug_info: DWARF records the "
                      f"description but no copy of it [{D.info_tag}]")
            prev = None
            n_noline = 0
            for row in f["lines"]:
                if (row["file"], row["line"]) != prev:
                    lab = f":{row['line']}" if row["line"] is not None else "  (no line number recorded on this row)"
                    print(f"   {row['addr']:#x}  {row['file']}{lab}" +
                          (f"  [{row['rest']}]" if row["rest"] else "") + f" [{D.dline_tag}]")
                    prev = (row["file"], row["line"])
                if row["line"] is None:
                    n_noline += 1
            if f["ranges"] is not None:
                print(f"   {len(f['lines'])} line-table row(s) in range ({n_noline} carry no line number); rows whose file:line "
                      f"repeats the previous row are collapsed in this print; the bracket is readelf's own column "
                      f"(x = statement row); a file name longer than readelf's column is printed clipped, as it printed it "
                      f"[{D.dline_tag}]")
    if "index" in out:
        for i in out["index"]:
            print(f"CU {i['cu']} (DIE {i['off']:#x}): {i['functions']} subprogram DIE(s), {i['inlined']} inlined subroutine(s), "
                  f"{i['globals']} CU-level variable(s), DW_AT_producer {'present' if i['producer'] else 'ABSENT'} [{D.info_tag}]")
    print("scope: these are DWARF attribute values as readelf printed them; type strings are built from DW_AT_type references by this tool. "
          "DWARF says what the compiler saw at the recorded optimization level, not what the code does. "
          "NOT established here: what any of it does at run time.")
    return rc


if __name__ == "__main__":
    sys.exit(main())
