#!/usr/bin/env python3
"""spec.py: asynchronous serial (UART 8N1) as numbers, and the comparison of a software UART's measurements with it (2026-12-03).

Chip-neutral and firmware-neutral: no import of firmware/ or periph/. The measurements come from soft_serial/escape32_boot.py (or any other extractor) as plain numbers.
Scope: bit rate and its error, sample point, frame layout (start / data / parity / stop), bit order, idle level of a single-wire line, receive timeout.
Not here: which pin, which timer, which code line (the extractor gives those in each measurement's "source").

check_uart(m) -> {"findings": [...], "counts": {...}}; a finding is {"item", "status", "measured", "spec", "text"}, status as in dshot/spec.py:
  match | differ | missing (nothing measured) | measured (the specification gives no number)
Every text starts with the conclusion. Standard library only."""
from __future__ import annotations

FRAME_8N1 = {"start_level": 0, "data_bits": 8, "parity_bits": 0, "stop_level": 1, "stop_bits": 1}
BIT_ORDER = "LSB first"
SAMPLE_POINT = 0.5               # middle of the bit, counted from the start-bit falling edge
SAMPLE_TOLERANCE = 0.05
BAUD_ERROR_LIMIT_PCT = 2.0       # [inference] a common per-side budget: the receiver samples the stop bit 9.5 bits after the edge; the whole link tolerates about +-5 %,
                                 # split between both ends. Not a number of a standard document.


def baud_error_pct(clock_hz: float, bit_ticks: int, nominal_baud: float) -> float:
    return (clock_hz / bit_ticks - nominal_baud) / nominal_baud * 100.0


def _f(item, status, measured, spec_value, text):
    return {"item": item, "status": status, "measured": measured, "spec": spec_value, "text": text}


def _src(m, key):
    s = (m.get("source") or {}).get(key)
    return f" ({s})" if s else ""


def check_uart(m: dict) -> dict:
    """m: nominal_baud, clock_hz, rx_bit_ticks, rx_sample_ticks, tx_bit_ticks, start_level, data_bits, parity_bits, stop_level, frame_error_action,
    rx_bit_order, tx_bit_order, idle_pull, timeout_s, tx_last_stop_hold_ticks, tx_release, rx_retime, source {key: text}. A key that is absent or None is reported as missing."""
    out = []
    nominal, clock = m.get("nominal_baud"), m.get("clock_hz")
    for path in ("rx", "tx"):
        ticks = m.get(f"{path}_bit_ticks")
        item = f"{path} bit rate"
        if not (ticks and clock and nominal):
            out.append(_f(item, "missing", None, nominal, f"{path.upper()} bit rate not established: the build gives no bit period in timer ticks or no clock{_src(m, path + '_bit_ticks')}"))
            continue
        err = baud_error_pct(clock, ticks, nominal)
        status = "match" if abs(err) <= BAUD_ERROR_LIMIT_PCT else "differ"
        out.append(_f(item, status, round(clock / ticks, 1), nominal,
                      f"{path.upper()} bit rate {status}: {clock} Hz / {ticks} ticks = {clock / ticks:.1f} bit/s, {err:+.3f} % from {nominal} "
                      f"(limit +-{BAUD_ERROR_LIMIT_PCT} % per side, [inference]){_src(m, path + '_bit_ticks')}"))
    ticks, sample = m.get("rx_bit_ticks"), m.get("rx_sample_ticks")
    if ticks and sample is not None:
        frac = sample / ticks
        status = "match" if abs(frac - SAMPLE_POINT) <= SAMPLE_TOLERANCE else "differ"
        out.append(_f("rx sample point", status, round(frac, 4), SAMPLE_POINT,
                      f"RX sample point {status}: compare at {sample} of {ticks} ticks = {frac:.4f} bit after the counter restarts (spec {SAMPLE_POINT} +-{SAMPLE_TOLERANCE}); "
                      f"the counter restart is the start-edge only if the source says so{_src(m, 'rx_sample_ticks')}"))
    else:
        out.append(_f("rx sample point", "missing", None, SAMPLE_POINT, f"RX sample point not established{_src(m, 'rx_sample_ticks')}"))
    for key, want in FRAME_8N1.items():
        got = m.get(key)
        if got is None:
            out.append(_f(key, "missing", None, want, f"{key} not established{_src(m, key)}"))
        else:
            status = "match" if got == want else "differ"
            out.append(_f(key, status, got, want, f"{key} {status}: {got} (8N1: {want}){_src(m, key)}"))
    for path in ("rx", "tx"):
        got = m.get(f"{path}_bit_order")
        if not got:
            out.append(_f(f"{path} bit order", "missing", None, BIT_ORDER, f"{path.upper()} bit order not established{_src(m, path + '_bit_order')}"))
        else:
            status = "match" if got == BIT_ORDER else "differ"
            out.append(_f(f"{path} bit order", status, got, BIT_ORDER, f"{path.upper()} bit order {status}: {got} (UART: {BIT_ORDER}){_src(m, path + '_bit_order')}"))
    pull = m.get("idle_pull")
    if pull is None:
        out.append(_f("idle level", "missing", None, "HIGH", f"idle level not established: no pull setting of the pin found{_src(m, 'idle_pull')}"))
    elif pull == "up":
        out.append(_f("idle level", "match", "pull-up", "HIGH", f"idle level match: the pin has its internal pull-up while receiving, the line idles HIGH{_src(m, 'idle_pull')}"))
    else:
        out.append(_f("idle level", "differ", f"pull {pull}", "HIGH",
                      f"idle level differ: the pin has no internal pull-up while receiving (pull {pull}); the line idles HIGH only with an external pull-up or a driving peer{_src(m, 'idle_pull')}"))
    # the last stop bit: UART needs the line HIGH for at least one bit after the last data bit; a transmitter that releases the pin earlier relies on the pull
    hold, bit = m.get("tx_last_stop_hold_ticks"), m.get("tx_bit_ticks")
    if hold is None or not bit:
        out.append(_f("last stop bit", "missing", None, "HIGH >= 1 bit", f"last stop bit not established: how long the transmitter drives it is not known{_src(m, 'tx_last_stop_hold_ticks')}"))
    elif hold >= bit:
        out.append(_f("last stop bit", "match", hold, bit, f"last stop bit match: driven HIGH {hold} ticks = a full bit ({bit}) before the pin is released{_src(m, 'tx_last_stop_hold_ticks')}"))
    else:
        pull = m.get("idle_pull")
        status = "match" if pull == "up" else "differ"
        out.append(_f("last stop bit", status, hold, bit,
                      f"last stop bit {status}: driven HIGH only {hold} of {bit} ticks, then the pin is released ({m.get('tx_release') or 'release line not found'}); "
                      + ("the internal pull-up keeps it HIGH" if pull == "up" else f"with pull {pull} the rest of the stop bit is HIGH only by an external pull-up or the peer")
                      + _src(m, "tx_last_stop_hold_ticks")))
    rt = m.get("rx_retime")
    out.append(_f("rx re-timing", "measured" if rt else "missing", rt, "start edge",
                  (f"rx re-timing measured: {rt}. UART aligns the sample grid at the start edge; a receiver that also re-times on later falling edges (data 1->0 transitions) "
                   "tolerates a larger bit-rate difference inside a byte (8N1: no falling edge from the last 1->0 data transition to the stop bit)" if rt else "rx re-timing not established")
                  + _src(m, "rx_retime")))
    for key in ("frame_error_action", "timeout_s"):
        got = m.get(key)
        out.append(_f(key, "measured" if got is not None else "missing", got, None,
                      f"{key} measured: {got}{_src(m, key)}" if got is not None else f"{key} not established{_src(m, key)}"))
    counts = {}
    for f in out:
        counts[f["status"]] = counts.get(f["status"], 0) + 1
    return {"findings": out, "counts": counts}


# I2C limits, standard / fast mode: TPS65224-Q1 datasheet SLVSH31A, I2C timing table (positions 13.2-13.10), as recorded in the vault note
# "TPS65224-Q1 ... 資料表分析 (SLVSH31A)". They are the limits that part accepts as an I2C target; the NXP I2C specification itself was not read.
I2C_LIMITS = {"standard": {"f_scl_khz": 100, "t_low_us": 4.7, "t_high_us": 4.0, "t_su_dat_us": 0.25, "t_hd_sta_us": 4.0, "t_su_sto_us": 4.0},
              "fast": {"f_scl_khz": 400, "t_low_us": 1.3, "t_high_us": 0.6, "t_su_dat_us": 0.1, "t_hd_sta_us": 0.6, "t_su_sto_us": 0.6}}
I2C_BIT_ORDER = "MSB first"


def check_i2c(m: dict) -> dict:
    """m: tx/rx_scl_high_us, tx/rx_scl_low_us (shortest programmed phase), t_hd_sta_us, t_su_sto_us, t_su_dat_us, start_sda_fall_while_scl_high,
    stop_sda_rise_while_scl_high, tx_ack_sampled_scl_high, rx_data_sampled_scl_high, open_drain, internal_pull_up, bit_order_tx/rx. Durations are lower bounds
    (programmed delays only), so a "match" on a minimum holds for the real waveform too; a frequency computed from them is an upper bound."""
    out = []
    for path in ("tx", "rx"):
        hi, lo = m.get(f"{path}_scl_high_us"), m.get(f"{path}_scl_low_us")
        if not (hi and lo):
            out.append(_f(f"{path} SCL", "missing", None, None, f"{path.upper()} SCL timing not established")); continue
        f_khz = 1000.0 / (hi + lo)
        mode = "standard" if f_khz <= I2C_LIMITS["standard"]["f_scl_khz"] else "fast" if f_khz <= I2C_LIMITS["fast"]["f_scl_khz"] else None
        if mode is None:
            out.append(_f(f"{path} SCL", "differ", round(f_khz, 1), 400, f"{path.upper()} SCL differ: at most {f_khz:.1f} kHz, above fast mode 400 kHz")); continue
        L = I2C_LIMITS[mode]
        ok = hi >= L["t_high_us"] and lo >= L["t_low_us"]
        out.append(_f(f"{path} SCL", "match" if ok else "differ", round(f_khz, 1), L["f_scl_khz"],
                      f"{path.upper()} SCL {'match' if ok else 'differ'}: high {hi:g} us, low {lo:g} us (programmed delays, lower bounds) -> at most {f_khz:.1f} kHz, "
                      f"{mode} mode (limits t_HIGH >= {L['t_high_us']} us, t_LOW >= {L['t_low_us']} us, f <= {L['f_scl_khz']} kHz)"))
    L = I2C_LIMITS["standard"]
    for key, item, lim in (("t_hd_sta_us", "START hold", L["t_hd_sta_us"]), ("t_su_sto_us", "STOP setup", L["t_su_sto_us"]), ("t_su_dat_us", "data setup", L["t_su_dat_us"])):
        v = m.get(key)
        out.append(_f(item, "missing" if v is None else "match" if v >= lim else "differ", v, lim,
                      f"{item} not established" if v is None else f"{item} {'match' if v >= lim else 'differ'}: {v:g} us (lower bound), standard-mode minimum {lim} us"))
    for key, item, want in (("start_sda_fall_while_scl_high", "START condition", "SDA falls while SCL is high"),
                            ("stop_sda_rise_while_scl_high", "STOP condition", "SDA rises while SCL is high"),
                            ("tx_ack_sampled_scl_high", "ACK sample", "SDA read while SCL is high"),
                            ("rx_data_sampled_scl_high", "RX data sample", "SDA read while SCL is high")):
        v = m.get(key)
        out.append(_f(item, "missing" if v is None else "match" if v else "differ", v, want,
                      f"{item} {'not established' if v is None else 'match' if v else 'differ'}: {want}" + ("" if v in (None, True) else " is not what the code does")))
    for path in ("tx", "rx"):
        got = m.get(f"bit_order_{path}")
        out.append(_f(f"{path} bit order", "missing" if not got else "match" if got == I2C_BIT_ORDER else "differ", got, I2C_BIT_ORDER,
                      f"{path.upper()} bit order {'not established' if not got else ('match' if got == I2C_BIT_ORDER else 'differ') + ': ' + got} (I2C: {I2C_BIT_ORDER})"))
    od, pu = m.get("open_drain"), m.get("internal_pull_up")
    out.append(_f("open drain", "match" if od else "differ" if od is False else "missing", od, True,
                  "open drain match: the pads are configured open-drain; the HIGH level comes from pull-ups" + ("" if pu else " (no internal pull-up configured: external pull-ups needed)")
                  if od else "open drain not configured: a pin driving HIGH can fight a target pulling LOW"))
    counts = {}
    for f in out:
        counts[f["status"]] = counts.get(f["status"], 0) + 1
    return {"findings": out, "counts": counts}
