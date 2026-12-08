#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""escape32_boot.py PROJECT --build B [--source FILE] [--json] : the software UART of an ESCape32 bootloader (recvbuf / sendbuf polled on a GPTIMER), computed (2026-12-03).

Firmware adapter of soft_serial/ (design: vault utilities/soft_serial 工具設計). ESCape32 boot names are here: recvbuf(), sendbuf(), initio(), the receive counter `n`, the byte `b`,
and the two source shapes: AM13E230x src/io.c (TIMG4 registers written directly, SysTick timeout) and MSPM0 boot/src/io.c (DriverLib TIMG7 bit timer, TIMA1 timeout and TX bit timer).
The UART numbers to compare against are soft_serial/spec.py; the timer is periph/timer_gptimer/ (gptimer.model for DriverLib setups, direct COUNTERREGS writes read here);
the pull resistor of the pin is periph/gpio_ti-cortex-m/ (pull_writes). A project whose timer IP has no adapter is refused loudly.
From the compiled lines of the build (firmware_facts: other #if branches are ignored, macros expanded) it states, each with its code line:
  RX bit period and half-bit compare (ticks), what restarts the counter at the start edge, the timer clock and its check against the SDK BUSCLK macro,
  the TX bit period (the timer sendbuf polls), the receive timeout, the frame recvbuf accepts (start level, data bits, stop level, what a framing error does),
  the bit order of recvbuf and sendbuf (firmware/bit_order.py), the pad that recvbuf reads and every pull setting of that pad before a receive.
Not established here: interrupt latency of the polled loops, the line driver outside the chip (an external pull-up), anything another #if branch would do. Standard library only."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FIRMWARE = ROOT / "firmware"
for _p in (str(ROOT / "periph"), str(ROOT / "periph" / "timer_gptimer"), str(ROOT / "periph" / "gpio_ti-cortex-m"), str(ROOT / "ledger"), str(FIRMWARE), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import detect  # noqa: E402
import gptimer  # noqa: E402
import gpio_input  # noqa: E402
import ledger  # noqa: E402
import spec  # noqa: E402
import timer_context  # noqa: E402
import ccp_events  # noqa: E402

TOOL = "soft_serial_escape32_boot"


def run_json(script, *args):
    p = subprocess.run([sys.executable, str(FIRMWARE / script), *args], capture_output=True, text=True, timeout=600)
    try:
        return json.loads(p.stdout)
    except ValueError:
        raise RuntimeError(f"{script} gave no JSON: {(p.stderr or p.stdout)[:300]}")


def find_source(project: Path) -> Path | None:
    """The file that defines both recvbuf and sendbuf (a locator; the numbers come from the compiled lines)."""
    from linked_resources import linked_resources
    cands = list(project.glob("**/*.c")) + [Path(x["real_path"]) for x in linked_resources(project) if x.get("exists") and x["real_path"].endswith(".c")]
    for f in sorted(set(cands)):
        if {"Debug", "Release"} & set(f.parts) or any(p.startswith("Release_") for p in f.parts):
            continue
        t = f.read_text(errors="replace")
        if re.search(r"\bint\s+recvbuf\s*\(", t) and re.search(r"\bvoid\s+sendbuf\s*\(", t):
            return f
    return None


def statements(rows):
    """Compiled rows joined into statements: {"line", "code", "expanded"}; a statement ends at ';', '{' or '}'."""
    out, cur = [], None
    for r in rows:
        if not r.get("compiled"):
            continue
        code, exp = (r.get("code") or "").strip(), (r.get("expanded") or r.get("code") or "").strip()
        if not code:
            continue
        if cur is None:
            cur = {"line": r["line"], "code": code, "expanded": exp}
        else:
            cur["code"] += " " + code; cur["expanded"] += " " + exp
        if code.endswith((";", "{", "}")):
            out.append(cur); cur = None
    if cur:
        out.append(cur)
    return out


def inside(st, fn):
    return fn and fn["first_line"] <= st["line"] <= fn["last_line"]


def inst_of(text):
    return re.sub(r"[()\s]", "", text)


def polled(sts, fn):
    """(instance, event text, line) of every timer status the function polls: DriverLib getRawInterruptStatus or a direct CPU_INT.RIS read."""
    out = []
    for st in sts:
        if not inside(st, fn):
            continue
        for m in re.finditer(r"DL_Timer\w*_getRawInterruptStatus\s*\(\s*(\(*\w+\)*)\s*,\s*([^)]*\w)", st["expanded"]):
            ev = re.search(r"DL_TIMER_INTERRUPT_\w+", st["code"])
            out.append((inst_of(m.group(1)), ev.group(0) if ev else m.group(2), st["line"]))
        for m in re.finditer(r"(\w+)->CPU_INT\.RIS", st["expanded"]):
            out.append((m.group(1), st["code"], st["line"]))
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="escape32_boot.py")
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("--source"); p.add_argument("--json", action="store_true")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    argv_rec = sys.argv[1:] if argv is None else list(argv)
    me = str(Path(__file__).resolve())
    project = Path(a.project).expanduser().resolve()
    src = Path(a.source).resolve() if a.source else find_source(project)
    if not src or not src.is_file():
        print(f"{TOOL}: no source defining recvbuf() and sendbuf() found (an ESCape32 bootloader only); give --source FILE", file=sys.stderr); return 2
    try:
        timer_mod = detect.adapter(project, "timer")
        gpio_mod = detect.adapter(project, "gpio")
    except detect.Unsupported as e:
        print(f"{TOOL}: {e}", file=sys.stderr); return 2
    if timer_mod is not timer_context:
        print(f"{TOOL}: the project has no GPTIMER (timer_gptimer) detected; only GPTIMER bootloaders are handled", file=sys.stderr); return 2
    found = detect.ips(project)
    sdk = gptimer.sdk_variant(found.get("device", ""))
    # the GPIO IP of every GPTIMER device (AM13E230x, MSPM0) is the TI Cortex-M GPIO: when SysConfig has no GPIO module (pins muxed by the timer only) its adapter still applies
    gpio_mod = gpio_mod or gpio_input
    try:
        facts = run_json("firmware_facts.py", str(project), "--build", a.build, f"{src}:1-{len(src.read_text(errors='replace').splitlines())}", "--json")
    except RuntimeError as e:
        print(f"{TOOL}: {e}", file=sys.stderr); return 2
    cite = (facts.get("cites") or [{}])[0]
    rows, fns = cite.get("lines", []), {f["name"]: f for f in cite.get("functions", [])}
    missing_fn = [n for n in ("recvbuf", "sendbuf", "initio") if n not in fns]
    if missing_fn:
        print(f"{TOOL}: {', '.join(missing_fn)} not compiled in {src} for build {a.build}", file=sys.stderr); return 2
    sts = statements(rows)
    rel = str(src)
    facts_out, meas, src_txt = [], {"nominal_baud": None, "source": {}}, {}

    def fact(kind, line, subject, value, text, key=None, file=None):
        f = Path(file) if file else src
        fid = ledger.record_fact(TOOL, argv_rec, kind, str(f), line or 1, line or 1, subject, value, text=text, build=a.build, tool_path=me)
        facts_out.append({"id": fid, "file": f.name if line else None, "line": line, "text": text})
        if key:
            meas["source"][key] = f"{f.name}:{line}" if line else text
        return fid

    def ev(exprs, at=None):
        """expression -> int by c_eval with the macros in scope at a line of the source (default: the first line of recvbuf)."""
        exprs = [e for e in exprs if e]
        if not exprs:
            return {}
        line = at or fns["recvbuf"]["first_line"]
        pr = subprocess.run([sys.executable, str(FIRMWARE / "c_eval.py"), str(project), "--build", a.build, "--at", f"{src}:{line}", *exprs, "--json"],
                            capture_output=True, text=True, timeout=300)
        try:
            data = json.loads(pr.stdout)
        except ValueError:
            return {}
        return {r["expr"]: int(r["value"]) for r in data.get("results", []) if isinstance(r.get("value"), (int, float))}

    clock = ev(["CLK"]).get("CLK")
    stage = timer_context.timer_stage(project, a.build, src)
    if clock:
        cmp = timer_context.compare_clock(stage, "CLK", clock)
        fact("value", None, "timer clock", clock, f"timer tick clock: firmware CLK = {clock} Hz (the expression the bit period is sized against); {cmp['text']}")
    meas["clock_hz"] = clock
    baud = None
    for name in ("IO_TIMER_BAUD", "SWUART_BAUD"):
        v = ev([name]).get(name)
        if v:
            baud = v; fact("value", None, "nominal baud", v, f"nominal bit rate {name} = {v} bit/s"); break
    meas["nominal_baud"] = baud

    rx_poll, tx_poll = polled(sts, fns["recvbuf"]), polled(sts, fns["sendbuf"])
    # RX bit timer: a polled instance of recvbuf that has a compare (the half-bit sampler)
    rx_inst = rx_bit = rx_cmp = rx_restart = None
    direct = {}                                         # instance -> {"load": (line, expr), "cc": [(line, expr)]}: AM13-style register writes
    for st in sts:
        m = re.search(r"(\w+)->COUNTERREGS\.LOAD\s*=\s*([^;]+);", st["expanded"])
        if m: direct.setdefault(m.group(1), {"load": None, "cc": []})["load"] = (st["line"], m.group(2))
        m = re.search(r"(\w+)->COUNTERREGS\.CC_01\[[^]]*\]\s*=\s*([^;]+);", st["expanded"])
        if m: direct.setdefault(m.group(1), {"load": None, "cc": []})["cc"].append((st["line"], m.group(2)))
    models = {}
    def driverlib_model(inst):
        if inst in models: return models[inst]
        fn = next((n for n, f in fns.items() for st in sts if inside(st, f) and re.search(r"DL_Timer\w*_initTimerMode\s*\(\s*\(*" + inst + r"\b", st["expanded"])), None)
        if not fn: models[inst] = None; return None
        decl = next((st["code"] for st in sts if inside(st, fns[fn]) and "initTimerMode" in st["code"]), "")
        name = re.search(r"initTimerMode\s*\(\s*(\w+)", decl).group(1)
        r = gptimer.model(project, a.build, rel, fn, name if name != inst else inst, clock)
        if r.get("unsupported"):                       # the AST names the macro as written; try the expanded instance too
            r = gptimer.model(project, a.build, rel, fn, inst, clock)
        models[inst] = r if not r.get("unsupported") else {"unsupported": r["unsupported"], "function": fn}
        return models[inst]

    for inst, evt, line in rx_poll:
        if inst in direct and direct[inst]["load"] and direct[inst]["cc"]:
            ln, expr = direct[inst]["load"]
            lval = ev([expr]).get(expr)
            ccs = {e: ev([e]).get(e) for _, e in direct[inst]["cc"]}
            if lval is not None and len(set(ccs.values())) == 1 and None not in ccs.values():
                rx_inst, rx_bit, rx_cmp = inst, lval + 1, next(iter(ccs.values()))
                fact("write", ln, f"{inst} LOAD", lval, f"RX bit period: {inst} LOAD = {lval} -> {lval + 1} ticks per bit (direct register write)", "rx_bit_ticks")
                for cl, ce in direct[inst]["cc"]:
                    fact("write", cl, f"{inst} CC", ccs[ce], f"half-bit compare: {inst} CC = {ccs[ce]} ticks after the counter restarts", "rx_sample_ticks")
                break
        mdl = driverlib_model(inst)
        if mdl and not mdl.get("unsupported"):
            var = mdl["variants"][0]
            cmpv = [e["tick"] for e in var["events"] if e["event"].startswith("compare-up")]
            if cmpv and len(mdl["variants"]) == 1:
                rx_inst, rx_bit, rx_cmp = inst, var["period_ticks"], cmpv[0]
                fact("write", mdl["line"], f"{inst} period", var["period_register"],
                     f"RX bit period: {inst} period register {var['period_register']} -> {var['period_ticks']} ticks per bit, divide {var['divide']}, prescale {var['prescale']} "
                     f"({mdl['function']}(), gptimer.model)", "rx_bit_ticks")
                fact("write", mdl["line"], f"{inst} compare", cmpv[0], f"half-bit compare: {inst} compare {cmpv[0]} ticks after the counter restarts ({mdl['function']}())", "rx_sample_ticks")
                if var["divide"] != 1 or var["prescale"] != 0:
                    rx_bit *= var["divide"] * (var["prescale"] + 1); rx_cmp *= var["divide"] * (var["prescale"] + 1)
                break
    if rx_inst:
        # what restarts the counter at the start edge
        for st in sts:
            if re.search(r"ZCOND_CC_TRIG_FALL|CZC", st["code"]) and inside(st, fns["initio"]) and rx_inst in st["expanded"]:
                rx_restart = st; break
        if not rx_restart:
            rx_restart = next((st for st in sts if inside(st, fns["recvbuf"]) and re.search(r"setTimerCount\s*\(\s*\(*" + rx_inst + r"\b[^,]*,\s*0", st["expanded"])), None)
        if rx_restart:
            how = "hardware: the timer zeroes its counter on the falling edge (zero condition on capture)" if "ZCOND" in rx_restart["code"] or "CZC" in rx_restart["code"] \
                else "software: the polled loop writes the counter to 0 when it reads the pin LOW (the delay of one loop pass adds to the sample point)"
            fact("line", rx_restart["line"], "counter restart", how, f"counter restart at the start edge: {how}: {rx_restart['code'][:160]}")
        if a.build and stage.get("sdk_variant") == "am13":
            gen = project / a.build / "syscfg" / "ti_sdk_dl_config.c"
            if gen.is_file():
                g = gen.read_text(errors="replace")
                cm = re.search(r"ClockConfig\s+g\w+ClockConfig\s*=\s*\{([^}]*)\}", g)
                if cm:
                    dv = re.search(r"DIVIDE_(\d+)", cm.group(1)); ps = re.search(r"\.prescale\s*=\s*(\d+)", cm.group(1))
                    ln = g[:cm.start()].count("\n") + 1
                    fact("config", ln, "timer clock divide", cm.group(1).strip(), file=gen, text= f"timer clock config (generated): divide {dv.group(1) if dv else '?'}, prescale {ps.group(1) if ps else '?'}"
                         + ("" if (dv and dv.group(1) == "1" and ps and ps.group(1) == "0") else " - the bit ticks above are NOT divided by it here; check"))
    meas["rx_bit_ticks"], meas["rx_sample_ticks"] = rx_bit, rx_cmp
    if rx_restart and ("ZCOND" in rx_restart["code"] or "CZC" in rx_restart["code"]):
        czc = next((st for st in sts if inside(st, fns["initio"]) and "CZC" in st["code"]), None)
        # the ZCOND in force while recvbuf runs: the last CCCTL write before a receive (initio, or the end of sendbuf); recvbuf itself writes none
        zc = [(st, ccp_events.zero_condition(st["code"])) for st in sts if (inside(st, fns["initio"]) or inside(st, fns["sendbuf"])) and ccp_events.zero_condition(st["code"])]
        in_recv = [st for st in sts if inside(st, fns["recvbuf"]) and ccp_events.zero_condition(st["code"])]
        last_init = [z for z in zc if inside(z[0], fns["initio"])][-1:] 
        last_send = [z for z in zc if inside(z[0], fns["sendbuf"])][-1:]
        states = {z[1] for z in last_init + last_send}
        if czc and not in_recv and len(states) == 1:
            edge = states.pop()
            meas["rx_retime"] = f"every {edge} edge (hardware ZCOND, independent of the software state)" if edge != "none" else "none"
            fact("derived", czc["line"], "rx re-timing", meas["rx_retime"],
                 f"RX re-timing: CTRCTL.CZC selects the capture channel's ZCOND (line {czc['line']}); ZCOND is {edge} after initio (line {last_init[0][0]['line'] if last_init else '?'}) "
                 f"and after sendbuf (line {last_send[0][0]['line'] if last_send else '?'}), recvbuf writes none: so while receiving EVERY {edge} edge on the pin zeroes the counter in "
                 f"hardware, also in the middle of a byte, whatever the software counter `n` is; the software only ignores the capture FLAG when n != 10", "rx_retime")
    elif rx_restart:
        cond = next((i["condition"] for i in fns["recvbuf"].get("ifs", []) if i["then"][0] <= rx_restart["line"] <= i["then"][1]), None)
        meas["rx_retime"] = f"software restart only when `{cond}`" if cond else "software restart"
        fact("derived", rx_restart["line"], "rx re-timing", meas["rx_retime"],
             f"RX re-timing: the counter is restarted only by software at line {rx_restart['line']}" + (f", under `if ({cond})`: once per byte, at the start edge" if cond else ""), "rx_retime")
    bus = (stage.get("bus_clock") or {}).get("hz")
    if rx_bit and clock and bus and bus != clock and baud:
        fact("derived", None, "bit rate at SDK BUSCLK", round(bus / rx_bit, 1),
             f"the bit rate rests on the timer clock: at the firmware CLK {clock} Hz it is {clock / rx_bit:.1f} bit/s; if the timer ran at the SDK BUSCLK macro "
             f"{stage['bus_clock']['macro']} = {bus} Hz it would be {bus / rx_bit:.1f} bit/s. Which one the silicon uses is not decided by the code: a measurement or the TRM clock tree decides")
    if not rx_inst:
        fact("absent", fns["recvbuf"]["first_line"], "rx timer", None, "RX bit timer not established: no polled timer of recvbuf has a period and one compare value in this build")

    # TX bit timer: the instance sendbuf polls; its period at the call in sendbuf, or the RX one
    tx_bit = None
    for inst, evt, line in tx_poll:
        if inst == rx_inst and rx_bit:
            tx_bit = rx_bit; fact("line", line, "tx timer", inst, f"TX bit period: sendbuf steps on the {inst} period event ({rx_bit} ticks, the RX bit timer)", "tx_bit_ticks"); break
        mdl = driverlib_model(inst)
        if mdl and not mdl.get("unsupported"):
            var = next((v for v in mdl["variants"] if v["call_site_line"] and fns["sendbuf"]["first_line"] <= v["call_site_line"] <= fns["sendbuf"]["last_line"]), None)
            if var:
                tx_bit = var["period_ticks"] * var["divide"] * (var["prescale"] + 1)
                fact("call", var["call_site_line"], "tx timer", inst, f"TX bit period: sendbuf arms {inst} at line {var['call_site_line']}: period {var['period_ticks']} ticks, divide {var['divide']}, "
                     f"prescale {var['prescale']} -> {tx_bit} clock ticks per bit", "tx_bit_ticks"); break
    meas["tx_bit_ticks"] = tx_bit
    tx_period = None                                      # timer ticks of one TX period (no divide / prescale), for the waveform below
    for inst, evt, line in tx_poll:
        if inst == rx_inst and rx_bit:
            tx_period = rx_bit
        else:
            mdl = models.get(inst)
            var = next((v for v in (mdl or {}).get("variants", []) if v["call_site_line"] and fns["sendbuf"]["first_line"] <= v["call_site_line"] <= fns["sendbuf"]["last_line"]), None)
            if var and var["divide"] == 1 and var["prescale"] == 0:
                tx_period = var["period_ticks"]
        break

    # TX waveform: the loop of sendbuf polls one event, writes a level that reaches the pin at its own event (periph/timer_gptimer/ccp_events.py),
    # and after the loop the pin is released. The last level written (the stop bit) is driven from its action event to the next poll event.
    def loop_range(fn):
        start = next((r["line"] for r in rows if r.get("compiled") and fn["first_line"] <= r["line"] <= fn["last_line"] and re.search(r"\bfor\s*\(\s*;\s*;\s*\)|\bwhile\s*\(\s*1\s*\)", r.get("code") or "")), None)
        if not start:
            return None
        depth, seen = 0, False
        for r in rows:
            if r["line"] < start or not r.get("compiled"):
                continue
            c = re.sub(r"'.'|\"[^\"]*\"", "", r.get("code") or "")
            depth += c.count("{") - c.count("}"); seen = seen or "{" in c
            if seen and depth <= 0:
                return (start, r["line"])
        return None
    lr = loop_range(fns["sendbuf"])
    if lr and tx_period:
        in_loop = [st for st in sts if lr[0] <= st["line"] <= lr[1]]
        poll = next(((st, ccp_events.poll_event(st["code"])) for st in in_loop if ccp_events.poll_event(st["code"])), (None, None))
        acts = [(st, ccp_events.action_event(st["code"])) for st in in_loop if ccp_events.action_event(st["code"])]
        release = next((st for st in sts if lr[1] < st["line"] <= fns["sendbuf"]["last_line"] and re.search(r"CCPD\s*=\s*0\b|DL_GPIO_disableOutput\s*\(", st["code"])), None)
        kinds = {k for _, k in acts}
        if poll[0] and len(kinds) == 1:
            act = kinds.pop()
            h = ccp_events.level_hold_ticks(poll[1], act, tx_period - 1)
            if h:
                meas["tx_last_stop_hold_ticks"] = h["last_hold"]
                meas["tx_release"] = f"{release['code'][:60]} ({src.name}:{release['line']})" if release else None
                fact("derived", acts[0][0]["line"], "tx level timing", h["last_hold"],
                     f"TX waveform: the loop polls the {poll[1]} event (line {poll[0]['line']}); each level is written to {'the pin at once (GPIO write)' if act == 'immediate' else 'an output action that acts on the ' + act + ' event'}, "
                     f"{h['delay']} ticks after the poll; so every bit lasts one period ({h['period']} ticks), and the LAST level written (the stop bit) is driven "
                     f"{h['last_hold']} tick(s) until the next {poll[1]} event, where the loop breaks"
                     + (f" and the pin is released at line {release['line']} (`{release['code'][:50]}`)" if release else ""), "tx_last_stop_hold_ticks")

    # receive timeout
    timeout = None
    for st in sts:
        if inside(st, fns["recvbuf"]) and "SysTick" in st["code"] and "COUNTFLAG" in st["code"] and "return 0" in st["code"]:
            gen = project / a.build / "syscfg" / ("ti_sdk_dl_config.c" if sdk == "am13" else "ti_msp_dl_config.c")
            g = gen.read_text(errors="replace") if gen.is_file() else ""
            sm = re.search(r"DL_SYSTICK_init\s*\(\s*(\d+)\s*\)", g)
            macro = "CPUCLK_FREQ_HZ" if sdk == "am13" else "CPUCLK_FREQ"
            cpu = gptimer.evaluate(project, a.build, rel, [macro], include=str(gen.with_suffix(".h"))).get(macro) if gen.is_file() else None
            if sm and cpu:
                timeout = int(sm.group(1)) / cpu
                fact("config", g[:sm.start()].count("\n") + 1, "rx timeout", timeout, file=gen, key="timeout_s", text=
                     f"receive timeout: SysTick COUNTFLAG (recvbuf line {st['line']}); DL_SYSTICK_init({sm.group(1)}) in {gen.name} = {sm.group(1)} CPU cycles / {macro} {cpu} Hz = {timeout:g} s; "
                     f"VAL is written 0 after each byte, so it is the time without a complete byte")
            break
    if timeout is None:
        for inst, evt, line in rx_poll:
            if inst == rx_inst:
                continue
            mdl = driverlib_model(inst)
            if mdl and not mdl.get("unsupported"):
                var = next((v for v in mdl["variants"] if v["call_site_line"] and fns["recvbuf"]["first_line"] <= v["call_site_line"] <= fns["recvbuf"]["last_line"]), None)
                if var and var["period_seconds"]:
                    timeout = var["period_seconds"]
                    fact("call", var["call_site_line"], "rx timeout", timeout, f"receive timeout: {inst} {evt} polled at line {line}; armed at line {var['call_site_line']}: "
                         f"period {var['period_ticks']} ticks at {var['tick_hz']:g} Hz (divide {var['divide']}, prescale {var['prescale']}) = {timeout:g} s", "timeout_s")
                    break
    meas["timeout_s"] = timeout

    # frame accepted by recvbuf, from the ifs on the counter
    ifs = fns["recvbuf"].get("ifs", [])
    code_at = {r["line"]: (r.get("code") or "") for r in rows if r.get("compiled")}
    def then_text(i): return " ".join(code_at.get(l, "") for l in range(i["then"][0], i["then"][1] + 1))
    start_if = next((i for i in ifs if re.fullmatch(r"!\s*(\w+)\+\+", i["condition"].strip())), None)
    if start_if:
        var = re.fullmatch(r"!\s*(\w+)\+\+", start_if["condition"].strip()).group(1)
        lvl = next((i for i in ifs if start_if["then"][0] < i["line"] <= start_if["then"][1] and i["condition"].strip() in ("p", "!p")), None)
        data_if = next((i for i in ifs if re.fullmatch(rf"{var}\s*<\s*(\d+)", i["condition"].strip())), None)
        if lvl:
            meas["start_level"] = 0 if lvl["condition"].strip() == "p" else 1
            fact("branch", lvl["line"], "start level", meas["start_level"], f"start bit: sampled at the first compare after the edge; a {'HIGH' if lvl['condition'].strip() == 'p' else 'LOW'} level is refused: "
                 f"{then_text(lvl).strip()[:100]}", "start_level")
        if data_if:
            k = int(re.fullmatch(rf"{var}\s*<\s*(\d+)", data_if["condition"].strip()).group(1))
            meas["data_bits"] = k - 2                         # `!n++` takes n = 0 (start); `n < k` after it sees n = 2 .. k-1
            fact("branch", data_if["line"], "data bits", k - 2, f"data bits: `{data_if['condition']}` after `!{var}++` holds for {var} = 2..{k - 1}: {k - 2} data bits; the next sample ({var} = {k}) is the stop bit", "data_bits")
            stop_if = next((i for i in ifs if i["line"] > data_if["then"][1] and i["condition"].strip() in ("p", "!p")), None)
            if stop_if:
                meas["stop_level"] = 1 if stop_if["condition"].strip() == "!p" else 0
                meas["stop_bits"], meas["parity_bits"] = 1, 0
                act = then_text(stop_if).strip()
                meas["frame_error_action"] = "resync: wait for the next falling edge, keep receiving (n = 10)" if re.search(rf"\b{var}\s*=\s*\d+", act) else \
                    "abort: recvbuf returns 0" if "return 0" in act else act[:80]
                fact("branch", stop_if["line"], "stop level", meas["stop_level"], f"stop bit: one sample, must be {'HIGH' if meas['stop_level'] else 'LOW'}; no parity sample; "
                     f"framing error -> {meas['frame_error_action']} ({act[:80]})", "stop_level")
                meas["source"]["frame_error_action"] = meas["source"]["parity_bits"] = meas["source"]["stop_bits"] = f"{src.name}:{stop_if['line']}"
    # bit order of recvbuf and sendbuf
    for fn, key in (("recvbuf", "rx_bit_order"), ("sendbuf", "tx_bit_order")):
        try:
            r = run_json("bit_order.py", str(project), "--build", a.build, str(src), fn, "b", "--json")
            meas[key] = r.get("bit_order")
            line = (r.get("statements") or [{}])[0].get("line")
            fact("derived", line, f"{fn} bit order", r.get("bit_order"), f"{fn} bit order: {r.get('bit_order') or 'not established'} - {r.get('why')}", key)
        except RuntimeError as e:
            fact("absent", fns[fn]["first_line"], f"{fn} bit order", None, f"{fn} bit order not established: {e}")

    # pad read by recvbuf and its pull resistor before a receive
    headers = gpio_input.pad_headers(project, a.build, rel, found.get("device", ""), sdk)
    pad = None
    for st in sts:
        if inside(st, fns["recvbuf"]):
            m = re.search(r"DL_GPIO_readPins\s*\(", st["expanded"])
            if m:
                depth, i = 1, m.end()
                while i < len(st["expanded"]) and depth:
                    depth += (st["expanded"][i] == "(") - (st["expanded"][i] == ")"); i += 1
                args = gptimer.split_args(st["expanded"][m.end():i - 1])
                if len(args) == 2:
                    pad = gpio_input.pad_of_read(args[0], args[1], sdk, headers)
                    fact("line", st["line"], "rx pad", pad, f"recvbuf reads the line level with DL_GPIO_readPins({args[0]}, {args[1]}) -> pad {pad or 'not established'}"); break
    pulls = []                                              # (phase, file, line, pull, meaning)
    gen = project / a.build / "syscfg" / ("ti_sdk_dl_config.c" if sdk == "am13" else "ti_msp_dl_config.c")
    if gen.is_file():
        gtext = gen.read_text(errors="replace")
        gh = gen.with_suffix(".h").read_text(errors="replace") if gen.with_suffix(".h").is_file() else ""
        pm = re.search(r"void\s+SYSCFG_DL_Pinmux_init\s*\(void\)\s*\{(.*?)\n\}", gtext, re.S)
        called = any(re.search(r"\bSYSCFG_DL_(?:Pinmux_)?init\s*\(\s*\)", f.read_text(errors="replace")) for f in project.glob("**/*.c") if "syscfg" not in f.parts and not any(x.startswith(("Debug", "Release")) for x in f.parts))
        if pm and called:
            base = gtext[:pm.start(1)].count("\n") + 1
            grows = []
            # statements of the generated function, with header macros substituted for the PINCM argument
            for m in re.finditer(r"DL_GPIO_\w+\s*\([^;]*\);", pm.group(1)):
                ln = base + pm.group(1)[:m.start()].count("\n")
                grows.append({"line": ln, "file": gen.name, "code": " ".join(m.group(0).split())})
            for w in gpio_mod.pull_writes(grows):
                arg = re.search(r"\(\s*(\w+)", w["code"]).group(1)
                dm = re.search(rf"#define\s+{arg}\s+\(?(\w+)\)?", gh)
                wpad = gpio_input.pad_of_pincm(dm.group(1) if dm else arg, headers)
                if pad and wpad == pad:
                    pulls.append(("boot (generated pinmux)", gen.name, w["line"], w["pull"], w["meaning"]))
    for phase, fn in (("initio", "initio"), ("recvbuf entry", "recvbuf"), ("sendbuf (transmit, then release)", "sendbuf")):
        crow = [{"line": st["line"], "code": st["expanded"]} for st in sts if inside(st, fns[fn])]
        for w in gpio_mod.pull_writes(crow):
            arg = re.search(r"\(\s*\(?(\w+)", w["code"])
            wpad = gpio_input.pad_of_pincm(arg.group(1), headers) if arg else None
            if pad and wpad == pad:
                pulls.append((phase, src.name, w["line"], w["pull"], w["meaning"]))
    for phase, fname, line, pull, meaning in pulls:
        fid = ledger.record_fact(TOOL, argv_rec, "write", str(gen if fname == gen.name else src), line, line, f"{pad} pull", pull,
                                 text=f"{pad} pull {pull} ({phase}): {meaning}", build=a.build, tool_path=me)
        facts_out.append({"id": fid, "file": fname, "line": line, "text": f"{pad} pull {pull} ({phase}): {meaning}"})
    if pad:
        recv = [x for x in pulls if x[0] == "recvbuf entry"]
        last_send = [x for x in pulls if x[0].startswith("sendbuf")]
        before_first = [x for x in pulls if x[0] in ("boot (generated pinmux)", "initio")]
        at_first = (recv or before_first or [None])[-1]
        after_send = (recv or last_send or before_first or [None])[-1]
        states = {x[3] for x in (at_first, after_send) if x}
        meas["idle_pull"] = None if not states else ("up" if states == {"up"} else sorted(states - {"up"})[0])
        meas["source"]["idle_pull"] = "; ".join(f"{w}: {x[1]}:{x[2]} pull {x[3]}" for w, x in (("first receive", at_first), ("receive after a send", after_send)) if x) or \
            f"no pull setting of {pad} found"
    else:
        meas["idle_pull"] = None
    res = spec.check_uart(meas)
    if a.json:
        print(json.dumps({"source": str(src), "measurements": meas, "facts": facts_out, "spec": res}, indent=2, default=str))
        return 0
    tag = lambda fid: f"[{fid}] " if fid else ""
    print(f"software UART of {src} (build {a.build}, {found.get('device')}):")
    for f in facts_out:
        print(f"{tag(f['id'])}{f['file'] + ':' + str(f['line']) + ': ' if f.get('file') and f['line'] else ''}{f['text']}")
    print(f"UART 8N1 comparison (soft_serial/spec.py): {', '.join(f'{v} {k}' for k, v in res['counts'].items())}")
    for f in res["findings"]:
        print(f"  {f['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
