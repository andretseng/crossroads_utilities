"""Shared artifact provenance, diagnostics and bounded archive reads."""
from __future__ import annotations

import hashlib
import re
import zipfile
from pathlib import Path, PurePosixPath

SCHEMA_VERSION = "1.0"
PARSER_VERSION = "0.2.1"
MAX_MEMBER = 250 * 1024 * 1024
MAX_TOTAL = 1024 * 1024 * 1024
MAX_MEMBERS = 10000


def fingerprint(path):
    path = Path(path)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"path": str(path.resolve()), "sha256": digest.hexdigest()}


def diagnostic(code, message, source=None, severity="unsupported"):
    return {"code": code, "message": message, "severity": severity, "source": source or {}}


def finish(data):
    data.setdefault("schema_version", SCHEMA_VERSION)
    data.setdefault("parser_version", PARSER_VERSION)
    data.setdefault("diagnostics", [])
    data["completeness"] = "partial" if data.get("completeness") in {"partial", "failed"} or any(
        d.get("severity") in {"error", "unsupported", "warning"} for d in data["diagnostics"]
    ) else "complete"
    return data


def attach_artifact(data, path):
    artifact = fingerprint(path)
    data.setdefault("source", artifact.copy())
    data["artifact_source"] = artifact
    return finish(data)


def check_envelope(data):
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    if data.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        raise ValueError(f"Unsupported schema_version: {data.get('schema_version')}")
    for key in ("source", "artifact_source"):
        if key in data and not isinstance(data[key], dict):
            raise ValueError(f"{key} must be an object")
    for key in ("diagnostics", "upstream_sources"):
        if key in data and (not isinstance(data[key], list) or
                            any(not isinstance(x, dict) for x in data[key])):
            raise ValueError(f"{key} must be an array of objects")
    if "completeness" in data and data["completeness"] not in {"complete", "partial", "failed"}:
        raise ValueError("Invalid completeness status")
    for row in data.get("diagnostics", []):
        if row.get("severity") not in {"info", "warning", "unsupported", "error"}:
            raise ValueError("Invalid diagnostic severity")
    if "schema_version" not in data:
        data.setdefault("diagnostics", []).append(diagnostic(
            "legacy_json", "Legacy unversioned artifact; re-export to establish the versioned contract.",
            severity="warning"))


def member_path(name):
    normalized = name.replace("\\", "/")
    p = PurePosixPath(normalized)
    if p.is_absolute() or ".." in p.parts or re.match(r"^[A-Za-z]:", normalized):
        raise ValueError(f"Unsafe archive member path: {name}")
    if not p.parts:
        raise ValueError("Empty archive member path")
    return p


class ArchiveReader:
    """Only read selected members; reject ambiguous names and bound actual bytes."""
    def __init__(self, archive, *, member_limit=None, total_limit=None):
        self.archive = archive
        self.member_limit = MAX_MEMBER if member_limit is None else member_limit
        self.total_limit = MAX_TOTAL if total_limit is None else total_limit
        self.total = 0
        infos = archive.infolist()
        if len(infos) > MAX_MEMBERS:
            raise ValueError("ZIP has too many members")
        self.members = {}
        for info in infos:
            # Unselected unsafe members are never extracted. Selection rejects them.
            key = str(PurePosixPath(info.filename.replace("\\", "/"))).casefold()
            if key in self.members:
                raise ValueError(f"Duplicate/case-colliding ZIP member: {info.filename}")
            self.members[key] = info

    def resolve(self, name):
        key = str(member_path(name)).casefold()
        if key not in self.members:
            raise ValueError(f"ZIP member not found: {name}")
        return self.members[key]

    def read(self, member):
        info = self.resolve(member) if isinstance(member, str) else member
        member_path(info.filename)
        if info.flag_bits & 1:
            raise ValueError(f"Encrypted ZIP member: {info.filename}")
        if info.file_size > self.member_limit:
            raise ValueError(f"ZIP member too large: {info.filename}")
        out = bytearray()
        with self.archive.open(info) as stream:
            while chunk := stream.read(min(1024 * 1024, self.member_limit - len(out) + 1)):
                out.extend(chunk)
                self.total += len(chunk)
                if len(out) > self.member_limit or self.total > self.total_limit:
                    raise ValueError(f"ZIP expansion limit exceeded: {info.filename}")
        return bytes(out)


def check_workbook_archive(path):
    with zipfile.ZipFile(path) as archive:
        reader = ArchiveReader(archive)
        for info in archive.infolist():
            if not info.is_dir():
                reader.read(info)
