#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""csa_select.py REQUIREMENTS.json DEVICE.json [DEVICE.json ...] : choose shunt, gain variant, REF divider and RC values for a requirement.

REQUIREMENTS.json (SI units):
  vs, i_pos, i_neg (magnitude; 0 = unidirectional), p_shunt_max, shunt_series (default E6), vref (optional; else the swing is split
  in proportion i_pos : i_neg), error_max_pct (at max current), bw_min (Hz), vcm [list, V]
  ref_divider (optional): {"top_volts", "error_max_pct" (input-referred, % of the max-current signal), "series" (E96), "vref_tol_pct"}
  input_fc, output_fc (optional, Hz); output_r (optional list of R to try, default 10, 22, 47 ... 1000 ohm)
Order (each step keeps the earlier choice):
  1 shunt   largest series value below p_shunt_max / I^2      SBOS793H Eq. 2 p.24
  2 gain    per device: gain limits from both swings (Eq. 3-4 p.24), bandwidth (p.8), RSS of gain error and offset (Eq. 7-8 p.31);
            the highest gain that passes all
  3 REF     divider pairs from the series with the largest Rx whose SBOA551 Eq. 12 error fits; none -> say buffer / reference IC
  4 input   R_F per leg <= 10 ohm (SBOS793H p.25), C_F for input_fc, gain error from the device formula
  5 output  C for output_fc per R (theory; ADC sampling load not modelled)
Bode (phase at the loop bandwidth) is deferred. Results are ledger facts (kind derived). Standard library only.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "ledger"))
import csa_core as cc  # noqa: E402
import csa_device  # noqa: E402


def select(req: dict, devs: list[dict]) -> dict:
    out = {"steps": []}
    say = lambda step, text: out["steps"].append((step, text))  # noqa: E731
    i_pos, i_neg = req["i_pos"], req.get("i_neg", 0.0)
    imax = max(i_pos, i_neg)
    series = req.get("shunt_series", "E6")
    r_lim = req["p_shunt_max"] / imax ** 2
    rs = cc.floor_value(r_lim, series)
    out["rs"] = rs
    say("shunt", f"R_sense < P/I^2 = {req['p_shunt_max']:g}/{imax:g}^2 = {r_lim:.6g} ohm (SBOS793H Eq. 2 p.24) -> {rs:g} ohm "
                 f"({series}; power {imax**2*rs:.4g} W at {imax:g} A)")
    vs = req["vs"]
    v0 = devs[0]["values"]
    if "vref" in req:
        vref, how = req["vref"], "given"
    elif i_neg == 0:
        vref, how = 0.0, "unidirectional: REF to GND (SBOS793H p.24 Eq. 4 then limits I_min)"
    else:
        lo, hi = v0["vsn"], vs - v0["vsp_drop"]
        vref, how = lo + (hi - lo) * i_neg / (i_pos + i_neg), "swing split i_pos : i_neg"
    out["vref"] = vref
    say("ref", f"Vref = {vref:.6g} V ({how})")

    best = None
    for d in sorted(devs, key=lambda d: d["values"]["gain"]):
        v = d["values"]
        g_pos, g_neg = cc.gain_limits(i_pos, i_neg, rs, vs, v["vsp_drop"], v["vsn"], vref)
        off = cc.offset_error_pct(v["vos"], imax, rs)
        tot = cc.rss(v["gain_error"] * 100, off)
        why = []
        if v["gain"] > min(g_pos, g_neg):
            why.append(f"G {v['gain']:g} > limit {min(g_pos, g_neg):.6g}")
        if v["bw"] < req.get("bw_min", 0):
            why.append(f"BW {v['bw']:g} < {req['bw_min']:g}")
        if tot > req.get("error_max_pct", 1e9):
            why.append(f"error {tot:.3g} % > {req['error_max_pct']:g} %")
        say("gain", f"{d['part']}: G {v['gain']:g}, limits {g_pos:.6g} (to VS, Eq. 3) / {g_neg:.6g} (to GND, Eq. 4), BW {v['bw']:g} Hz, "
                    f"offset {off:.3g} %, RSS {tot:.3g} % (Eq. 7-8) -> {'FAIL: ' + '; '.join(why) if why else 'pass'}")
        if not why:
            best = d
    if best is None:
        say("gain", "no device passes; lower R_sense or the gain, or relax the requirement")
        return out
    out["device"] = best["part"]
    v = best["values"]
    g = v["gain"]
    say("gain", f"chosen {best['part']} (highest gain that passes)")

    rd = req.get("ref_divider")
    if rd and vref > 0:
        p = {"ri": v["ri"], "rf": v["rf"]}
        vcms = req.get("vcm") or []
        if not vcms:
            say("ref", "single_stage REF error depends on Vcm: give vcm"); return out
        signal = imax * rs
        cands = []
        for rb in cc.series_values(rd.get("series", "E96"), 100, 1e6):
            ra = cc.nearest(rb * (rd["top_volts"] / vref - 1), rd.get("series", "E96"))
            vx, rx = cc.thevenin(rd["top_volts"], ra, rb)
            if abs(vx - vref) / vref * 100 > rd.get("vref_tol_pct", 1.0):
                continue
            worst = max(abs(cc.ref_error("single_stage", p, rx, vx, signal, vc)["total"]) for vc in vcms)
            pct = worst / g / signal * 100
            if pct <= rd["error_max_pct"]:
                cands.append((rx, ra, rb, vx, pct, worst))
        if cands:
            cands.sort(reverse=True)
            out["ref_divider"] = cands[:5]
            for rx, ra, rb, vx, pct, worst in cands[:5]:
                say("ref", f"Ra {ra:g} / Rb {rb:g}: Vref {vx:.5g} V, Rx {rx:.5g} ohm, divider current {rd['top_volts']/(ra+rb)*1e6:.4g} uA, "
                           f"worst REF error {worst*1e3:.4g} mV at OUT = {pct:.3g} % of the {imax:g} A signal (SBOA551 Eq. 12, Vcm {vcms})")
        else:
            say("ref", f"no divider in {rd.get('series', 'E96')} 100..1M meets {rd['error_max_pct']:g} %: drive REF from a buffer or "
                       f"reference IC (SBOA551 Table 4-1 p.9)")

    if req.get("input_fc"):
        fc = req["input_fc"]
        for r in cc.series_values("E6", 1, 10):
            c = cc.nearest(1 / (2 * 3.141592653589793 * 2 * r * fc), "E12")
            gef = cc.ina181_gain_error_factor(v["r_int"], r) if best["filter"] == "ina181_eq5" else None
            say("input", f"R_F {r:g} ohm per leg, C_F {c:.3g} F: fc {cc.input_filter_fc(r, c):.5g} Hz (p.25)"
                         + (f", added gain error {(1-gef)*100:.3g} % (Eq. 5-6)" if gef is not None else ", gain error: no device formula"))
    if req.get("output_fc"):
        fc = req["output_fc"]
        for r in req.get("output_r") or [10.0, 22.0, 47.0, 100.0, 220.0, 470.0, 1000.0]:
            c = cc.nearest(1 / (2 * 3.141592653589793 * r * fc), "E12")
            say("output", f"R {r:g} ohm, C {c:.3g} F: fc {cc.rc_fc(r, c):.5g} Hz (theory; ADC sampling load not modelled)")
    return out


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 2:
        print(__doc__)
        return 2
    try:
        devs = [csa_device.load(p) for p in argv[1:]]
    except csa_device.DeviceError as e:
        print(f"REFUSED: {e}")
        return 1
    if len({d["topology"] for d in devs}) != 1 or devs[0]["topology"] != "single_stage":
        print("REFUSED: selection is written for single_stage devices only")
        return 1
    res = select(json.loads(Path(argv[0]).read_text()), devs)
    import ledger
    for step, text in res["steps"]:
        fid = ledger.record_fact("csa_select", argv, "derived", "", 0, 0, f"select.{step}", text, text=text, tool_path=__file__)
        print(f"{('[' + fid + '] ') if fid else ''}[{step}] {text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
