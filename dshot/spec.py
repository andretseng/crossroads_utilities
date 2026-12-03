#!/usr/bin/env python3
"""spec.py: the DShot / Bidirectional DShot specification as numbers, and the comparison of a firmware's measurements with it (2026-12-03).

Chip-neutral and firmware-neutral: no import of firmware/ or periph/. The measurements come from dshot/escape32.py (or any other extractor) as plain numbers.
Scope: bit rate, decode threshold, reply rate, reply delay, GCR table, CRC result, eRPM limit. Not established here: frame layout, edge counts, polarity handling
(structure of the code: dshot/escape32.py) and which timer clock the numbers rest on (periph/timer_gptimer/).

check_spec(measurements) -> {"findings": [...], "counts": {...}}; a finding is {"item", "status", "measured", "spec", "text"}:
  status "match"    the measurement equals the specification within its tolerance
  status "differ"   the measurement is another number than the specification gives
  status "missing"  the firmware build has no such quantity (nothing measured)
  status "measured" the specification gives no number; the measurement is reported as it is
Every text starts with the conclusion. Standard library only."""
from __future__ import annotations

GCR = [0x19, 0x1b, 0x12, 0x13, 0x1d, 0x15, 0x16, 0x17, 0x1a, 0x09, 0x0a, 0x0b, 0x1e, 0x0d, 0x0e, 0x0f]    # DShot / BLHeli GCR nibble table
RATES = {0: "DShot150", 1: "DShot300", 2: "DShot600", 3: "DShot1200"}
BIT_HIGH_1 = 0.75               # a 1 is high for 3/4 of the bit
BIT_HIGH_0 = 0.375              # a 0 is high for 3/8 of the bit
DECODE_THRESHOLD = 0.5          # the decode threshold lies between the two high times; 1/2 bit is the nominal value
REPLY_BIT_FRACTION = 0.8        # a reply bit lasts 4/5 of a DShot bit: the reply rate is 5/4 of the DShot rate
REPLY_RATE_MULT = 1.25
REPLY_DELAY_US = 30.0           # the reply starts about 30 us after the frame
ERPM_MAX = 511 << 7             # 9-bit mantissa, exponent up to 7
TOLERANCE = {"threshold": 0.05, "reply_fraction": 0.05, "reply_delay_us": 1.0}


def bit_rate(m: int) -> int:
    """DShot bit rate in bit/s for rate index m (0 = DShot150 ... 3 = DShot1200)."""
    return 150000 << m


def crc(value: int, inverted: bool) -> int:
    """The specification CRC of a 12-bit value: XOR of its three nibbles, inverted for Bidirectional DShot, low 4 bits."""
    c = (value ^ (value >> 4) ^ (value >> 8)) & 0xf
    return (~c & 0xf) if inverted else c


def _f(item, status, measured, spec, text):
    return {"item": item, "status": status, "measured": measured, "spec": spec, "text": text}


def check_spec(measurements: dict) -> dict:
    """measurements: {"clock_hz": int, "rates": [{"m", "frame_gap_ticks", "threshold_ticks" | None, "reply_bit_ticks"}], "reply_delay_ticks": int | None,
    "gcr_values": list | None, "crc_mismatches": int | None, "erpm_max": int | None (optional: absent = not checked)}. A key that is absent or None is reported as missing, except erpm_max."""
    clock = measurements["clock_hz"]
    out = []
    for r in measurements.get("rates", []):
        name = RATES[r["m"]]
        bit_ticks = clock / bit_rate(r["m"])
        gap_bits = r["frame_gap_ticks"] / bit_ticks
        out.append(_f(f"{name} frame gap", "measured", round(gap_bits, 3), None,
                      f"{name} frame-gap timeout is {round(gap_bits, 3)} DShot bit periods ({r['frame_gap_ticks']} ticks of {round(bit_ticks, 3)} ticks per bit); the specification gives no number"))
        if r.get("threshold_ticks") is None:
            out.append(_f(f"{name} decode threshold", "missing", None, DECODE_THRESHOLD, f"{name} decode threshold is missing: no compiled line derives it from the frame-gap value"))
        else:
            frac = r["threshold_ticks"] / bit_ticks
            inside = BIT_HIGH_0 < frac < BIT_HIGH_1
            ok = abs(frac - DECODE_THRESHOLD) <= TOLERANCE["threshold"]
            out.append(_f(f"{name} decode threshold", "match" if ok else "differ", round(frac, 3), DECODE_THRESHOLD,
                          f"{name} decode threshold {'matches' if ok else 'differs from'} the specification: {round(frac, 3)} of a bit (nominal {DECODE_THRESHOLD}; a 1 is high {BIT_HIGH_1}, a 0 is high {BIT_HIGH_0}); "
                          f"it is {'inside' if inside else 'outside'} the interval ({BIT_HIGH_0}, {BIT_HIGH_1})"))
        if r.get("reply_bit_ticks") is None:                           # the firmware's reply bit time is not known (e.g. its variable is set but never read)
            out.append(_f(f"{name} reply rate", "missing", None, REPLY_BIT_FRACTION,
                          f"{name} reply rate not established: {measurements.get('reply_unread') or 'no reply bit time was measured'} (specification {REPLY_RATE_MULT} x the DShot rate)"))
            continue
        frac = r["reply_bit_ticks"] / bit_ticks
        mult = 1 / frac
        ok = abs(frac - REPLY_BIT_FRACTION) <= TOLERANCE["reply_fraction"]
        out.append(_f(f"{name} reply rate", "match" if ok else "differ", round(frac, 3), REPLY_BIT_FRACTION,
                      f"{name} reply bit rate {'matches' if ok else 'differs from'} the specification: {round(mult, 3)} x the DShot rate ({round(frac, 3)} of a DShot bit time; specification {REPLY_RATE_MULT} x, {REPLY_BIT_FRACTION})"))
    ticks = measurements.get("reply_delay_ticks")
    if ticks is None:
        out.append(_f("reply delay", "missing", None, REPLY_DELAY_US, "reply delay is missing: no compiled line sets it (specification: about 30 us)"))
    else:
        us = ticks / clock * 1e6
        ok = abs(us - REPLY_DELAY_US) <= TOLERANCE["reply_delay_us"]
        out.append(_f("reply delay", "match" if ok else "differ", round(us, 2), REPLY_DELAY_US,
                      f"reply delay {'matches' if ok else 'differs from'} the specification: {round(us, 2)} us (specification about {REPLY_DELAY_US} us)"))
    gcr = measurements.get("gcr_values")
    if gcr is None:
        out.append(_f("gcr table", "missing", None, GCR, "gcr table is missing: no compiled line holds it"))
    else:
        bad = [i for i in range(max(len(gcr), len(GCR))) if i >= len(gcr) or i >= len(GCR) or gcr[i] != GCR[i]]
        out.append(_f("gcr table", "match" if not bad else "differ", gcr, GCR,
                      "gcr table equals the specification table" if not bad else f"gcr table differs from the specification table at entries {bad}"))
    mism = measurements.get("crc_mismatches")
    if mism is None:
        out.append(_f("crc", "missing", None, 0, "crc run is missing: the function was not compiled and run"))
    else:
        out.append(_f("crc", "match" if mism == 0 else "differ", mism, 0,
                      f"dshotcrc {'equals' if mism == 0 else 'differs from'} the specification CRC: {mism} mismatches on all 8192 inputs"))
    erpm = measurements.get("erpm_max")
    if "erpm_max" not in measurements:
        pass                                                  # an extractor that does not read the limit from the firmware does not report it
    elif erpm is None:
        out.append(_f("erpm max", "missing", None, ERPM_MAX, "eRPM limit is missing"))
    else:
        out.append(_f("erpm max", "match" if erpm == ERPM_MAX else "differ", erpm, ERPM_MAX,
                      f"eRPM limit {'equals' if erpm == ERPM_MAX else 'differs from'} the specification: {erpm} (9-bit mantissa, exponent up to 7: {ERPM_MAX})"))
    counts = {s: sum(1 for x in out if x["status"] == s) for s in ("match", "differ", "missing", "measured")}
    return {"findings": out, "counts": counts}
