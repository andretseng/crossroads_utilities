#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""csa_device.py check DEVICE.json : verify a CSA device file against its datasheet pages before any calculation uses it.

The model writes DEVICE.json from the datasheet; this tool refuses it unless every value is printed where it says:
  params.<name> = {"printed": "150", "unit": "kHz", "page": 8, "row": "A3 devices, CLOAD", "which": "typ"}
      the printed text must stand as a token on PDF page `page`, on the line containing `row` (or within `near` lines, default 0:
      only for a label and its values that pdftotext puts on different lines; keep it 0 where neighbour rows hold other variants);
      value = number in `printed` x unit prefix (k, M, m, μ/µ/u, n, p; % -> /100). `which` (min/typ/max) is recorded, NOT checked:
      the layout text does not keep columns, so the model must say which column it read.
  pins = {"page": 4, "columns": ["SOT-23", "SC70"], "package": "SOT-23", "map": {"OUT": "1", ...}}
      a line on that page that starts with the pin name (en dash = '-') must carry the number in the package's column.
Required params per topology are in REQUIRED. single_stage derives Ri, Rf from gain and r_int (SBOA551 Eq. 20, p.14).
Each checked value is a ledger fact (kind doc). Standard library only; reads the PDF through ../notes/pdf_facts.py (pdftotext).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "notes"))
sys.path.insert(0, str(HERE.parent / "ledger"))
import csa_core  # noqa: E402

REQUIRED = {
    "single_stage": ("gain", "vsp_drop", "vsn", "bw", "vos", "gain_error", "r_int"),
}
# Device-specific input-filter gain-error formulas, by name (each is one datasheet's equation).
FILTER_FORMULAS = {"ina181_eq5": "SBOS793H Eq. 5, p.25"}
_UNIT = re.compile(r"^(p|n|u|µ|μ|m|k|M)?(V/V|V|A|Hz|Ω|ohm|F|W|%)$")


class DeviceError(Exception):
    pass


def _norm(s: str) -> str:
    return s.replace("–", "-").replace("−", "-")


def _scale(unit: str) -> float:
    if unit == "%":
        return 0.01
    m = _UNIT.match(unit or "")
    if not m:
        raise DeviceError(f"unit {unit!r} not understood (use e.g. V, mV, μV, kHz, kΩ, V/V, %)")
    return csa_core._PREFIX[m.group(1) or ""]


def _number(printed: str) -> float:
    m = re.search(r"\d+(?:\.\d+)?", printed)
    if not m:
        raise DeviceError(f"printed text {printed!r} has no number")
    return float(m.group())


def _token_in(line: str, printed: str) -> bool:
    return re.search(r"(?<![\w.])" + re.escape(_norm(printed)) + r"(?![\w.])", _norm(line)) is not None


def load(path: str | Path, record: bool = True) -> dict:
    """Read and check a device file. Returns {part, topology, doc, values: {name: SI}, cites: {name: (page, which)}, pins, filter}.
    Raises DeviceError listing every value that is not found."""
    import pdf_facts
    path = Path(path)
    dev = json.loads(path.read_text())
    doc = Path(dev["doc"]).expanduser()
    if not doc.is_absolute():
        doc = (path.parent / doc).resolve()
    if not doc.is_file():
        raise DeviceError(f"datasheet {doc} not found")
    topo = dev.get("topology")
    if topo not in REQUIRED:
        raise DeviceError(f"topology {topo!r}: these tools are written for {', '.join(REQUIRED)} only (SBOA551 classes; others not built)")
    pages = pdf_facts.pages_of(doc)
    problems, values, cites = [], {}, {}
    params = dev.get("params", {})
    for name in REQUIRED[topo]:
        if name not in params:
            problems.append(f"{name}: missing (required for {topo})")
    for name, p in params.items():
        try:
            n = int(p["page"])
            lines = pages[n - 1].split("\n") if 0 < n <= len(pages) else []
            rows = [i for i, l in enumerate(lines) if _norm(p["row"]).lower() in _norm(l).lower()]
            if not rows:
                problems.append(f"{name}: row text {p['row']!r} not on p.{n}")
                continue
            near = int(p.get("near", 0))
            if not any(_token_in(lines[j], p["printed"]) for i in rows for j in range(max(0, i - near), min(len(lines), i + near + 1))):
                problems.append(f"{name}: {p['printed']!r} not printed on the line of {p['row']!r}" + (f" (+-{near})" if near else "") + f" on p.{n}")
                continue
            values[name] = _number(p["printed"]) * _scale(p["unit"])
            cites[name] = (n, p.get("which", ""))
        except (KeyError, ValueError, DeviceError) as e:
            problems.append(f"{name}: {e}")
    pins = dev.get("pins")
    if pins:
        lines = pages[int(pins["page"]) - 1].split("\n")
        cols = pins["columns"]
        if not any(all(c in l for c in cols) and l.index(cols[0]) < l.index(cols[-1]) for l in lines):
            problems.append(f"pins: header with columns {cols} not on p.{pins['page']}")
        k = cols.index(pins["package"])
        for pin, num in pins["map"].items():
            ok = False
            for l in lines:
                t = _norm(l).split()
                if t and t[0] == _norm(pin):
                    nums = [x for x in t[1:1 + len(cols)] if x.isdigit()]
                    ok = ok or (len(nums) > k and nums[k] == str(num))
            if not ok:
                problems.append(f"pins: {pin} = {num} ({pins['package']}) not in the pin table on p.{pins['page']}")
    flt = dev.get("input_filter_formula")
    if flt and flt not in FILTER_FORMULAS:
        problems.append(f"input_filter_formula {flt!r} unknown; known: {', '.join(FILTER_FORMULAS)}")
    if problems:
        raise DeviceError(f"{path.name} refused ({len(problems)}):\n  " + "\n  ".join(problems))
    if topo == "single_stage":
        values.update(csa_core.internal_resistors_single_stage(values["gain"], values["r_int"]))
    out = {"part": dev["part"], "topology": topo, "doc": str(doc), "values": values, "cites": cites, "pins": pins, "filter": flt}
    if record:
        import ledger
        for name, v in values.items():
            page, which = cites.get(name, (0, ""))
            src = f"{doc.name} p.{page}" if page else "SBOA551 Eq. 20, p.14 (from gain and r_int)"
            ledger.record_fact("csa_device", ["check", str(path)], "doc" if page else "derived", str(doc) if page else "", page, page,
                               f"{dev['part']}.{name}", v, text=f"{name} = {v:g} ({which or 'derived'}; {src})", tool_path=__file__)
    return out


def cite(dev: dict, name: str) -> str:
    page, which = dev["cites"].get(name, (0, ""))
    if not page:
        return "SBOA551 Eq. 20 p.14"
    return f"{Path(dev['doc']).name} p.{page}{' ' + which if which else ''}"


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] != "check":
        print(__doc__)
        return 2
    try:
        dev = load(argv[1])
    except DeviceError as e:
        print(e)
        return 1
    print(f"{dev['part']} ({dev['topology']}): all values found on their pages")
    for name, v in dev["values"].items():
        print(f"  {name:12s} {v:<12g} {cite(dev, name)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
