"""Build the register indexes that the family tests read, into a temporary folder, from the TRM PDF and the SDK header
(2026-12-07: the tests read indexes an earlier session had left in /tmp/utilities_codex; a reboot wiped /tmp and 9 tests
errored). Building one index takes about 4 s. The PDF folder is TRM_PDF_DIR (default ~/llm-wiki/RAW); a missing PDF or
SDK header makes the caller skip with the path it looked for, never pass silently. Standard library only."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

INDEX = Path(__file__).resolve().parents[1] / "notes/register_index.py"
PDF_DIR = Path(os.environ.get("TRM_PDF_DIR", Path.home() / "llm-wiki/RAW"))


def build(pdf_name: str, headers: dict[str, Path], datasheets: dict[str, str] | None = None) -> tuple[tempfile.TemporaryDirectory, Path]:
    """One index per device: <tmp>/<device>/<doc>.jsonl. `datasheets` names the device datasheet PDF (in PDF_DIR) for TRM
    layouts that need it (MSPM0 L series). Returns the TemporaryDirectory (keep it alive) and its path."""
    datasheets = datasheets or {}
    pdf = PDF_DIR / pdf_name
    needed = [pdf, *headers.values(), *(PDF_DIR / d for d in datasheets.values())]
    missing = [str(p) for p in needed if not p.exists()]
    if missing:
        raise unittest.SkipTest("register index not built, missing: " + ", ".join(missing))
    tmp = tempfile.TemporaryDirectory(prefix="trm_index_")
    root = Path(tmp.name)
    try:
        for device, header in headers.items():
            cmd = [sys.executable, str(INDEX), "build", str(pdf), "--out", str(root / device), "--sdk-header", str(header)]
            if device in datasheets:
                cmd += ["--datasheet", str(PDF_DIR / datasheets[device])]
            p = subprocess.run(cmd, capture_output=True, text=True)
            if p.returncode:
                raise RuntimeError(f"register_index build failed for {device} (exit {p.returncode}): {p.stdout[-400:]}{p.stderr[-400:]}")
    except BaseException:
        tmp.cleanup()
        raise
    return tmp, root
