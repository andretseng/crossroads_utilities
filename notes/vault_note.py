#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""vault_note.py EN.md --title T --tags a,b [--source S] [--root DIR ...] [--name FILE] [--dry-run] : turn an English
Application Report into a vault-format Traditional Chinese (Taiwan) note under /tmp/pi_notes/ (2026-12-04).

Steps, all deterministic except the translation call:
1. translate_zh_tw.py EN -> ZH (the local model translates; code, numbers, identifiers and quotes are masked);
2. translate_zh_tw.py --check EN ZH: numbers, code, quotes, [inferenced] tags and heading count must survive;
3. tw_wording.convert: mainland wording -> Taiwan wording outside code;
4. frontmatter from the arguments: title, date (today), tags, source;
5. note_check.py: frontmatter present, every [[wikilink]] resolves in the vault, every cite resolves under --root.
The note is written to /tmp/pi_notes/NAME only when every check passes; otherwise nothing is written there and the
problems are printed (exit 3). The English report is kept next to it as NAME with .en.md, the evidence the note came from.
A person moves the note into the vault; this tool never writes the vault.
"""
from __future__ import annotations

import argparse
import datetime
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import tw_wording  # noqa: E402

OUT_DIR = Path("/tmp/pi_notes")
VAULT = Path.home() / "llm-wiki"
BAD_NAME = re.compile(r'[\\/:*?"<>|]')


def frontmatter(title: str, tags: list[str], source: str | None, day: str) -> str:
    lines = ["---", f"title: {title}", f"date: {day}", "tags: [" + ", ".join(tags) + "]"]
    if source:
        lines.append(f"source: {source}")
    return "\n".join(lines + ["---", ""]) + "\n"


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=3600)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("english")
    p.add_argument("--title", required=True)
    p.add_argument("--tags", required=True, help="comma-separated, at least one")
    p.add_argument("--source", help="where the facts came from, e.g. the project path and build")
    p.add_argument("--root", action="append", default=[], help="folder that cited file paths are relative to (the project)")
    p.add_argument("--name", help="file name; default: the title + .md")
    p.add_argument("--dry-run", action="store_true", help="no model call: translation step only normalises wording (tests)")
    a = p.parse_args(argv)

    en = Path(a.english)
    text = en.read_text(encoding="utf-8") if en.is_file() else None
    if text is None:
        print(f"vault_note: {en} does not exist", file=sys.stderr); return 2
    if text.lstrip().startswith("---"):
        print("vault_note: the English report already has a frontmatter block; give the report body only", file=sys.stderr); return 2
    tags = [t.strip() for t in a.tags.split(",") if t.strip()]
    if not tags:
        print("vault_note: --tags needs at least one tag", file=sys.stderr); return 2
    missing = [r for r in a.root if not Path(r).is_dir()]
    if missing:
        print(f"vault_note: --root {', '.join(missing)} is not a folder; cites could not be checked against it", file=sys.stderr); return 2
    name = a.name or f"{a.title}.md"
    if BAD_NAME.search(name) or not name.endswith(".md"):
        print(f"vault_note: file name {name!r} must end in .md and contain no / \\ : * ? \" < > |", file=sys.stderr); return 2

    work = Path(tempfile.mkdtemp(prefix="vault_note_", dir="/tmp"))
    zh = work / "zh.md"
    cmd = [sys.executable, str(HERE / "translate_zh_tw.py"), str(en), "--out", str(zh)] + (["--dry-run"] if a.dry_run else [])
    r = run(cmd)
    if r.returncode != 0 or not zh.is_file():
        print(f"vault_note: translation failed (exit {r.returncode}): {(r.stderr or r.stdout)[-600:]}", file=sys.stderr); return 3
    r = run([sys.executable, str(HERE / "translate_zh_tw.py"), "--check", str(en), str(zh)])
    if r.returncode != 0:
        print("vault_note: the translation lost or changed protected content; no note written:\n" + (r.stdout + r.stderr)[-1500:], file=sys.stderr)
        return 3

    body = tw_wording.convert(zh.read_text(encoding="utf-8"))
    draft = work / name
    draft.write_text(frontmatter(a.title, tags, a.source, datetime.date.today().isoformat()) + body, encoding="utf-8")
    check = [sys.executable, str(HERE / "note_check.py"), str(draft), "--vault", str(VAULT)]
    for root in a.root:
        check += ["--root", root]
    r = run(check)
    findings = [l for l in r.stdout.splitlines() if l.strip()]
    errors = [l for l in findings if not l.startswith("wording")]
    if r.returncode not in (0, 1) or errors:
        print("vault_note: the note fails the vault checks; no note written:\n" + "\n".join(errors or [r.stderr[-600:]]), file=sys.stderr)
        print(f"(draft kept for reading: {draft})", file=sys.stderr)
        return 3

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / name
    (OUT_DIR / (name[:-3] + ".en.md")).write_text(text, encoding="utf-8")
    draft.replace(out) if draft.stat().st_dev == OUT_DIR.stat().st_dev else out.write_text(draft.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"note written: {out}")
    print(f"English source kept: {OUT_DIR / (name[:-3] + '.en.md')}")
    for w in findings:
        if w.startswith("wording"):
            print("warning: " + w)
    print("A person moves the note into the vault folder it belongs to.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
