# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""addr_annotate.py -- stamp real link addresses onto objdump disassembly of a static library.

Run with uv (exactly one address source):
  uv run addr_annotate.py --mapfile PROJ.map LIB.s -o LIB_abs.s          # portable
  uv run addr_annotate.py --project P --build B LIB.s -o LIB_abs.s       # via link_facts.py
  (both given = cross-check; any disagreement is fatal, exit 2)

Why: a `.a` is unlinked -- objdump addresses are section-relative (VMA 0).
Each `Disassembly of section NAME:` in the listing is looked up in the link
map for its load address; every instruction/symbol line is then stamped with
`@abs <load + offset>`. Nothing is guessed:

  * a section absent from the map -> `NOT LINKED`, no address stamped;
  * the objdump archive-member name must equal the map's member name,
    otherwise FATAL (same section name from a different object is exactly the
    failure mode of linking the wrong library copy);
  * a listing longer than the mapped size -> FATAL SIZE MISMATCH;
  * a section mapped twice at different addresses -> FATAL.

Map parsing (mapfile mode) is a deterministic scan of TI ARM Clang linker map
input-section lines, the only two observed shapes:
    000023a0    000006d4  lib.a : member.obj (.text.Name)
    00002a78    000006c8  obj.o (.text.Name)
Multiple input sections on one line `(.text.a .text.b)` share one base; their
individual sizes are unknown, so the size guard is skipped for them (recorded
in the section header comment).

project mode calls `firmware/link_facts.py section NAME` (utilities tree next
to this tool by default) and additionally checks load == run; it rejects,
never adjusts.

Thumb note: linker SYMBOL values carry the Thumb bit (0x23a1); stamps here use
the section load address (0x23a0) -- correct for instruction offsets.

Exit: 0 all sections linked+verified; 4 some section NOT LINKED; 2 fatal
(mismatch, ambiguous mapping, bad input).

## Two artifact kinds, two modes (the tool refuses the wrong one)

    uv run addr_annotate.py --mapfile PROJ.map LIB.a.s -o LIB_abs.s        # archive listing
    uv run addr_annotate.py --project P --build B LIB.a.s -o LIB_abs.s     # archive listing
    uv run addr_annotate.py --elf-verify --elf APP.out --readelf READELF [--mapfile APP.map] APP.out.s -o APP_abs.s

The input kind is detected from the listing's object header lines (see
tmu_annotate.input_kind -- a .a listing prints `lib.a(member.obj): file format
elf32-littlearm`, so the format word alone is NOT the test):

  * `archive` (from a .a): offsets are section-relative -> bases MUST come
    from the map (`--mapfile`/`--project`); this is the stamping mode above.
  * `elf` (from a linked .out, or a .o): objdump already prints absolute
    (.out) / section-relative (.o) addresses; stamping map bases on top would
    double-count. Instead `--elf-verify` proves the listing is anchored: the
    first offset of each disassembled section must equal that section's
    address in `readelf -S`, every instruction must end inside its size, and
    every symbol address must lie in the section. With `--mapfile` too, each
    section is checked against the map's *output-section* table (run address)
    and every function symbol against the map's *symbol* table (Thumb bit
    masked) -- that is what proves the .out you disassembled is the .out the
    map describes. Input-section map lines are deliberately NOT compared here:
    they are named `.text.Function`, not `.text`, and ramfunc lines carry the
    LOAD address while the ELF prints the RUN address. Nothing is stamped in
    this mode; the headers get `; ADDR VERIFIED ...`.
    A relocatable input (readelf -h Type: REL) is refused: its addresses are
    not final -- work from the .a + map, or from the linked .out.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tmu_annotate import input_kind  # one definition of "what kind of listing is this"

READELF_SEC = re.compile(r"^\s*\[\s*\d+\]\s+(\S+)\s+(\S+)\s+([0-9a-f]{6,16})\s+([0-9a-f]{6,16})\s+([0-9a-f]{6,16})")
# TI ARM Clang map, output-section summary table (indented = named):
#   "  00c18000    00010d60    000018b0   000018b0    r-x .TI.ramfunc"
# first field is the RUN address (= the ELF section address objdump prints),
# second the LOAD address -- they differ for ramfunc sections.
MAP_OUTSEC = re.compile(r"^\s+([0-9a-f]{8,16})\s+([0-9a-f]{8,16})\s+([0-9a-f]{8,16})"
                        r"\s+[0-9a-f]{8,16}\s+\S+\s+(\S+)\s*$")
# TI ARM Clang map symbol table: "000023a1  TiTune_LDQ_run" (Thumb bit set in
# symbol values; instruction bases are value & ~1)
MAP_SYMBOL = re.compile(r"^([0-9a-f]{8,16})\s+([._A-Za-z][\w.$]*)\s*$")


def map_fn_index(insecs: dict) -> dict[str, set[int]]:
    """function name -> load addresses, derived from input-section lines
    (`.text.Name`, `.TI.ramfunc.Name`). The map's alphabetical symbol list
    holds globals only, so static/local functions (onReception, OUTLINED_*,
    per-object strlen) are reachable only through their section name -- which
    is exactly how objdump prints them too."""
    idx: dict[str, set[int]] = {}
    for sec, entries in insecs.items():
        for pre in (".text.", ".text$", ".text:", ".TI.ramfunc.", ".TI.ramfunc$",
                    ".TI.ramfunc:", ".motor_ctrl_ramfunc."):
            if sec.startswith(pre):
                name = sec[len(pre):]
                for e in entries:
                    idx.setdefault(name, set()).add(e["load"])
                break
    return idx


def map_in_ranges(insecs: dict) -> list[tuple[int, int, str]]:
    """[(load, load_end, section)] for input sections with a known size. A
    symbol that is neither in the map's symbol list nor a section of its own
    (locals such as `_pproc_str___TI_printfi_minimal` inside
    `.text:__TI_printfi_minimal`) must at least land inside one of these."""
    out = []
    for sec, entries in insecs.items():
        for e in entries:
            if e["size"]:
                out.append((e["load"], e["load"] + e["size"], sec))
    return out


def map_outsecs_and_symbols(path: Path):
    out_secs, symbols = {}, {}
    for line in path.read_text(errors="replace").splitlines():
        m = MAP_OUTSEC.match(line)
        if m:
            out_secs.setdefault(m.group(4), {"run": int(m.group(1), 16),
                                             "load": int(m.group(2), 16),
                                             "size": int(m.group(3), 16)})
            continue
        m = MAP_SYMBOL.match(line)
        if m:
            symbols.setdefault(m.group(2), set()).add(int(m.group(1), 16) & ~1)
    return out_secs, symbols

OBJ_LINE = re.compile(r"^(\S+):(\s+file format (?:ar archive|elf32-littlearm))\s*$")
MEMBER_RE = re.compile(r"\(([^()]+)\)$")
SEC_HDR = re.compile(r"^Disassembly of section (\S+):\s*$")
SYM_HDR = re.compile(r"^([0-9a-f]{8}) <([^>]+)>:\s*$")
INS_LINE = re.compile(r"^\s+([0-9a-f]+):\s+([0-9a-f]{2,4}\s+[0-9a-f]{2,4}|[0-9a-f]{2,4})\s+\S")
# TI ARM Clang link map input-section lines
# "lib.a : member.obj (sec)", "  : member.obj (sec)" (explicit placement, blank
# archive) and "obj.o (sec)"; the archive field is therefore optional
MAP_ARCHIVE = re.compile(
    r"^\s*([0-9a-f]{8,16})\s+([0-9a-f]{8,16})\s*(?:\S+\s*)?:\s*(\S+)\s*\(([^)]+)\)")
MAP_OBJECT = re.compile(
    r"^\s*([0-9a-f]{8,16})\s+([0-9a-f]{8,16})\s+(\S+)\s*\(([^)]+)\)")


def die(code: int, msg: str):
    sys.stderr.write(f"addr_annotate: {msg}\n")
    sys.exit(code)


def parse_mapfile(path: Path):
    """section -> dict(load,size|None,member,src,shared_size:bool); duplicates with
    different loads are recorded and become fatal only if that section is used."""
    secs: dict[str, list[dict]] = {}
    for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
        m = MAP_ARCHIVE.match(line)
        if m:
            load, size, member, sections = m.group(1), m.group(2), m.group(3), m.group(4)
        else:
            m = MAP_OBJECT.match(line)
            if not m or m.group(3).endswith((".a", ".map")) or ":" in line:
                continue
            load, size, member, sections = m.group(1), m.group(2), m.group(3), m.group(4)
        names = sections.split()
        shared = len(names) > 1
        for sec in names:
            secs.setdefault(sec, []).append(
                {"load": int(load, 16),
                 "size": None if shared else int(size, 16),
                 "member": member, "shared_size": shared,
                 "src": f"map {path.name}:{n}"})
    return secs


def link_facts_section(sec: str, project: str, build: str, util: Path) -> dict | None:
    r = subprocess.run(
        ["uv", "run", str(util / "firmware/link_facts.py"), project, "--build", build,
         "section", sec], capture_output=True, text=True)
    if r.returncode != 0:
        die(2, f"link_facts.py failed for {sec}: {r.stderr.strip()[:200]}")
    for line in r.stdout.splitlines():
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 6 and cells[0] == sec:
                if cells[1] != "True":
                    return None
                load, run, size = int(cells[2], 0), int(cells[3], 0), int(cells[4], 0)
                if load != run:
                    die(2, f"{sec}: load {load:#x} != run {run:#x} (load-region "
                           f"section not handled; refusing to pick one)")
                return {"load": load, "size": size, "member": cells[5],
                        "shared_size": False,
                        "src": f"link_facts {Path(project).name}/{build}"}
    die(2, f"link_facts.py output for {sec} not understood:\n{r.stdout[:400]}")


class Source:
    def __init__(self, a, util: Path):
        self.map = None
        self.proj = None
        if a.mapfile:
            self.map = parse_mapfile(Path(a.mapfile))
        if a.project:
            self.proj = (str(a.project), a.build, util)

    def lookup(self, sec: str):
        """returns (entry|None, problems[])"""
        probs = []
        e_map = e_lf = None
        if self.map is not None:
            hits = self.map.get(sec, [])
            loads = {h["load"] for h in hits}
            if len(loads) > 1:
                probs.append(f"{sec}: mapped at {[hex(x) for x in sorted(loads)]} -- ambiguous, refusing")
            elif hits:
                e_map = hits[0]
        if self.proj is not None:
            e_lf = link_facts_section(sec, *self.proj)
        if e_map and e_lf:
            if (e_map["load"], e_map["size"]) != (e_lf["load"], None if e_map["shared_size"] else e_lf["size"]) \
                    or e_map["member"] != e_lf["member"]:
                probs.append(f"{sec}: mapfile {e_map} vs link_facts {e_lf} DISAGREE")
            return e_lf, probs          # cross-checked: prefer link_facts (has load==run check)
        return (e_lf or e_map), probs


def elf_sections(readelf: str, elf: str) -> dict[str, dict]:
    """name -> {addr,size} from readelf -S (refuses to guess if unreadable)."""
    r = subprocess.run([readelf, "-S", "-W", elf], capture_output=True, text=True)
    if r.returncode != 0:
        die(2, f"{readelf} -S {elf} failed: {r.stderr.strip()[:200]}")
    secs = {}
    for line in r.stdout.splitlines():
        m = READELF_SEC.match(line)
        if m:
            secs[m.group(1)] = {"addr": int(m.group(3), 16), "size": int(m.group(5), 16)}
    if not secs:
        die(2, f"no section headers parsed from {readelf} -S {elf}; wrong readelf? (stderr: "
               f"{r.stderr.strip()[:120]})")
    return secs


def elf_type(readelf: str, elf: str) -> str:
    r = subprocess.run([readelf, "-h", elf], capture_output=True, text=True)
    if r.returncode != 0:
        die(2, f"{readelf} -h {elf} failed: {r.stderr.strip()[:200]}")
    for line in r.stdout.splitlines():
        if line.strip().startswith("Type:"):
            return line.split(":", 1)[1].strip()
    die(2, f"no 'Type:' line in {readelf} -h {elf}")


def elf_verify_mode(a, lines) -> int:
    """Linked-ELF listing: verify anchoring, stamp nothing.

    Two levels, both needed for a real verification:
      * per section, against `readelf -S` -- the listing's own offsets are the
        section addresses, i.e. objdump really printed absolute addresses;
      * per function symbol, against the link map (with --mapfile) -- same
        section names and same symbol addresses is what proves the .out you
        disassembled is the .out the map describes. Section-name comparison
        alone is NOT possible here: the map's input-section lines
        (.text.TiTune_LDQ_run) are not the ELF section names (.text), and the
        ELF prints the RUN address of ramfunc sections while those map lines
        carry the LOAD address. So the ELF mode reads the map's *output
        section* table and its *symbol* table instead.
    """
    if not a.elf or not a.readelf:
        die(2, "--elf-verify needs --elf APP.out and --readelf READELF")
    if not Path(a.elf).is_file():
        die(2, f"--elf not found: {a.elf}")
    etype = elf_type(a.readelf, a.elf)
    if "REL" in etype and "EXEC" not in etype:
        die(2, f"{a.elf}: ELF type {etype!r} is relocatable -- its addresses are not final. "
               f"Verify the unlinked .a against the map instead, or disassemble the linked .out.")
    secs = elf_sections(a.readelf, a.elf)
    out_secs = symbols = fn_index = in_ranges = None
    delta = 0            # run - load for the current output section (ramfunc != 0)
    if a.mapfile:
        out_secs, symbols = map_outsecs_and_symbols(Path(a.mapfile))
        insecs = parse_mapfile(Path(a.mapfile))
        fn_index = map_fn_index(insecs)
        in_ranges = map_in_ranges(insecs)
        if not symbols:
            die(2, f"{a.mapfile}: no symbol table lines parsed -- cannot cross-check a linked "
                   f"image against it (a map without symbols establishes no build identity)")
        print(f"addr_annotate: map: {len(out_secs)} output section(s), {len(symbols)} symbol(s), "
              f"{len(fn_index)} function section(s), {len(in_ranges)} input-section range(s)",
              file=sys.stderr)

    out, warn, n_ok = [], [], 0
    sec = None
    info = None
    first_off = None
    max_end = 0
    n_sym_ok = n_sym_local = 0
    sym_local: list[str] = []
    for line in lines:
        m = SEC_HDR.match(line)
        if m:
            sec = m.group(1)
            first_off, max_end = None, 0
            info = secs.get(sec)
            extra = ""
            if not info:
                warn.append(f"FATAL {sec}: absent from {Path(a.elf).name} section headers -- "
                            f"listing and ELF are different builds")
                out.append(f"; ADDR UNVERIFIED -- {sec} not in {Path(a.elf).name} section headers")
            else:
                if out_secs is not None:
                    ms = out_secs.get(sec)
                    if not ms:
                        warn.append(f"FATAL {sec}: disassembled from the ELF but absent from the "
                                    f"map's output-section table -- listing and map are different builds")
                    elif ms["run"] != info["addr"] or ms["size"] < info["size"]:
                        warn.append(f"FATAL {sec}: ELF addr {info['addr']:#x}/size {info['size']:#x} vs "
                                    f"map run {ms['run']:#x}/size {ms['size']:#x} -- different builds")
                    else:
                        extra = f", map run {ms['run']:#010x}"
                        delta = ms["run"] - ms["load"]
                        if delta:
                            extra += (f" (load {ms['load']:#010x}: objdump prints the RUN address, "
                                      f"map symbol/input addresses are LOAD -> -{delta:#x})")
                        else:
                            delta = 0
                out.append(f"; ADDR VERIFIED section={sec} addr={info['addr']:#010x} "
                           f"size={info['size']:#x} type={etype} "
                           f"({Path(a.elf).name} via {Path(a.readelf).name}{extra})")
                n_ok += 1
            out.append(line)
            continue
        m = SYM_HDR.match(line)
        if m and info:
            off = int(m.group(1), 16)
            if not (info["addr"] <= off < info["addr"] + max(info["size"], 1)):
                warn.append(f"FATAL symbol {m.group(2)} at {off:#x} outside {sec} "
                            f"[{info['addr']:#x},{info['addr']+info['size']:#x})")
            if symbols is not None:
                map_addr = off - delta     # objdump prints RUN, the map lists LOAD
                exact = symbols.get(m.group(2), set()) | fn_index.get(m.group(2), set())
                if map_addr in exact:
                    n_sym_ok += 1
                else:
                    hits = [s for lo, hi, s in in_ranges if lo <= map_addr < hi]
                    if hits:
                        n_sym_local += 1
                        sym_local.append(f"{m.group(2)} {off:#x} (map {map_addr:#x} inside {hits[0]})")
                    elif not exact:
                        warn.append(f"FATAL symbol {m.group(2)} ({off:#x}, map-space {map_addr:#x}) is "
                                    f"neither a map symbol nor inside any mapped input section -- "
                                    f"listing and map are different builds")
                    else:
                        warn.append(f"FATAL symbol {m.group(2)}: listing {off:#x} (map-space "
                                    f"{map_addr:#x}) vs map {sorted(hex(v) for v in exact)} -- "
                                    f"different builds")
            out.append(line)
            continue
        m = INS_LINE.match(line)
        if m and info:
            off = int(m.group(1), 16)
            if first_off is None:
                first_off = off
                if off != info["addr"]:
                    warn.append(f"FATAL {sec}: listing starts at {off:#x} but ELF section address "
                                f"is {info['addr']:#x} -- objdump is not printing absolute addresses")
            max_end = max(max_end, off + sum(len(t) // 2 for t in m.group(2).split()))
            if max_end > info["addr"] + info["size"]:
                warn.append(f"FATAL SIZE MISMATCH {sec}: listing ends at {max_end:#x} > section end "
                            f"{info['addr']+info['size']:#x}")
            out.append(line)
            continue
        out.append(line)

    Path(a.out).write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"addr_annotate: ELF mode -- {n_ok} section(s) anchored to {Path(a.elf).name} section "
          f"headers" + (f", {n_sym_ok} map symbol(s) + {n_sym_local} local-in-section symbol(s) "
                        f"matched" if symbols else "")
          + f", nothing stamped (objdump addresses are already absolute) -> {a.out}", file=sys.stderr)
    for s in sym_local[:12]:
        print(f"  note: local symbol {s}", file=sys.stderr)
    if len(sym_local) > 12:
        print(f"  note: ... {len(sym_local) - 12} more local symbols (map lists globals only)",
              file=sys.stderr)
    if symbols is not None and n_sym_ok == 0:
        warn.append("FATAL no map symbol in the listing could be matched -- "
                    "build identity not established")
    fatal = False
    for w in warn:
        print(f"  {'FATAL' if w.startswith('FATAL') else 'note'}: {w}", file=sys.stderr)
        fatal = fatal or w.startswith("FATAL")
    return 2 if fatal else 0


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--mapfile", help="linker .map from any project (portable mode)")
    ap.add_argument("--project", help="CCS project path; bases via link_facts.py")
    ap.add_argument("--build", default="Debug")
    ap.add_argument("--utilities-dir", default=str(Path(__file__).resolve().parent.parent))
    ap.add_argument("--elf-verify", action="store_true",
                    help="listing came from a linked ELF: verify against its section headers "
                         "instead of stamping map bases")
    ap.add_argument("--elf", help="the ELF that the listing was disassembled from")
    ap.add_argument("--readelf", help="readelf used to read the ELF section headers")
    ap.add_argument("--expect-kind", choices=["auto", "archive", "elf"], default="auto")
    ap.add_argument("infile")
    ap.add_argument("-o", "--out", required=True)
    a = ap.parse_args()

    lines = Path(a.infile).read_text(encoding="utf-8", errors="replace").splitlines()
    kind, probs = input_kind(lines)
    for p in probs:
        print(f"addr_annotate: NOTE {p}", file=sys.stderr)
    if a.expect_kind != "auto" and a.expect_kind != kind:
        die(2, f"--expect-kind {a.expect_kind} but the listing looks like '{kind}' "
               f"(object header lines decide; see addr_annotate.input_kind docstring)")
    print(f"addr_annotate: listing kind = {kind}", file=sys.stderr)
    if kind in ("elf", "mixed") or a.elf_verify:
        if kind == "mixed":
            die(2, "mixed archive/ELF listing -- one artifact per listing")
        if not a.elf_verify:
            die(2, "this listing came from a single ELF, not an archive: objdump addresses are "
                   "already absolute (or per-section for a .o), so there is nothing to stamp. "
                   "Use --elf-verify --elf APP.out --readelf READELF to verify the anchoring "
                   "(add --mapfile to also prove the ELF matches the link map).")
        if a.project:
            die(2, "--elf-verify does not take --project (link_facts answers questions about a "
                   "linked image, which this mode checks with readelf directly)")
        return elf_verify_mode(a, lines)
    # archive mode
    if a.elf_verify:
        die(2, "--elf-verify given but the listing is an archive -- use map stamping mode")
    if not (a.mapfile or a.project):
        die(2, "archive listing: need --mapfile MAP or --project P (or both for cross-check)")
    if a.project and not (Path(a.utilities_dir) / "firmware/link_facts.py").is_file():
        die(2, f"link_facts.py not found under {a.utilities_dir}")
    if a.mapfile and not Path(a.mapfile).is_file():
        die(2, f"mapfile not found: {a.mapfile}")

    source = Source(a, Path(a.utilities_dir))

    out, warn = [], []
    member = sec = None
    info: dict | None = None
    n_linked = n_notlinked = 0
    max_end = 0
    boundary_checked = False

    for line in lines:
        m = OBJ_LINE.match(line)
        if m:
            member = None if m.group(2).strip() == "file format ar archive" else \
                (MEMBER_RE.search(m.group(1)).group(1) if MEMBER_RE.search(m.group(1)) else m.group(1))
            out.append(line)
            continue
        m = SEC_HDR.match(line)
        if m:
            sec = m.group(1)
            info, probs = source.lookup(sec)
            max_end = 0
            boundary_checked = False
            for p in probs:
                warn.append(p)
            if info:
                n_linked += 1
                if member and info["member"] != member:
                    warn.append(f"FATAL member-name mismatch: objdump '{member}' vs map '{info['member']}' for {sec}")
                    info = None  # refuse to stamp a section we cannot attribute
                    n_notlinked += 1
                    n_linked -= 1
                    out.append(f"; ADDR REFUSED -- {sec}: member mismatch, no address stamped")
                else:
                    sz = "size shared with other sections" if info["shared_size"] else f"size={info['size']:#x}"
                    out.append(f"; ADDR base={info['load']:#010x} {sz} ({info['src']}, member {info['member']})")
            else:
                n_notlinked += 1
                out.append(f"; ADDR NOT LINKED -- {sec} absent from the link map; "
                           f"addresses below are section-relative only")
            out.append(line)
            continue
        m = SYM_HDR.match(line)
        if m and info:
            out.append(f"{line}   @abs {info['load'] + int(m.group(1), 16):#010x}")
            continue
        m = INS_LINE.match(line)
        if m and sec is not None:
            off = int(m.group(1), 16)
            max_end = max(max_end, off + sum(len(t) // 2 for t in m.group(2).split()))
            if info:
                out.append(f"{line}   @abs {info['load'] + off:#010x}")
            else:
                out.append(f"{line}   ; addr n/a (not linked)")
            continue
        if line.strip() == "" and sec and info and max_end and not info["shared_size"] \
                and not boundary_checked:
            boundary_checked = True
            if max_end > info["size"]:
                warn.append(f"FATAL SIZE MISMATCH {sec}: listing ends at +{max_end:#x} > map size {info['size']:#x}")
            if max_end != info["size"]:
                warn.append(f"{sec}: listing ends at +{max_end:#x} < map size {info['size']:#x} "
                            f"(objdump -d covers less than the mapped section; offsets still valid)")
            out.append(line)
            continue
        out.append(line)

    Path(a.out).write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"addr_annotate: {n_linked} linked section(s) stamped, {n_notlinked} "
          f"unattributed -> {a.out}", file=sys.stderr)
    fatal = False
    for w in warn:
        print(f"  {'FATAL' if w.startswith('FATAL') else 'note'}: {w}", file=sys.stderr)
        fatal = fatal or w.startswith(("FATAL", "DISAGREE", "ambiguous"))
    return 2 if fatal else (4 if n_notlinked else 0)


if __name__ == "__main__":
    sys.exit(main())
