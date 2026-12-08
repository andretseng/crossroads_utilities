"""Equations of the current-sense amplifier (CSA) front end. Pure functions, SI units (V, A, ohm, F, Hz). Standard library only.

Sources (each function names its own):
  SBOA551  TI "Driving Voltage Reference Pins of Current-Sensing Amplifiers" (June 2022)
  SBOS793H TI INAx181 datasheet (Rev. H, Nov 2023)
  theory   first-order RC circuit theory (not from a document)
"""
from __future__ import annotations

import math
import re

TOPOLOGIES = ("single_stage", "diff_buffer", "vfb_multistage", "cfb_multistage")

# --------------------------------------------------------------------------- component values

_PREFIX = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "": 1.0, "r": 1.0, "R": 1.0,
           "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}
_VALUE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([pnuµμmrRkKMG]?)(\d*)\s*(?:ohms?|Ω|F|f)?(?=$|[\s/_,;(])")


def parse_value(text: str) -> float | None:
    """'10k' 4k7 '0R001' '1m' '100nF/50V' '4.7 uF' '10K 1%' -> SI value; None when the text does not start with a value.
    For a resistor 'm' is milli-ohm; for a capacitor 'm' is milli-farad (never used): the caller knows the part."""
    m = _VALUE.match(text or "")
    if not m:
        return None
    whole, prefix, frac = m.groups()
    if frac and "." in whole:
        return None                                            # '4.7k7' is not a value
    return float(f"{whole}.{frac}" if frac else whole) * _PREFIX[prefix]


E_SERIES = {
    "E6": [1.0, 1.5, 2.2, 3.3, 4.7, 6.8],
    "E12": [1.0, 1.2, 1.5, 1.8, 2.2, 2.7, 3.3, 3.9, 4.7, 5.6, 6.8, 8.2],
    "E24": [1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0, 3.3, 3.6, 3.9, 4.3, 4.7, 5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1],
    "E96": [float(x) for x in """
1.00 1.02 1.05 1.07 1.10 1.13 1.15 1.18 1.21 1.24 1.27 1.30 1.33 1.37 1.40 1.43 1.47 1.50 1.54 1.58 1.62 1.65 1.69 1.74
1.78 1.82 1.87 1.91 1.96 2.00 2.05 2.10 2.15 2.21 2.26 2.32 2.37 2.43 2.49 2.55 2.61 2.67 2.74 2.80 2.87 2.94 3.01 3.09
3.16 3.24 3.32 3.40 3.48 3.57 3.65 3.74 3.83 3.92 4.02 4.12 4.22 4.32 4.42 4.53 4.64 4.75 4.87 4.99 5.11 5.23 5.36 5.49
5.62 5.76 5.90 6.04 6.19 6.34 6.49 6.65 6.81 6.98 7.15 7.32 7.50 7.68 7.87 8.06 8.25 8.45 8.66 8.87 9.09 9.31 9.53 9.76""".split()],                  # IEC 60063
}


def series_values(series: str, lo: float, hi: float) -> list[float]:
    """Every value of an E series in [lo, hi]."""
    out = []
    for dec in range(math.floor(math.log10(lo)) - 1, math.ceil(math.log10(hi)) + 1):
        for b in E_SERIES[series]:
            v = round(b * 10 ** dec, 12)
            if lo * (1 - 1e-9) <= v <= hi * (1 + 1e-9):
                out.append(v)
    return sorted(set(out))


def nearest(value: float, series: str) -> float:
    return min(series_values(series, value / 10, value * 10), key=lambda v: abs(math.log(v / value)))


def floor_value(value: float, series: str) -> float:
    """Largest series value not above value."""
    return max(v for v in series_values(series, value / 100, value) if v <= value * (1 + 1e-12))


# --------------------------------------------------------------------------- REF drive (SBOA551)

def thevenin(v_top: float, ra: float, rb: float, v_bottom: float = 0.0) -> tuple[float, float]:
    """Divider Ra (to v_top) over Rb (to v_bottom) -> (Vref_x, Rx). SBOA551 Eq. 8-9, p.10."""
    return v_bottom + (v_top - v_bottom) * rb / (ra + rb), ra * rb / (ra + rb)


def internal_resistors_single_stage(gain: float, r_int: float) -> dict:
    """Ri = R_INT, Rf = G * R_INT: SBOA551 Eq. 20, p.14 (single-stage: gain = Rf / Ri)."""
    return {"ri": r_int, "rf": gain * r_int}


def ref_error(topology: str, p: dict, rx: float, vref_x: float, vdiff: float, vcm: float | None = None) -> dict:
    """Output error from a REF source of Thevenin resistance rx, split in its three terms (output-referred, V).
      single_stage   SBOA551 Eq. 12, p.11   p: ri, rf                 needs vcm (input common mode)
      diff_buffer    SBOA551 Eq. 19, p.13   p: ri, rf, ri2            needs vcm
      vfb_multistage SBOA551 Eq. 15, p.12   p: ri2, rf2, g1, vcm2
      cfb_multistage SBOA551 Eq. 18, p.13   p: rl, rf, ri, vbias
    m = C / (1 + C), C = rx / (sum of the resistors the REF pin sees)."""
    if topology in ("single_stage", "diff_buffer"):
        if vcm is None:
            raise ValueError(f"{topology}: the error depends on the input common-mode voltage; give vcm")
        total_r, v_cm = p["ri"] + p["rf"], vcm
        k = 1.0 if topology == "single_stage" else 1 + 2 * (1 + p["rf"] / p["ri"]) * p["rf"] / p["ri2"]
        d = k * vdiff / 2
    elif topology == "vfb_multistage":
        total_r, v_cm, d = p["ri2"] + p["rf2"], p["vcm2"], vdiff * p["g1"] / 2
    elif topology == "cfb_multistage":
        total_r, v_cm, d = p["rl"] + p["rf"], p["vbias"], vdiff / 2 * p["rl"] / p["ri"]
    else:
        raise ValueError(f"unknown topology {topology!r}; known: {', '.join(TOPOLOGIES)}")
    c = rx / total_r
    m = c / (1 + c)
    terms = {"err_vref": -m * vref_x, "err_vcm": m * v_cm, "err_vdiff": m * d}
    return {"c": c, "m": m, "r_seen": total_r, "vcm_term": v_cm, **terms, "total": sum(terms.values())}


def ref_error_shared(vref_x: float, rx: float, loads: list[tuple[float, float]]) -> float:
    """REF node error (V) when one Thevenin source (vref_x, rx) drives N single-stage CSAs. Each CSA is a resistor
    Ri+Rf from REF to its IN+ voltage vp = Vcm + Vdiff/2 (the circuit model of SBOA551 Fig. 5-2 / Eq. 10); the node is solved
    by Kirchhoff. Vout = G*Vdiff + V_node, so the output error of every CSA is V_node - vref_x. With one load it is Eq. 12
    (test). Shared REF is not analysed in SBOA551: this is that model extended, labelled theory."""
    g_sum = 1 / rx + sum(1 / r for r, _ in loads)
    return sum((vp - vref_x) / r for r, vp in loads) / g_sum


# --------------------------------------------------------------------------- range (SBOS793H)

def gain_limits(i_pos: float, i_neg: float, r_sense: float, vs: float, vsp_drop: float, vsn: float, vref: float) -> tuple[float, float]:
    """Largest gain before the output swings into a rail: positive I_pos (Eq. 3, p.24) and negative I_neg (Eq. 4 rearranged for a
    bidirectional current below VREF). i_neg is a magnitude; 0 means unidirectional (no limit from that side)."""
    g_pos = (vs - vsp_drop - vref) / (i_pos * r_sense) if i_pos > 0 else math.inf
    g_neg = (vref - vsn) / (i_neg * r_sense) if i_neg > 0 else math.inf
    return g_pos, g_neg


def current_range(gain: float, r_sense: float, vs: float, vsp_drop: float, vsn: float, vref: float) -> tuple[float, float]:
    """(I at the positive swing limit, I at the negative swing limit) for Vout = G*I*Rsense + Vref (SBOS793H p.24, Eq. 3-4)."""
    return (vs - vsp_drop - vref) / (gain * r_sense), (vsn - vref) / (gain * r_sense)


def offset_error_pct(vos: float, i: float, r_sense: float) -> float:
    """SBOS793H Eq. 7, p.31."""
    return vos / (i * r_sense) * 100


def rss(*pct: float) -> float:
    """SBOS793H Eq. 8, p.31: root-sum-square of uncorrelated errors."""
    return math.sqrt(sum(x * x for x in pct))


# --------------------------------------------------------------------------- filters

def input_filter_fc(r_leg: float, c_diff: float, c_cm: float = 0.0) -> float:
    """Differential cutoff of a series R per leg with C_F across the inputs: 1/(2*pi*(R_F+R_F)*C_F), SBOS793H Fig. 8-2, p.25.
    Common-mode caps from each input to GND add C_cm/2 to the differential capacitance (theory: the two in series)."""
    return 1 / (2 * math.pi * 2 * r_leg * (c_diff + c_cm / 2))


def ina181_gain_error_factor(r_int: float, r_f: float) -> float:
    """SBOS793H Eq. 5, p.25 (INAx181 only: 1250 is that device's bias network constant)."""
    return 1250 * r_int / (1250 * r_f + 1250 * r_int + r_f * r_int)


def rc_fc(r: float, c: float) -> float:
    """First-order RC low-pass: 1/(2*pi*R*C) (theory)."""
    return 1 / (2 * math.pi * r * c)
