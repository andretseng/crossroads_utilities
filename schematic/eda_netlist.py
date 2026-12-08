#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["openpyxl>=3.1,<4", "olefile>=0.46,<1"]
# ///
"""Export Altium or OrCAD schematic connectivity to canonical JSON in Python."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import posixpath
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from altium_native import ParseError as AltiumParseError, altium_project, parse_altium_sheet
from orcad_native import ParseError as OrCadParseError, parse_orcad
from eda_common import ArchiveReader, attach_artifact, member_path, finish


class ExportError(ValueError):
    pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_member(name: str) -> PurePosixPath:
    try:
        return member_path(name)
    except ValueError as exc:
        raise ExportError(str(exc)) from exc


def _select_entry(zf: zipfile.ZipFile, requested: str | None, suffixes: set[str]) -> str:
    names = [n for n in zf.namelist() if not n.endswith("/") and Path(n).suffix.lower() in suffixes]
    if requested:
        if requested not in names:
            raise ExportError(f"Archive entry not found or unsupported: {requested}")
        return requested
    projects = [n for n in names if Path(n).suffix.lower() in {".prjpcb", ".dsn"}]
    candidates = projects or names
    if len(candidates) != 1:
        raise ExportError(f"Archive has {len(candidates)} matching designs; specify --entry")
    return candidates[0]


def export_zip(archive: Path, entry: str | None) -> dict:
    with zipfile.ZipFile(archive) as zf, tempfile.TemporaryDirectory(prefix="native-eda-") as td:
        reader = ArchiveReader(zf)
        requested = _select_entry(zf, entry, {".dsn", ".prjpcb", ".schdoc"})
        root = Path(td)
        source_map = {}
        payloads = {}
        def extract(name, relative=None):
            info = reader.resolve(name)
            member = _safe_member(relative or info.filename)
            target = root.joinpath(*member.parts)
            if info.filename not in payloads:
                payloads[info.filename] = reader.read(info)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payloads[info.filename])
            source_map[str(target.resolve())] = {"path": f"{archive.resolve()}!{info.filename}",
                "archive_entry": info.filename, "sha256": sha256_bytes(payloads[info.filename])}
            return target
        design_path = extract(requested)
        suffix = Path(requested).suffix.lower()
        if suffix == ".prjpcb":
            text = design_path.read_text(encoding="cp1252", errors="replace")
            refs = re.findall(r"(?im)^DocumentPath=(.*?\.SchDoc)(?:\|.*)?\s*$", text)
            if not refs:
                raise ExportError(f"No SchDoc paths found in project entry {requested}")
            base = str(PurePosixPath(requested).parent)
            for raw in refs:
                raw = raw.replace("\\", "/")
                if PurePosixPath(raw).is_absolute() or re.match(r"^[A-Za-z]:", raw):
                    raise ExportError(f"Absolute project dependency: {raw}")
                normalized = posixpath.normpath(posixpath.join(base, raw))
                _safe_member(normalized)
                extract(normalized, normalized)
            for info in zf.infolist():
                pp = PurePosixPath(info.filename.replace("\\", "/"))
                if str(pp.parent).casefold() == base.casefold() and pp.suffix.lower() == ".prjpcbvariants":
                    extract(info.filename)
            result = altium_project(design_path)
        else:
            result = parse_orcad(design_path) if suffix == ".dsn" else parse_altium_sheet(design_path)
        def rewrite(value):
            if isinstance(value, dict):
                for k, v in list(value.items()):
                    if isinstance(v, str) and v in source_map:
                        value[k] = source_map[v]["path"]
                    else:
                        rewrite(v)
            elif isinstance(value, list):
                for i, v in enumerate(value):
                    if isinstance(v, str) and v in source_map:
                        value[i] = source_map[v]["path"]
                    else:
                        rewrite(v)
        rewrite(result)
        result["upstream_sources"] = list(source_map.values())
        result["source"] = {"path": f"{archive.resolve()}!{requested}", "archive_sha256": sha256_file(archive),
                            "design_entry_sha256": sha256_bytes(payloads[requested])}
        result["design_source"] = result["source"]["path"]
    return finish(result)


def export_design(path: Path, entry: str | None = None) -> dict:
    if path.suffix.lower() == ".zip":
        return export_zip(path, entry)
    ext = path.suffix.lower()
    if ext == ".dsn":
        result = parse_orcad(path)
    elif ext == ".prjpcb":
        result = altium_project(path)
    elif ext == ".schdoc":
        result = parse_altium_sheet(path)
    else:
        raise ExportError("Expected .DSN, .PrjPcb, .SchDoc, or ZIP containing one")
    result["source"] = {"path": str(path.resolve()), "sha256": sha256_file(path)}
    return finish(result)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("design", type=Path, help=".DSN, .PrjPcb, .SchDoc or ZIP archive")
    ap.add_argument("--entry", help="native design path inside ZIP; required when multiple candidates exist")
    ap.add_argument("-o", "--output", type=Path, required=True, help="output JSON file")
    args = ap.parse_args()
    try:
        result = export_design(args.design, args.entry)
    except (ExportError, AltiumParseError, OrCadParseError, OSError, ValueError, zipfile.BadZipFile) as exc:
        ap.error(str(exc))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"format": result["format"], "components": len(result["components"]),
                      "nets": len(result["nets"]), "endpoints": len({(n["ref"], n["pin"]) for net in result["nets"] for n in net["nodes"]}),
                      "node_records": sum(len(n["nodes"]) for n in result["nets"]),
                      "completeness": result.get("completeness"),
                      "output": str(args.output.resolve())}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
