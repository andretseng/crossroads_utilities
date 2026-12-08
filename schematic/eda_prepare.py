#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["openpyxl>=3.1,<4", "olefile>=0.46,<1"]
# ///
"""Unified schematic ingest, verification, atomic RAW/ flat-sidecar publication, and isolated query.

Supports both input tracks under one schema_version 1.0 contract:
  - Track A (--package): design ZIP or extracted folder (PDF + native .PrjPcb/.SchDoc/.DSN + opt. BOM/IPC)
  - Track B (--pdf-only): standalone schematic PDF (OrCAD vector reconstruction -> partial netlist.json,
                          or explicit pdf_only_visual fallback for unsupported/scanned PDFs)

Retains ONLY flat sidecar PDF + JSON files in RAW/:
  <board>.pdf, [<board>.netlist.json], [<board>.bom.json], [<board>.ipc.json],
  <board>.validation.json, <board>.manifest.json

Source packages and PDFs are never modified or deleted.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from eda_common import (  # noqa: E402
    ArchiveReader,
    PARSER_VERSION,
    SCHEMA_VERSION,
    check_envelope,
    diagnostic,
    fingerprint,
    member_path,
)
import eda_evidence as ev  # noqa: E402
import eda_netlist as nl_export  # noqa: E402


BOARD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._() -]{0,120}$")
ALL_FOUR_ROLES = ("pdf", "netlist", "bom", "ipc")
VALID_IMPORT_MODES = {"native_package", "pdf_vector", "pdf_only_visual"}


class PrepareError(ValueError):
    pass


def validate_board_id(board_id: str) -> str:
    if not board_id or board_id != board_id.strip():
        raise PrepareError(f"Invalid board ID: {board_id!r}")
    if ".." in board_id or "/" in board_id or "\\" in board_id or not BOARD_ID_RE.match(board_id):
        raise PrepareError(f"Unsafe or unsupported board ID: {board_id!r}")
    if board_id.endswith("."):
        raise PrepareError(f"Board ID cannot end with a dot: {board_id!r}")
    return board_id


def sidecar_name(board_id: str, role: str) -> str:
    suffix = {
        "pdf": ".pdf",
        "netlist": ".netlist.json",
        "bom": ".bom.json",
        "ipc": ".ipc.json",
        "validation": ".validation.json",
        "manifest": ".manifest.json",
    }[role]
    return f"{board_id}{suffix}"


def _check_pdf_header(path: Path) -> None:
    with path.open("rb") as stream:
        if not stream.read(5).startswith(b"%PDF-"):
            raise PrepareError(f"Not a valid PDF file: {path}")


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")


def _select_candidate(candidates: list[str], selected: str | None, role: str, *, required: bool) -> str | None:
    if selected is not None:
        norm = str(PurePosixPath(selected.replace("\\", "/")))
        matches = [c for c in candidates if str(PurePosixPath(c.replace("\\", "/"))) == norm]
        if len(matches) != 1:
            raise PrepareError(f"Requested --{role}-entry not found or unsupported: {selected}")
        return matches[0]
    if not candidates:
        if required:
            raise PrepareError(f"No {role} candidate found; provide --{role}-entry or adjust mode.")
        return None
    if len(candidates) > 1:
        raise PrepareError(f"Multiple {role} candidates found ({candidates}); specify --{role}-entry explicitly.")
    return candidates[0]


def _pick_design_candidate(candidates: list[str], selected: str | None, *, required: bool) -> str | None:
    if selected is not None:
        return _select_candidate(candidates, selected, "design", required=True)
    projects = [c for c in candidates if Path(c).suffix.lower() in {".prjpcb", ".dsn"}]
    pool = projects or candidates
    return _select_candidate(pool, None, "design", required=required)


def _list_dir_files(root: Path) -> list[str]:
    root_resolved = root.resolve()
    relpaths: list[str] = []
    seen_case: dict[str, str] = {}
    for item in sorted(root.rglob("*")):
        if item.is_dir():
            continue
        resolved = item.resolve()
        try:
            resolved.relative_to(root_resolved)
        except ValueError as exc:
            raise PrepareError(f"Symlink escapes package root: {item}") from exc
        rel = item.relative_to(root).as_posix()
        key = rel.casefold()
        if key in seen_case:
            raise PrepareError(f"Case-colliding files in package directory: {seen_case[key]} and {rel}")
        seen_case[key] = rel
        relpaths.append(rel)
    return relpaths


PDF_EXTRACTORS = (
    ("altium", "altium_pdf_nets.py"),
    ("orcad", "orcad_pdf_nets.py"),
)


def _find_pdf_script(script_name: str) -> Path:
    script = HERE / script_name
    if not script.is_file():
        raise PrepareError(f"PDF vector extractor not found: {script}")
    return script


def _run_pdf_extractor(script_name: str, pdf_path: Path, out_json: Path, pages: str) -> subprocess.CompletedProcess:
    script = _find_pdf_script(script_name)
    cmd_tail = [str(script), str(pdf_path), "--pages", pages, "--netlist", str(out_json)]
    # Prefer a Python that already has pymupdf installed (fast & works offline), else uv run.
    for candidate in (sys.executable, shutil.which("python3")):
        if not candidate:
            continue
        probe = subprocess.run([candidate, "-c", "import pymupdf"], capture_output=True, text=True, timeout=15)
        if probe.returncode == 0:
            return subprocess.run([candidate, *cmd_tail], capture_output=True, text=True, timeout=600)
    uv_bin = shutil.which("uv")
    if uv_bin:
        return subprocess.run([uv_bin, "run", *cmd_tail], capture_output=True, text=True, timeout=600)
    raise PrepareError(f"No Python runtime with PyMuPDF or uv available to run {script_name}")


def _build_validation(
    board_id: str,
    import_mode: str,
    missing_roles: list[str],
    netlist: dict | None,
    bom: dict | None,
    ipc: dict | None,
    extra_diagnostics: list[dict],
) -> dict:
    blocking_issues: list[str] = []
    partial_reasons: list[str] = []
    diagnostics = list(extra_diagnostics)
    netlist_val = None
    ipc_cmp = None

    if netlist is not None:
        netlist_val = ev.validate(netlist, bom)
        diagnostics.extend(netlist_val.get("diagnostics", []))
        if netlist_val["status"] == "failed":
            blocking_issues.append("netlist_structural_validation_failed")
        elif netlist_val["status"] == "partial":
            partial_reasons.append("netlist_or_bom_validation_partial")
    else:
        if import_mode != "pdf_only_visual":
            blocking_issues.append("missing_netlist_for_import_mode")

    if bom is not None and netlist is None:
        diagnostics.extend(bom.get("diagnostics", []))
        if bom.get("completeness") != "complete":
            partial_reasons.append("bom_partial")

    if ipc is not None:
        ipc_val = ev.validate(ipc)
        if ipc_val["status"] == "failed":
            blocking_issues.append("ipc_structural_validation_failed")
        if netlist is not None:
            ipc_cmp = ev.compare(ipc, netlist)
            if ipc_cmp["split_left_nets"] or ipc_cmp["merged_left_nets"]:
                blocking_issues.append("ipc_schematic_partition_conflict")
            if ipc_cmp["ambiguous_common_endpoints"] > 0:
                blocking_issues.append("ipc_schematic_ambiguous_endpoints")
            if ipc_cmp["left_only_endpoints"] > 0:
                partial_reasons.append("ipc_endpoints_missing_from_schematic")

    if missing_roles:
        partial_reasons.append(f"missing_roles:{','.join(missing_roles)}")
    if import_mode in {"pdf_vector", "pdf_only_visual"}:
        partial_reasons.append(f"import_mode:{import_mode}")

    status = "fail" if blocking_issues else ("partial" if partial_reasons else "pass")
    return {
        "schema_version": SCHEMA_VERSION,
        "parser_version": PARSER_VERSION,
        "board_id": board_id,
        "import_mode": import_mode,
        "status": status,
        "missing_roles": list(missing_roles),
        "blocking_issues": blocking_issues,
        "partial_reasons": sorted(set(partial_reasons)),
        "netlist_validation": netlist_val,
        "ipc_comparison": ipc_cmp,
        "diagnostics": diagnostics,
    }


def _artifact_entry(path: Path) -> dict:
    fp = fingerprint(path)
    return {
        "filename": path.name,
        "sha256": fp["sha256"],
        "size_bytes": path.stat().st_size,
    }


def _prepare_stage_dir(stage_dir: Path) -> None:
    if stage_dir.exists():
        if not stage_dir.is_dir():
            raise PrepareError(f"Staging path is not a directory: {stage_dir}")
        if any(stage_dir.iterdir()):
            raise PrepareError(f"Staging directory must be empty: {stage_dir}")
    else:
        stage_dir.mkdir(parents=True, exist_ok=True)


def ingest_package(
    package_path: Path,
    board_id: str,
    stage_dir: Path,
    *,
    pdf_entry: str | None = None,
    design_entry: str | None = None,
    bom_entry: str | None = None,
    ipc_entry: str | None = None,
    bom_sheet: str | None = None,
    bom_columns: dict | None = None,
    allow_missing_design: bool = False,
    design: str = "unknown",
    revision: str = "unknown",
    assembly: str = "unknown",
    download_url: str | None = None,
) -> dict:
    board_id = validate_board_id(board_id)
    package_path = Path(package_path)
    if not package_path.exists():
        raise PrepareError(f"Package not found: {package_path}")
    _prepare_stage_dir(stage_dir)

    consumed_inputs: list[dict] = []
    missing_roles: list[str] = []
    extra_diagnostics: list[dict] = []
    artifacts: dict[str, dict] = {}
    netlist_data: dict | None = None
    bom_data: dict | None = None
    ipc_data: dict | None = None

    pdf_out = stage_dir / sidecar_name(board_id, "pdf")
    netlist_out = stage_dir / sidecar_name(board_id, "netlist")
    bom_out = stage_dir / sidecar_name(board_id, "bom")
    ipc_out = stage_dir / sidecar_name(board_id, "ipc")

    if package_path.is_file():
        if package_path.suffix.lower() != ".zip":
            raise PrepareError(f"Expected a .zip archive or directory for --package: {package_path}")
        pkg_fp = fingerprint(package_path)
        source_package = {"kind": "zip", "path": pkg_fp["path"], "sha256": pkg_fp["sha256"]}
        try:
            archive = zipfile.ZipFile(package_path)
        except zipfile.BadZipFile as exc:
            raise PrepareError(f"Invalid ZIP archive: {package_path}") from exc
        with archive, tempfile.TemporaryDirectory(prefix="eda-prep-") as td:
            reader = ArchiveReader(archive)
            all_files = [info.filename for info in archive.infolist() if not info.is_dir()]
            sel_pdf = _select_candidate(
                [n for n in all_files if Path(n).suffix.lower() == ".pdf"], pdf_entry, "pdf", required=True
            )
            sel_design = _pick_design_candidate(
                [n for n in all_files if Path(n).suffix.lower() in {".prjpcb", ".dsn", ".schdoc"}],
                design_entry,
                required=not allow_missing_design,
            )
            sel_bom = _select_candidate(
                [n for n in all_files if Path(n).suffix.lower() in {".xlsx", ".csv"}],
                bom_entry,
                "bom",
                required=False,
            )
            sel_ipc = _select_candidate(
                [n for n in all_files if Path(n).suffix.lower() == ".ipc"],
                ipc_entry,
                "ipc",
                required=False,
            )

            pdf_bytes = reader.read(sel_pdf)
            pdf_out.write_bytes(pdf_bytes)
            _check_pdf_header(pdf_out)
            artifacts["pdf"] = _artifact_entry(pdf_out)
            consumed_inputs.append({
                "role": "pdf",
                "path": f"{package_path.resolve()}!{sel_pdf}",
                "sha256": artifacts["pdf"]["sha256"],
            })

            if sel_design is not None:
                netlist_data = nl_export.export_design(package_path, sel_design)
                _write_json(netlist_out, netlist_data)
                artifacts["netlist"] = _artifact_entry(netlist_out)
                for up in netlist_data.get("upstream_sources", []):
                    consumed_inputs.append({"role": "native_schematic", "path": up["path"], "sha256": up["sha256"]})
            else:
                missing_roles.extend(["native_schematic", "netlist"])
                extra_diagnostics.append(diagnostic(
                    "missing_native_schematic", "No native schematic selected in package.", severity="warning"
                ))

            if sel_bom is not None:
                bom_tmp = Path(td) / f"bom{Path(sel_bom).suffix.lower()}"
                bom_tmp.write_bytes(reader.read(sel_bom))
                bom_virtual = f"{package_path.resolve()}!{sel_bom}"
                bom_data = ev.load_bom(bom_tmp, sheet=bom_sheet, columns=bom_columns)
                bom_sha = bom_data["source"]["sha256"]
                ev._archive_path(bom_data, str(bom_tmp.resolve()), bom_virtual)
                bom_data.pop("artifact_source", None)
                _write_json(bom_out, bom_data)
                artifacts["bom"] = _artifact_entry(bom_out)
                consumed_inputs.append({"role": "bom", "path": bom_virtual, "sha256": bom_sha})
            else:
                missing_roles.append("bom")

            if sel_ipc is not None:
                ipc_tmp = Path(td) / "board.ipc"
                ipc_tmp.write_bytes(reader.read(sel_ipc))
                ipc_virtual = f"{package_path.resolve()}!{sel_ipc}"
                ipc_data = ev.load_netlist(ipc_tmp, "ipc")
                ipc_sha = ipc_data["source"]["sha256"]
                ev._archive_path(ipc_data, str(ipc_tmp.resolve()), ipc_virtual)
                ipc_data.pop("artifact_source", None)
                _write_json(ipc_out, ipc_data)
                artifacts["ipc"] = _artifact_entry(ipc_out)
                consumed_inputs.append({"role": "ipc", "path": ipc_virtual, "sha256": ipc_sha})
            else:
                missing_roles.append("ipc")
    elif package_path.is_dir():
        source_package = {"kind": "directory", "path": str(package_path.resolve()), "sha256": ""}
        all_files = _list_dir_files(package_path)
        sel_pdf = _select_candidate(
            [n for n in all_files if Path(n).suffix.lower() == ".pdf"], pdf_entry, "pdf", required=True
        )
        sel_design = _pick_design_candidate(
            [n for n in all_files if Path(n).suffix.lower() in {".prjpcb", ".dsn", ".schdoc"}],
            design_entry,
            required=not allow_missing_design,
        )
        sel_bom = _select_candidate(
            [n for n in all_files if Path(n).suffix.lower() in {".xlsx", ".csv"}],
            bom_entry,
            "bom",
            required=False,
        )
        sel_ipc = _select_candidate(
            [n for n in all_files if Path(n).suffix.lower() == ".ipc"],
            ipc_entry,
            "ipc",
            required=False,
        )

        src_pdf = package_path / sel_pdf
        shutil.copy2(src_pdf, pdf_out)
        _check_pdf_header(pdf_out)
        artifacts["pdf"] = _artifact_entry(pdf_out)
        consumed_inputs.append({"role": "pdf", "path": str(src_pdf.resolve()), "sha256": artifacts["pdf"]["sha256"]})

        if sel_design is not None:
            src_design = package_path / sel_design
            netlist_data = nl_export.export_design(src_design)
            _write_json(netlist_out, netlist_data)
            artifacts["netlist"] = _artifact_entry(netlist_out)
            upstreams = netlist_data.get("upstream_sources") or [netlist_data["source"]]
            for up in upstreams:
                consumed_inputs.append({"role": "native_schematic", "path": up["path"], "sha256": up.get("sha256", "")})
        else:
            missing_roles.extend(["native_schematic", "netlist"])
            extra_diagnostics.append(diagnostic(
                "missing_native_schematic", "No native schematic selected in package directory.", severity="warning"
            ))

        if sel_bom is not None:
            src_bom = package_path / sel_bom
            bom_data = ev.load_bom(src_bom, sheet=bom_sheet, columns=bom_columns)
            bom_data.pop("artifact_source", None)
            _write_json(bom_out, bom_data)
            artifacts["bom"] = _artifact_entry(bom_out)
            consumed_inputs.append({"role": "bom", "path": bom_data["source"]["path"], "sha256": bom_data["source"]["sha256"]})
        else:
            missing_roles.append("bom")

        if sel_ipc is not None:
            src_ipc = package_path / sel_ipc
            ipc_data = ev.load_netlist(src_ipc, "ipc")
            ipc_data.pop("artifact_source", None)
            _write_json(ipc_out, ipc_data)
            artifacts["ipc"] = _artifact_entry(ipc_out)
            consumed_inputs.append({"role": "ipc", "path": ipc_data["source"]["path"], "sha256": ipc_data["source"]["sha256"]})
        else:
            missing_roles.append("ipc")
    else:
        raise PrepareError(f"Unsupported package path: {package_path}")

    import_mode = "native_package" if netlist_data is not None else "pdf_only_visual"
    validation = _build_validation(board_id, import_mode, missing_roles, netlist_data, bom_data, ipc_data, extra_diagnostics)
    validation_out = stage_dir / sidecar_name(board_id, "validation")
    _write_json(validation_out, validation)
    artifacts["validation"] = _artifact_entry(validation_out)

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "parser_version": PARSER_VERSION,
        "board_id": board_id,
        "import_mode": import_mode,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "design": design,
        "revision": revision,
        "assembly": assembly,
        "download_url": download_url or "",
        "source_package": source_package,
        "consumed_inputs": consumed_inputs,
        "artifacts": artifacts,
        "missing_roles": missing_roles,
    }
    manifest_out = stage_dir / sidecar_name(board_id, "manifest")
    _write_json(manifest_out, manifest)
    return {"manifest": manifest, "validation": validation}


def ingest_pdf_only(
    pdf_path: Path,
    board_id: str,
    stage_dir: Path,
    *,
    pages: str = "auto",
    pdf_family: str = "auto",
    strict_vector: bool = False,
    design: str = "unknown",
    revision: str = "unknown",
    assembly: str = "unknown",
    download_url: str | None = None,
) -> dict:
    board_id = validate_board_id(board_id)
    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        raise PrepareError(f"PDF file not found: {pdf_path}")
    _check_pdf_header(pdf_path)
    _prepare_stage_dir(stage_dir)

    pdf_out = stage_dir / sidecar_name(board_id, "pdf")
    netlist_out = stage_dir / sidecar_name(board_id, "netlist")
    shutil.copy2(pdf_path, pdf_out)
    pdf_fp = fingerprint(pdf_path)
    artifacts: dict[str, dict] = {"pdf": _artifact_entry(pdf_out)}
    consumed_inputs = [{"role": "pdf", "path": pdf_fp["path"], "sha256": pdf_fp["sha256"]}]
    extra_diagnostics: list[dict] = []
    netlist_data: dict | None = None

    extractors = PDF_EXTRACTORS if pdf_family == "auto" else tuple(
        item for item in PDF_EXTRACTORS if item[0] == pdf_family
    )
    if not extractors:
        raise PrepareError(f"Unsupported --pdf-family: {pdf_family}")

    refusals: list[str] = []
    for fam, script_name in extractors:
        if netlist_out.exists():
            netlist_out.unlink()
        proc = _run_pdf_extractor(script_name, pdf_path, netlist_out, pages)
        if proc.returncode == 0 and netlist_out.is_file():
            netlist_data = json.loads(netlist_out.read_text(encoding="utf-8"))
            _write_json(netlist_out, netlist_data)
            artifacts["netlist"] = _artifact_entry(netlist_out)
            break
        if proc.returncode == 2 and "NOT SUPPORTED" in (proc.stderr or ""):
            if netlist_out.exists():
                netlist_out.unlink()
            refusals.append(f"[{fam}] {proc.stderr.strip()}")
            continue
        if netlist_out.exists():
            netlist_out.unlink()
        raise PrepareError(f"PDF vector extractor {script_name} failed (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()}")

    if netlist_data is not None:
        import_mode = "pdf_vector"
        missing_roles = ["native_schematic", "bom", "ipc"]
    else:
        reason = "; ".join(refusals) or "No supported PDF vector family matched"
        if strict_vector:
            raise PrepareError(reason)
        import_mode = "pdf_only_visual"
        missing_roles = ["native_schematic", "netlist", "bom", "ipc"]
        extra_diagnostics.append(diagnostic(
            "pdf_family_unsupported",
            reason,
            {"file": pdf_fp["path"], "pages": pages, "family": pdf_family},
            severity="unsupported",
        ))

    validation = _build_validation(board_id, import_mode, missing_roles, netlist_data, None, None, extra_diagnostics)
    validation_out = stage_dir / sidecar_name(board_id, "validation")
    _write_json(validation_out, validation)
    artifacts["validation"] = _artifact_entry(validation_out)

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "parser_version": PARSER_VERSION,
        "board_id": board_id,
        "import_mode": import_mode,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "design": design,
        "revision": revision,
        "assembly": assembly,
        "download_url": download_url or "",
        "source_package": {"kind": "pdf_only", "path": pdf_fp["path"], "sha256": pdf_fp["sha256"]},
        "consumed_inputs": consumed_inputs,
        "artifacts": artifacts,
        "missing_roles": missing_roles,
    }
    manifest_out = stage_dir / sidecar_name(board_id, "manifest")
    _write_json(manifest_out, manifest)
    return {"manifest": manifest, "validation": validation}


def _resolve_manifest_path(directory: Path, board_id: str | None) -> Path:
    directory = Path(directory)
    if not directory.is_dir():
        raise PrepareError(f"Directory not found: {directory}")
    if board_id is not None:
        validate_board_id(board_id)
        path = directory / sidecar_name(board_id, "manifest")
        if not path.is_file():
            raise PrepareError(f"Manifest not found: {path}")
        return path
    manifests = sorted(directory.glob("*.manifest.json"))
    if len(manifests) != 1:
        raise PrepareError(f"Expected one *.manifest.json in {directory}; found {len(manifests)}. Pass --board.")
    return manifests[0]


def _safe_artifact_path(directory: Path, filename: str) -> Path:
    p = member_path(filename)
    if len(p.parts) != 1:
        raise PrepareError(f"Flat sidecar filename cannot contain subdirectories: {filename}")
    return directory / p.parts[0]


def verify_directory(directory: Path, board_id: str | None = None) -> dict:
    directory = Path(directory)
    manifest_path = _resolve_manifest_path(directory, board_id)
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PrepareError(f"Unreadable manifest {manifest_path}: {exc}") from exc

    errors: list[str] = []
    partial_reasons: list[str] = []
    if not isinstance(manifest, dict):
        raise PrepareError("Manifest must be a JSON object")
    if manifest.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"Unsupported manifest schema_version: {manifest.get('schema_version')!r}")
    bid = manifest.get("board_id")
    if not isinstance(bid, str):
        errors.append("Manifest missing string board_id")
    else:
        try:
            validate_board_id(bid)
            if manifest_path.name != sidecar_name(bid, "manifest"):
                errors.append(f"Manifest filename {manifest_path.name} does not match board_id {bid}")
        except PrepareError as exc:
            errors.append(str(exc))

    import_mode = manifest.get("import_mode")
    if import_mode not in VALID_IMPORT_MODES:
        errors.append(f"Unsupported import_mode: {import_mode!r}")

    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, dict):
        errors.append("Manifest artifacts must be an object")
        artifacts = {}
    if "manifest" in artifacts:
        errors.append("Manifest must not recursively hash itself")
    for req in ("pdf", "validation"):
        if req not in artifacts:
            errors.append(f"Manifest missing required artifact role: {req}")

    missing_roles = manifest.get("missing_roles")
    if not isinstance(missing_roles, list) or any(not isinstance(r, str) for r in missing_roles):
        errors.append("Manifest missing_roles must be an array of strings")
        missing_roles = []
    for role in ("pdf", "netlist", "bom", "ipc"):
        if role in artifacts and role in missing_roles:
            errors.append(f"Role {role} is both present in artifacts and listed in missing_roles")

    resolved_paths: dict[str, Path] = {}
    for role, meta in artifacts.items():
        if not isinstance(meta, dict) or not isinstance(meta.get("filename"), str) or not isinstance(meta.get("sha256"), str):
            errors.append(f"Malformed artifact metadata for role {role}")
            continue
        try:
            art_path = _safe_artifact_path(directory, meta["filename"])
        except (ValueError, PrepareError) as exc:
            errors.append(str(exc))
            continue
        if isinstance(bid, str) and role in {"pdf", "netlist", "bom", "ipc", "validation"}:
            if meta["filename"] != sidecar_name(bid, role):
                errors.append(f"Artifact filename mismatch for {role}: {meta['filename']}")
        if not art_path.is_file():
            errors.append(f"Missing artifact file for {role}: {meta['filename']}")
            continue
        actual_sha = fingerprint(art_path)["sha256"]
        if actual_sha != meta["sha256"]:
            errors.append(f"SHA-256 mismatch for {role} ({meta['filename']}): expected {meta['sha256']}, got {actual_sha}")
        resolved_paths[role] = art_path

    if "pdf" in resolved_paths:
        try:
            _check_pdf_header(resolved_paths["pdf"])
        except PrepareError as exc:
            errors.append(str(exc))

    netlist_data = bom_data = ipc_data = None
    if "netlist" in resolved_paths:
        try:
            netlist_data = ev.load_netlist(resolved_paths["netlist"], "eda-json")
            if netlist_data.get("format") == "ipc-d-356":
                errors.append("Netlist artifact has format ipc-d-356 instead of a schematic netlist")
        except (ev.ParseError, ValueError, OSError) as exc:
            errors.append(f"Invalid netlist JSON: {exc}")
    elif import_mode in {"native_package", "pdf_vector"}:
        errors.append(f"Import mode {import_mode} requires a netlist artifact")

    if "bom" in resolved_paths:
        try:
            bom_data = ev.load_bom(resolved_paths["bom"])
        except (ev.ParseError, ValueError, OSError) as exc:
            errors.append(f"Invalid BOM JSON: {exc}")

    if "ipc" in resolved_paths:
        try:
            ipc_data = ev.load_netlist(resolved_paths["ipc"], "eda-json")
            if ipc_data.get("format") != "ipc-d-356":
                errors.append(f"IPC artifact has unexpected format: {ipc_data.get('format')}")
        except (ev.ParseError, ValueError, OSError) as exc:
            errors.append(f"Invalid IPC JSON: {exc}")

    stored_validation = None
    if "validation" in resolved_paths:
        try:
            stored_validation = json.loads(resolved_paths["validation"].read_text(encoding="utf-8"))
            check_envelope(stored_validation)
            if stored_validation.get("board_id") != bid:
                errors.append("validation.json board_id does not match manifest")
        except (ValueError, json.JSONDecodeError, OSError) as exc:
            errors.append(f"Invalid validation.json: {exc}")

    live_validation = None
    if not errors:
        live_validation = _build_validation(
            bid,
            import_mode,
            missing_roles,
            netlist_data,
            bom_data,
            ipc_data,
            stored_validation.get("diagnostics", []) if (stored_validation and import_mode == "pdf_only_visual") else [],
        )
        errors.extend(live_validation["blocking_issues"])
        partial_reasons.extend(live_validation["partial_reasons"])

    status = "fail" if errors else ("partial" if partial_reasons else "pass")
    return {
        "board_id": bid,
        "import_mode": import_mode,
        "manifest_path": str(manifest_path),
        "status": status,
        "errors": errors,
        "partial_reasons": sorted(set(partial_reasons)),
        "missing_roles": missing_roles,
        "artifacts": sorted(artifacts.keys()),
        "live_validation": live_validation,
    }


def promote_stage(stage_dir: Path, raw_dir: Path, *, board_id: str | None = None, allow_partial: bool = False) -> dict:
    stage_dir, raw_dir = Path(stage_dir), Path(raw_dir)
    ver = verify_directory(stage_dir, board_id)
    if ver["status"] == "fail":
        raise PrepareError(f"Refusing to promote failed package: {ver['errors']}")
    if ver["status"] == "partial" and not allow_partial:
        raise PrepareError(
            f"Package is partial ({ver['partial_reasons']}); re-run with --allow-partial to publish partial evidence."
        )
    bid = ver["board_id"]
    manifest_src = Path(ver["manifest_path"])
    manifest = json.loads(manifest_src.read_text(encoding="utf-8"))
    raw_dir.mkdir(parents=True, exist_ok=True)

    lock_path = raw_dir / f".eda_prepare.{bid}.lock"
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        os.close(fd)
    except FileExistsError as exc:
        raise PrepareError(f"Concurrent promotion lock already held for {bid}: {lock_path}") from exc

    temp_files: list[Path] = []
    committed_files: list[Path] = []
    try:
        non_manifest_names = [meta["filename"] for meta in manifest["artifacts"].values()]
        manifest_name = manifest_src.name
        all_names = non_manifest_names + [manifest_name]

        existing = [name for name in all_names if (raw_dir / name).exists()]
        if existing:
            raise PrepareError(f"Refusing to overwrite existing RAW/ files for {bid}: {existing}")

        staged_pairs: list[tuple[Path, Path]] = []
        for name in all_names:
            src = stage_dir / name
            tmp = raw_dir / f".tmp.{bid}.{os.getpid()}.{name}"
            with src.open("rb") as fin, tmp.open("wb") as fout:
                shutil.copyfileobj(fin, fout, length=1024 * 1024)
                fout.flush()
                os.fsync(fout.fileno())
            temp_files.append(tmp)
            staged_pairs.append((tmp, raw_dir / name))

        # Re-check collisions right before atomic commit; manifest is committed LAST.
        existing = [dest.name for _, dest in staged_pairs if dest.exists()]
        if existing:
            raise PrepareError(f"Refusing to overwrite existing RAW/ files for {bid}: {existing}")

        for tmp, dest in staged_pairs:
            os.replace(tmp, dest)
            temp_files.remove(tmp)
            committed_files.append(dest)

        post_ver = verify_directory(raw_dir, bid)
        if post_ver["status"] == "fail":
            raise PrepareError(f"Post-promotion verification failed: {post_ver['errors']}")
        return {
            "board_id": bid,
            "raw_dir": str(raw_dir.resolve()),
            "status": post_ver["status"],
            "published_files": [p.name for p in committed_files],
        }
    except Exception:
        for tmp in list(temp_files):
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


def query_retained(
    raw_dir: Path,
    board_id: str,
    *,
    component: str | None = None,
    net: str | None = None,
    compare_ipc: bool = False,
) -> dict:
    raw_dir = Path(raw_dir)
    ver = verify_directory(raw_dir, board_id)
    if ver["status"] == "fail":
        raise PrepareError(f"Retained package failed integrity verification: {ver['errors']}")
    manifest = json.loads(Path(ver["manifest_path"]).read_text(encoding="utf-8"))
    artifacts = manifest["artifacts"]

    netlist = ev.load_netlist(raw_dir / artifacts["netlist"]["filename"], "eda-json") if "netlist" in artifacts else None
    bom = ev.load_bom(raw_dir / artifacts["bom"]["filename"]) if "bom" in artifacts else None
    ipc = ev.load_netlist(raw_dir / artifacts["ipc"]["filename"], "eda-json") if "ipc" in artifacts else None

    out: dict = {
        "board_id": manifest["board_id"],
        "import_mode": manifest["import_mode"],
        "design": manifest.get("design", "unknown"),
        "revision": manifest.get("revision", "unknown"),
        "assembly": manifest.get("assembly", "unknown"),
        "verification_status": ver["status"],
        "missing_roles": manifest["missing_roles"],
        "pdf": str((raw_dir / artifacts["pdf"]["filename"]).resolve()),
    }
    if component is not None:
        if netlist is None:
            raise PrepareError(f"Cannot query component {component}: no netlist retained for {board_id} ({manifest['import_mode']})")
        out["component"] = ev.query_component(netlist, component, bom)
    if net is not None:
        if netlist is None:
            raise PrepareError(f"Cannot query net {net}: no netlist retained for {board_id} ({manifest['import_mode']})")
        out["net"] = ev.query_net(netlist, net)
    if compare_ipc:
        if netlist is None or ipc is None:
            raise PrepareError(f"Cannot compare IPC for {board_id}: requires both retained netlist and IPC JSON")
        out["ipc_comparison"] = ev.compare(ipc, netlist)
    if component is None and net is None and not compare_ipc:
        out["artifacts"] = manifest["artifacts"]
        out["validation"] = ver["live_validation"]
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--indent", type=int, default=2)
    sub = parser.add_subparsers(dest="command", required=True)

    p_ing = sub.add_parser("ingest", help="Stage flat sidecar PDF + JSON from a design package or standalone PDF")
    src_grp = p_ing.add_mutually_exclusive_group(required=True)
    src_grp.add_argument("--package", type=Path, help="Track A: design ZIP archive or extracted directory")
    src_grp.add_argument("--pdf-only", type=Path, help="Track B: standalone schematic PDF")
    p_ing.add_argument("--board", required=True, help="Flat sidecar board stem (e.g. MCU178E2_001)")
    p_ing.add_argument("--stage", required=True, type=Path, help="Empty or new staging directory")
    p_ing.add_argument("--pdf-entry", help="Track A: explicit PDF path inside package")
    p_ing.add_argument("--design-entry", help="Track A: explicit .PrjPcb/.DSN/.SchDoc path inside package")
    p_ing.add_argument("--bom-entry", help="Track A: explicit BOM .xlsx/.csv path inside package")
    p_ing.add_argument("--ipc-entry", help="Track A: explicit .ipc path inside package")
    p_ing.add_argument("--bom-sheet", help="Track A: BOM worksheet name")
    p_ing.add_argument("--bom-columns", type=Path, help="Track A: JSON file mapping canonical BOM columns")
    p_ing.add_argument("--allow-missing-design", action="store_true", help="Track A: allow package without native schematic")
    p_ing.add_argument("--pages", default="auto", help="Track B: page range A-B or 'auto' (default: auto)")
    p_ing.add_argument("--pdf-family", choices=("auto", "altium", "orcad"), default="auto",
                       help="Track B: PDF vector extractor family (default: auto)")
    p_ing.add_argument("--strict-vector", action="store_true", help="Track B: fail instead of falling back to pdf_only_visual")
    p_ing.add_argument("--design", default="unknown")
    p_ing.add_argument("--revision", default="unknown")
    p_ing.add_argument("--assembly", default="unknown")
    p_ing.add_argument("--download-url", default="")

    p_ver = sub.add_parser("verify", help="Verify flat sidecar hashes, schemas, and connectivity consistency")
    p_ver.add_argument("directory", type=Path, help="Staging or RAW/ directory")
    p_ver.add_argument("--board", help="Board stem (required when directory has multiple manifests)")
    p_ver.add_argument("--allow-partial", action="store_true", help="Exit 0 for valid partial packages (never for fail)")

    p_pro = sub.add_parser("promote", help="Atomically publish verified flat sidecars into RAW/ without overwriting")
    p_pro.add_argument("stage", type=Path, help="Verified staging directory")
    p_pro.add_argument("--raw-dir", required=True, type=Path, help="Destination RAW/ directory")
    p_pro.add_argument("--board", help="Board stem (auto-detected if staging contains one manifest)")
    p_pro.add_argument("--allow-partial", action="store_true", help="Explicitly permit publishing partial evidence")

    p_qry = sub.add_parser("query", help="Query retained flat sidecars in RAW/ without original design packages")
    p_qry.add_argument("raw_dir", type=Path, help="RAW/ directory containing published sidecars")
    p_qry.add_argument("--board", required=True, help="Board stem to query")
    p_qry.add_argument("--component", help="Query component refdes (with BOM if retained)")
    p_qry.add_argument("--net", help="Query net name or alias")
    p_qry.add_argument("--compare-ipc", action="store_true", help="Compare retained IPC against retained netlist")

    try:
        args = parser.parse_args(argv)
        if args.command == "ingest":
            if args.package is not None:
                columns = json.loads(args.bom_columns.read_text(encoding="utf-8")) if args.bom_columns else None
                res = ingest_package(
                    args.package,
                    args.board,
                    args.stage,
                    pdf_entry=args.pdf_entry,
                    design_entry=args.design_entry,
                    bom_entry=args.bom_entry,
                    ipc_entry=args.ipc_entry,
                    bom_sheet=args.bom_sheet,
                    bom_columns=columns,
                    allow_missing_design=args.allow_missing_design,
                    design=args.design,
                    revision=args.revision,
                    assembly=args.assembly,
                    download_url=args.download_url,
                )
            else:
                res = ingest_pdf_only(
                    args.pdf_only,
                    args.board,
                    args.stage,
                    pages=args.pages,
                    pdf_family=args.pdf_family,
                    strict_vector=args.strict_vector,
                    design=args.design,
                    revision=args.revision,
                    assembly=args.assembly,
                    download_url=args.download_url,
                )
            print(json.dumps(res, indent=args.indent, ensure_ascii=False, sort_keys=True))
            return 0
        if args.command == "verify":
            res = verify_directory(args.directory, args.board)
            print(json.dumps(res, indent=args.indent, ensure_ascii=False, sort_keys=True))
            if res["status"] == "pass" or (args.allow_partial and res["status"] == "partial"):
                return 0
            return 1
        if args.command == "promote":
            res = promote_stage(args.stage, args.raw_dir, board_id=args.board, allow_partial=args.allow_partial)
            print(json.dumps(res, indent=args.indent, ensure_ascii=False, sort_keys=True))
            return 0
        if args.command == "query":
            res = query_retained(
                args.raw_dir,
                args.board,
                component=args.component,
                net=args.net,
                compare_ipc=args.compare_ipc,
            )
            print(json.dumps(res, indent=args.indent, ensure_ascii=False, sort_keys=True))
            return 0
    except (PrepareError, ev.ParseError, nl_export.ExportError, ValueError, OSError, zipfile.BadZipFile) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
