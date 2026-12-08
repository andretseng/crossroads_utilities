#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""tisci_clock_selects.py DIR [DIR ...] [--source NAME ...] : which clock parents the software of a TI Sitara / AM27x project selects through TISCI, and each one's root reference.

Why (AM275x v2r3 2026-11-26): the model saw `txHclkExpected = 24576000` and concluded the demo uses the 24.576 MHz oscillator; the generated code selects the McASP AUXCLK parent from MAIN PLL4.
  1. every .c / .h file under the directories (generated SysConfig output and sources; comments removed) is searched for clock parent constants `TISCI_DEV_..._PARENT_<name>`
  2. each use is a fact: device, the selected parent, the file and line, and the requested frequency when the same initializer gives one
  3. root reference: a parent from a MAIN PLL (`..._MAIN_<n>_...`) is traced with SysConfig's AM275x clock tree to the PLL's reference selector and that selector's reset value; it is the reset
     default unless a selection of that selector is found in the same files
  4. --source NAME (for example HFOSC1 LFOSC0): says for each whether any selected parent or selector write names it, listing how many files were searched
Constants in a header that only DEFINES the names (tisci_clocks.h) are not uses. It cannot see selections made inside prebuilt libraries or by ROM. Every result is a ledger fact. Standard library only."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

for p in (Path.home() / "utilities/ledger", Path.home() / "utilities/firmware"):
    sys.path.insert(0, str(p))
import ledger  # noqa: E402
import syscfg_clocktree  # noqa: E402

USE = re.compile(r"\bTISCI_DEV_(\w+?)_PARENT_(\w+)")
SKIP_NAMES = re.compile(r"^tisci_|^cslr_|^sdlr_")


def uncomment(text: str) -> str:
    return re.sub(r"/\*.*?\*/|//[^\n]*", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)


def scan(dirs: list[Path]):
    uses, files = [], 0
    for d in dirs:
        for f in sorted(d.rglob("*.[ch]")) if d.is_dir() else [d]:
            if SKIP_NAMES.match(f.name):
                continue
            try:
                text = uncomment(f.read_text(errors="replace"))
            except OSError:
                continue
            files += 1
            lines = text.split("\n")
            for i, line in enumerate(lines):
                if line.lstrip().startswith("#define"):
                    continue
                for m in USE.finditer(line):
                    block = "\n".join(lines[max(0, i - 8):i + 1])
                    block = block[block.rfind("{") + 1:]                       # the initializer this line belongs to
                    freq = re.findall(r"\.freq\s*=\s*(\d+)", block)
                    uses.append({"file": str(f), "line": i + 1, "device": m.group(1), "parent": m.group(2), "freq": int(freq[-1]) if freq else None})
    return uses, files


def root_of(parent: str, tree, selected: set) -> str:
    m = re.search(r"(?:HSDIV\w*?|PLL\w*?)_MAIN_(\d+)_", parent, re.I)
    if not m:
        return ""
    n = m.group(1)
    mux = f"MAIN_PLL{n}_HFOSC_SEL"
    if not tree or mux not in tree.ips:
        return f"MAIN PLL{n}; SysConfig's tree has no reference selector for it"
    resets = {}
    for pin in (p["name"] for p in tree.ips[mux].get("inPins", [])):
        s = tree.select(mux, pin)
        sig = next((x[2] for src, outs in tree.out.items() for x in outs if x[0] == mux and x[1] == pin), pin)
        if s:
            resets[pin] = (sig, s)
    default = next((sig for sig, s in resets.values() if str(s[3]) == str(s[2])), "unknown")
    changed = [x for x in selected if mux.replace("MAIN_", "").split("_")[0] in x]
    return (f"MAIN PLL{n}, whose reference is chosen by {mux}: at reset {default}" + (f"; the files also select {', '.join(sorted(changed))}" if changed else "; none of these files selects it"))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="tisci_clock_selects.py")
    p.add_argument("dirs", nargs="+"); p.add_argument("--source", action="append", default=[]); p.add_argument("--device", default="AM275x"); p.add_argument("--json", action="store_true")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    argv_rec = sys.argv[1:] if argv is None else list(argv)
    me = str(Path(__file__).resolve())
    dirs = [Path(d).expanduser().resolve() for d in a.dirs]
    missing = [str(d) for d in dirs if not d.exists()]
    if missing:
        print(f"tisci_clock_selects: no such path: {', '.join(missing)}", file=sys.stderr); return 2
    uses, files = scan(dirs)
    data = syscfg_clocktree.data_file(a.device)
    tree = syscfg_clocktree.Tree(json.loads(data.read_text())) if data else None
    selected = {u["parent"] for u in uses}
    rows, seen = [], set()
    for u in uses:
        k = (u["file"], u["device"], u["parent"])
        if k in seen:
            continue
        seen.add(k)
        root = root_of(u["parent"], tree, selected)
        hz = f", requested {u['freq']} Hz" if u["freq"] else ""
        text = f"{u['device']} selects clock parent {u['parent']}{hz} ({'/'.join(Path(u['file']).parts[-3:])}:{u['line']})" + (f"; root: {root}" if root else "")
        u["text"] = text
        u["fact"] = ledger.record_fact("tisci_clock_selects", argv_rec, "derived", u["file"], u["line"], u["line"], f"{u['device']} clock parent", u["parent"], text=text, name=f"{u['device']} clock parent", tool_path=me)
        rows.append(u)
    verdicts = []
    scope = ", ".join("/".join(d.parts[-3:]) for d in dirs)
    for s in a.source:
        hit = sorted({f"{u['device']}->{u['parent']}" for u in uses if s.upper() in u["parent"].upper()})
        text = (f"{s}: selected as a clock parent by {'; '.join(hit)} ({files} files under {scope})" if hit
                else f"{s}: none of the {len(rows)} clock parent selections in {files} files under {scope} names it (selections inside prebuilt libraries or ROM are not seen)")
        fid = ledger.record_fact("tisci_clock_selects", argv_rec, "derived", str(dirs[0]), 1, 1, f"software selection of {s} in {scope}", "selected" if hit else "not selected", text=text, name=f"selection of {s}", tool_path=me)
        verdicts.append({"source": s, "selected_by": hit, "text": text, "fact": fid})
    if a.json:
        print(json.dumps({"files": files, "selections": rows, "sources": verdicts}, indent=1)); return 0
    for r in rows:
        print(f"{('[' + r['fact'] + '] ') if r['fact'] else ''}{r['text']}")
    for v in verdicts:
        print(f"{('[' + v['fact'] + '] ') if v['fact'] else ''}{v['text']}")
    if not rows and not verdicts:
        print(f"tisci_clock_selects: no clock parent selection in {files} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
