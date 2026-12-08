#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""find_name.py PROJECT NAME [NAME ...] [--also DIR ...]: where a name appears in the project's C/C++ files (a locator, not evidence).
Prints `file:line  code` with comments removed (a comment is never evidence), and no fact id: the lines may sit in a branch this build does not compile.
Open the places with firmware_facts.py PROJECT --build B file:line to get compiled facts. Replaces `grep -n NAME file.c` (v2r24: grep showed
the comment `// Half-bit time` to the explorer). Searches the project folder (build output folders skipped) and --also folders (e.g. an SDK folder). Standard library only."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import facts_log  # noqa: E402

SUFFIX = {".c", ".h", ".cc", ".cpp", ".hpp", ".cxx", ".hh"}
SKIP = {"Debug", "Release", "Release_TIMER", ".git", "node_modules", "__pycache__"}
MAX_HITS = 80
TIME_LIMIT = 60            # one search of ~/ti took 806 s and the run waited for it (softuart v2r23 2026-11-27)


def files(root: Path, names: list[str]):
    """The C/C++ files under root that contain one of the names: grep picks them, so large SDK folders are not read file by file."""
    cmd = ["grep", "-rliIF"] + [f"--include=*{x}" for x in sorted(SUFFIX | {x.upper() for x in SUFFIX})] + [f"--exclude-dir={d}" for d in sorted(SKIP)]
    for name in names:
        cmd += ["-e", name]
    found = subprocess.run(cmd + [str(root)], capture_output=True, text=True, errors="replace", timeout=TIME_LIMIT)
    for p in sorted(Path(x) for x in found.stdout.splitlines()):
        if p.is_file():
            yield p


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    also: list[Path] = []
    if "--also" in a:
        i = a.index("--also")
        also = [Path(x).expanduser() for x in a[i + 1:]]
        a = a[:i]
    if len(a) < 2:
        print(__doc__.splitlines()[0], file=sys.stderr)
        return 2
    for x in also:                                           # a wrong SDK folder name gave silent "no hits"
        if not x.exists():
            print(f"find_name: --also folder does not exist: {x}", file=sys.stderr)
            return 2
    project, names = Path(a[0]).expanduser().resolve(), a[1:]
    if not project.exists():
        print(f"find_name: project path does not exist: {project}", file=sys.stderr)
        return 2
    pat = re.compile(r"(?<![A-Za-z0-9_])(?:" + "|".join(re.escape(n) for n in names) + r")(?![A-Za-z0-9_])", re.I)
    from linked_resources import linked_resources
    if any(x.resolve() in ((Path.home() / "ti").resolve(), Path.home().resolve(), Path("/")) for x in also):
        print("find_name: --also takes ONE SDK or source folder, for example ~/ti/<the SDK this build uses> (project_facts.py PROJECT shows it); all of ~/ti is too large", file=sys.stderr)
        return 2
    roots = [project] + also + [Path(x["real_path"]) for x in linked_resources(project) if x["exists"]]
    matches = []
    seen_files = set()
    for root in roots:
        candidates = [root] if root.is_file() and root.suffix.lower() in SUFFIX else files(root.resolve(), names) if root.is_dir() else []
        try:
            candidates = list(candidates)
        except subprocess.TimeoutExpired:
            print(f"find_name: {root} is too large to search in {TIME_LIMIT} s; give a smaller folder with --also", file=sys.stderr)
            return 3
        for p in candidates:
            if p in seen_files: continue
            seen_files.add(p)
            try:
                rows = p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for n, (code, _comment) in enumerate(facts_log.split_comments(rows), 1):
                if any(len(name) < 3 and name.lower() in code.lower() for name in names) or pat.search(code):
                    matches.append((str(p), n, code.strip()[:160]))
    grouped = {}
    for path, number, code in matches:
        grouped.setdefault(path, []).append((number, code))
    paths = list(grouped)
    linked_c = {str(Path(x["real_path"]).resolve()) for x in linked_resources(project) if x["exists"] and Path(x["real_path"]).suffix.lower() == ".c"}
    paths.sort(key=lambda path: (0 if any(term.lower() in Path(path).name.lower() for term in names) else 1,
                                0 if path in linked_c else 1, path))
    ordered = []
    max_depth = max((len(grouped[path]) for path in paths), default=0)
    for i in range(max_depth):
        ordered.extend((path, *grouped[path][i]) for path in paths if i < len(grouped[path]))
    for path, number, code in ordered[:MAX_HITS]:
        print(f"{path}:{number}  {code}")
    if len(matches) > MAX_HITS:
        print(f"... {len(matches) - MAX_HITS} more: give a more specific name")
    if not matches:
        print(f"{', '.join(names)}: not in any C/C++ file of {project} (comments are not searched)")
    print("(a locator, not evidence: the line may be in a branch this build does not compile; open it with firmware_facts.py PROJECT --build B FILE:LINE)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
