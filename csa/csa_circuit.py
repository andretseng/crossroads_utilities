#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""csa_circuit.py NETLIST.json --csa U5 --device DEVICE.json [--out circuit.json] : the parts around one current-sense amplifier.

NETLIST.json is the normalized netlist `~/utilities/schematic/eda_evidence.py export` (or eda_netlist.py --output) writes:
{"components": [{"ref", "value", ...}], "nets": [{"name", "nodes": [{"ref", "pin"}]}]}. Read as JSON; nothing is imported from there.
The CSA's pin numbers come from DEVICE.json (checked against the datasheet by csa_device.py).

From the CSA pins it walks only two-terminal R and C parts (designator R/RS/RSH/RSENSE or C + digit, exactly two pins):
  inputs  series R per leg (IN+ / IN- to a far net), the shunt R between the two sense nets, C across the inputs (C_diff),
          C from an input net to GND (C_cm)
  REF     the net on REF (or REF1/REF2): resistors to another net (divider legs), C to GND, other ICs driving it; a part with the
          same value as the CSA, connected by its own REF pin, is a further CSA load on the same REF (csa_loads), not a driver
  OUT     series R to a far net, C to GND at OUT or at the far net, R from the far net to GND (divider), ICs on the far net
Everything else touching those nets is listed under `unclassified` with the reason; nothing is guessed. Rail voltages are not read
from net names: give them to csa_calc.py. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import csa_core  # noqa: E402


_KIND = re.compile(r"^(?:(R|RS|RSH|RSENSE)|(C))\d", re.I)       # RT/RV/RN (thermistor, varistor, network) are not resistors here


def _passive_kind(ref: str) -> str | None:
    m = _KIND.match(ref)
    return None if not m else ("R" if m.group(1) else "C")


class Netlist:
    def __init__(self, data: dict):
        self.comp = {c["ref"]: c for c in data["components"]}
        self.pin_net = {}
        self.net_nodes = defaultdict(list)
        for net in data["nets"]:
            for n in net["nodes"]:
                self.pin_net[(n["ref"], str(n["pin"]))] = net["name"]
                self.net_nodes[net["name"]].append((n["ref"], str(n["pin"])))
        self.pins_of = defaultdict(list)
        for (ref, pin), net in self.pin_net.items():
            self.pins_of[ref].append((pin, net))

    def two_terminal(self, ref):
        """(kind, value, (net_a, net_b)) for an R/C with two connected pins, else None."""
        k = _passive_kind(ref)
        pins = self.pins_of.get(ref, [])
        if not k or len(pins) != 2:
            return None
        return k, csa_core.parse_value(self.comp.get(ref, {}).get("value", "")), (pins[0][1], pins[1][1])

    def parts_on(self, net):
        return sorted({ref for ref, _ in self.net_nodes.get(net, [])})


def walk(data: dict, csa: str, pins: dict) -> dict:
    nl = Netlist(data)
    if csa not in nl.comp:
        raise SystemExit(f"{csa}: not in the netlist")

    def net_of(name):
        net = nl.pin_net.get((csa, str(pins[name])))
        if net is None:
            raise SystemExit(f"{csa} pin {pins[name]} ({name}): not connected in the netlist")
        return net

    gnd = net_of("GND")
    assumptions = []

    def is_gnd(net):
        """The CSA's GND net; a PDF-only netlist (orcad_pdf_nets.py) names each unnamed ground symbol '?gnd...', and those are taken as
        that GND with the assumption written into the output (2026-12-05 E63: C31, R29, C58 go to unnamed ground symbols)."""
        if net == gnd:
            return True
        if str(gnd).startswith("?gnd") and str(net).startswith("?gnd"):
            note = "unnamed ground symbols ('?gnd...') taken as the CSA's GND net: the PDF prints no ground names"
            if note not in assumptions:
                assumptions.append(note)
            return True
        return False

    def gnd_in(pair):
        return any(is_gnd(n) for n in pair)

    def gnd_side(pair):
        return next((n for n in pair if is_gnd(n)), gnd)

    def non_gnd(pair):
        return next((n for n in pair if not is_gnd(n)), pair[0])

    def is_link(ref):
        """A zero-ohm link: value 0, or printed Short/Jumper/NetTie (E63 R74 '*Short_0201')."""
        v = nl.comp.get(ref, {}).get("value", "")
        return csa_core.parse_value(v) == 0 or bool(re.match(r"^\*?(?:Short|Jumper|NetTie)", v, re.I))
    out = {"csa": csa, "value": nl.comp[csa].get("value", ""), "nets": {}, "unclassified": [], "used": []}
    used = {csa}

    def part(ref, kind, value, a, b):
        used.add(ref)
        d = {"ref": ref, "value_text": nl.comp[ref].get("value", ""), "value": value, "nets": [a, b]}
        if value is None:
            out["unclassified"].append({"ref": ref, "reason": f"{kind} value {d['value_text']!r} not parsed"})
        return d

    def other(net_pair, net):
        a, b = net_pair
        return b if a == net else a

    # ---- inputs
    n_p, n_n = net_of("IN+"), net_of("IN-")
    out["nets"].update({"IN+": n_p, "IN-": n_n, "GND": gnd, "VS": net_of("VS"), "OUT": net_of("OUT")})
    legs, c_diff, c_cm, shunt = {}, [], [], None
    for leg, net in (("IN+", n_p), ("IN-", n_n)):
        for ref in nl.parts_on(net):
            t = nl.two_terminal(ref) if ref != csa else None
            if not t:
                continue
            k, v, nets = t
            far = other(nets, net)
            if k == "R" and far not in (n_p, n_n) and not is_gnd(far) and not is_link(ref):
                legs.setdefault(leg, []).append(part(ref, k, v, net, far))
    sense = {"IN+": legs["IN+"][0]["nets"][1] if len(legs.get("IN+", [])) == 1 else n_p,
             "IN-": legs["IN-"][0]["nets"][1] if len(legs.get("IN-", [])) == 1 else n_n}
    links = []
    for leg in ("IN+", "IN-"):                                 # through zero-ohm links to the shunt (E63: R22 -> R74 -> R13)
        for _ in range(3):
            hop = [r for r in nl.parts_on(sense[leg]) if r not in used and is_link(r) and nl.two_terminal(r)]
            if len(hop) != 1:
                break
            t = nl.two_terminal(hop[0])
            far = other(t[2], sense[leg])
            links.append(part(hop[0], "R", 0.0, sense[leg], far)); links[-1]["link"] = True
            sense[leg] = far
    for leg in ("IN+", "IN-"):
        if len(legs.get(leg, [])) > 1:
            out["unclassified"].append({"ref": ",".join(x["ref"] for x in legs[leg]), "reason": f"more than one R from {leg}: not a single series R"})
            legs[leg] = []
            sense[leg] = net_of(leg)
    if sense["IN+"] == sense["IN-"]:
        raise SystemExit(f"{csa}: IN+ and IN- reach the same net {sense['IN+']}: no shunt between them")
    for ref in sorted(set(nl.parts_on(sense["IN+"])) & set(nl.parts_on(sense["IN-"]))):
        t = nl.two_terminal(ref)
        if t and t[0] == "R" and set(t[2]) == {sense["IN+"], sense["IN-"]}:
            if shunt:
                out["unclassified"].append({"ref": ref, "reason": f"second R across the sense nets (first: {shunt['ref']})"})
            else:
                shunt = part(ref, "R", t[1], sense["IN+"], sense["IN-"])
    for ref in sorted(set(nl.parts_on(n_p)) | set(nl.parts_on(n_n))):
        t = nl.two_terminal(ref) if ref not in used else None
        if t and t[0] == "C":
            if set(t[2]) == {n_p, n_n}:
                c_diff.append(part(ref, "C", t[1], n_p, n_n))
            elif gnd_in(t[2]):
                c_cm.append(part(ref, "C", t[1], non_gnd(t[2]), gnd_side(t[2])))
    out["input"] = {"shunt": shunt, "r_leg": {k: (v[0] if v else None) for k, v in (("IN+", legs.get("IN+")), ("IN-", legs.get("IN-")))},
                    "sense_nets": sense, "links": links, "c_diff": c_diff, "c_cm": c_cm}
    if shunt is None:
        out["unclassified"].append({"ref": "-", "reason": f"no R found across sense nets {sense['IN+']} / {sense['IN-']}"})

    # ---- REF
    ref_pins = [p for p in ("REF", "REF1", "REF2") if p in pins]
    ref_nets = sorted({net_of(p) for p in ref_pins})
    out["nets"].update({p: net_of(p) for p in ref_pins})
    refs = []
    for rn in ref_nets:
        r = {"net": rn, "to_gnd": is_gnd(rn), "to_vs": rn == out["nets"]["VS"], "r_up": [], "r_down": [], "c": [], "ics": [], "csa_loads": []}
        if not (r["to_gnd"] or r["to_vs"]):
            for ref in nl.parts_on(rn):
                if ref == csa:
                    continue
                t = nl.two_terminal(ref)
                if t and t[0] == "R":
                    far = other(t[2], rn)
                    (r["r_down"] if is_gnd(far) else r["r_up"]).append(part(ref, "R", t[1], rn, far))
                elif t and t[0] == "C" and gnd_in(t[2]):
                    r["c"].append(part(ref, "C", t[1], rn, gnd_side(t[2])))
                elif not t and not _passive_kind(ref):
                    used.add(ref)
                    at = [p for p, n in nl.pins_of[ref] if n == rn]
                    same = nl.comp.get(ref, {}).get("value", "") == nl.comp[csa].get("value", "") and at == [str(pins[ref_pins[0]])]
                    (r["csa_loads"] if same else r["ics"]).append({"ref": ref, "value_text": nl.comp.get(ref, {}).get("value", ""), "pins": at,
                                     **({"in_plus_net": nl.pin_net.get((ref, str(pins["IN+"])))} if same else {})})
        refs.append(r)
    out["ref"] = refs

    # ---- OUT
    n_o = out["nets"]["OUT"]
    o = {"r_series": None, "c_at_out": [], "c_at_far": [], "r_far_gnd": [], "far_net": None, "ics": []}
    series = []
    for ref in nl.parts_on(n_o):
        t = nl.two_terminal(ref) if ref != csa else None
        if t and t[0] == "R" and not gnd_in(t[2]):
            series.append((ref, t))
        elif t and t[0] == "C" and gnd_in(t[2]):
            o["c_at_out"].append(part(ref, "C", t[1], n_o, gnd_side(t[2])))
    if len(series) == 1:
        ref, t = series[0]
        far = other(t[2], n_o)
        o["r_series"], o["far_net"] = part(ref, "R", t[1], n_o, far), far
        for r2 in nl.parts_on(far):
            if r2 == ref:
                continue
            t2 = nl.two_terminal(r2)
            if t2 and gnd_in(t2[2]):
                (o["c_at_far"] if t2[0] == "C" else o["r_far_gnd"]).append(part(r2, t2[0], t2[1], far, gnd_side(t2[2])))
            elif not t2 and not _passive_kind(r2):
                used.add(r2)
                o["ics"].append({"ref": r2, "value_text": nl.comp.get(r2, {}).get("value", ""), "pins": [p for p, n in nl.pins_of[r2] if n == far]})
    elif len(series) > 1:
        out["unclassified"].append({"ref": ",".join(r for r, _ in series), "reason": "more than one series R on OUT"})
    for ref in nl.parts_on(n_o):
        if ref not in used and not nl.two_terminal(ref) and not _passive_kind(ref):
            used.add(ref)
            o["ics"].append({"ref": ref, "value_text": nl.comp.get(ref, {}).get("value", ""), "pins": [p for p, n in nl.pins_of[ref] if n == n_o]})
    out["output"] = o

    # ---- anything else on the walked nets
    walked = {n_p, n_n, sense["IN+"], sense["IN-"], n_o, *(r["net"] for r in refs if not (r["to_gnd"] or r["to_vs"]))}
    if o["far_net"]:
        walked.add(o["far_net"])
    for net in sorted(walked):
        for ref in nl.parts_on(net):
            if ref not in used and not any(u["ref"] == ref for u in out["unclassified"]):
                out["unclassified"].append({"ref": ref, "reason": f"on net {net}, value {nl.comp.get(ref, {}).get('value', '')!r}: not a pattern this walk knows"})
    out["used"] = sorted(used)
    out["assumptions"] = assumptions
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="csa_circuit.py", description=__doc__.split("\n")[0])
    ap.add_argument("netlist"); ap.add_argument("--csa", required=True); ap.add_argument("--device", required=True); ap.add_argument("--out")
    a = ap.parse_args(argv)
    import csa_device
    try:
        dev = csa_device.load(a.device)
    except csa_device.DeviceError as e:
        print(e)
        return 1
    circ = walk(json.loads(Path(a.netlist).read_text()), a.csa, dev["pins"]["map"])
    circ["netlist"] = str(Path(a.netlist).resolve())
    text = json.dumps(circ, indent=1, ensure_ascii=False)
    if a.out:
        Path(a.out).write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
