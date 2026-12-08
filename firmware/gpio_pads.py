#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""gpio_pads.py PROJECT --build B [--source FILE] [--json] : the pads this build's code names or muxes: pad, pin mux, function and timer channel (MSPM0 and AM13E).

Why (softuart and DShot runs 2026-11-25/26, user 2026-11-26): firmware sets a pin in C, not in SysConfig (`#define IOTIM_GPIO_PIN DL_GPIO_PIN_28`). Facts then held GPIOA and the mask
0x10000000, no fact held the name PA28, the claim was refused, and the answer lost the pad. This tool takes it from the compiler and the vendor headers:
  1. `-E -dD` of the build's sources: every macro definition this build really takes (#if branches resolved), with file:line
  2. a project macro is followed through its aliases to a vendor name:
       MSPM0  DL_GPIO_PIN_n with its X_PORT = GPIO<L> ; IOMUX_PINCMn / IOMUX_PINCMn_PF_<function> (pad from the header's IOMUX_PINCMn_PF_GPIO<L>_DIO<k>)
       AM13E  IOMUX_PINCM_P<L><n> ; IOMUX_P<L><n>_<function> (the pad is in the vendor name)
  3. AM13E code that writes `IOMUX->...PINCM[index] = value`: the compiler gives index and value, the header hw_pinmap.h gives the pad of the index (its IOMUX_PINCM_P.. enum) and the
     function names whose number is value & IOMUX_PINCM_PF_MASK
Other families are not supported (it says so). Pins set up only in SysConfig: pin_facts.py. `symbol_uses.py` shows where a macro is used. Every pad is a ledger fact. Standard library only."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

U = Path.home() / "utilities"
sys.path.insert(0, str(U / "firmware"))
sys.path.insert(0, str(U / "ledger"))
import c_facts  # noqa: E402
import config_calls  # noqa: E402
import call_chain  # noqa: E402
import ledger  # noqa: E402
import project_facts  # noqa: E402

LINEMARK = re.compile(r'^#(?:line)?\s+(\d+)\s+"((?:[^"\\]|\\.)*)"')
DEFINE = re.compile(r"^#define\s+([A-Za-z_]\w*)\s+(.+?)\s*$")
UNDEF = re.compile(r"^#undef\s+([A-Za-z_]\w*)")
FINAL = re.compile(r"^(?:DL_GPIO_PIN_(?P<bit>\d+)|GPIO(?P<port>[A-C])|IOMUX_PINCM(?P<cm>\d+)(?:_PF_(?P<cmfn>\w+))?"
                   r"|IOMUX_PINCM_P(?P<ap>[A-C])(?P<an>\d+)|IOMUX_P(?P<fp>[A-C])(?P<fn>\d+)_(?P<ff>[A-Z]\w*))$")
ENUM_PAD = re.compile(r"\bIOMUX_PINCM_P([A-C])(\d+)\s*=\s*(\d+)")
PF_MASK = 0x3F


def definitions(text: str) -> dict:
    """{name: (value, file, line)} of the macros alive at the end of a `-E -dD` output."""
    out, file, line = {}, "", 0
    for l in text.splitlines():
        m = LINEMARK.match(l)
        if m:
            line, file = int(m.group(1)), m.group(2)
            continue
        d = DEFINE.match(l)
        if d:
            out[d.group(1)] = (d.group(2), file, line)
        else:
            u = UNDEF.match(l)
            if u:
                out.pop(u.group(1), None)
        line += 1
    return out


def follow(name: str, defs: dict):
    """The DriverLib / IOMUX name a project macro stands for, or None (parentheses and aliases only: no arithmetic)."""
    seen = set()
    while name not in seen:
        seen.add(name)
        if FINAL.match(name):
            return name
        if name not in defs:
            return None
        v = defs[name][0].strip()
        while v.startswith("(") and v.endswith(")"):
            v = v[1:-1].strip()
        if not re.fullmatch(r"[A-Za-z_]\w*", v):
            return None
        name = v
    return None


def pads(defs: dict) -> list[dict]:
    dio = {}                                                      # PINCM number -> pad, from the vendor header's own macro names
    for n in defs:
        m = re.fullmatch(r"IOMUX_PINCM(\d+)_PF_GPIO([A-C])_DIO(\d+)", n)
        if m:
            dio[int(m.group(1))] = f"P{m.group(2)}{int(m.group(3))}"
    own = {n: follow(n, defs) for n, (v, f, _) in defs.items() if not n.startswith(("IOMUX_", "DL_", "GPIO", "__")) and "/source/ti/" not in f}
    own = {n: t for n, t in own.items() if t}
    out: dict[str, dict] = {}

    def entry(pad):
        return out.setdefault(pad, {"pad": pad, "pincm": None, "functions": [], "macros": [], "problems": []})

    def add(e, name):
        _, f, line = defs[name]
        rec = {"name": name, "value": own[name], "file": f, "line": line}
        if rec not in e["macros"]:
            e["macros"].append(rec)
    def function(e, name):
        if name and not re.fullmatch(r"(?:GPIO[A-C]_DIO\d+|GPIO\d+)", name) and name not in e["functions"]:
            e["functions"].append(name)
    for n, t in own.items():
        m = FINAL.match(t)
        if m["cm"]:                                               # MSPM0: IOMUX_PINCMn or a pin function of it
            k = int(m["cm"])
            if k not in dio:
                continue
            e = entry(dio[k])
            e["pincm"] = k
            add(e, n)
            function(e, m["cmfn"])
        elif m["ap"]:                                             # AM13E: the pad is part of the vendor name
            e = entry(f"P{m['ap']}{int(m['an'])}")
            add(e, n)
        elif m["fp"]:
            e = entry(f"P{m['fp']}{int(m['fn'])}")
            add(e, n)
            function(e, m["ff"])
        elif m["bit"] is not None:                                # a pin mask: its port is the sibling macro X_PORT of X_PIN
            port = own.get(re.sub(r"_PIN$", "_PORT", n)) if n.endswith("_PIN") else None
            if port and re.fullmatch(r"GPIO[A-C]", port):
                e = entry(f"P{port[4]}{int(m['bit'])}")
                add(e, re.sub(r"_PIN$", "_PORT", n))
                add(e, n)
    for e in out.values():
        for rec in e["macros"]:
            m = FINAL.match(rec["value"])
            if m["cm"] and dio.get(int(m["cm"])) != e["pad"]:
                e["problems"].append(f"{rec['name']} is a pin mux of {dio.get(int(m['cm']))}, not of {e['pad']}")
    return sorted(out.values(), key=lambda e: (e["pad"][1], int(e["pad"][2:])))


def pinmux_writes(writes: list[dict], pinmap: str, defs: dict) -> list[dict]:
    """AM13E: compiled writes `IOMUX->..PINCM[index] = value` (from config_calls) -> one entry per pad with the functions its values select."""
    by_index = {int(k): f"P{l}{int(n)}" for l, n, k in ENUM_PAD.findall(pinmap)}
    out: dict[str, dict] = {}
    for w in writes:
        k = w.get("index_value")                              # config_calls gives the target without the index, and the index evaluated by the compiler
        if not re.search(r"IOMUX\b.*\bPINCM\b", w.get("target") or "") or k is None or int(k) not in by_index:
            continue
        pad = by_index[int(k)]
        e = out.setdefault(pad, {"pad": pad, "pincm": int(k), "functions": [], "macros": [], "problems": [], "writes": []})
        v = w.get("value_int")
        names = []
        if v is not None:
            pf = v & PF_MASK
            for n, (val, _, _) in defs.items():
                d = re.fullmatch(rf"IOMUX_{pad}_([A-Z]\w*)", n)
                if d and re.fullmatch(rf"\(*\s*{pf}[Uu]?\s*\)*", val):
                    names.append(d.group(1))
        e["writes"].append({"file": w.get("file"), "line": w.get("line"), "value": w.get("value"), "value_int": v, "selects": sorted(names)})
    return list(out.values())


def sentence(e: dict) -> str:
    fn = "; ".join(re.sub(r"_(?=[A-Z0-9]+$)", " ", f) for f in e["functions"])
    mux = f", IOMUX_PINCM{e['pincm']}" if e["pincm"] else ""
    if e["pincm"] and not e["macros"]:
        mux = f", PINCM index {e['pincm']}"
    text = f"pad {e['pad']} (GPIO{e['pad'][1]} bit {e['pad'][2:]}{mux})" + (f", muxed to {fn}" if fn else "")
    if e["macros"]:
        text += ": named by " + ", ".join(f"{m['name']} = {m['value']}" for m in e["macros"])
    for w in e.get("writes", []):
        what = f" selects {' / '.join(w['selects'])}" if w["selects"] else ""
        text += f"; {Path(w['file']).name}:{w['line']} writes PINCM = {w['value']}" + (f" (0x{w['value_int']:x})" if w["value_int"] is not None else "") + what
    return text


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="gpio_pads.py")
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("--source", action="append", default=[]); p.add_argument("--json", action="store_true")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    argv_rec = sys.argv[1:] if argv is None else list(argv)
    me = str(Path(__file__).resolve())
    project = Path(a.project).expanduser().resolve()
    try:
        builddir, _ = c_facts.resolve_build(project_facts, project, a.build)
    except Exception as e:
        print(f"gpio_pads: {e}", file=sys.stderr); return 2
    sources = [s for s in call_chain.build_sources(project, builddir) if s.suffix == ".c" and (not a.source or s.name in {Path(x).name for x in a.source})]
    if not sources:
        print("gpio_pads: no .c sources found for this build (never built, or --source names none of them)", file=sys.stderr); return 2
    found: dict[str, dict] = {}
    errors = []
    for src in sources:
        try:
            rel = src.relative_to(project).as_posix()
        except ValueError:
            rel = src.name
        try:
            compiler, flags = project_facts.compile_command(project, a.build, source=rel)
            flags = [f for f in flags if f not in ("-c",)]
            r = subprocess.run([compiler, *flags, "-E", "-dD", str(src)], cwd=str(builddir), capture_output=True, text=True, errors="replace", timeout=120)
            if r.returncode != 0:
                raise RuntimeError(r.stderr.strip().splitlines()[0] if r.stderr.strip() else f"exit {r.returncode}")
        except Exception as e:
            errors.append(f"{src.name}: {str(e)[:160]}"); continue
        defs = definitions(r.stdout)
        extra = []
        if re.search(r"PINCM\s*\[", src.read_text(errors="replace")):
            pinmap = next((Path(f) for _, f, _ in defs.values() if f.endswith("hw_pinmap.h")), None)
            if pinmap:
                try:
                    writes = config_calls.collect_file(config_calls._load_project_facts(), config_calls._load_platforms(), config_calls._load_backends(), project, a.build, rel, [])
                    pm = pinmap if pinmap.is_absolute() else Path(builddir) / pinmap
                    extra = pinmux_writes([w for w in writes if w.get("kind") == "register"], pm.read_text(errors="replace"), defs)
                except Exception as ex:
                    errors.append(f"{src.name} (pin mux writes): {str(ex)[:160]}")
        for e in pads(defs) + extra:
            have = found.get(e["pad"])
            if not have:
                found[e["pad"]] = e
                continue
            have["pincm"] = have["pincm"] or e["pincm"]
            for k in ("functions", "macros", "problems", "writes"):
                have.setdefault(k, []).extend([x for x in e.get(k, []) if x not in have.get(k, [])])
    for x in errors:
        print("gpio_pads: skipped " + x, file=sys.stderr)
    if not found:
        print("gpio_pads: no GPIO / IOMUX_PINCM macro of the project found. MSPM0 and AM13E projects only; for pins set up in SysConfig use pin_facts.py", file=sys.stderr)
        return 3
    rows = sorted(found.values(), key=lambda e: (e["pad"][1], int(e["pad"][2:])))
    for e in rows:
        m = next((x for x in e["macros"] if x["file"] and "/" in x["file"]), None) or (e["macros"] or e["writes"])[0]
        path = Path(m["file"]) if Path(m["file"]).is_absolute() else (Path(builddir) / m["file"])
        e["text"] = sentence(e)
        e["fact"] = ledger.record_fact("gpio_pads", argv_rec, "config", str(path.resolve()), m["line"], m["line"], e["pad"], e["text"], text=e["text"], name=e["pad"], build=a.build, tool_path=me)
    if a.json:
        print(json.dumps(rows, indent=1)); return 0
    print("Pads named by the code of this build (pins set up only in SysConfig: pin_facts.py):")
    for e in rows:
        print(f"{('[' + e['fact'] + '] ') if e['fact'] else ''}{e['text']}")
        for x in e["problems"]:
            print(f"  MISMATCH: {x}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
