#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""csa_calc.py CIRCUIT.json DEVICE.json --rails RAILS.json [--vcm V ...] [--imax A] [--adc-vref V --adc-bits N]

What one CSA front end does, from the parts csa_circuit.py found and the datasheet values csa_device.py checked:
  1 range    Vout = G*I*Rsense + Vref; the current at each output swing limit; at the ADC pin and in counts when given
  2 REF      Thevenin of the REF drive and the output error it adds (SBOA551 Eq. 12 for single_stage) at each --vcm, also
             input-referred (/G) and as current (/(G*Rsense))
  3 input    differential cutoff of the input RC, and the datasheet's gain-error factor of the series R (INA181: Eq. 5)
  4 output   cutoff of the output RC, and the divider ratio if an R goes from the far net to GND
  5 error    at --imax: offset (Eq. 7), RSS (Eq. 8) of gain error, filter gain error and offset (+ REF error, this tool's choice)
RAILS.json: {"<net>": {"volts": 5.0, "basis": "why: regulator part and its datasheet, or the label"}}; must hold the VS net and
the top net of a REF divider. A REF net driven by an IC must be listed too (its voltage), with "rout" in ohm if known (else 0).
Bode (gain/phase) is deferred. Every number is printed with its source; results are ledger facts (kind derived). Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "ledger"))
import csa_core  # noqa: E402
import csa_device  # noqa: E402


class CalcError(Exception):
    pass


def ref_drive(circ: dict, rails: dict) -> dict:
    """{vref, rx, how, parts}: from the REF network csa_circuit found."""
    refs = circ["ref"]
    if len(refs) != 1:
        raise CalcError(f"REF pins on {len(refs)} different nets ({', '.join(r['net'] for r in refs)}): split-supply REF1/REF2 not built yet")
    r = refs[0]
    vs = rail(rails, circ["nets"]["VS"])
    if r["to_gnd"]:
        return {"vref": 0.0, "rx": 0.0, "how": "REF tied to GND (unidirectional)", "parts": []}
    if r["to_vs"]:
        return {"vref": vs, "rx": 0.0, "how": "REF tied to VS", "parts": []}
    if r["ics"] or r["net"] in rails:
        if r["net"] not in rails:
            raise CalcError(f"REF net {r['net']} is driven by {', '.join(i['ref'] for i in r['ics'])}: give its voltage in RAILS (and 'rout')")
        e = rails[r["net"]]
        if r["r_up"] or r["r_down"]:
            raise CalcError(f"REF net {r['net']} has an IC and divider resistors: not a pattern this tool knows")
        return {"vref": e["volts"], "rx": float(e.get("rout", 0.0)), "how": f"driven ({e.get('basis', 'no basis given')}); Rx = rout "
                f"{'given' if 'rout' in e else 'not given, 0 assumed'}", "parts": [i["ref"] for i in r["ics"]]}
    if len(r["r_up"]) == 1 and len(r["r_down"]) == 1:
        ra, rb = r["r_up"][0], r["r_down"][0]
        top = ra["nets"][1]
        v_top = rail(rails, top)
        vref, rx = csa_core.thevenin(v_top, ra["value"], rb["value"])
        return {"vref": vref, "rx": rx, "how": f"divider {ra['ref']} {ra['value_text']} to {top} ({v_top:g} V) over {rb['ref']} "
                f"{rb['value_text']} to GND; SBOA551 Eq. 8-9", "parts": [ra["ref"], rb["ref"]], "i_divider": v_top / (ra["value"] + rb["value"]),
                "shared": [x["ref"] for x in r.get("csa_loads", [])]}
    raise CalcError(f"REF net {r['net']}: {len(r['r_up'])} R up, {len(r['r_down'])} R to GND, no IC: not a single divider")


def rail(rails: dict, net: str) -> float:
    if net not in rails:
        raise CalcError(f"net {net}: voltage not in RAILS (give it with its basis; names are not read as voltages)")
    return float(rails[net]["volts"])


def calc(circ: dict, dev: dict, rails: dict, vcms: list[float], imax: float | None, adc_vref=None, adc_bits=None) -> list[tuple]:
    """Rows (section, subject, value, unit, source)."""
    v, rows = dev["values"], []
    g = v["gain"]
    sh = circ["input"]["shunt"]
    if not sh or sh["value"] is None:
        raise CalcError("no shunt value: see circuit 'unclassified'")
    rs = sh["value"]
    vs = rail(rails, circ["nets"]["VS"])
    rd = ref_drive(circ, rails)
    ds = csa_device.cite
    rows.append(("range", "R_sense", rs, "ohm", f"{sh['ref']} {sh['value_text']} (schematic)"))
    rows.append(("range", "G", g, "V/V", ds(dev, "gain")))
    rows.append(("range", "VS", vs, "V", rails[circ["nets"]["VS"]].get("basis", "rails")))
    rows.append(("range", "Vref (Thevenin)", rd["vref"], "V", rd["how"]))
    i_hi, i_lo = csa_core.current_range(g, rs, vs, v["vsp_drop"], v["vsn"], rd["vref"])
    rows.append(("range", "I at swing to VS", i_hi, "A", f"(VS - {v['vsp_drop']:g} - Vref)/(G*Rs); SBOS793H Eq. 3 p.24; swing {ds(dev, 'vsp_drop')}"))
    rows.append(("range", "I at swing to GND", i_lo, "A", f"({v['vsn']:g} - Vref)/(G*Rs); SBOS793H Eq. 4 p.24; swing {ds(dev, 'vsn')}"))
    rows.append(("range", "sensitivity", g * rs, "V/A", "G*Rs"))
    o = circ["output"]
    k_div = 1.0
    if o["r_series"] and o["r_far_gnd"]:
        r1, r2 = o["r_series"]["value"], o["r_far_gnd"][0]["value"]
        k_div = r2 / (r1 + r2)
        rows.append(("output", "divider to far net", k_div, "", f"{o['r_far_gnd'][0]['ref']}/({o['r_series']['ref']}+{o['r_far_gnd'][0]['ref']})"))
    if adc_vref:
        lsb = adc_vref / 2 ** adc_bits
        rows.append(("range", "ADC counts per A", g * rs * k_div / lsb, "count/A", f"ADC {adc_bits} bit, Vref {adc_vref:g} V (given)"))
        for name, vo in (("ADC clip at", adc_vref), ("ADC zero at", 0.0)):
            i = (vo / k_div - rd["vref"]) / (g * rs)
            rows.append(("range", f"{name} {vo:g} V", i, "A", "current where the ADC pin reaches that voltage"))
        lim = (min(adc_vref / k_div, vs - v["vsp_drop"]) - rd["vref"]) / (g * rs)
        rows.append(("range", "first limit (positive)", lim, "A", "ADC full scale" if adc_vref / k_div < vs - v["vsp_drop"] else "CSA swing"))
        lim_n = (max(0.0, v["vsn"]) - rd["vref"]) / (g * rs)
        rows.append(("range", "first limit (negative)", lim_n, "A", "CSA swing to GND (ADC 0 V is lower)" if v["vsn"] > 0 else "ADC 0 V"))
    if imax:
        rows.append(("range", f"shunt power at {imax:g} A", imax ** 2 * rs, "W", "I^2*Rs"))

    # REF error
    p = {k: v[k] for k in ("ri", "rf") if k in v}
    if rd["rx"] == 0:
        rows.append(("REF", "Rx", 0.0, "ohm", rd["how"] + ": no source-impedance error term"))
    else:
        rows.append(("REF", "Rx", rd["rx"], "ohm", rd["how"]))
        vdiff = (imax or 0.0) * rs
        shared = rd.get("shared") or []
        if shared:
            r_load = p["ri"] + p["rf"]
            rows.append(("REF", "shared with", ", ".join(shared), "", f"{len(shared) + 1} CSAs on one divider: node solved by Kirchhoff, each CSA = "
                         f"Ri+Rf {r_load:g} ohm to its IN+ (csa_core.ref_error_shared; SBOA551 model extended, theory); others at zero current"))
            k = (1 / r_load) / (1 / rd["rx"] + (len(shared) + 1) / r_load)
            rows.append(("REF", "crosstalk: OUT change per V on another CSA's IN+", k, "V/V", "same node solution"))
        for vcm in vcms or []:
            e = csa_core.ref_error(dev["topology"], p, rd["rx"], rd["vref"], vdiff, vcm)
            if shared:
                loads = [(r_load, vcm + vdiff / 2)] + [(r_load, vcm)] * len(shared)
                e = {**e, "total": csa_core.ref_error_shared(rd["vref"], rd["rx"], loads)}
                rows.append(("REF", f"Vcm {vcm:g} V: one-CSA value (SBOA551 Eq. 12)", csa_core.ref_error(dev["topology"], p, rd["rx"], rd["vref"], vdiff, vcm)["total"], "V", "as if this CSA were alone on the divider"))
            src = ("shared REF node (theory, above)" if shared else "SBOA551 Eq. 12 p.11") + f"; Ri+Rf = {e['r_seen']:g} ({ds(dev, 'r_int')}, Rf = G*Ri Eq. 20); Vdiff = {vdiff:g} V"
            rows.append(("REF", f"Vcm {vcm:g} V: error at OUT", e["total"], "V", src))
            if not shared:
                rows.append(("REF", f"Vcm {vcm:g} V: terms Vref/Vcm/Vdiff", f"{e['err_vref']*1e3:.3f} / {e['err_vcm']*1e3:.3f} / {e['err_vdiff']*1e3:.3f} mV", "", "m = C/(1+C), C = Rx/(Ri+Rf)"))
            rows.append(("REF", f"Vcm {vcm:g} V: input-referred", e["total"] / g, "V", "SBOA551 p.9: divide by G"))
            rows.append(("REF", f"Vcm {vcm:g} V: as current", e["total"] / (g * rs), "A", "/(G*Rs)"))
        if not vcms:
            rows.append(("REF", "error", "not computed", "", "single_stage error depends on input Vcm: give --vcm (low-side ~0 V, high-side = bus)"))
        rows.append(("REF", "note", "typical resistors; up to 15 % device spread; do not use to correct readings", "", "SBOA551 p.13, p.16"))

    # input filter
    inp = circ["input"]
    legs = [inp["r_leg"].get("IN+"), inp["r_leg"].get("IN-")]
    gef = None
    if all(legs):
        r1, r2 = legs[0]["value"], legs[1]["value"]
        if r1 != r2:
            rows.append(("input", "leg mismatch", f"{legs[0]['ref']} {r1:g} vs {legs[1]['ref']} {r2:g}", "ohm", "datasheet formulas assume equal R_F (SBOS793H Fig. 8-2)"))
        r_leg = (r1 + r2) / 2
        if r_leg > 10:
            rows.append(("input", "warning", f"R_F {r_leg:g} ohm > 10 ohm", "", "SBOS793H p.25: keep series resistors to 10 ohm or less"))
        cd = sum(c["value"] for c in inp["c_diff"])
        cc = [c["value"] for c in inp["c_cm"]]
        if cd or cc:
            c_cm = min(cc) if len(cc) == 2 else 0.0
            fc = csa_core.input_filter_fc(r_leg, cd, c_cm)
            rows.append(("input", "fc differential", fc, "Hz", "1/(2pi(R_F+R_F)C_F) SBOS793H Fig. 8-2 p.25" + ("; + C_cm/2 (theory)" if c_cm else "")))
            if len(cc) == 1 or (len(cc) == 2 and cc[0] != cc[1]):
                rows.append(("input", "warning", "unequal C to GND on the inputs", "", "C_cm mismatch turns common-mode steps into differential (theory)"))
        if dev["filter"] == "ina181_eq5":
            gef = csa_core.ina181_gain_error_factor(v["r_int"], r_leg)
            rows.append(("input", "gain error factor", gef, "", f"SBOS793H Eq. 5 p.25, R_INT {ds(dev, 'r_int')}"))
            rows.append(("input", "added gain error", (1 - gef) * 100, "%", "SBOS793H Eq. 6 p.26"))
        else:
            rows.append(("input", "gain error of R_F", "not stated", "", "device has no input_filter_formula"))
    elif any(legs):
        rows.append(("input", "warning", "series R on one input only", "", "unbalanced: not a datasheet filter"))

    # output filter
    if o["r_series"]:
        c_far = sum(c["value"] for c in o["c_at_far"])
        if c_far:
            r_th = o["r_series"]["value"] if not o["r_far_gnd"] else 1 / (1 / o["r_series"]["value"] + 1 / o["r_far_gnd"][0]["value"])
            rows.append(("output", "fc", csa_core.rc_fc(r_th, c_far), "Hz", f"1/(2pi R C), R = {r_th:g} (theory); ADC input load not modelled"))
    if o["c_at_out"]:
        rows.append(("output", "C directly on OUT", sum(c["value"] for c in o["c_at_out"]), "F", "check the datasheet maximum capacitive load (INA181: 1 nF, p.8)"))
    rows.append(("output", "CSA bandwidth", v["bw"], "Hz", ds(dev, "bw")))

    # error budget at imax
    if imax:
        off = v["vos"]
        off_pct = csa_core.offset_error_pct(off, imax, rs)
        rows.append(("error", f"offset at {imax:g} A", off_pct, "%", f"Vos {off*1e6:g} uV ({ds(dev, 'vos')}); SBOS793H Eq. 7 p.31"))
        parts = [v["gain_error"] * 100, off_pct]
        names = "gain error, offset"
        if gef is not None:
            parts.append((1 - gef) * 100); names += ", filter"
        rows.append(("error", f"total (RSS) at {imax:g} A", csa_core.rss(*parts), "%", f"SBOS793H Eq. 8 p.31 over {names}"))
        if rd["rx"] and vcms:
            def tot(vc):
                if rd.get("shared"):
                    rl = p["ri"] + p["rf"]
                    return csa_core.ref_error_shared(rd["vref"], rd["rx"], [(rl, vc + imax * rs / 2)] + [(rl, vc)] * len(rd["shared"]))
                return csa_core.ref_error(dev["topology"], p, rd["rx"], rd["vref"], imax * rs, vc)["total"]
            worst = max(abs(tot(vc)) for vc in vcms)
            ref_pct = worst / g / (imax * rs) * 100
            rows.append(("error", "REF error (worst Vcm)", ref_pct, "%", "input-referred / (I*Rs); SBOA551"))
            rows.append(("error", f"total incl. REF (RSS) at {imax:g} A", csa_core.rss(*parts, ref_pct), "%", "adding REF to Eq. 8 is this tool's choice"))
    return rows


def fmt(x):
    return f"{x:.6g}" if isinstance(x, float) else str(x)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="csa_calc.py", description=__doc__.split("\n")[0])
    ap.add_argument("circuit"); ap.add_argument("device"); ap.add_argument("--rails", required=True)
    ap.add_argument("--vcm", type=float, action="append", default=[]); ap.add_argument("--imax", type=float)
    ap.add_argument("--adc-vref", type=float); ap.add_argument("--adc-bits", type=int, default=12)
    a = ap.parse_args(argv)
    try:
        dev = csa_device.load(a.device)
        circ = json.loads(Path(a.circuit).read_text())
        rows = calc(circ, dev, json.loads(Path(a.rails).read_text()), a.vcm, a.imax, a.adc_vref, a.adc_bits)
    except (csa_device.DeviceError, CalcError) as e:
        print(f"REFUSED: {e}")
        return 1
    if circ.get("unclassified"):
        print("UNCLASSIFIED parts on the walked nets (not in the numbers below):")
        for u in circ["unclassified"]:
            print(f"  {u['ref']}: {u['reason']}")
    import ledger
    sec = None
    for s, subj, val, unit, src in rows:
        if s != sec:
            print(f"\n[{s}]"); sec = s
        fid = ledger.record_fact("csa_calc", sys.argv[1:] if argv is None else argv, "derived", "", 0, 0,
                                 f"{circ['csa']}.{s}.{subj}", val, text=f"{subj} = {fmt(val)} {unit} ({src})", tool_path=__file__)
        print(f"  {('[' + fid + '] ') if fid else ''}{subj}: {fmt(val)} {unit}   <- {src}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
