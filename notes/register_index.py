#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""register_index.py build PDF [--out DIR] | query --doc NAME (--address 0x50000000 | --register EPWM_TBCTL) [--field F]

A register index made from a TI register document by a program, never by a model (user 2026-11-24: register facts
must be exact; /pdf-analysis notes are for explanation, this index is for facts).
build: `pdftotext -layout` the PDF and parse, in the TI "Register Addendum" layout (AM261x SPRUJ94B):
  - "<Module> Instance Table": instance name -> physical base address;
  - "<n.n.n> <REG> Register (Offset = <hex>h) [reset = <hex>h]" and its description;
  - "<REG> Register Field Descriptions" tables: Bit, Field, Type, Reset, Description (continued over pages).
The scrambled column headers of the summary tables are not used: absolute address = instance base + offset.
Writes DIR/<doc>.jsonl (one register per line, with the printed page) and DIR/<doc>.meta.json (PDF sha256, counts).
query: the registers whose absolute address or name matches, as JSON lines. Standard library + pdftotext.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from families.mspm0.mspm0_trm import (
    join_instances as join_mspm0g_instances,
    parse as parse_mspm0g,
    parse_datasheet as parse_mspm0g_datasheet,
    join_l_instances as join_mspm0l_instances,
    parse_sdk_header as parse_mspm0c_header,
    join_c_instances as join_mspm0c_instances,
    parse_mspm33c_header,
    join_mspm33c_instances,
)

DEFAULT_DIR = Path(os.environ.get("REGISTER_INDEX_DIR", os.path.expanduser("~/.local/share/register_index")))

REG = re.compile(r"^\s*[\d.]+\s+(\w+) Register \(Offset = ([0-9A-Fa-f]+)h(?: \+ formula)?\) \[[Rr]eset = ([0-9A-Fa-fXx_]+)h?\]")
FORMULA = re.compile(r"Offset = ([0-9A-Fa-f]+)h \+ \((\w) \* ([0-9A-Fa-f]+)h\); where \w = ([0-9A-Fa-f]+)h to ([0-9A-Fa-f]+)h")
BASE_TABLE = re.compile(r"Table [\w-]+\.\s+(\w+) Base Address Table")          # TRM layout (AM13E230x SPRUJF2A)
MEMORY_MAP = re.compile(r"Table [\w-]+\.\s+Peripheral Registers Memory Map")    # TRM: one global table
MAP_ROW = re.compile(r"^\s*(\w+)\s+(\w+)\s+0x([0-9A-Fa-f]{4})_?([0-9A-Fa-f]{4})\s*$")
BASE_ROW = re.compile(r"^\s*(\w+)\s+(\w+)(?:\s+(\w+))?\s+0x([0-9A-Fa-f]{4})_?([0-9A-Fa-f]{4})\s*$")
REGS_SECTION = re.compile(r"^\s*\d+(?:\.\d+)+\s+(\w+) Registers\s*$")
INSTANCE_TABLE = re.compile(r"Table [\w-]+\.\s+(\w+) Instance Table")
SUMMARY = re.compile(r"Table [\w-]+\.\s+(\w+) Registers, Base Address=([0-9A-F]{4}) ([0-9A-F]{4})h")
SUMMARY_ROW = re.compile(r"^\s*([0-9A-Fa-f]+)h\s+\d+\s+(\w+)\s+((?:[0-9A-F]{4} [0-9A-F]{4}h\s*)+)$")
INSTANCE_ROW = re.compile(r"^\s+(\w+)\s+([0-9A-F]{4}) ([0-9A-F]{4})h\s*$")
FIELD_TABLE = re.compile(r"Table [\w-]+\.\s+(\w+) Register Field Descriptions")
FIELD_HEAD = re.compile(r"^\s*Bit\s+Field\s+Type\s+Reset\s+Description")
FIELD_ROW = re.compile(r"^\s*(\d+(?:[:-]\d+)?)\s{2,}(\S+)\s{2,}(\S+)\s{2,}(\S+)(?:\s{2,}(.*))?$")
SECTION = re.compile(r"^\s*\d+(?:\.\d+)+\s+\S")
FOOTER_PAGE = re.compile(r"^\s*(\d+)\s{2,}.*\bSPRU\w+ – |\bSPRU\w+ – .*?\s{2,}(\d+)\s*$")
NOISE = re.compile(r"Submit Document Feedback|Copyright ©|^\s*www\.ti\.com\b|www\.ti\.com\s*$|SPRU\w+ – \w+ \d{4}")


def parse(text: str, doc: str) -> list[dict]:
    regs, tables, module, cur, in_fields, desc_col, page, desc_done = [], {}, "", None, False, 0, 0, False
    row_bases: dict[tuple[str, int], set[int]] = {}   # (register, offset) -> instance bases, from the summary rows
    section, in_base, in_map = "", False, False      # TRM layout: the "<STRUCT> Registers" section a register is in
    lines = text.split("\n")
    pending_pages: list[dict] = []          # registers whose printed page is known only at the page footer
    for raw in lines:
        line = raw.replace("\f", "")
        fp = FOOTER_PAGE.search(line)
        if fp:
            page = int(fp.group(1) or fp.group(2))
            for r in pending_pages:
                r["page"] = page
            pending_pages = []
            continue
        if NOISE.search(line):
            continue
        if MEMORY_MAP.search(line):
            in_map = True
            continue
        if in_map:
            if re.match(r"^\s*Chapter \d+", line) or SECTION.match(line):
                in_map = False
            else:
                m = MAP_ROW.match(line)
                if m:                       # Structure, DriverLib name, Base Address (rows split over lines are skipped)
                    tables.setdefault(m.group(1), [])
                    a = int(m.group(3) + m.group(4), 16)
                    if a not in {i["address"] for i in tables[m.group(1)]}:
                        tables[m.group(1)].append({"name": re.sub(r"_BASE$", "", m.group(2)), "address": a})
                continue
        m = BASE_TABLE.search(line)
        if m:
            in_base = True
            continue
        if in_base:
            m = BASE_ROW.match(line)
            if m:                           # Instance, Structure, DriverLib name, Base Address -> the structure's instances
                struct, name = (m.group(2), m.group(3) or m.group(1))
                a = int(m.group(4) + m.group(5), 16)
                tables.setdefault(struct, [])
                tables[struct] = [i for i in tables[struct] if i["address"] != a] + [{"name": name, "address": a}]
                continue
            if REGS_SECTION.match(line) or SECTION.match(line):
                in_base = False
        m = REGS_SECTION.match(line)
        if m:
            section = m.group(1)
        m = INSTANCE_TABLE.search(line)
        if m:
            module, in_fields = m.group(1), False
            tables[module] = []
            continue
        m = SUMMARY.search(line)
        if m:                               # a module with one instance gives its base address in the summary table title
            if m.group(1) not in tables:
                tables[m.group(1)] = [{"name": m.group(1), "address": int(m.group(2) + m.group(3), 16)}]
            module = ""                     # rows after this title are summary rows, not instance rows
            continue
        m = SUMMARY_ROW.match(line)
        if m:                               # every instance's address of one register (the column headers are not trusted)
            off = int(m.group(1), 16)
            for a in re.findall(r"([0-9A-F]{4}) ([0-9A-F]{4})h", m.group(3)):
                row_bases.setdefault((m.group(2), off), set()).add(int(a[0] + a[1], 16) - off)
            continue
        m = INSTANCE_ROW.match(line)
        if m and module:                    # an instance row has exactly a name and one address
            tables[module].append({"name": m.group(1), "address": int(m.group(2) + m.group(3), 16)})
            continue
        m = REG.match(line)
        if m:
            # the instances of a register: the instance table whose module name starts the register name (EPWM_TBCTL -> EPWM);
            # the last table seen is not used (the EQEP and SDFM registers follow the EPWM table in the document)
            owner = section if section in tables else max((k for k in tables if m.group(1).startswith(k + "_")), key=len, default="")
            cur = {"doc": doc, "page": None, "module": owner, "register": m.group(1), "base_name": re.sub(r"_[a-z]$", "", m.group(1)),
                   "array": None, "offset": int(m.group(2), 16),
                   "reset": m.group(3), "description": "", "fields": [], "instances": list(tables.get(owner, []))}
            known = {i["address"] for i in cur["instances"]}
            for base in sorted(row_bases.get((cur["register"], cur["offset"]), set()) - known):
                cur["instances"].append({"name": f"{owner or cur['register'].split('_')[0]}@{base:#x}", "address": base})
            regs.append(cur)
            pending_pages.append(cur)
            in_fields, desc_col, desc_done = False, 0, False
            continue
        if cur is None:
            continue
        m = FORMULA.search(line)
        if m and not cur["array"]:           # an array register: Offset = 1870h + (y * 4h); where y = 0h to 1h
            cur["array"] = {"stride": int(m.group(3), 16), "first": int(m.group(4), 16), "last": int(m.group(5), 16)}
            continue
        if FIELD_TABLE.search(line):
            in_fields = True
            continue
        if in_fields and FIELD_HEAD.match(line):
            desc_col = line.index("Description")
            continue
        if in_fields:
            m = FIELD_ROW.match(line)
            if m and desc_col:
                cur["fields"].append({"bits": m.group(1).replace("-", ":"), "name": m.group(2), "type": m.group(3), "reset": m.group(4),
                                      "description": (m.group(5) or "").strip()})
                continue
            if cur["fields"] and line.strip() and len(line) - len(line.lstrip()) >= desc_col - 2 and desc_col:
                f = cur["fields"][-1]
                f["description"] = (f["description"] + " " + line.strip()).strip()
                continue
            if SECTION.match(line) or line.lstrip().startswith(("Figure", "Table")):
                in_fields = False
            continue
        if line.lstrip().startswith(("Figure", "Table")):
            desc_done = True                # the description ends where the bit figure begins
        elif "Return to" in line or re.search(r"\bis shown in Figure\b", line):
            continue                        # links, not description
        elif line.strip() and not desc_done and not cur["fields"]:
            cur["description"] = (cur["description"] + " " + line.strip()).strip()
    for r in pending_pages:
        r["page"] = page + 1 if page else None
    return regs


def detect_layout(text: str) -> str | None:
    """Choose a parser from printed document structures and register table titles."""
    first = "\n".join(text.splitlines()[:180])
    if "MSPM0 G-Series" in first and "Technical Reference Manual" in first:
        return "mspm0_g_trm"
    if "MSPM0 L-Series" in first and "Technical Reference Manual" in first:
        return "mspm0_l_trm"
    if "MSPM0 C-Series" in first and "Technical Reference Manual" in first:
        return "mspm0_c_trm"
    if "MSPM33 C3-Series" in first and "Technical Reference Manual" in first:
        return "mspm33_c3_trm"
    if "Register Addendum" in first or re.search(r"Registers, Base Address=", text):
        return "addendum"
    if ("Technical Reference Manual" in first or "Technical Reference Guide" in first) and re.search(
            r"Register \(Offset =", text):
        return "trm_base_table"
    return None


LAYOUTS = {"addendum": parse, "trm_base_table": parse, "mspm0_g_trm": parse_mspm0g,
           "mspm0_l_trm": parse_mspm0g, "mspm0_c_trm": parse_mspm0g,
           "mspm33_c3_trm": parse_mspm0g}
LAYOUT_DATASHEETS = {"mspm0_g_trm": Path.home() / "llm-wiki/RAW/mspm0g3507.pdf"}


def build(pdf: Path, out: Path, datasheet: Path | None = None, sdk_header: Path | None = None) -> int:
    doc = pdf.stem.upper()
    text = subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True, text=True, errors="replace",
                          timeout=1800).stdout
    layout = detect_layout(text)
    parser = LAYOUTS.get(layout)
    if parser is None:
        print(f"ERROR layout {layout or 'unknown'}: no parser", file=sys.stderr)
        return 3
    regs = parser(text, doc)
    companion = datasheet or LAYOUT_DATASHEETS.get(layout)
    if layout == "mspm0_l_trm" and companion is None:
        print(f"ERROR layout {layout}: pass the device datasheet with --datasheet", file=sys.stderr)
        return 3
    unmapped_instances = []
    if companion:
        if not companion.is_file():
            print(f"ERROR layout {layout}: companion datasheet missing: {companion}", file=sys.stderr)
            return 3
        ds_text = subprocess.run(["pdftotext", "-layout", str(companion), "-"], capture_output=True,
                                 text=True, errors="replace", timeout=1800).stdout
        ds_instances = parse_mspm0g_datasheet(ds_text)
        if not ds_instances:
            print(f"ERROR layout {layout}: no rows parsed from datasheet Peripheral Summary table", file=sys.stderr)
            return 3
        if layout == "mspm0_l_trm":
            regs, unmapped_instances = join_mspm0l_instances(regs, ds_instances)
        else:
            regs, unmapped_instances = join_mspm0g_instances(regs, ds_instances)
    if layout == "mspm0_c_trm":
        if sdk_header is None or not sdk_header.is_file():
            print(f"ERROR layout {layout}: pass an existing SDK device header with --sdk-header", file=sys.stderr)
            return 3
        header_text = sdk_header.read_text(encoding="utf-8", errors="replace")
        ds_instances = parse_mspm0c_header(header_text)
        if not ds_instances:
            print(f"ERROR layout {layout}: no literal peripheral _BASE macros parsed from {sdk_header}", file=sys.stderr)
            return 3
        regs, unmapped_instances = join_mspm0c_instances(regs, ds_instances)
    if layout == "mspm33_c3_trm":
        if sdk_header is None or not sdk_header.is_file():
            print(f"ERROR layout {layout}: pass an existing SDK device header with --sdk-header", file=sys.stderr)
            return 3
        header_text = sdk_header.read_text(encoding="utf-8", errors="replace")
        ds_instances = parse_mspm33c_header(header_text)
        if not ds_instances or any("address" not in i or "address_secure" not in i for i in ds_instances):
            print(f"ERROR layout {layout}: SDK header lacks paired non-secure/secure literal _BASE macros", file=sys.stderr)
            return 3
        regs, unmapped_instances = join_mspm33c_instances(regs, ds_instances)
    without_data = sum(not r["fields"] and not r["instances"] for r in regs)
    if not regs:
        print(f"ERROR layout {layout}: parsed 0 registers", file=sys.stderr)
        return 3
    if layout not in ("mspm0_l_trm", "mspm0_c_trm", "mspm33_c3_trm") and without_data / len(regs) > 0.05:
        print(f"ERROR layout {layout}: {without_data}/{len(regs)} registers have neither field tables nor instances", file=sys.stderr)
        return 3
    out.mkdir(parents=True, exist_ok=True)
    with open(out / f"{pdf.stem}.jsonl", "w", encoding="utf-8") as f:
        for r in regs:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    title = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True).stdout
    tm = re.search(r"^Title:\s*(.*)$", title, re.M)
    chip = re.match(r"([A-Za-z0-9]+)", tm.group(1)).group(1).lower() if tm and tm.group(1).strip() else ""
    meta = {"doc": doc, "title": tm.group(1).strip() if tm else "", "chip": chip, "pdf": str(pdf.resolve()), "pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
            "layout": layout, "registers": len(regs), "fields": sum(len(r["fields"]) for r in regs),
            "without_fields": sum(1 for r in regs if not r["fields"]), "without_instances": sum(1 for r in regs if not r["instances"])}
    if companion:
        meta["companion_datasheet"] = str(companion.resolve())
        meta["companion_sha256"] = hashlib.sha256(companion.read_bytes()).hexdigest()
        meta["datasheet_instances"] = len(ds_instances)
        meta["unmapped_instances"] = unmapped_instances
        meta["modules_without_instances"] = sorted({r["module"] for r in regs if not r["instances"]})
    if layout == "mspm0_c_trm":
        meta["instance_source"] = "sdk_header"
        meta["instance_header"] = str(sdk_header.resolve())
        meta["instance_header_sha256"] = hashlib.sha256(sdk_header.read_bytes()).hexdigest()
        meta["sdk_instances"] = len(ds_instances)
        meta["unmapped_instances"] = unmapped_instances
        meta["modules_without_instances"] = sorted({r["module"] for r in regs if not r["instances"]})
    if layout == "mspm33_c3_trm":
        meta["instance_source"] = "sdk_header"
        meta["instance_header"] = str(sdk_header.resolve())
        meta["instance_header_sha256"] = hashlib.sha256(sdk_header.read_bytes()).hexdigest()
        meta["sdk_instances"] = len(ds_instances)
        meta["unmapped_instances"] = unmapped_instances
        meta["modules_without_instances"] = sorted({r["module"] for r in regs if not r["instances"]})
    (out / f"{pdf.stem}.meta.json").write_text(json.dumps(meta, indent=1))
    print(json.dumps(meta, indent=1))
    return 0


def load(doc: str, d: Path = DEFAULT_DIR) -> list[dict]:
    p = d / f"{doc.lower()}.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.is_file() else []


def by_address(regs: list[dict], address: int) -> list[tuple[dict, str]]:
    out = []
    for r in regs:
        for i in r["instances"]:
            a = r.get("array")
            for base_key, suffix in (("address", ""), ("address_secure", "_S")):
                if base_key not in i:
                    continue
                d = address - i[base_key] - r["offset"]
                if d == 0 and not a:
                    out.append((r, i["name"] + suffix))
                elif a and d >= 0 and d % a["stride"] == 0 and a["first"] <= d // a["stride"] + a["first"] <= a["last"]:
                    out.append((r, f"{i['name']}{suffix} [{d // a['stride'] + a['first']}]"))
    return out


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    if a[:1] == ["build"] and len(a) >= 2:
        out = Path(a[a.index("--out") + 1]) if "--out" in a else DEFAULT_DIR
        datasheet = Path(a[a.index("--datasheet") + 1]).expanduser() if "--datasheet" in a else None
        sdk_header = Path(a[a.index("--sdk-header") + 1]).expanduser() if "--sdk-header" in a else None
        return build(Path(a[1]).expanduser(), out, datasheet, sdk_header)
    if a[:1] == ["query"] and "--doc" in a:
        regs = load(a[a.index("--doc") + 1], Path(a[a.index("--dir") + 1]) if "--dir" in a else DEFAULT_DIR)
        if "--address" in a:
            hits = by_address(regs, int(a[a.index("--address") + 1], 0))
        else:
            name = a[a.index("--register") + 1]
            hits = [(r, "") for r in regs if r["register"] == name or r["register"].endswith("_" + name)]
        field = a[a.index("--field") + 1] if "--field" in a else None
        for r, inst in hits:
            fs = [f for f in r["fields"] if not field or f["name"] == field]
            print(json.dumps({**{k: r[k] for k in ("doc", "page", "module", "register", "offset", "reset", "description")},
                              "instance": inst, "instance_verification": next((i.get("verification") for i in r["instances"] if i["name"] == inst), None), "fields": fs}, ensure_ascii=False))
        return 0 if hits else 1
    print(__doc__.splitlines()[0], file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
