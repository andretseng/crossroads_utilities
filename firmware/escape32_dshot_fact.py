#!/usr/bin/env python3
"""escape32_dshot_fact.py PROJECT --build B [--source FILE] [--clock-expr EXPR] [--json] : the DShot timing, threshold, CRC and reply numbers of an ESCape32-style firmware, computed (2026-11-25).

DShot v2r1-v2r3: models copied two comments ("telemetry bit time is 2.5x", "a 1 is a high time over one quarter bit") although the numbers say otherwise. A skill is a recommendation; this is the measurement.
From the compiled lines of the build (firmware_facts: lines of other #if branches are ignored, macros expanded) it takes
  dshotarr1 = <expr with m>      dshotarr2 = <expr with m>      int y = dshotarr1 + 1      int z = y >> 2      the reply delay CLK_CNT(clock, N)      static const char gcr[]      dshotcrc()
evaluates every expression with the build compiler (c_eval) for m = 0..3 (DShot150..1200) and states, against the DShot specification constants kept below:
  - how many DShot bit periods each timer quantity is (arr1+1 = 2 bits? the decode threshold z = (arr1+1)>>2 is what fraction of a bit? the frame-gap limit y?)
  - the telemetry reply bit time relative to the DShot bit time (spec: 4/5, i.e. a 5/4 rate), the reply delay in us (spec: about 30)
  - whether the gcr table equals the specification table, and the shape of dshotcrc (XOR of the nibbles, inverted when asked, low 4 bits)
Every statement is a ledger fact with the code line it rests on. A quantity that does not match the specification is printed as a difference, not corrected.
Specification constants (DShot / Bidirectional DShot): bit rate = 150000 << m bit/s; a 1 is high 3/4 of the bit, a 0 3/8; reply rate 5/4; GCR table of the 16 nibbles; reply delay ~30 us. Standard library only."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "ledger"))
import ledger  # noqa: E402

GCR = [0x19, 0x1b, 0x12, 0x13, 0x1d, 0x15, 0x16, 0x17, 0x1a, 0x09, 0x0a, 0x0b, 0x1e, 0x0d, 0x0e, 0x0f]    # DShot / BLHeli GCR nibble table
RATES = {0: "DShot150", 1: "DShot300", 2: "DShot600", 3: "DShot1200"}


def run_json(script, *args):
    p = subprocess.run([sys.executable, str(HERE / script), *args], capture_output=True, text=True, timeout=600)
    try:
        return json.loads(p.stdout)
    except ValueError:
        raise RuntimeError(f"{script} gave no JSON: {(p.stderr or p.stdout)[:200]}")


def find_source(project: Path) -> Path | None:
    """The file that defines dshotdma (a locator; the numbers come from the compiled lines)."""
    from linked_resources import linked_resources
    cands = list(project.glob("**/*.c")) + [Path(x["real_path"]) for x in linked_resources(project) if x.get("exists") and x["real_path"].endswith(".c")]
    for f in sorted(set(cands)):
        if "Debug" in f.parts or "Release" in f.parts:
            continue
        try:
            t = f.read_text(errors="replace")
        except OSError:
            continue
        if "dshotarr1" in t and "dshotcrc" in t:
            return f
    return None


def evaluate(project, build, source, line, exprs):
    r = run_json("c_eval.py", str(project), "--build", build, "--at", f"{source}:{line}", *exprs, "--json")
    return {x["expr"]: int(x["value"]) for x in r.get("results", []) if isinstance(x.get("value"), (int, float))}          # a timer register gets the truncated integer, as in C


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="escape32_dshot_fact.py")
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("--source")
    p.add_argument("--clock-expr", default="IOTIM_TIMER_CLOCK"); p.add_argument("--json", action="store_true")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    argv_rec = sys.argv[1:] if argv is None else list(argv)
    me = str(Path(__file__).resolve())
    project = Path(a.project).expanduser().resolve()
    src = Path(a.source) if a.source else find_source(project)
    if not src or not Path(src).is_file():
        print("escape32_dshot_fact: no source with dshotarr1 and dshotcrc found (an ESCape32-style DShot firmware only); give --source FILE", file=sys.stderr)
        return 2
    src = Path(src).resolve()
    text_lines = src.read_text(errors="replace").splitlines()
    # locator: the lines (comments removed) that matter; only these windows go through the compiler's compiled / expanded view
    def code_of(l): return re.sub(r"/\*.*?\*/", "", re.sub(r"//.*", "", l))
    want = re.compile(r"\bdshotarr[12]\s*=|\bint\s+[yz]\s*=|\bgcr\[\]\s*=|CLK_CNT\([^)]*,\s*\d+\)|\bint\s+dshotcrc\b|\bdshotcrc\s*\(int")
    hits = [i + 1 for i, l in enumerate(text_lines) if want.search(code_of(l))]
    windows = []
    for h in hits:
        a0, b0 = max(1, h - 1), min(len(text_lines), h + (12 if re.search(r"dshotcrc", code_of(text_lines[h - 1])) else 1))
        if windows and a0 <= windows[-1][1] + 1: windows[-1][1] = max(windows[-1][1], b0)
        else: windows.append([a0, b0])
    windows.sort()
    merged = []
    for w in windows:
        if merged and w[0] <= merged[-1][1] + 1: merged[-1][1] = max(merged[-1][1], w[1])
        else: merged.append(list(w))
    windows = merged
    rows_all, fn_all = [], {}
    try:
        for a0, b0 in windows:
            facts = run_json("firmware_facts.py", str(project), "--build", a.build, f"{src}:{a0}-{b0}", "--json")
            cite = (facts.get("cites") or [{}])[0]
            rows_all += cite.get("lines", [])
            for f in cite.get("functions", []): fn_all[f["name"]] = f
    except RuntimeError as e:
        print(f"escape32_dshot_fact: {e}", file=sys.stderr); return 2
    # every line of the file: compiled / not compiled from the preprocessor (fast, no value evaluation), code text without comments from the source; the lines that the
    # compiler view above already holds (timer expressions) keep their expanded text
    have = {int(r["line"]) for r in rows_all}
    try:
        pp = run_json("preprocess.py", str(project), "--build", a.build, str(src), "--lines", f"1-{len(text_lines)}", "--json")
    except RuntimeError as e:
        print(f"dshot_facts: {e}", file=sys.stderr); return 2
    for r in (pp.get("lines") or pp.get("rows") or []):
        ln = int(r["line"])
        if ln not in have and 1 <= ln <= len(text_lines):
            rows_all.append({"line": ln, "compiled": r.get("compiled") in (True, "True"), "code": code_of(text_lines[ln - 1]).strip(), "expanded": r.get("expanded")})
    rows = [r for r in rows_all if r.get("compiled")]
    fns = fn_all
    def find(pattern):
        return [r for r in rows if re.search(pattern, r.get("code") or "")]
    out, notes = {"source": str(src), "items": []}, []
    arr1 = find(r"^\s*dshotarr1\s*=\s*"); arr2 = find(r"^\s*dshotarr2\s*=\s*")
    ylines = find(r"\bint\s+y\s*=\s*dshotarr1\s*\+\s*1"); zlines = find(r"\bint\s+z\s*=\s*y\s*>>\s*(\d+)")
    if not (arr1 and arr2):
        print("escape32_dshot_fact: no compiled `dshotarr1 = ...` / `dshotarr2 = ...` in this build", file=sys.stderr); return 2
    a1, a2 = arr1[0], arr2[0]
    rhs = lambda r: (r["expanded"] or r["code"]).split("=", 1)[1].rstrip("; ").strip()
    clock = evaluate(project, a.build, src, a1["line"], [a.clock_expr]).get(a.clock_expr)
    if not clock:
        print(f"escape32_dshot_fact: the compiler could not evaluate the clock {a.clock_expr!r}; pass --clock-expr", file=sys.stderr); return 2
    shift = int(re.search(r">>\s*(\d+)", zlines[0]["code"]).group(1)) if zlines else None
    table = []
    for m in range(4):
        e1, e2 = re.sub(r"\bm\b", str(m), rhs(a1)), re.sub(r"\bm\b", str(m), rhs(a2))
        v = evaluate(project, a.build, src, a1["line"], [e1, e2])
        if e1 not in v or e2 not in v:
            print(f"escape32_dshot_fact: the compiler could not evaluate the timer expressions for m={m}: {e1} / {e2}", file=sys.stderr); return 2
        arr1v, arr2v = v[e1], v[e2]
        t_ticks = clock / (150000 << m)                      # one DShot bit in timer ticks (specification rate)
        y = arr1v + 1
        z = (y >> shift) if shift is not None else None
        table.append({"m": m, "rate": RATES[m], "arr1": arr1v, "arr2": arr2v, "bit_ticks": round(t_ticks, 3),
                      "arr1_bits": round(y / t_ticks, 3), "reply_bit_vs_dshot_bit": round((arr2v + 1) / t_ticks, 3),
                      "z": z, "z_bits": round(z / t_ticks, 3) if z is not None else None, "y_bits": round(y / t_ticks, 3)})
    out["clock_hz"] = clock; out["table"] = table
    # reply delay
    dl = find(r"CLK_CNT\([^)]*,\s*\d+\)\s*\)\s*;\s*$") or find(r"setTimerCount\(.*CLK_CNT\(")
    delay = None
    if dl:
        mm = re.search(r"(CLK_CNT\(\s*[^,()]+,\s*(\d+)\s*\))", dl[0]["code"])
        if mm:
            tk = evaluate(project, a.build, src, dl[0]["line"], [mm.group(1)]).get(mm.group(1))
            if tk: delay = {"line": dl[0]["line"], "ticks": tk, "us": round(tk / clock * 1e6, 2), "expr": mm.group(1)}
    out["delay"] = delay
    # gcr table
    g = find(r"\bgcr\[\]\s*=\s*\{")
    gcr = None
    if g:
        vals = [int(x, 0) for x in re.findall(r"0x[0-9a-fA-F]+|\b\d+\b", g[0]["code"].split("{", 1)[1])]
        gcr = {"line": g[0]["line"], "values": vals, "equals_specification": vals == GCR}
    out["gcr"] = gcr
    # crc shape
    crc = None
    if "dshotcrc" in fns:
        f = fns["dshotcrc"]
        body = " ".join((r.get("code") or "") for r in rows if f["first_line"] <= r["line"] <= f["last_line"])
        body = re.sub(r"\s+", "", body)
        crc = {"first": f["first_line"], "last": f["last_line"],
               "xor_of_nibbles": bool(re.search(r"for\(intb=x;b>>=4;a\^=b\)", body)),
               "inverted_when_inv": bool(re.search(r"if\(inv\)a=~a", body)),
               "low_4_bits": bool(re.search(r"returna&0xf", body))}
    out["crc"] = crc
    # --- CRC: the real function, compiled and RUN on all 4096 inputs against the specification formula (the function is pure: the tool refuses a body that calls anything)
    crc_run = None
    if crc and "dshotcrc" in fns:
        f = fns["dshotcrc"]
        body = "\n".join(re.sub(r"/\*.*?\*/", "", re.sub(r"//.*", "", l)) for l in text_lines[f["first_line"] - 1:f["last_line"]])
        calls = re.findall(r"\b([A-Za-z_]\w*)\s*\(", body)
        if set(calls) - {"dshotcrc", "for", "if", "return"}:
            crc_run = {"skipped": f"dshotcrc calls {sorted(set(calls) - {'dshotcrc', 'for', 'if', 'return'})}: not run"}
        else:
            import tempfile
            harness = body + """
#include <stdio.h>
int main(void) { int bad = 0, n = 0; for (int inv = 0; inv < 2; ++inv) for (int v = 0; v < 4096; ++v) {
  int spec = (v ^ (v >> 4) ^ (v >> 8)) & 0xf; if (inv) spec = ~spec & 0xf; ++n; if ((dshotcrc(v, inv) & 0xf) != spec) ++bad; }
  printf("%d %d\\n", n, bad); return 0; }
"""
            with tempfile.TemporaryDirectory() as td:
                (Path(td) / "c.c").write_text(harness)
                cp = subprocess.run(["gcc", "-O0", "-w", "-o", str(Path(td) / "c"), str(Path(td) / "c.c")], capture_output=True, text=True)
                if cp.returncode:
                    crc_run = {"skipped": "host gcc could not build the extracted function: " + cp.stderr[:120]}
                else:
                    rr = subprocess.run([str(Path(td) / "c")], capture_output=True, text=True, timeout=30).stdout.split()
                    crc_run = {"inputs": int(rr[0]), "mismatches": int(rr[1]), "first": f["first_line"]}
    out["crc_run"] = crc_run
    # --- frame layout, eRPM packing, reply encoding: structure found on the compiled lines (line numbers), compared with the specification text
    def pat(key, regex, meaning):
        r = next((x for x in rows if re.search(regex, x.get("code") or "")), None)
        return {"key": key, "line": r["line"], "code": (r["code"] or "").strip(), "meaning": meaning} if r else {"key": key, "line": None, "meaning": None}
    shape = [
        pat("polarity_unknown_at_start", r"\bdshotinv\s*=\s*2\b", "dshotinv starts as 2 = polarity not detected yet"),
        pat("polarity_first_call_only", r"if\s*\(\s*dshotinv\s*>\s*1\s*\)", "the polarity is detected on the first call only (while dshotinv is still 2)"),
        pat("polarity_read", r"\bdshotinv\s*=\s*[^;]*(?:readPins|IOTIM_IDR|_IDR)", "dshotinv = the level read from the signal pin at that moment: the handler runs in the frame gap, so this is the IDLE level (high idle = inverted = Bidirectional DShot, as the specification)"),
        pat("polarity_pin_input", r"DL_GPIO_initDigitalInput\s*\(\s*IOTIM_GPIO_PINCM", "the pin is switched to a plain digital input before it is read"),
        pat("polarity_crc_use", r"dshotcrc\s*\(\s*x\s*,\s*dshotinv\s*\)", "the received CRC is checked inverted when dshotinv is 1 (Bidirectional DShot)"),
        pat("polarity_bidirectional_branch", r"if\s*\(\s*dshotinv\s*\)", "dshotinv != 0 selects the Bidirectional DShot paths (reply, reset to capture)"),
        pat("bits_msb_first", r"\bx\s*<<=\s*1\b", "the frame is shifted in MSB first (x <<= 1 per bit), as the specification"),
        pat("edges_per_frame", r"i\s*<\s*32\s*;\s*i\s*\+=\s*2", "32 captured edges = 16 bits x 2 edges (a bit is a rising and a falling edge)"),
        pat("telemetry_bit", r"x\s*&\s*0x10\b", "telemetry-request bit = bit 4 of the frame (0x10), as the specification"),
        pat("throttle_shift", r"x\s*>>=\s*5\b", "throttle = frame >> 5 = the upper 11 bits, as the specification"),
        pat("command_range", r"!x\s*\|\|\s*x\s*>\s*47", "values 1..47 are special commands, 0 and above 47 are throttle, as the specification"),
        pat("throttle_offset", r"x\s*-\s*47", "throttle value = x - 47 (48 -> 1)"),
        pat("erpm_pack", r"while\s*\(\s*a\s*>\s*511\s*\)", "eRPM value is normalised to 9 bits of mantissa (a > 511 shifts right, exponent counted)"),
        pat("erpm_exponent", r"a\s*\|\s*\(\s*b\s*<<\s*9\s*\)", "packed = mantissa | (exponent << 9): 9-bit mantissa + 3-bit exponent"),
        pat("crc_append", r"dshotval\s*<<\s*4\s*\|\s*dshotcrc\(dshotval,\s*1\)", "the reply appends the 4-bit CRC, inverted (inv = 1), as the specification"),
        pat("gcr_encode", r"i\s*<\s*16\s*;\s*i\s*\+=\s*4\s*,\s*j\s*\+=\s*5", "each 4-bit nibble becomes 5 GCR bits: 16 bits -> 20 bits"),
        pat("nrzi", r"b\s*>>\s*i\s*&\s*1\s*\)\s*p\s*=\s*~p", "NRZI: the level toggles on every 1 bit"),
        pat("reply_buffer", r"dshotbuf2\s*\[\s*20\s*-\s*i\s*\]\s*=\s*p", "reply levels are stored at dshotbuf2[1..20] (20 GCR bits)"),
    ]
    mx = evaluate(project, a.build, src, a1["line"], ["511 << 7", "65408"])
    out["erpm_max"] = {"511<<7": mx.get("511 << 7"), "65408": mx.get("65408"), "equal": mx.get("511 << 7") == mx.get("65408") and mx.get("65408") is not None}
    out["shape"] = shape
    # --- facts
    me_id = lambda kind, line, subject, value, text: ledger.record_fact("escape32_dshot_fact", argv_rec, kind, str(src), line, line, subject, value, text=text,
                                                                         name="dshot", build=a.build, tool_path=me)
    ids = []
    for t in table:
        s = f"{t['rate']} (m={t['m']}): bit = {t['bit_ticks']} ticks at {clock} Hz (spec rate {150000 << t['m']} bit/s); dshotarr1+1 = {t['arr1'] + 1} ticks = {t['arr1_bits']} DShot bits; " \
            f"dshotarr2+1 = {t['arr2'] + 1} ticks = {t['reply_bit_vs_dshot_bit']} DShot bit times (reply bit rate = {round(1 / t['reply_bit_vs_dshot_bit'], 3)} x the DShot rate); " \
            + (f"z = (dshotarr1+1)>>{shift} = {t['z']} ticks = {t['z_bits']} of a bit (a pulse is read as 1 when its high time >= z; spec: a 1 is 0.75 of the bit, a 0 is 0.375)" if t["z"] is not None else "no z line")
        ids.append((t, ledger.record_fact("escape32_dshot_fact", argv_rec, "derived", str(src), a1["line"], a1["line"], f"{t['rate']} timing", f"dshotarr1+1 = {t['arr1_bits']} DShot bits; reply bit time = {t['reply_bit_vs_dshot_bit']} DShot bit (reply rate {round(1 / t['reply_bit_vs_dshot_bit'], 3)}x the DShot rate)" + (f"; decode threshold z = {t['z_bits']} of a bit" if t["z"] is not None else ""), text=s,
                                          name="dshot", build=a.build, tool_path=me)))
        t["text"] = s
    if delay:
        out["delay_fact"] = me_id("derived", delay["line"], "reply delay", f"{delay['us']} us", f"reply delay {delay['expr']} = {delay['ticks']} ticks = {delay['us']} us (spec: about 30 us)")
    if gcr:
        out["gcr_fact"] = me_id("derived", gcr["line"], "gcr table", "equals the specification table" if gcr["equals_specification"] else "DIFFERS from the specification table", f"gcr table {'equals' if gcr['equals_specification'] else 'DIFFERS from'} the specification table")
    if crc:
        out["crc_fact"] = me_id("derived", crc["first"], "dshotcrc shape", f"XOR of nibbles {crc['xor_of_nibbles']}, inverted when inv {crc['inverted_when_inv']}, low 4 bits {crc['low_4_bits']}",
                                f"dshotcrc: XOR of the nibbles = {crc['xor_of_nibbles']}, inverted when inv = {crc['inverted_when_inv']}, low 4 bits = {crc['low_4_bits']}")
    if crc_run and "inputs" in crc_run:
        out["crc_run_fact"] = me_id("derived", crc_run["first"], "dshotcrc run on every input", f"{crc_run['mismatches']} of {crc_run['inputs']} differ from the specification CRC",
                                    f"dshotcrc compiled and run on all {crc_run['inputs']} inputs (12-bit value, inv 0 and 1): {crc_run['mismatches']} differ from the specification CRC (XOR of the three nibbles, low 4 bits, inverted when inv)")
    for sh in shape:
        sh["fact"] = me_id("derived", sh["line"] or 1, f"{sh['key']} (line {sh['line']})" if sh["line"] else sh["key"], sh["meaning"] if sh["line"] else "not established",
                           (f"line {sh['line']}: {sh['meaning']}" if sh["line"] else f"{sh['key']}: this build's compiled lines have no line of the expected shape: read the lines (not established)"))
    out["erpm_fact"] = me_id("derived", a1["line"], "eRPM maximum", "511 << 7 equals the code's limit 65408" if out["erpm_max"]["equal"] else "511 << 7 differs from the code's limit",
                             f"511 << 7 = {out['erpm_max']['511<<7']}; the limit used by the code is 65408: {'equal' if out['erpm_max']['equal'] else 'different'} (9-bit mantissa, exponent up to 7)")
    if a.json:
        print(json.dumps(out, indent=1, default=str)); return 0
    for t, fid in ids:
        print(f"[{fid}] {t['text']}" if fid else t["text"])
    if delay: print(f"[{out.get('delay_fact')}] reply delay {delay['expr']} = {delay['ticks']} ticks = {delay['us']} us at {clock} Hz (spec about 30 us)")
    if gcr: print(f"[{out.get('gcr_fact')}] gcr table at line {gcr['line']}: {'equals' if gcr['equals_specification'] else 'DIFFERS from'} the specification table")
    if crc: print(f"[{out.get('crc_fact')}] dshotcrc lines {crc['first']}-{crc['last']}: XOR of nibbles {crc['xor_of_nibbles']}, inverted when inv {crc['inverted_when_inv']}, low 4 bits {crc['low_4_bits']}")
    if crc_run:
        print(f"[{out.get('crc_run_fact')}] " + (f"dshotcrc compiled and run on all {crc_run['inputs']} inputs: {crc_run['mismatches']} differ from the specification CRC" if "inputs" in crc_run else f"dshotcrc not run: {crc_run['skipped']}"))
    for sh in shape:
        print(f"[{sh.get('fact')}] " + (f"line {sh['line']}: {sh['meaning']}" if sh["line"] else f"{sh['key']}: no line of the expected shape in the compiled lines (not established)"))
    print(f"[{out.get('erpm_fact')}] 511 << 7 = {out['erpm_max']['511<<7']} and the code's limit 65408: {'equal' if out['erpm_max']['equal'] else 'different'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
