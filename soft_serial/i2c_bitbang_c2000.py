#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""i2c_bitbang_c2000.py PROJECT --build B FILE [--json] : the waveform of a delay-driven bit-banged I2C master on C2000 (driverlib GPIO_writePin /
GPIO_readPin / DEVICE_DELAY_US), and its comparison with the I2C timing limits (soft_serial/spec.py check_i2c) (2026-12-04).

C2000 (cl2000) has no AST in this tool set, so this reads the file text (comments removed) and fails loudly on anything it does not model:
preprocessor branches inside the file, a loop whose count is not a literal, a call it cannot follow, a delay that is not a literal or macro.
How it decides:
  - SDA is the pin the code reads with GPIO_readPin; SCL is the other written pin (behaviour, not the macro names);
  - time advances only by DEVICE_DELAY_US(x), x evaluated by the build compiler (c_eval.py); the time of GPIO writes, calls and loop control is NOT counted,
    so every duration printed is the programmed delay sum, a lower bound of the real one;
  - an if / else whose branches both write the same pin with the same delays is one step whose level depends on the data ("D").
Standard library only."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import spec  # noqa: E402

FN = re.compile(r"^[A-Za-z_][\w\s\*]*?\b(\w+)\s*\(([^;{}]*)\)\s*\{", re.M)


class Unsupported(Exception):
    pass


def strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def functions(text: str) -> dict[str, dict]:
    out = {}
    for m in FN.finditer(text):
        i, depth = m.end(), 1
        while depth and i < len(text):
            depth += {"{": 1, "}": -1}.get(text[i], 0); i += 1
        out[m.group(1)] = {"body": text[m.end():i - 1], "line": text.count("\n", 0, m.start()) + 1}
    return out


def statements(body: str) -> list:
    """Top-level statements: strings, ("for", count_text, [stmts]) or ("if", cond, [then], [else])."""
    out, i, s = [], 0, body
    while i < len(s):
        while i < len(s) and s[i] in " \t\n;":
            i += 1
        if i >= len(s):
            break
        m = re.match(r"(for|if|while)\s*\(", s[i:])
        if m:
            j, depth = i + m.end(), 1
            while depth:
                depth += {"(": 1, ")": -1}.get(s[j], 0); j += 1
            head = s[i + m.end():j - 1]
            blk, j = _block(s, j)
            if m.group(1) == "for":
                c = re.fullmatch(r"\s*\w+\s*=\s*0U?\s*;\s*\w+\s*<\s*(\d+)U?\s*;\s*\w+\+\+\s*", head)
                if not c:
                    raise Unsupported(f"loop `for({head})` has no literal count")
                out.append(("for", int(c.group(1)), statements(blk)))
            elif m.group(1) == "while":
                raise Unsupported(f"`while({head})` is not modelled")
            else:
                k = j
                while k < len(s) and s[k] in " \t\n":
                    k += 1
                els = []
                if s.startswith("else", k):
                    els, j = _block(s, k + 4)
                    els = statements(els)
                out.append(("if", head.strip(), statements(blk), els))
            i = j
            continue
        j = s.find(";", i)
        j = len(s) if j < 0 else j
        out.append(" ".join(s[i:j].split())); i = j + 1
    return out


def _block(s: str, j: int) -> tuple[str, int]:
    while s[j] in " \t\n":
        j += 1
    if s[j] != "{":
        k = s.find(";", j)
        return s[j:k + 1], k + 1
    depth, k = 1, j + 1
    while depth:
        depth += {"{": 1, "}": -1}.get(s[k], 0); k += 1
    return s[j + 1:k - 1], k


class Sim:
    def __init__(self, fns: dict, delay_us):
        self.fns, self.delay_us = fns, delay_us

    def run(self, name: str, depth: int = 0) -> list[tuple]:
        """[(t_us, kind, pin, level)] kind = write | read; t counts only DEVICE_DELAY_US."""
        if depth > 6:
            raise Unsupported(f"call depth at {name}()")
        self.t, self.ev = 0.0, []
        self._block(statements(self.fns[name]["body"]), depth)
        return self.ev

    def _block(self, stmts, depth, level_tag=None):
        for st in stmts:
            if isinstance(st, tuple) and st[0] == "for":
                for _ in range(st[1]):
                    self._block(st[2], depth, level_tag)
            elif isinstance(st, tuple):
                self._stmt(st[1], depth)                           # a read in the condition, e.g. if (GPIO_readPin(SDA) != 0U)
                t0, e0 = self.t, list(self.ev)
                self._block(st[2], depth, level_tag)
                then = (self.t - t0, [(k, p) for _, k, p, _ in self.ev[len(e0):]])
                if st[3]:
                    self.t = t0; self.ev = e0
                    self._block(st[3], depth, level_tag)
                    other = (self.t - t0, [(k, p) for _, k, p, _ in self.ev[len(e0):]])
                    if other == then:                              # same pins and delays: one step, level from the data
                        self.ev = e0 + [(t, k, p, "D" if k == "write" else lv) for t, k, p, lv in self.ev[len(e0):]]
                    else:
                        raise Unsupported(f"if ({st[1]}): branches differ in pins or delays")
                elif then[0] or then[1]:
                    if any(k == "write" for k, _ in then[1]):
                        self.ev = e0 + [(t, k, p, "D" if k == "write" else lv) for t, k, p, lv in self.ev[len(e0):]]
                        self.t = t0 + then[0]
            else:
                self._stmt(st, depth)

    def _stmt(self, st: str, depth):
        for m in re.finditer(r"GPIO_writePin\s*\(\s*(\w+)\s*,\s*(\w+)\s*\)|GPIO_readPin\s*\(\s*(\w+)\s*\)|DEVICE_DELAY_US\s*\(\s*(\w+)\s*\)|\b(\w+)\s*\(", st):
            if m.group(1):
                self.ev.append((self.t, "write", m.group(1), 1 if m.group(2).rstrip("uU") in ("1", "true") else 0))
            elif m.group(3):
                self.ev.append((self.t, "read", m.group(3), None))
            elif m.group(4):
                self.t += self.delay_us(m.group(4))
            elif m.group(5) in self.fns:
                sub = Sim(self.fns, self.delay_us)
                evs = sub.run(m.group(5), depth + 1)
                self.ev = self.ev + [(self.t + t, k, p, lv) for t, k, p, lv in evs]
                self.t += sub.t


def phases(ev: list[tuple], scl: str, sda: str) -> dict:
    """SCL high / low durations, and per SDA change whether SCL was high (START / STOP) or low (data), from one function's events."""
    scl_lv, scl_t, highs, lows, sda_edges, reads = None, None, [], [], [], []
    for t, k, p, lv in ev:
        if k == "read":
            reads.append((t, scl_lv)); continue
        if p == scl and lv != scl_lv:
            if scl_t is not None:
                (highs if scl_lv == 1 else lows).append(t - scl_t)
            scl_lv, scl_t = lv, t
        elif p == sda:
            sda_edges.append((t, lv, scl_lv, (t - scl_t) if scl_t is not None else None))
    return {"scl_high": highs, "scl_low": lows, "sda": sda_edges, "reads": reads}


def analyse(project: Path, build: str, file: str) -> dict:
    src = (project / file).read_text(errors="replace")
    text = strip_comments(src)
    if re.search(r"^\s*#\s*if", text, re.M):
        raise Unsupported(f"{file} has preprocessor branches: not modelled")
    fns = functions(text)
    cache = {}

    def delay_us(name):
        if re.fullmatch(r"\d+U?", name):
            return float(name.rstrip("uU"))
        if name not in cache:
            r = subprocess.run([sys.executable, str(HERE.parent / "firmware" / "c_eval.py"), str(project), "--build", build, "--at", f"{file}:{src.count(chr(10))}", name, "--json"],
                               capture_output=True, text=True, timeout=300)
            try:
                cache[name] = float(json.loads(r.stdout)["results"][0]["value"])
            except (ValueError, KeyError, IndexError):
                raise Unsupported(f"delay {name} not evaluated by the build compiler")
        return cache[name]

    read_pins = {m.group(1) for m in re.finditer(r"GPIO_readPin\s*\(\s*(\w+)", text)}
    write_pins = {m.group(1) for m in re.finditer(r"GPIO_writePin\s*\(\s*(\w+)", text)}
    if len(read_pins) != 1 or len(write_pins) != 2:
        raise Unsupported(f"expected one read pin and two written pins, found read {sorted(read_pins)} write {sorted(write_pins)}")
    sda = next(iter(read_pins)); scl = next(iter(write_pins - read_pins))
    out = {"file": file, "scl": scl, "sda": sda, "functions": {}}
    for name in fns:
        try:
            ev = Sim(fns, delay_us).run(name)
        except Unsupported as exc:
            out["functions"][name] = {"unsupported": str(exc)}; continue
        if not ev:
            continue
        out["functions"][name] = {"line": fns[name]["line"], **phases(ev, scl, sda)}
    pad = re.findall(r"GPIO_setPadConfig\s*\(\s*\w+\s*,\s*([^)]+)\)", text)
    out["pad_config"] = sorted(set(" ".join(p.split()) for p in pad))
    out["bit_order_tx"] = "MSB first" if re.search(r"&\s*0x80U?\b", text) and re.search(r"<<=\s*1", text) else None
    out["bit_order_rx"] = "MSB first" if re.search(r"<<=\s*1U?\s*;", text) and re.search(r"\|=\s*0x0?1U?\b", text) else None
    return out


def measurements(a: dict) -> dict:
    """Numbers for spec.check_i2c from the per-function phases."""
    f = a["functions"]
    tx_hi, tx_lo = grab_by(f, "writeByte", "scl_high"), grab_by(f, "writeByte", "scl_low")
    rx_hi, rx_lo = grab_by(f, "readByte", "scl_high"), grab_by(f, "readByte", "scl_low")
    start = next((v for k, v in f.items() if k.lower().endswith("start") and "sda" in v), None)
    stop = next((v for k, v in f.items() if k.lower().endswith("stop") and "sda" in v), None)
    m = {"tx_scl_high_us": min(tx_hi) if tx_hi else None, "tx_scl_low_us": min(tx_lo) if tx_lo else None,
         "rx_scl_high_us": min(rx_hi) if rx_hi else None, "rx_scl_low_us": min(rx_lo) if rx_lo else None,
         "open_drain": any("OD" in p for p in a["pad_config"]), "internal_pull_up": any("PULLUP" in p for p in a["pad_config"]),
         "bit_order_tx": a["bit_order_tx"], "bit_order_rx": a["bit_order_rx"]}
    if start:
        falls = [e for e in start["sda"] if e[1] == 0 and e[2] == 1]
        m["start_sda_fall_while_scl_high"] = bool(falls)
        m["t_hd_sta_us"] = start["scl_high"][-1] - falls[0][3] if falls and start["scl_high"] else None
    if stop:
        rises = [e for e in stop["sda"] if e[1] == 1 and e[2] == 1]
        m["stop_sda_rise_while_scl_high"] = bool(rises)
        m["t_su_sto_us"] = rises[-1][3] if rises else None
    for fn in ("writeByte", "readByte"):
        v = next((x for k, x in f.items() if k.endswith(fn) and "reads" in x), None)
        if v and v["reads"]:
            m[f"{'tx_ack' if fn == 'writeByte' else 'rx_data'}_sampled_scl_high"] = all(lv == 1 for _, lv in v["reads"])
    w = next((x for k, x in f.items() if k.endswith("writeByte") and "sda" in x), None)
    if w:
        setups = [e[3] for e in w["sda"] if e[2] == 0 and e[3] is not None]
        m["t_su_dat_us"] = min(setups) if setups else None
    return m


def grab_by(f, suffix, key):
    v = next((x for k, x in f.items() if k.endswith(suffix) and key in x), None)
    return v[key] if v else []


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="i2c_bitbang_c2000.py")
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("file"); p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    try:
        res = analyse(Path(a.project).expanduser().resolve(), a.build, a.file)
    except Unsupported as exc:
        print(f"i2c_bitbang_c2000: not supported: {exc}", file=sys.stderr); return 3
    m = measurements(res)
    chk = spec.check_i2c(m)
    if a.json:
        print(json.dumps({"analysis": res, "measurements": m, "spec": chk}, indent=1)); return 0
    print(f"{a.file}: SCL = {res['scl']}, SDA = {res['sda']} (SDA is the pin the code reads). Durations are the programmed DEVICE_DELAY_US sums: "
          "the time of the GPIO writes, calls and loop control is not counted, so each is a lower bound.")
    for name, v in res["functions"].items():
        if "unsupported" in v:
            print(f"  {name}(): not modelled: {v['unsupported']}"); continue
        print(f"  {name}(): SCL high {sorted(set(v['scl_high'])) or '-'} us, SCL low {sorted(set(v['scl_low'])) or '-'} us; "
              f"SDA changes (level, SCL level at the change, us since the last SCL change): {[(lv, s, d) for _, lv, s, d in v['sda']][:6]}"
              + (f"; SDA read with SCL {'high' if all(l == 1 for _, l in v['reads']) else 'not always high'} ({len(v['reads'])}x)" if v["reads"] else ""))
    print(f"  pad config: {', '.join(res['pad_config']) or 'none found'}")
    print("I2C comparison (limits: TPS65224-Q1 datasheet SLVSH31A I2C timing table, standard / fast mode):")
    for f in chk["findings"]:
        print(f"  {f['text']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
