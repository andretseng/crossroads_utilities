#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["openpyxl>=3.1,<4", "olefile>=0.46,<1"]
# ///
"""Native-Python schematic netlist extraction prototype.

Reads Altium .PrjPcb/.SchDoc documents directly. The parser deliberately emits
the same compact component/net model as eda_evidence.py; no EDA application or
TypeScript runtime is used.
"""
from __future__ import annotations

import argparse
import configparser
import json
import math
import re
import struct
from collections import defaultdict
from pathlib import Path
from typing import Any

import olefile
from eda_common import diagnostic, finish, fingerprint


class ParseError(ValueError):
    pass


def read_records(data: bytes) -> list[dict[str, str]]:
    """Decode Altium's four-byte-sized, pipe-delimited schematic records."""
    if len(data) < 6:
        raise ParseError("Altium record stream is too short")
    # Lengths are authoritative; validate every boundary instead of scanning
    # for sentinel bytes that may also occur in field data.
    records = []
    pos = 0
    while pos + 4 <= len(data):
        size = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if size == 0:
            if any(data[pos:]):
                raise ParseError("Unexpected data after zero-length Altium record")
            break
        if size > len(data) - pos:
            # Some Altium versions use a length prefix whose top byte overlaps
            # the next record marker; fall back to the documented 00 00 '|'
            # boundary only when a length is demonstrably invalid.
            raise ParseError(f"Invalid Altium record length {size} at offset {pos - 4}")
        raw = data[pos:pos + size]
        pos += size
        raw = raw.split(b"\0", 1)[0]
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
        fields: dict[str, str] = {}
        utf8_fields: dict[str, str] = {}
        for field in text.strip("|").split("|"):
            if "=" not in field:
                continue
            key, value = field.split("=", 1)
            if key.startswith("%UTF8%"):
                utf8_fields[key[6:]] = value
            elif key:
                fields[key.upper()] = value
        fields.update({k.upper(): v for k, v in utf8_fields.items()})
        records.append(fields)
    if not records or not any("HEADER" in row for row in records[:1]):
        # The actual format stores a five-byte prefix before the first record.
        # Retry using the record-boundary convention from Altium's stream.
        return _read_altium_segments(data)
    return records


def _read_altium_segments(data: bytes) -> list[dict[str, str]]:
    """Split FileHeader using its observed 00 00 7c record boundaries."""
    starts = [0]
    for i in range(0, len(data) - 2):
        if data[i:i+3] == b"\0\0|":
            starts.append(i + 3)
    records: list[dict[str, str]] = []
    for n, start in enumerate(starts):
        end = (starts[n + 1] - 7) if n + 1 < len(starts) else len(data)
        if end <= start:
            continue
        segment = data[start:end].split(b"\0", 1)[0]
        if not segment:
            continue
        try:
            text = segment.decode("utf-8")
        except UnicodeDecodeError:
            text = segment.decode("cp1252", errors="replace")
        row: dict[str, str] = {}
        alt: dict[str, str] = {}
        for item in text.strip("|").split("|"):
            if "=" not in item:
                continue
            key, value = item.split("=", 1)
            if key.startswith("%UTF8%"):
                alt[key[6:].upper()] = value
            elif key:
                row[key.upper()] = value
        row.update(alt)
        if row:
            records.append(row)
    if not records or "HEADER" not in records[0]:
        raise ParseError("Could not decode Altium FileHeader records")
    return records


def _num(row: dict[str, str], key: str, default: float = 0.0) -> float:
    try:
        return float(row.get(key.upper(), default))
    except (ValueError, TypeError):
        return default


def _pt(row: dict[str, str], key: str = "LOCATION") -> tuple[float, float]:
    return (_num(row, key + ".X") + _num(row, key + ".X_FRAC") / 100000,
            _num(row, key + ".Y") + _num(row, key + ".Y_FRAC") / 100000)


def _points(row: dict[str, str]) -> list[tuple[float, float]]:
    count = int(_num(row, "LOCATIONCOUNT"))
    return [(_num(row, f"X{i}") + _num(row, f"X{i}_FRAC") / 100000,
             _num(row, f"Y{i}") + _num(row, f"Y{i}_FRAC") / 100000)
            for i in range(1, count + 1)]


def _coord_key(pt: tuple[float, float]) -> tuple[int, int]:
    # Altium's records use integer grid coordinates; imported designs may use
    # sub-unit fractions. Quantizing to 0.5 units covers observed rounding.
    return (round(pt[0] * 2), round(pt[1] * 2))


def _segments_touch(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> bool:
    x, y = pt
    ax, ay = a
    bx, by = b
    if abs(ax - bx) < 0.5:
        return abs(x - ax) <= 0.5 and min(ay, by) - 0.5 <= y <= max(ay, by) + 0.5
    if abs(ay - by) < 0.5:
        return abs(y - ay) <= 0.5 and min(ax, bx) - 0.5 <= x <= max(ax, bx) + 0.5
    # General straight segment projection, allowing only the format's rounding tolerance.
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    if not denom:
        return math.hypot(x - ax, y - ay) <= 0.5
    t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / denom))
    return math.hypot(x - (ax + t * dx), y - (ay + t * dy)) <= 0.5


def _record_tree(records: list[dict[str, str]]) -> list[dict[str, Any]]:
    for i, row in enumerate(records):
        row["_INDEX"] = str(i)
        row["_CHILDREN"] = []
    roots = []
    for row in records:
        owner = row.get("OWNERINDEX")
        parent = records[int(owner)] if owner and owner.isdigit() and int(owner) < len(records) else None
        if parent is None:
            roots.append(row)
        else:
            parent["_CHILDREN"].append(row)
    return roots


def parse_altium_sheet(path: Path) -> dict[str, Any]:
    diagnostics = []
    try:
        ole = olefile.OleFileIO(str(path))
        raw = ole.openstream("FileHeader").read()
        additional = ole.openstream("Additional").read() if ole.exists("Additional") else b""
        ole.close()
    except Exception as exc:
        raise ParseError(f"Cannot read Altium SchDoc {path}: {exc}") from exc
    rows = read_records(raw)
    if additional:
        try:
            extra = read_records(additional)
            base_count = sum("RECORD" in row for row in rows)
            for row in extra:
                owner = row.get("OWNERINDEX")
                if owner and owner.isdigit():
                    row["OWNERINDEX"] = str(int(owner) + base_count)
            rows.extend(r for r in extra if "RECORD" in r)
        except ParseError as exc:
            diagnostics.append(diagnostic("altium_additional", str(exc), {"file": str(path), "stream": "Additional"}, "error"))
    roots = _record_tree([r for r in rows if "RECORD" in r])
    flat = rows
    unsupported = {"15": "sheet symbol", "16": "sheet entry", "26": "bus", "37": "bus entry", "215": "off-sheet connector", "216": "harness"}
    for row in flat:
        if row.get("RECORD") in unsupported:
            diagnostics.append(diagnostic("altium_unsupported", unsupported[row["RECORD"]],
                {"file": str(path), "record": row.get("_INDEX")}))
    components: dict[str, dict[str, Any]] = {}
    component_owner: dict[int, str] = {}
    for row in flat:
        if row.get("RECORD") != "1":
            continue
        desc = row
        designator = next((c.get("TEXT", "") for c in flat if c.get("RECORD") == "34" and c.get("OWNERINDEX") == row.get("_INDEX") and c.get("NAME", "").lower() == "designator"), "")
        props = {c.get("NAME", "").lower(): c.get("TEXT", "") for c in flat
                 if c.get("RECORD") == "41" and c.get("OWNERINDEX") == row.get("_INDEX")}
        value = next((c.get("TEXT", "") for c in flat if c.get("RECORD") == "34" and c.get("OWNERINDEX") == row.get("_INDEX") and c.get("NAME", "").lower() in {"comment", "value"}), "")
        if designator and not designator.startswith("$"):
            component = {"ref": designator, "value": value or props.get("comment", "") or props.get("value", "") or desc.get("COMPONENTDESCRIPTION", ""),
                                      "footprint": props.get("footprint", ""), "sheet": path.stem,
                                      "fields": {**props, "lib_reference": desc.get("LIBREFERENCE", "")},
                                      "source": {"file": str(path), "record": int(row["_INDEX"])}}
            occurrence = {"sheet": path.stem, "source": component["source"].copy(),
                          "part_id": row.get("CURRENTPARTID", "1"), "display_mode": row.get("DISPLAYMODE", "0"),
                          "fields": component["fields"].copy()}
            components.setdefault(designator, component).setdefault("occurrences", []).append(occurrence)
            component_owner[int(row["_INDEX"])] = designator
    pins = []
    pin_owner = {}
    owners = {int(r["_INDEX"]): r for r in flat if r.get("RECORD") == "1"}
    for row in flat:
        if row.get("RECORD") != "2":
            continue
        owner = int(row.get("OWNERINDEX", "-1"))
        ref = component_owner.get(owner)
        pin = row.get("DESIGNATOR", "")
        if not ref or not pin:
            continue
        owner_row = owners[owner]
        if int(_num(row, "OWNERPARTDISPLAYMODE")) != int(_num(owner_row, "DISPLAYMODE")):
            continue
        if int(_num(row, "OWNERPARTID", 1)) not in {0, int(_num(owner_row, "CURRENTPARTID", 1))}:
            continue
        if row.get("CONNECTTO"):
            diagnostics.append(diagnostic("altium_hidden_connection", "Implicit CONNECTTO pin requires native compiler resolution",
                                          {"file": str(path), "record": row["_INDEX"]}))
        x, y = _pt(row)
        # PinConglomerate's low two bits give quarter-turns in Altium's page
        # coordinate system; Location and the PinLength endpoint both touch
        # electrical geometry, while pins meet one another tip-to-tip.
        turn = int(_num(row, "PINCONGLOMERATE")) & 3
        angle = turn * math.pi / 2
        length = _num(row, "PINLENGTH") + _num(row, "PINLENGTH_FRAC") / 100000
        tip = (x + round(math.cos(angle) * length), y + round(math.sin(angle) * length))
        pins.append({"ref": ref, "pin": pin, "name": row.get("NAME", ""), "point": tip,
                     "record": int(row["_INDEX"])})
        pin_owner[int(row["_INDEX"])] = ref
    wires = []
    labels = []
    for row in flat:
        typ = row.get("RECORD")
        if typ == "27":
            points = _points(row)
            if len(points) >= 2:
                wires.append(points)
        elif typ in {"25", "17", "18"}:
            name = row.get("TEXT", row.get("NAME", "")).strip()
            if name:
                labels.append((name, _pt(row), typ))
    # Split each wire into node points at endpoints, vertices, and pin/label
    # positions lying on the drawn path. Union those points into net groups.
    point_parent: dict[tuple[int, int], tuple[int, int]] = {}
    def find(a):
        point_parent.setdefault(a, a)
        if point_parent[a] != a:
            point_parent[a] = find(point_parent[a])
        return point_parent[a]
    def union(a, b):
        aa, bb = find(a), find(b)
        if aa != bb:
            point_parent[bb] = aa
    segments = [(a, b) for line in wires for a, b in zip(line, line[1:])]
    candidates = [pt for line in wires for pt in line]
    candidates += [pin["point"] for pin in pins]
    candidates += [pt for _, pt, _ in labels]
    candidates += [_pt(row) for row in flat if row.get("RECORD") == "29"]
    # Build each path's point set and connect each point lying on any segment.
    for a, b in segments:
        on = [p for p in candidates if _segments_touch(p, a, b)]
        if len(on) > 1:
            first = _coord_key(on[0])
            for p in on[1:]:
                union(first, _coord_key(p))
    # A pin tip/label touching a wire joins the corresponding coordinate key.
    for pt in candidates:
        k = _coord_key(pt)
        if k not in point_parent:
            point_parent[k] = k
    # Logical connectivity joins equal identifiers of the SAME kind on this sheet.
    identifier_points = {}
    for name, pt, kind in labels:
        identity = (kind, name.casefold())
        if identity in identifier_points:
            union(_coord_key(pt), identifier_points[identity])
        else:
            identifier_points[identity] = _coord_key(pt)
    net_names: dict[tuple[int, int], set[str]] = defaultdict(set)
    net_identifiers = defaultdict(list)
    for name, pt, kind in labels:
        net_names[find(_coord_key(pt))].add(name)
        net_identifiers[find(_coord_key(pt))].append({"name": name, "kind": kind})
    net_nodes: dict[tuple[int, int], list[dict[str, str]]] = defaultdict(list)
    for pin in pins:
        key = find(_coord_key(pin["point"]))
        # Pins with no wire still become a one-node group; omit those from the
        # netlist just as the upstream netlist model does.
        net_nodes[key].append({"ref": pin["ref"], "pin": pin["pin"], "pinfunction": pin["name"], "pintype": "",
                               "source": {"file": str(path), "record": pin["record"]}})
    nets = []
    unconnected = []
    for idx, (key, nodes) in enumerate(net_nodes.items(), 1):
        if len(nodes) < 2 and not net_names.get(key):
            unconnected.extend(nodes)
            continue
        names = sorted(net_names.get(key) or [])
        # Anonymous nets are scoped to their source sheet. Reusing N$1 across
        # different SchDocs would incorrectly short unrelated nets when the
        # project model is assembled.
        name = names[0] if names else f"N${path.stem}:{idx}"
        nets.append({"name": name, "code": str(idx), "nodes": nodes, "aliases": names,
                     "scope": str(path), "identifiers": net_identifiers[key],
                     "source": {"file": str(path), "record_group": idx}})
    # Separate identifiers may legitimately produce the same display name.
    name_counts = defaultdict(int)
    for net in nets:
        name_counts[net["name"]] += 1
    for net in nets:
        if name_counts[net["name"]] > 1:
            net["name"] = f'{net["name"]}@{net["code"]}'
    return finish({"format": "altium-native", "design_source": str(path), "tool": "Altium SchDoc",
            "source": fingerprint(path), "upstream_sources": [fingerprint(path)],
            "sheets": [path.stem], "components": list(components.values()), "nets": nets,
            "unconnected_pins": unconnected, "diagnostics": diagnostics,
            "record_types": sorted({r["RECORD"] for r in flat if "RECORD" in r})})


def project_sheets(project: Path) -> list[Path]:
    text = project.read_text(encoding="cp1252", errors="replace")
    sheets = re.findall(r"(?im)^DocumentPath=(.*?\.SchDoc)(?:\|.*)?\s*$", text)
    if not sheets:
        raise ParseError(f"No SchDoc DocumentPath entries found in {project}")
    paths = []
    for rel in sheets:
        path = project.parent / Path(rel.replace("\\", "/"))
        if not path.is_file():
            raise ParseError(f"Project sheet is missing: {path}")
        paths.append(path.resolve())
    if len(set(paths)) != len(paths):
        raise ParseError("Duplicate project sheet references")
    return paths


def altium_project(project: Path) -> dict[str, Any]:
    paths = project_sheets(project)
    results = [parse_altium_sheet(path) for path in paths]
    diagnostics = [d for result in results for d in result.get("diagnostics", [])]
    text = project.read_text(encoding="cp1252", errors="replace")
    mode_match = re.search(r"(?im)^HierarchyMode=(.*?)\s*$", text)
    mode = mode_match[1] if mode_match else None
    types = {t for result in results for t in result.get("record_types", [])}
    # Automatic behavior follows Altium's documented identifier-scope rules.
    # Nonzero serialized enum values are not inferred from dropdown positions.
    if mode == "0" and not types.intersection({"15", "16"}):
        scope = "flat" if "18" in types else "global"
    else:
        scope = "unresolved"
        diagnostics.append(diagnostic("altium_scope", "Project scope needs explicit native-compiler verification; cross-sheet joins withheld",
                                      {"file": str(project), "HierarchyMode": mode}))
    variants = list(project.parent.glob("*.PrjPCBVariants"))
    if variants:
        diagnostics.append(diagnostic("altium_variants", "Variant overrides are not applied; BOM assembly must be selected independently",
                                      {"files": [str(p) for p in variants]}))
    all_nets = [n for result in results for n in result["nets"]]
    parent = list(range(len(all_nets)))
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    shared = {}
    for i, net in enumerate(all_nets):
        for ident in net.get("identifiers", []):
            kind = ident["kind"]
            if scope == "unresolved" or (kind == "25" and scope != "global"):
                continue
            key = (kind, ident["name"].casefold())
            if key in shared:
                parent[find(i)] = find(shared[key])
            else:
                shared[key] = i
    groups = defaultdict(list)
    for i, net in enumerate(all_nets):
        groups[find(i)].append(net)
    nets = []
    for i, members in enumerate(groups.values(), 1):
        aliases = sorted({a for n in members for a in n.get("aliases", [])})
        nodes = {}
        for n in members:
            for node in n["nodes"]:
                key = (node["ref"], node["pin"])
                if key not in nodes:
                    nodes[key] = {**node, "sources": []}
                nodes[key]["sources"].append(node.get("source", n["source"]))
        nets.append({"name": aliases[0] if aliases else members[0]["name"], "code": str(i),
                     "aliases": aliases, "scope": scope,
                     "nodes": list(nodes.values()),
                     "source": {"file": str(project), "groups": [n["source"] for n in members]}})
    counts = defaultdict(int)
    for net in nets:
        counts[net["name"]] += 1
    for net in nets:
        if counts[net["name"]] > 1:
            net["name"] = f'{net["name"]}@{net["code"]}'
    components = {}
    for result in results:
        for c in result["components"]:
            if c["ref"] not in components:
                components[c["ref"]] = {**c, "occurrences": []}
            components[c["ref"]]["occurrences"].extend(c.get("occurrences", [{"source": c["source"]}]))
    return finish({"format": "altium-native", "design_source": str(project), "tool": "Altium native Python",
            "source": fingerprint(project), "upstream_sources": [fingerprint(p) for p in [project, *paths, *variants]],
            "sheets": [p.stem for p in paths], "components": list(components.values()), "nets": nets,
            "unconnected_pins": [n for r in results for n in r.get("unconnected_pins", [])],
            "scope": scope, "diagnostics": diagnostics})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("design", type=Path, help="Altium .PrjPcb project or single .SchDoc")
    parser.add_argument("-o", "--output", type=Path)
    args = parser.parse_args()
    try:
        data = altium_project(args.design) if args.design.suffix.lower() == ".prjpcb" else parse_altium_sheet(args.design)
        rendered = json.dumps(data, indent=2, ensure_ascii=False)
        if args.output:
            args.output.write_text(rendered + "\n", encoding="utf-8")
        else:
            print(rendered)
        return 0
    except ParseError as exc:
        parser.error(str(exc))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
