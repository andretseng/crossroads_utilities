#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""When each AM13E230x ADC sequence samples, relative to the MCPWM period that triggers it: trigger source, SOCs and channels in order,
sample window as the driver programs it, the MCPWM event (zero / period / counter = CMPx up or down) and its time in the PWM period,
then every runtime write in the build that can move these settings (overwrite_trace), because the generated init is not the last word.

  adc_trigger_timing.py PROJECT --build B

Why: Idc_A runs 30-32 named the sampling instant and ISR rate from memory (center of the low-side pulse, 60 kHz) without tracing the
trigger: the generated CMPC is 0, but HAL_SetupThreeShuntPWMConfig() writes `*pwmDownCountTriggerSource` (the CMPC shadow register) at
run time.

One family: AM13E230x SysConfig output (ti_sdk_dl_config.c, DL_ADC_* / DL_MCPWM_*). Event times use the MCPWM counter: in up-down mode
one PWM period is 2*P TBCLK, the counter is 0 at t = 0 and P at t = P; counter = C counting up is t = C, counting down is t = 2P - C.
Sample window: DL_ADC_setupSequencer() in dl_adc.h (SYSCLK cycles, rounded up as that code does). Standard library only.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIRMWARE = HERE.parent.parent / "firmware"
sys.path.insert(0, str(HERE.parent.parent / "ledger"))
RUNTIME = r"period|CMPCS|CMPC\b|compareC|TriggerSource|TriggerEventPrescale|ADCTrigger|SOC_|clockDivider|counterMode|sampleWindow|Prescaler"


def structs(c: str) -> dict:
    """{name: {field: value}} of `static const T name = { .f = v, ... };` in the generated C."""
    out = {}
    for m in re.finditer(r"static const \w+ (\w+)\s*=\s*\{(.*?)\};", c, re.S):
        out[m.group(1)] = dict(re.findall(r"\.(\w+)\s*=\s*([^,\n]+?)\s*,?\s*$", m.group(2), re.M))
    return out


def bodies(c: str) -> dict:
    return {m.group(1): m.group(2) for m in re.finditer(r"void SYSCFG_DL_(\w+)_init\(void\)\s*\{(.*?)\n\}", c, re.S)}


def sample_window(w: int) -> int:
    """SYSCLK cycles the driver programs for sampleWindow w (DL_ADC_setupSequencer rounding)."""
    if w > 448:
        return w + (16 - w % 16) % 16
    if w > 192:
        return w + (4 - w % 4) % 4
    if w > 64:
        return w + w % 2
    return w


def event_time(source: str, mode: str) -> str:
    s = source.replace("DL_MCPWM_SOC_", "")
    up_down = "UP_DOWN" in mode
    if s == "TBCTR_ZERO":
        return "counter = 0: t = 0"
    if s == "TBCTR_PERIOD":
        return "counter = P: t = P" + (" (middle of the up-down period)" if up_down else "")
    if s == "TBCTR_ZERO_PERIOD":
        return "counter = 0 and counter = P: t = 0 and t = P (two events per period)"
    m = re.match(r"TBCTR_([UD])_CMP(\w+)", s)
    if m:
        reg = f"CMP{m.group(2)}"
        if not up_down:
            return f"counter = {reg} while counting {'up' if m.group(1) == 'U' else 'down'} (counter mode {mode}: check the direction exists)"
        return (f"counter = {reg} while counting up: t = {reg} TBCLK after counter zero" if m.group(1) == "U" else
                f"counter = {reg} while counting down: t = 2P - {reg} TBCLK after counter zero")
    return f"{s}: not interpreted here"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="adc_trigger_timing.py")
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("--no-runtime", action="store_true")
    a = p.parse_args(argv)
    import ledger
    argv_rec = sys.argv[1:] if argv is None else list(argv)

    def fact(file, subject, text):
        """Print one line with its ledger fact id (every configuration line is a fact)."""
        fid = ledger.record_fact("adc_trigger_timing", argv_rec, "config", str(file), 0, 0, subject, text, text=text.strip(),
                                 build=a.build, tool_path=str(Path(__file__).resolve()))
        print((f"[{fid}] " if fid else "") + text)
    project = Path(a.project).expanduser().resolve()
    gen = next(iter(sorted((project / a.build).rglob("ti_sdk_dl_config.c"))), None)
    cfg = next(iter(sorted(x for x in project.glob("*.syscfg"))), None)
    if not gen or not cfg:
        print("adc_trigger_timing: no ti_sdk_dl_config.c in the build or no .syscfg: nothing is claimed (AM13E230x SysConfig output only)")
        return 2
    c, rows = gen.read_text(errors="replace"), cfg.read_text(errors="replace")
    st, bd = structs(c), bodies(c)
    names = {}                                              # ADC_0 -> {SOC0: MTR1_IV_SEN}
    for var, inst in re.findall(r'^(\w+)\.\$name\s*=\s*"(\w+)"', rows, re.M):
        names[inst] = dict(re.findall(rf'^{var}\.(SOC\d+)\.name\s*=\s*"(\w+)"', rows, re.M))
    pwm_var = {v: per for v, per in re.findall(r'^(\w+)\.peripheral\.\$assign\s*=\s*"(MCPWM\d+)"', rows, re.M)}
    print(f"ADC TRIGGER TIMING (from {gen.name} and {cfg.name} of build {a.build}; generated init values, then runtime writes)")
    used = set()
    for inst, body in bd.items():
        seqs = re.findall(r"DL_ADC_sequencerInit\(\w+,\s*DL_ADC_SEQ_NUMBER(\d+),\s*\(\w+ \*\)&(\w+)\)", body)
        if not seqs:
            continue
        pres = re.search(r"DL_ADC_setPrescaler\(\w+,\s*(\w+)\)", body)
        socs = re.findall(r"DL_ADC_socInit\(\w+,\s*DL_ADC_SOC_NUMBER(\d+),\s*\(\w+ \*\)&(\w+)\)", body)
        end = re.search(r"DL_ADC_setSeqEndSOC\(\w+,\s*DL_ADC_SOC_NUMBER(\d+)\)", body)
        for seq, sname in seqs:
            s = st.get(sname, {})
            trig = s.get("trigger", "?")
            first, last = int(re.sub(r"\D", "", s.get("socStartNumber", "0")) or 0), int(end.group(1)) if end else None
            order = [f"SOC{n} {names.get(inst, {}).get('SOC' + n, '')} ({st.get(g, {}).get('channel', '?')})".replace(" ()", "")
                     for n, g in socs if last is None or first <= int(n) <= last]
            w = int(s.get("sampleWindow", "0") or 0)
            fact(gen, f"{inst} SEQ{seq} trigger", f"  {inst} SEQ{seq}: trigger {trig}; converts in order {', '.join(order)}; sample window {w} -> {sample_window(w)} SYSCLK "
                  f"cycles each (DL_ADC_setupSequencer rounding); ADC clock {pres.group(1) if pres else 'not set here'}")
            m = re.match(r"DL_ADC_TRIGGER_PWM(\d+)_SOC(\w)", trig)
            if m:
                used.add((m.group(1), m.group(2)))
    for num, letter in sorted(used):
        var = next((v for v, per in pwm_var.items() if per == f"MCPWM{num}"), None)
        src = re.search(rf'^{var}\.eventTrigger\.SOC{letter}_eventSource\s*=\s*"(\w+)"', rows, re.M) if var else None
        nm = re.search(rf'^{var}\.\$name\s*=\s*"(\w+)"', rows, re.M) if var else None
        tb = st.get(f"g{nm.group(1)}_TimeBaseConfig", {}) if nm else {}
        cc = st.get(f"g{nm.group(1)}_CounterCompareConfig", {}) if nm else {}
        mode, period = tb.get("counterMode", "?"), tb.get("periodValue", "?")
        source = src.group(1) if src else "DL_MCPWM_SOC_* not found in the .syscfg"
        fact(cfg, f"MCPWM{num} SOC{letter} event", f"  MCPWM{num} SOC{letter}: event {source} -> {event_time(source, mode)}. Generated init: P = {period}, counter mode {mode}, "
              f"TBCLK divider {tb.get('clockDivider', '?')}, compareCValue {cc.get('compareCValue', '?')}, compareDValue {cc.get('compareDValue', '?')}.")
        if "UP_DOWN" in mode and period.isdigit():
            fact(gen, f"MCPWM{num} up-down period", f"    up-down: one PWM period = 2*P = {2 * int(period)} TBCLK; a sample at counter = C (up) is C/(2P) of the period after counter zero.")
    print("  Not computed here: SYSCLK / TBCLK frequencies (syscfg_graph.py clock), conversion time per SOC (datasheet), and which phase "
          "current is valid at the event (needs the action settings and the circuit: compare_context, half_bridge_average).")
    if a.no_runtime:
        return 0
    print(f"  RUNTIME WRITES that can change the values above (overwrite_trace '{RUNTIME}'; the generated init runs first, a later write wins "
          "for the register it reaches; which register each pointer reaches is shown by its init row):")
    r = subprocess.run([sys.executable, str(FIRMWARE / "overwrite_trace.py"), str(project), "--build", a.build, RUNTIME],
                       capture_output=True, text=True)
    keep = [l for l in r.stdout.splitlines() if re.match(r"(\[\w+\] )?(assign|call|init)\s", l) and "ti_sdk_dl_config.c" not in l]
    for l in keep:
        print("    " + l)
        # 2026-12-07 runs 46/51: the runtime CMPCS write was listed but read as "no runtime write to CMPC". Name the register's role here.
        w = re.search(r"\s(\S+:\d+):\s.*-> register CMPCS\b", l)
        if w and re.search(r"_CMPC\b", rows):
            print(f"      ^ {w.group(1)} writes register CMPCS. CMPCS is the 'Counter compare C shadow register' (hw_mcpwm.h); "
                  "DL_MCPWM_setCounterCompareShadowValue(..., DL_MCPWM_COUNTER_COMPARE_C, ...) in dl_mcpwm.h writes mcpwm->CMPCS, so it sets compare C, "
                  "the C of the SOC event TBCTR_U_CMPC / TBCTR_D_CMPC. When this write runs after the "
                  "generated init, it replaces the generated compareCValue, and the sample time uses this row's value.")
    if not keep:
        print(f"    none found (overwrite_trace exit {r.returncode})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
