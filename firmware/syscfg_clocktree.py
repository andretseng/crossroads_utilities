#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""syscfg_clocktree.py DEVICE consumers SOURCE | inputs [TEXT] : the clock tree of a device as SysConfig holds it (deviceData/<DEVICE>/clocktree.json); no project or build needed.

Why (AM275x customer question 2026-11-26: "can we remove the 32.768 kHz and 24.576 MHz crystals?"): what a clock source can feed, and which mux setting each consumer needs, is data SysConfig has.
  inputs [TEXT]       the clock signals of the device whose name holds TEXT (names to give to `consumers`)
  consumers SOURCE    everything downstream of the signal(s) whose name holds SOURCE: for each module clock pin or output pin reached, the mux selections needed
                      (register field = value) and the reset value of that field. A path stops at a module (what the module derives from its clock is not followed).
Limit, printed with every result: SysConfig's tree holds the clocks SysConfig configures; a selector missing from it (AM275x ASRC sync selects name HFOSC1_CLKOUT in the TRM and are not here)
does not show. Check the TRM mux tables before saying "nothing else uses it". Every consumer is a ledger fact. Standard library only."""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path.home() / "utilities" / "ledger"))
import ledger  # noqa: E402

PASS = {"Mux", "Gate", "Divider", "PLL", "hsdiv", "ClockInverter"}


def data_file(device: str):
    found = sorted(Path.home().glob(f"ti/ccs*/ccs/utils/sysconfig_*/dist/deviceData/{device}/clocktree.json"))
    return found[-1] if found else None


class Tree:
    def __init__(self, d: dict):
        self.ips = {x["name"]: x for x in d["ipInstances"]}
        self.out = collections.defaultdict(list)
        self.signals = {}
        for c in d["connectivity"]:
            src = (c["source"]["instName"], c["source"]["pinName"])
            self.signals.setdefault(c["signal"], src)
            for t in c["targets"]:
                self.out[src].append((t["instName"], t["pinName"], c["signal"]))

    def select(self, mux: str, pin: str):
        """(register, field, value, reset) that makes `mux` pass its input `pin`, or None when the data names no register."""
        ip = self.ips[mux]
        index = next((m["index"] for m in ip.get("clock_muxes", []) if m["clk_input"] == pin), None)
        regs = ip.get("registers") or []
        if index is None or not regs:
            return None
        fields = regs[0].get("fields") or regs[0].get("bitfields") or []
        f = fields[0] if fields else {}
        return (regs[0].get("register_name", "?"), f.get("name", "?"), index, f.get("reset_value"))

    def consumers(self, signal: str):
        """[(consumer 'INST.pin', [selections], [path])] downstream of a signal; one entry per consumer and selection set."""
        results, seen = {}, set()

        def walk(src, conds, path):
            for inst, pin, sig in self.out[src]:
                ip = self.ips.get(inst, {})
                kind = ip.get("type", "unknown")
                step = path + [sig]
                if kind == "Mux":
                    s = self.select(inst, pin)
                    new = conds + [(inst, pin) + (s or ("?", "?", "?", None))]
                else:
                    new = conds
                outs = [o["name"] for o in ip.get("outPins", [])]
                if kind in PASS and outs:
                    for o in outs:
                        k = (inst, o, tuple(c[:2] for c in new))
                        if k not in seen:
                            seen.add(k)
                            walk((inst, o), new, step)
                else:
                    results.setdefault((f"{inst}.{pin}", tuple(c[:2] for c in new)), (f"{inst}.{pin}", new, step))
        walk(self.signals[signal], [], [signal])
        return list(results.values())


def describe(c) -> str:
    mux, pin, reg, field, value, reset = c
    state = "unknown reset value" if reset is None else ("selected at reset" if str(reset) == str(value) else f"reset value {reset}: NOT selected at reset")
    return f"{mux} {pin} ({reg}.{field} = {value}; {state})"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="syscfg_clocktree.py")
    p.add_argument("device"); p.add_argument("command", choices=("inputs", "consumers")); p.add_argument("text", nargs="?", default=""); p.add_argument("--json", action="store_true")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    argv_rec = sys.argv[1:] if argv is None else list(argv)
    me = str(Path(__file__).resolve())
    path = data_file(a.device)
    if not path:
        print(f"syscfg_clocktree: SysConfig has no clocktree.json for {a.device} (device names are those under sysconfig .../dist/deviceData/)", file=sys.stderr); return 2
    tree = Tree(json.loads(path.read_text()))
    names = sorted(s for s in tree.signals if a.text.upper() in s.upper())
    if a.command == "inputs":
        print("\n".join(names) if names else f"no clock signal holds '{a.text}'"); return 0 if names else 3
    if not a.text or not names:
        print(f"syscfg_clocktree: no clock signal holds '{a.text}'; list them with `inputs TEXT`", file=sys.stderr); return 3
    exact = [n for n in names if n.upper() == a.text.upper()]
    rows = []
    for sig in (exact or names)[:4]:
        for consumer, conds, steps in tree.consumers(sig):
            need = " AND ".join(describe(c) for c in conds) or "no selector: always connected"
            rows.append({"source": sig, "consumer": consumer, "needs": need, "path": steps, "via": ", ".join(f"{c[0]} {c[1]}" for c in conds) or "direct",
                         "at_reset": bool(conds) is False or all(c[5] is not None and str(c[5]) == str(c[4]) for c in conds)})
    rows.sort(key=lambda r: (r["source"], r["consumer"], len(r["needs"])))
    for r in rows:
        text = f"{r['source']} can feed {r['consumer']}; needs: {r['needs']}"
        r["fact"] = ledger.record_fact("syscfg_clocktree", argv_rec, "config", str(path), 1, 1, f"{r['source']} -> {r['consumer']} via {r['via']}", r["needs"], text=text, name="SysConfig clock tree", tool_path=me)
    if a.json:
        print(json.dumps(rows, indent=1)); return 0
    for r in rows:
        print(f"{('[' + r['fact'] + '] ') if r['fact'] else ''}{r['source']} -> {r['consumer']}: {r['needs']}")
    on = [r["consumer"] for r in rows if r["at_reset"]]
    print(f"consumers with this source selected at reset: {', '.join(sorted(set(on))) or 'none'}")
    print("Limit: SysConfig's tree only. A selector it does not model does not show here; check the TRM mux tables before concluding that nothing else uses this clock.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
