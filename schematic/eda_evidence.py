# /// script
# requires-python = ">=3.12"
# dependencies = ["openpyxl>=3.1,<4", "olefile>=0.46,<1"]
# ///
"""Read-only EDA export inspection. All facts retain their source file and locator."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

import openpyxl
from eda_common import (ArchiveReader, attach_artifact, check_envelope, check_workbook_archive,
                        diagnostic, finish, SCHEMA_VERSION)


class ParseError(ValueError):
    pass


def fingerprint(path: Path) -> dict:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"path": str(path.resolve()), "sha256": digest.hexdigest()}


def _tokens(text: str):
    """Tokenize KiCad netlist S-expressions, including quoted strings."""
    index = 0
    while index < len(text):
        char = text[index]
        if char.isspace():
            index += 1
        elif char in "()":
            yield ("delimiter", char)
            index += 1
        elif char == '"':
            start = index
            index += 1
            escaped = False
            while index < len(text):
                current = text[index]
                index += 1
                if escaped:
                    escaped = False
                elif current == "\\":
                    escaped = True
                elif current == '"':
                    break
            else:
                raise ParseError("Unterminated quoted string")
            try:
                yield ("atom", json.loads(text[start:index]))
            except json.JSONDecodeError as exc:
                raise ParseError(f"Invalid KiCad quoted string at character {start}") from exc
        else:
            start = index
            while index < len(text) and not text[index].isspace() and text[index] not in "()":
                index += 1
            yield ("atom", text[start:index])


def sexpr(text: str) -> list:
    roots: list = []
    stack: list[list] = []
    for kind, token in _tokens(text):
        if kind == "delimiter" and token == "(":
            node: list = []
            (stack[-1] if stack else roots).append(node)
            stack.append(node)
        elif kind == "delimiter" and token == ")":
            if not stack:
                raise ParseError("Unexpected closing parenthesis")
            stack.pop()
        else:
            if not stack:
                raise ParseError("Atom outside root expression")
            stack[-1].append(token)
    if stack or len(roots) != 1 or not roots[0] or roots[0][0] != "export":
        raise ParseError("Expected one complete KiCad export expression")
    return roots[0]


def items(node: list, key: str) -> list[list]:
    return [x for x in node[1:] if isinstance(x, list) and x and x[0] == key]


def first(node: list, key: str) -> list:
    found = items(node, key)
    if len(found) != 1:
        raise ParseError(f"Expected one {key} section; found {len(found)}")
    return found[0]


def value(node: list, key: str, default: str = "") -> str:
    found = items(node, key)
    return str(found[0][1]) if found and len(found[0]) > 1 else default


def _kicad_sexpr(path: Path) -> dict:
    tree = sexpr(path.read_text(encoding="utf-8-sig"))
    design = first(tree, "design")
    components = []
    for item in items(first(tree, "components"), "comp"):
        ref = value(item, "ref")
        if not ref:
            raise ParseError("Component without reference")
        fields = {}
        for field in items(items(item, "fields")[0], "field") if items(item, "fields") else []:
            fields[value(field, "name")] = str(field[2]) if len(field) > 2 else ""
        for prop in items(item, "property"):
            fields[value(prop, "name")] = value(prop, "value")
        sheetpath = items(item, "sheetpath")
        components.append({"ref": ref, "value": value(item, "value"), "footprint": value(item, "footprint"),
                           "sheet": value(sheetpath[0], "names") if sheetpath else "", "fields": fields,
                           "source": {"file": str(path.resolve()), "section": "components", "ref": ref}})
    nets = []
    for item in items(first(tree, "nets"), "net"):
        name = value(item, "name")
        code = value(item, "code")
        if not name:
            raise ParseError(f"Net code {code} has no name")
        nodes = []
        for node in items(item, "node"):
            ref, pin = value(node, "ref"), value(node, "pin")
            if not ref or not pin:
                raise ParseError(f"Net {name} contains incomplete endpoint")
            nodes.append({"ref": ref, "pin": pin, "pinfunction": value(node, "pinfunction"),
                          "pintype": value(node, "pintype")})
        nets.append({"name": name, "code": code, "nodes": nodes,
                     "source": {"file": str(path.resolve()), "section": "nets", "code": code}})
    return {"format": "kicad-sexpr", "design_source": value(design, "source"),
            "tool": value(design, "tool"), "sheets": [value(s, "name") for s in items(design, "sheet")],
            "components": components, "nets": nets}


def _kicad_xml(path: Path) -> dict:
    if re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b", path.read_bytes().replace(b"\x00", b""), re.I):
        raise ParseError("DTD/entity declarations are not supported in KiCad XML")
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise ParseError(str(exc)) from exc
    if root.tag != "export":
        raise ParseError("Expected KiCad XML export")
    design = root.find("design")
    comps = root.find("components")
    nets_root = root.find("nets")
    if design is None or comps is None or nets_root is None:
        raise ParseError("Missing KiCad XML design/components/nets")
    components = []
    for item in comps.findall("comp"):
        ref = item.get("ref", "")
        if not ref:
            raise ParseError("Component without reference")
        fields = {f.get("name", ""): f.text or "" for f in item.findall("./fields/field")}
        fields.update({p.get("name", ""): p.get("value", "") for p in item.findall("property")})
        sheetpath = item.find("sheetpath")
        components.append({"ref": ref, "value": item.findtext("value", ""),
                           "footprint": item.findtext("footprint", ""),
                           "sheet": sheetpath.get("names", "") if sheetpath is not None else "",
                           "fields": fields, "source": {"file": str(path.resolve()), "section": "components", "ref": ref}})
    nets = []
    for item in nets_root.findall("net"):
        name, code = item.get("name", ""), item.get("code", "")
        if not name:
            raise ParseError(f"Net code {code} has no name")
        nodes = []
        for node in item.findall("node"):
            ref, pin = node.get("ref", ""), node.get("pin", "")
            if not ref or not pin:
                raise ParseError(f"Net {name} contains incomplete endpoint")
            nodes.append({"ref": ref, "pin": pin, "pinfunction": node.get("pinfunction", ""),
                          "pintype": node.get("pintype", "")})
        nets.append({"name": name, "code": code, "nodes": nodes,
                     "source": {"file": str(path.resolve()), "section": "nets", "code": code}})
    return {"format": "kicad-xml", "design_source": design.findtext("source", ""),
            "tool": design.findtext("tool", ""), "sheets": [s.findtext("name", "") for s in design.findall("sheet")],
            "components": components, "nets": nets}


def _ipc(path: Path) -> dict:
    aliases = {}
    lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    for line in lines:
        match = re.match(r"^P\s+(NNAME\S+)\s+(\S+)\s*$", line)
        if match:
            if match[1] in aliases and aliases[match[1]] != match[2]:
                raise ParseError(f"Conflicting IPC alias {match[1]}")
            aliases[match[1]] = match[2]
    grouped = defaultdict(list)
    ignored = Counter()
    for line_no, line in enumerate(lines, 1):
        if line[:3] not in {"317", "327"}:
            continue
        if len(line) < 30:
            raise ParseError(f"Short IPC record at line {line_no}")
        net = line[3:20].strip()
        ref = line[20:26].strip()
        raw_pin = line[26:31].strip()
        if not net or not ref:
            raise ParseError(f"Incomplete IPC record at line {line_no}")
        if net == "N/C" or ref == "VIA" or not raw_pin or raw_pin == "-":
            ignored["not_component_pin"] += 1
            continue
        net = aliases.get(net, net)
        if re.fullmatch(r"NNAME[0-9]+", net) and net not in aliases.values():
            raise ParseError(f"Undefined IPC net alias {net} at line {line_no}")
        if not raw_pin.startswith("-") or len(raw_pin) == 1:
            raise ParseError(f"Unexpected IPC pin field at line {line_no}: {raw_pin}")
        grouped[net].append({"ref": ref, "pin": raw_pin[1:], "source_line": line_no})
    if not grouped:
        raise ParseError("No IPC component-pin records found")
    return {"format": "ipc-d-356", "nets": [
        {"name": name, "code": "", "nodes": nodes,
         "source": {"file": str(path.resolve()), "lines": [n["source_line"] for n in nodes]}}
        for name, nodes in sorted(grouped.items())], "components": [], "sheets": [],
        "ignored_records": dict(ignored), "aliases": aliases,
        "records": [{"line": i, "opcode": line[:3], "raw": line}
                    for i, line in enumerate(lines, 1)],
        "diagnostics": [diagnostic("ipc_scope", "Connectivity indexes 317/327 component pins only; all raw records retained.", severity="info")]}


def _eda_json(path: Path) -> dict:
    """Read JSON emitted by eda_netlist.py and validate its canonical shape."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ParseError(f"Invalid netlist JSON: {exc}") from exc
    try:
        check_envelope(data)
    except ValueError as exc:
        raise ParseError(str(exc)) from exc
    if data.get("format") not in {
        "altium-native", "orcad-dsn-native", "kicad-sexpr", "kicad-xml", "ipc-d-356",
        "orcad-pdf-vector", "kicad-pdf-vector", "altium-pdf-vector",
    }:
        raise ParseError("JSON is not a supported schematic/IPC netlist")
    if not isinstance(data.get("components"), list) or not isinstance(data.get("nets"), list):
        raise ParseError("Native netlist JSON requires components and nets arrays")
    for component in data["components"]:
        if not isinstance(component, dict) or not isinstance(component.get("ref"), str) or not component["ref"]:
            raise ParseError("Native netlist JSON contains a component without ref")
        component.setdefault("value", "")
        component.setdefault("footprint", "")
        component.setdefault("sheet", "")
        component.setdefault("fields", {})
        if not isinstance(component["fields"], dict):
            raise ParseError("Component fields must be an object")
        for key in ("value", "footprint", "sheet"):
            if not isinstance(component[key], str):
                raise ParseError(f"Component {key} must be a string")
        if "source" in component and not isinstance(component["source"], dict):
            raise ParseError("Component source must be an object")
        if "occurrences" in component and (not isinstance(component["occurrences"], list) or
                                            any(not isinstance(o, dict) for o in component["occurrences"])):
            raise ParseError("Component occurrences must be an array of objects")
    for net in data["nets"]:
        if not isinstance(net, dict) or not isinstance(net.get("name"), str) or not net["name"] or not isinstance(net.get("nodes"), list):
            raise ParseError("Native netlist JSON contains an invalid net")
        net.setdefault("code", "")
        net.setdefault("source", {"file": str(path.resolve())})
        if not isinstance(net["source"], dict) or not isinstance(net["code"], str):
            raise ParseError("Net source/code have invalid types")
        if "aliases" in net and (not isinstance(net["aliases"], list) or any(not isinstance(a, str) for a in net["aliases"])):
            raise ParseError("Net aliases must be an array of strings")
        for node in net["nodes"]:
            if not isinstance(node, dict) or any(not isinstance(node.get(k), str) or not node[k] for k in ("ref", "pin")):
                raise ParseError(f"Native netlist JSON net {net.get('name')} has an invalid endpoint")
            node.setdefault("pinfunction", "")
            node.setdefault("pintype", "")
            if any(not isinstance(node[k], str) for k in ("pinfunction", "pintype")):
                raise ParseError("Endpoint pinfunction/pintype must be strings")
            if "source" in node and not isinstance(node["source"], dict):
                raise ParseError("Endpoint source must be an object")
    data.setdefault("sheets", [])
    if not isinstance(data["sheets"], list) or any(not isinstance(x, str) for x in data["sheets"]):
        raise ParseError("sheets must be an array of strings")
    return data


def load_netlist(path: str | Path, fmt: str = "auto") -> dict:
    path = Path(path)
    if fmt == "auto":
        with path.open("rb") as stream:
            prefix = stream.read(256).lstrip(b"\xef\xbb\xbf \t\r\n")
        if prefix.startswith((b"<?xml", b"<export")):
            fmt = "kicad-xml"
        elif prefix.startswith(b"(export"):
            fmt = "kicad-sexpr"
        elif prefix.startswith(b"{"):
            fmt = "eda-json"
        else:
            with path.open("rb") as stream:
                fmt = "ipc" if b"IPC-D-356" in stream.read(4096) else "unknown"
    parser = {"kicad-sexpr": _kicad_sexpr, "kicad-xml": _kicad_xml,
              "ipc": _ipc, "eda-json": _eda_json}.get(fmt)
    if not parser:
        raise ParseError(f"Unsupported netlist format: {fmt}")
    result = parser(path)
    return attach_artifact(result, path)


def _norm_header(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", header.lower())


DEFAULT_COLUMNS = {
    "designator": ("designator", "reference", "references", "refdes", "ref", "partreference"),
    "fitted": ("fitted", "populate", "population", "assemblystatus", "dn p", "dnp", "dni"),
    "quantity": ("quantity", "qty"),
    "value": ("value",),
    "part_number": ("partnumber", "mpn", "manufacturerpartnumber", "mfrpartnumber"),
    "manufacturer": ("manufacturer", "mfr", "mfrname"),
    "footprint": ("packagereference", "footprint", "package"),
    "description": ("description",),
}


def _designators(raw: str, locator: str, separator: str | None = None) -> list[str]:
    if not raw.strip():
        raise ParseError(f"Empty designator at {locator}")
    result = []
    if separator not in {None, "whitespace"}:
        raise ParseError(f"Unsupported designator_separator {separator!r}; use 'whitespace' or omit it")
    parts = re.split(r"\s+", raw.strip()) if separator == "whitespace" else re.split(r"[,;\n]", raw)
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if separator is None and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.+-]*(?:\s+[A-Za-z][A-Za-z0-9_.+-]*)+", part):
            raise ParseError(f"Whitespace-grouped designators '{part}' at {locator}; enable designator_separator='whitespace'")
        if re.search(r"[~:]", part) or re.search(r"\d\s*-\s*(?:[A-Za-z]+)?\d", part) or not re.fullmatch(r"[^\s,;~:]+", part):
            raise ParseError(f"Ambiguous designator '{part}' at {locator}; supply explicit comma-separated names")
        result.append(part)
    if not result or len(result) != len(set(result)):
        raise ParseError(f"Empty or repeated designator at {locator}")
    return result


def _status(raw: str) -> str:
    value = _norm_header(raw)
    if value in {"fitted", "yes", "true", "y", "populate", "populated", "installed", "1"}:
        return "fitted"
    if value in {"notfitted", "dnp", "dnf", "dni", "no", "false", "n", "notpopulated", "0"}:
        return "not_fitted"
    return "unknown"


def load_bom(path: str | Path, sheet: str | None = None, columns: dict | None = None) -> dict:
    path = Path(path)
    suffix = path.suffix.lower()
    if columns is not None and not isinstance(columns, dict):
        raise ParseError("BOM columns must be a JSON object")
    if suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        try:
            check_envelope(data)
        except ValueError as exc:
            raise ParseError(str(exc)) from exc
        if data.get("format") not in {"xlsx", "csv"} or not isinstance(data.get("entries"), list):
            raise ParseError("Expected normalized BOM JSON")
        seen = set()
        for row in data["entries"]:
            if not isinstance(row, dict) or not isinstance(row.get("ref"), str) or not row["ref"] or row["ref"] in seen:
                raise ParseError("Invalid or duplicate BOM reference")
            seen.add(row["ref"])
            if row.get("population") not in {"fitted", "not_fitted", "unknown", "conflict"}:
                raise ParseError("Invalid BOM population")
            if not isinstance(row.get("source"), dict):
                raise ParseError("BOM row requires a source locator")
        if not isinstance(data.get("quantity_differences"), list):
            raise ParseError("BOM quantity_differences must be an array")
        return attach_artifact(data, path)
    if suffix == ".xlsx":
        check_workbook_archive(path)
        book = openpyxl.load_workbook(path, read_only=True, data_only=False)
        try:
            if sheet is None and len(book.sheetnames) != 1:
                raise ParseError(f"Workbook has multiple sheets {book.sheetnames}; select one with --sheet")
            if sheet is not None and sheet not in book.sheetnames:
                raise ParseError(f"No workbook sheet named {sheet}")
            active = book[sheet] if sheet else book.active
            workbook_sheets = list(book.sheetnames)
            rows = [(i, ["" if v is None else str(v) for v in row]) for i, row in enumerate(active.iter_rows(values_only=True), 1)]
            sheet_name = active.title
        finally:
            book.close()
    elif suffix == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            rows = [(i, row) for i, row in enumerate(csv.reader(stream), 1)]
        sheet_name = ""
        workbook_sheets = []
    else:
        raise ParseError(f"Unsupported BOM format: {suffix}")
    if not rows:
        raise ParseError("Empty BOM")
    wanted_designator = _norm_header((columns or {}).get("designator", ""))
    header_names = {wanted_designator} if wanted_designator else set(DEFAULT_COLUMNS["designator"])
    header_row = (columns or {}).get("header_row")
    header_line, headers = next(((i, row) for i, row in rows
        if (i == header_row if header_row is not None else any(_norm_header(v) in header_names for v in row))), (0, []))
    if not header_line:
        raise ParseError("Cannot find BOM header; supply designator mapping/header_row")
    normalized = [_norm_header(h) for h in headers]
    mapping = {}
    for field, candidates in DEFAULT_COLUMNS.items():
        wanted = _norm_header((columns or {}).get(field, "")) if (columns or {}).get(field) else ""
        possible = [i for i, name in enumerate(normalized) if name == wanted] if wanted else [
            i for i, name in enumerate(normalized) if name in {_norm_header(c) for c in candidates}]
        if len(possible) > 1:
            raise ParseError(f"Ambiguous BOM column for {field}: {[headers[i] for i in possible]}")
        if possible:
            mapping[field] = possible[0]
        elif wanted or field == "designator":
            raise ParseError(f"Missing BOM column for {field}")
    entries, seen, quantity_differences, diagnostics = [], {}, [], []
    designator_separator = (columns or {}).get("designator_separator")
    polarity = (columns or {}).get("population_polarity", "dnp" if "fitted" in mapping and
                normalized[mapping["fitted"]] in {"dnp", "dni"} else "fitted")
    if polarity not in {"fitted", "dnp"}:
        raise ParseError("population_polarity must be fitted or dnp")
    for line, row in rows:
        if line <= header_line or not any(v.strip() for v in row):
            continue
        def cell(field: str) -> str:
            index = mapping.get(field)
            return row[index].strip() if index is not None and index < len(row) else ""
        locator = f"{path}:{sheet_name or 'csv'}:{line}"
        designators = _designators(cell("designator"), locator, designator_separator)
        population_raw = cell("fitted")
        status = _status(population_raw)
        if polarity == "dnp" and _norm_header(population_raw) in {"yes", "true", "y", "1", "no", "false", "n", "0"}:
            status = {"fitted": "not_fitted", "not_fitted": "fitted"}.get(status, status)
        dni_fields = (columns or {}).get("dni_fields", [])
        if not isinstance(dni_fields, list) or any(k not in DEFAULT_COLUMNS for k in dni_fields):
            raise ParseError("dni_fields must list canonical BOM fields")
        markers = [k for k in dni_fields if _norm_header(cell(k)) in {"dni", "dnp", "dnf"}]
        if markers:
            status = "conflict" if status == "fitted" else "not_fitted"
            population_raw = population_raw or "; ".join(f"{k}={cell(k)}" for k in markers)
        if status == "conflict":
            diagnostics.append(diagnostic("bom_population_conflict", locator, severity="error"))
        for j, raw in enumerate(row):
            if raw.startswith("="):
                diagnostics.append(diagnostic("bom_formula", "Formula retained without evaluating cached results", {"row": line, "column": j + 1}))
        quantity = cell("quantity")
        if quantity:
            try:
                amount = float(quantity)
            except ValueError as exc:
                raise ParseError(f"Invalid BOM quantity at {locator}: {quantity}") from exc
            if not math.isfinite(amount) or amount < 0 or not amount.is_integer():
                raise ParseError(f"Invalid BOM quantity at {locator}: {quantity}")
            expected = 0 if status == "not_fitted" else len(designators)
            if amount != expected:
                quantity_differences.append({"source": locator, "quantity": quantity,
                                             "designators": len(designators), "population": status,
                                             "note": "Quantity conventions vary across BOM exporters; review this row."})
        for ref in designators:
            if ref in seen:
                raise ParseError(f"Duplicate BOM designator {ref} at {locator} and {seen[ref]}")
            seen[ref] = locator
            entries.append({"ref": ref, "population": status, "population_raw": population_raw,
                            "quantity_raw": quantity,
                            "value": cell("value"), "part_number": cell("part_number"),
                            "manufacturer": cell("manufacturer"), "footprint": cell("footprint"),
                            "description": cell("description"), "source": {"file": str(path.resolve()),
                            "sheet": sheet_name, "row": line},
                            "raw_cells": list(row),
                            "extra_fields": [{"column": j + 1, "header": headers[j] if j < len(headers) else "", "value": v}
                                             for j, v in enumerate(row) if j not in mapping.values()]})
    return attach_artifact({"format": "xlsx" if suffix == ".xlsx" else "csv", "source": fingerprint(path),
            "sheet": sheet_name, "columns": {field: headers[index] for field, index in mapping.items()},
            "header_row": header_line, "headers": headers, "population_polarity": polarity,
            "workbook_sheets": workbook_sheets,
            "preamble": [{"row": i, "cells": row} for i, row in rows if i < header_line],
            "diagnostics": diagnostics, "quantity_differences": quantity_differences, "entries": entries}, path)


def validate(netlist: dict, bom: dict | None = None) -> dict:
    refs = [c["ref"] for c in netlist["components"]]
    endpoint_nets = defaultdict(set)
    duplicate_nodes = []
    for net in netlist["nets"]:
        local = set()
        for node in net["nodes"]:
            endpoint = (node["ref"], node["pin"])
            if endpoint in local:
                duplicate_nodes.append({"endpoint": list(endpoint), "net": net["name"]})
            local.add(endpoint)
            endpoint_nets[endpoint].add(net["name"])
    result = {"source": netlist["source"], "format": netlist["format"],
              "counts": {"components": len(refs), "nets": len(netlist["nets"]),
                         "endpoints": len(endpoint_nets), "sheets": len(netlist["sheets"])},
              "duplicate_component_refs": sorted(r for r, n in Counter(refs).items() if n > 1),
              "duplicate_net_names": sorted(r for r, n in Counter(n["name"] for n in netlist["nets"]).items() if n > 1),
              "duplicate_nodes": duplicate_nodes,
              "multi_net_endpoints": [{"endpoint": list(p), "nets": sorted(ns)} for p, ns in sorted(endpoint_nets.items()) if len(ns) > 1]}
    if netlist["format"] != "ipc-d-356":
        result["undefined_component_refs"] = sorted({ref for ref, _ in endpoint_nets} - set(refs))
    if bom is not None:
        bom_refs = {e["ref"] for e in bom["entries"]}
        result["bom"] = {"source": bom["source"], "entries": len(bom_refs),
                         "population": dict(sorted(Counter(e["population"] for e in bom["entries"]).items())),
                         "quantity_differences": bom["quantity_differences"],
                         "bom_only_refs": sorted(bom_refs - set(refs)) if refs else [],
                         "netlist_only_refs": sorted(set(refs) - bom_refs) if refs else [],
                         "note": "KiCad symbol Value and BOM Value may represent different fields; compare only after configuring a field mapping."}
    result["diagnostics"] = netlist.get("diagnostics", []) + (bom.get("diagnostics", []) if bom else [])
    failures = ("duplicate_component_refs", "duplicate_net_names", "multi_net_endpoints", "undefined_component_refs")
    result["status"] = "failed" if any(result.get(k) for k in failures) else (
        "partial" if netlist.get("completeness") in {"partial", "failed"} or (bom and bom.get("completeness") in {"partial", "failed"}) or any(
            d.get("severity") in {"error", "unsupported", "warning"} for d in result["diagnostics"]
        ) else "complete")
    if not netlist["nets"] or (bom is not None and not bom["entries"]):
        result["status"] = "failed"
    if bom and any(result["bom"][k] for k in ("bom_only_refs", "netlist_only_refs", "quantity_differences")) and result["status"] == "complete":
        result["status"] = "partial"
    return result


def query_component(netlist: dict, ref: str, bom: dict | None = None) -> dict:
    comps = [c for c in netlist["components"] if c["ref"] == ref]
    if len(comps) > 1:
        raise ParseError(f"Ambiguous component reference: {ref}")
    pins = [{"pin": n["pin"], "net": net["name"], "pinfunction": n.get("pinfunction", ""),
             "net_source": net["source"]} for net in netlist["nets"] for n in net["nodes"] if n["ref"] == ref]
    entries = [e for e in bom["entries"] if e["ref"] == ref] if bom else []
    if not comps and not pins and not entries:
        raise ParseError(f"No component {ref}")
    return {"ref": ref, "component": comps[0] if comps else None,
            "pins": sorted(pins, key=lambda x: (x["pin"], x["net"])),
            "bom": entries[0] if entries else None, "bom_source": bom["source"] if bom else None,
            "netlist_source": netlist["source"], "artifact_source": netlist.get("artifact_source"),
            "diagnostics": netlist.get("diagnostics", []), "completeness": netlist.get("completeness", "unknown"),
            "validation_status": validate(netlist, bom)["status"]}


def query_net(netlist: dict, name: str) -> dict:
    matches = [n for n in netlist["nets"] if n["name"] == name or name in n.get("aliases", [])]
    if len(matches) != 1:
        raise ParseError(f"Expected one net named {name}; found {len(matches)}")
    return {"net": matches[0], "netlist_source": netlist["source"],
            "artifact_source": netlist.get("artifact_source"), "diagnostics": netlist.get("diagnostics", []),
            "completeness": netlist.get("completeness", "unknown"), "validation_status": validate(netlist)["status"]}


def compare(first_netlist: dict, second_netlist: dict) -> dict:
    def partition(nl: dict):
        endpoint = defaultdict(set)
        for net in nl["nets"]:
            for node in net["nodes"]:
                endpoint[(node["ref"], node["pin"])].add(net["name"])
        return endpoint
    left, right = partition(first_netlist), partition(second_netlist)
    common = {p for p in left.keys() & right.keys() if len(left[p]) == len(right[p]) == 1}
    left_to_right, right_to_left = defaultdict(lambda: defaultdict(list)), defaultdict(lambda: defaultdict(list))
    for endpoint in sorted(common):
        a, b = next(iter(left[endpoint])), next(iter(right[endpoint]))
        left_to_right[a][b].append(list(endpoint))
        right_to_left[b][a].append(list(endpoint))
    return {"left": first_netlist["source"], "right": second_netlist["source"],
            "scope": "Shared component-pin endpoints with exactly one net on each side; net names are not assumed equal.",
            "common_endpoints": len(common), "left_only_endpoints": len(left.keys() - right.keys()),
            "right_only_endpoints": len(right.keys() - left.keys()),
            "ambiguous_common_endpoints": len((left.keys() & right.keys()) - common),
            "left_only_endpoint_details": [{"endpoint": list(p), "nets": sorted(left[p])} for p in sorted(left.keys() - right.keys())],
            "right_only_endpoint_details": [{"endpoint": list(p), "nets": sorted(right[p])} for p in sorted(right.keys() - left.keys())],
            "ambiguous_endpoint_details": [{"endpoint": list(p), "left_nets": sorted(left[p]), "right_nets": sorted(right[p])}
                                           for p in sorted((left.keys() & right.keys()) - common)],
            "diagnostics": first_netlist.get("diagnostics", []) + second_netlist.get("diagnostics", []),
            "split_left_nets": {k: dict(v) for k, v in sorted(left_to_right.items()) if len(v) > 1},
            "merged_left_nets": {k: dict(v) for k, v in sorted(right_to_left.items()) if len(v) > 1}}


def _bundle_member(archive: zipfile.ZipFile, suffixes: tuple[str, ...], selected: str | None, role: str,
                   required: bool = True) -> zipfile.ZipInfo | None:
    candidates = [info for info in archive.infolist() if not info.is_dir() and
                  (info.filename == selected if selected else Path(info.filename).suffix.lower() in suffixes)]
    if not candidates and not required and selected is None:
        return None
    if len(candidates) != 1:
        names = [info.filename for info in candidates]
        raise ParseError(f"Expected one {role} in ZIP; found {names}. Select it with --{role}-entry.")
    info = candidates[0]
    if info.file_size > 250 * 1024 * 1024:
        raise ParseError(f"ZIP member too large: {info.filename}")
    return info


def _archive_path(data, temporary: str, virtual: str):
    """Replace temporary file locators with archive-member locators in parsed records."""
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, str) and value.startswith(temporary):
                data[key] = virtual + value[len(temporary):]
            else:
                _archive_path(value, temporary, virtual)
    elif isinstance(data, list):
        for value in data:
            _archive_path(value, temporary, virtual)


def load_bundle(archive_path: str | Path, pdf_path: str | Path, *, netlist_entry: str | None = None,
                ipc_entry: str | None = None, bom_entry: str | None = None,
                sheet: str | None = None, columns: dict | None = None,
                component: str | None = None, net: str | None = None) -> dict:
    """Inspect PDF plus ZIP without extracting unselected files or writing into the source folder."""
    archive_path, pdf_path = Path(archive_path), Path(pdf_path)
    with pdf_path.open("rb") as stream:
        if not stream.read(5).startswith(b"%PDF-"):
            raise ParseError(f"Not a PDF: {pdf_path}")
    pdf_source = fingerprint(pdf_path)
    archive_source = fingerprint(archive_path)
    try:
        archive = zipfile.ZipFile(archive_path)
    except zipfile.BadZipFile as exc:
        raise ParseError(f"Invalid ZIP: {archive_path}") from exc
    with archive, tempfile.TemporaryDirectory(prefix="schematic-bundle-") as temp:
        reader = ArchiveReader(archive)
        net_info = _bundle_member(archive, (".net", ".xml", ".json"), netlist_entry, "netlist")
        bom_info = _bundle_member(archive, (".xlsx", ".csv"), bom_entry, "bom")
        ipc_info = _bundle_member(archive, (".ipc",), ipc_entry, "ipc", required=False)

        def read(info: zipfile.ZipInfo, role: str) -> tuple[Path, str]:
            target = Path(temp) / f"{role}{Path(info.filename).suffix.lower()}"
            target.write_bytes(reader.read(info))
            return target, f"{archive_path.resolve()}!{info.filename}"

        net_path, net_virtual = read(net_info, "netlist")
        bom_path, bom_virtual = read(bom_info, "bom")
        ipc_path, ipc_virtual = read(ipc_info, "ipc") if ipc_info else (None, None)
        schematic = load_netlist(net_path)
        if schematic["format"] == "ipc-d-356":
            raise ParseError("Selected netlist entry is IPC; a KiCad schematic netlist is required")
        bom = load_bom(bom_path, sheet, columns)
        pcb = load_netlist(ipc_path, "ipc") if ipc_path else None
        for model, temporary, virtual in ((schematic, net_path, net_virtual), (bom, bom_path, bom_virtual),
                                           (pcb, ipc_path, ipc_virtual)):
            if model is not None:
                _archive_path(model, str(temporary.resolve()), virtual)
        result = {"archive": archive_source, "pdf": pdf_source,
                  "entries": {"netlist": net_virtual, "bom": bom_virtual, "ipc": ipc_virtual},
                  "validation": validate(schematic, bom)}
        if pcb is not None:
            result["connectivity_comparison"] = compare(pcb, schematic)
        if component is not None:
            result["component"] = query_component(schematic, component, bom)
        if net is not None:
            result["net"] = query_net(schematic, net)
        result["pdf_status"] = "File signature and hash checked; visual and text analysis requires a PDF tool."
        return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--indent", type=int, default=2)
    command = parser.add_subparsers(dest="command", required=True)
    for name in ("inspect", "verify", "export", "component", "net", "compare", "bom", "bundle"):
        sub = command.add_parser(name)
        if name == "bundle":
            sub.add_argument("archive", type=Path)
            sub.add_argument("--pdf", required=True, type=Path)
            sub.add_argument("--netlist-entry")
            sub.add_argument("--ipc-entry")
            sub.add_argument("--bom-entry")
            sub.add_argument("--sheet")
            sub.add_argument("--columns", type=Path)
            sub.add_argument("--component")
            sub.add_argument("--net")
        elif name == "bom":
            sub.add_argument("file", type=Path)
        else:
            sub.add_argument("netlist", type=Path)
            sub.add_argument("--format", choices=("auto", "kicad-sexpr", "kicad-xml", "ipc", "eda-json"), default="auto")
        if name in {"inspect", "verify", "component"}:
            sub.add_argument("--bom", type=Path)
        if name in {"inspect", "verify", "component", "bom"}:
            sub.add_argument("--sheet")
            sub.add_argument("--columns", type=Path, help="JSON map of canonical BOM fields to exact column names")
        if name == "component":
            sub.add_argument("ref")
        if name == "net":
            sub.add_argument("name")
        if name == "compare":
            sub.add_argument("other", type=Path)
            sub.add_argument("--other-format", choices=("auto", "kicad-sexpr", "kicad-xml", "ipc", "eda-json"), default="auto")
    try:
        args = parser.parse_args(argv)
        if args.command == "bundle":
            columns = json.loads(args.columns.read_text()) if args.columns else None
            result = load_bundle(args.archive, args.pdf, netlist_entry=args.netlist_entry,
                                 ipc_entry=args.ipc_entry, bom_entry=args.bom_entry,
                                 sheet=args.sheet, columns=columns, component=args.component, net=args.net)
            print(json.dumps(result, indent=args.indent, ensure_ascii=False, sort_keys=True))
            return 0
        nl = load_netlist(args.netlist, args.format) if args.command != "bom" else None
        bom = None
        if args.command in {"inspect", "verify", "component", "bom"} and (args.command == "bom" or args.bom):
            columns = json.loads(args.columns.read_text()) if args.columns else None
            bom = load_bom(args.file if args.command == "bom" else args.bom, args.sheet, columns)
        result = (bom if args.command == "bom" else nl if args.command == "export" else validate(nl, bom) if args.command in {"inspect", "verify"} else
                  query_component(nl, args.ref, bom) if args.command == "component" else
                  query_net(nl, args.name) if args.command == "net" else
                  compare(nl, load_netlist(args.other, args.other_format)))
    except (OSError, ParseError, ValueError, RuntimeError, json.JSONDecodeError, ET.ParseError,
            zipfile.BadZipFile) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=args.indent, ensure_ascii=False, sort_keys=True))
    if args.command == "verify" and result["status"] != "complete":
        return 1
    if args.command == "inspect" and result["status"] == "failed":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
