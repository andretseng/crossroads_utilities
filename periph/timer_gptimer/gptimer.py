#!/usr/bin/env python3
"""gptimer.py : what a GPTIMER DriverLib timer setup (AM13E230x and MSPM0 share the IP) does per counter period, with every number computed by the build compiler (not read from text).

Moved from firmware/mspm0_timer.py (2026-12-03). Used by timer_events.py (DL_Timer_* code).
SDK_PROFILE holds the integration differences of the two SDKs (clock macro, clock names, SysConfig module path); the register map and the DL_Timer_* semantics are the same IP.
Scope: the periodic-up compare setup of one function; capture mode, DMA routing and runtime changes of the timer are timer_context.py. From the AST of the function (the build compiler's frontend) it takes the calls on the instance:
  DL_Timer_initTimerMode(inst, &(DL_Timer_TimerConfig){...})   .timerMode  .period
  DL_Timer_setClockConfig(inst, &(DL_Timer_ClockConfig){...})  .divideRatio .prescale
  DL_Timer_setCaptureCompareValue(inst, value, DL_TIMER_CC_n_INDEX)   (with DL_Timer_setCaptureCompareCtl(... DL_TIMER_CC_MODE_COMPARE ...))
The field names of a positional initializer come from the struct declaration in the compiler's AST; every expression is evaluated by c_eval (the build's macros and enums);
only the identifier names of enumerators (DL_TIMER_TIMER_MODE_PERIODIC_UP, DL_TIMER_CLOCK_DIVIDE_8) say what a mode is. When a value is a parameter of the function
(a helper like tima1_arm(div, psc, arr)), each call site of the helper in the same file is evaluated instead (a locator finds the call sites; the values are the compiler's).
Anything else is `not modelled: <what>`: no guess. Standard library only."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIRMWARE = HERE.parent.parent / "firmware"
sys.path.insert(0, str(FIRMWARE))
import c_facts  # noqa: E402
import call_chain  # noqa: E402
import config_calls  # noqa: E402
import platforms  # noqa: E402
import project_facts  # noqa: E402

try:
    from linked_resources import resolve_in_project
except ImportError:                                           # pragma: no cover
    resolve_in_project = lambda project, rel: (Path(project) / rel) if (Path(project) / rel).exists() else None


# SDK integration of the same GPTIMER IP (design dshot_decouple_design.md section 3.2). `bus_macro`: the generated-header macro that is the BUSCLK frequency;
# `fixed`: source clocks whose frequency the SDK fixes; `no_clock`: DL_TIMER_CLOCK_* names the SDK has no such source for.
SDK_PROFILE = {
    "mspm0": {"bus_macro": "CPUCLK_FREQ", "generated_header": "ti_msp_dl_config.h", "bus_note": "BUSCLK is CPUCLK_FREQ, or half of it for a power-domain-0 timer", "bus_divisors": (1, 2),
              "fixed": {"MFCLK": 4000000, "LFCLK": 32768}, "no_clock": (), "syscfg_module": "/ti/driverlib/TIMER", "clk_div_text": "{n}"},
    "am13": {"bus_macro": "SEMIMCLK_FREQ_HZ", "generated_header": "ti_sdk_dl_config.h", "bus_note": "BUSCLK is SEMIMCLK_FREQ_HZ (MCLK / 2)", "bus_divisors": (1,),
             "fixed": {"LFCLK": 32000}, "no_clock": ("MFCLK", "2X_BUSCLK"), "syscfg_module": "/drivers/timer", "clk_div_text": '"DL_TIMER_CLOCK_DIVIDE_{n}"'},
}
SDK_PROFILE["mspm33"] = SDK_PROFILE["mspm0"]          # same SDK flavour as MSPM0 (design section 3.4); power-domain clock strings are not modelled


def sdk_variant(device: str) -> str:
    """'am13' | 'mspm0' | 'mspm33' from the SysConfig device name; '' for any other device (nothing is guessed)."""
    d = (device or "").upper()
    return "am13" if d.startswith("AM13") else "mspm33" if d.startswith("MSPM33") else "mspm0" if d.startswith("MSPM0") else ""


def clock_refusal(clock_hz: int, source: str, bus_hz: int | None, sdk: str = "mspm0") -> str:
    """"" when --clock can be this timer's source clock, else why not. A guessed clock gave a wrong time as a fact (softuart v2r29 2026-11-27: --clock 10000000, the
    divided clock; the tool divides again). `bus_hz` is the build's BUSCLK macro (SDK_PROFILE[sdk]['bus_macro']); with none in the build nothing is checked for BUSCLK."""
    prof = SDK_PROFILE[sdk]
    for name in prof["no_clock"]:
        if name in source:
            return (f"--clock {clock_hz} cannot be the source clock of this timer: the {sdk} SDK has no {name} source for a timer. "
                    "Give the SOURCE clock before the divider and prescaler (the tool applies them itself). Nothing recorded.")
    for name, hz in prof["fixed"].items():
        if name in source:
            allowed, what = [hz], f"{name} is {hz} Hz"
            break
    else:
        if not bus_hz:
            return ""
        allowed, what = [bus_hz // d for d in prof["bus_divisors"]], f"{prof['bus_note']} ({prof['bus_macro']} {bus_hz} Hz)"
    if clock_hz in allowed:
        return ""
    return (f"--clock {clock_hz} cannot be the source clock of this timer: {what}. Give the SOURCE clock before the divider and prescaler (the tool applies them itself). "
            "Nothing recorded.")


def evaluate(project: Path, build: str, source: str, exprs: list[str], include: str | None = None) -> dict:
    """expression text -> int, computed by c_eval with the build's flags; an expression it cannot evaluate is missing from the result."""
    exprs = sorted(set(e for e in exprs if e))
    if not exprs:
        return {}
    p = subprocess.run([sys.executable, str(FIRMWARE / "c_eval.py"), str(project), "--build", build, "--source", source, *(["--include", include] if include else []), *exprs, "--json"],
                       capture_output=True, text=True, timeout=300)
    try:
        data = json.loads(p.stdout)
    except ValueError:
        return {}
    return {r["expr"]: int(r["value"]) for r in data.get("results", []) if isinstance(r.get("value"), (int, float))}          # a timer register gets the truncated integer, as in C


def struct_fields(compiler, flags, src, builddir, name):
    ast = c_facts._parse_concatenated_json(c_facts.run_ast_dump(compiler, flags, src, name, builddir))
    for n in ast:
        fields = [x.get("name") for x in call_chain.walk(n) if x.get("kind") == "FieldDecl"]
        if fields:
            return fields
    return []


def split_args(text: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in text:
        if ch in "([{": depth += 1
        if ch in ")]}": depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip()); cur = ""
        else:
            cur += ch
    return out + ([cur.strip()] if cur.strip() else [])


def configured_in(text: str) -> str:
    """'f() (line N, INSTANCE)' for every DL_Timer_initTimerMode call in the source (a locator for the message, not a fact)."""
    out, function = [], ""
    for n, line in enumerate(text.splitlines(), 1):
        head = re.match(r"[A-Za-z_][\w \t*]*?\b(\w+)\s*\([^;]*$", line)
        if head and not line.startswith((" ", "\t")):
            function = head.group(1)
        m = re.search(r"DL_Timer\w*_initTimerMode\s*\(\s*([^,()]+)", line)
        if m and function:
            out.append(f"{function}() (line {n}, {m.group(1).strip()})")
    return "; ".join(out)


def call_sites(text: str, function: str) -> list[tuple[int, list[str]]]:
    """(line, argument texts) of each call of `function` in the file: a locator; the values of the arguments are evaluated by the compiler later."""
    nocomment = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    nocomment = re.sub(r"//[^\n]*", "", nocomment)
    out = []
    for m in re.finditer(rf"\b{re.escape(function)}\s*\(", nocomment):
        if re.match(r"\s*(?:static\s+)?(?:void|int)\b", nocomment[max(0, m.start() - 12):m.start()]) or re.search(r"(?:void|int)\s+$", nocomment[max(0, m.start() - 12):m.start()]):
            continue                                            # the definition
        depth, i = 1, m.end()
        while i < len(nocomment) and depth:
            depth += (nocomment[i] == "(") - (nocomment[i] == ")"); i += 1
        out.append((nocomment.count("\n", 0, m.start()) + 1, split_args(nocomment[m.end():i - 1])))
    return out


def model(project: Path, build: str, source_rel: str, function: str, instance: str, clock_hz: int | None) -> dict:
    project = Path(project).resolve()
    tu = resolve_in_project(project, source_rel)
    if not tu:
        return {"unsupported": f"source {source_rel} not found in {project}"}
    text = Path(tu).read_text(errors="replace")
    builddir, _ = c_facts.resolve_build(project_facts, project, build)
    compiler, flags = project_facts.compile_command(project, build, source=source_rel)
    ast_compiler, ast_flags, backend = platforms.ast_compiler(compiler, flags)
    ast = c_facts._parse_concatenated_json(c_facts.run_ast_dump(ast_compiler, ast_flags, str(tu), function, builddir))
    defs = call_chain.defs_in(ast, function)
    if not defs:
        return {"unsupported": f"function {function} not found in {source_rel}"}
    fn = defs[0]
    params = [x.get("name") for x in fn.get("inner", []) if x.get("kind") == "ParmVarDecl"]
    cfg: dict[str, str] = {}                                    # setting -> expression text
    names: dict[str, str] = {}                                  # setting -> enumerator / identifier name (what the mode is)
    compares: dict[str, tuple[str, bool]] = {}                  # CC index name -> (value expression, mode compare)
    cc_mode: dict[str, str] = {}
    line = None
    for n in call_chain.walk(fn):
        if n.get("kind") != "CallExpr":
            continue
        refs = [x.get("referencedDecl", {}).get("name") for x in call_chain.walk(n) if x.get("kind") == "DeclRefExpr"]
        if not refs or not str(refs[0]).startswith("DL_Timer"):
            continue
        callee, args = refs[0], (n.get("inner") or [])[1:]
        if not args or instance not in [x.get("referencedDecl", {}).get("name") for x in call_chain.walk(args[0]) if x.get("kind") == "DeclRefExpr"]:
            continue
        line = line or call_chain.c_facts._node_line(n, c_facts._LineWalker(c_facts._make_offset_to_line(text)))
        def src(node): return (config_calls._source_text(node, text) or "").strip()
        if callee in ("DL_Timer_initTimerMode", "DL_Timer_setClockConfig"):
            lit = next((x for x in call_chain.walk(args[1]) if x.get("kind") == "InitListExpr"), None) if len(args) > 1 else None
            if lit is None:
                return {"unsupported": f"{callee} takes a configuration that is not a literal initializer"}
            rec = "DL_Timer_TimerConfig" if callee == "DL_Timer_initTimerMode" else "DL_Timer_ClockConfig"
            fields = struct_fields(ast_compiler, ast_flags, str(tu), builddir, rec)
            for field, node in zip(fields, lit.get("inner", [])):
                if node.get("kind") == "ImplicitValueInitExpr":
                    continue
                cfg[field] = src(node)
                ident = next((x.get("referencedDecl", {}).get("name") for x in call_chain.walk(node) if x.get("kind") == "DeclRefExpr"), None)
                if ident: names[field] = ident
        elif callee == "DL_Timer_setCaptureCompareValue" and len(args) >= 3:
            idx = next((x.get("referencedDecl", {}).get("name") for x in call_chain.walk(args[2]) if x.get("kind") == "DeclRefExpr"), src(args[2]))
            compares[idx] = (src(args[1]), True)
        elif callee == "DL_Timer_setCaptureCompareCtl" and len(args) >= 4:
            idx = next((x.get("referencedDecl", {}).get("name") for x in call_chain.walk(args[3]) if x.get("kind") == "DeclRefExpr"), src(args[3]))
            cc_mode[idx] = src(args[1])                      # the constant as written (DL_TIMER_CC_MODE_COMPARE is a macro: no DeclRefExpr in the AST)
    if "period" not in cfg:
        where = configured_in(text)
        return {"unsupported": (f"Timers are configured in: {where}. " if where else "") + "no DL_Timer_initTimerMode with a literal configuration on this instance in this function. Give --function the function that "
                "configures the timer (search the source for DL_Timer_initTimerMode); a function that only restarts or reads it has no period of its own"}
    mode = names.get("timerMode", "")
    if mode != "DL_TIMER_TIMER_MODE_PERIODIC_UP":
        return {"unsupported": f"timer mode {mode or cfg.get('timerMode')} (only periodic-up is modelled)"}
    for idx, (_, _) in compares.items():
        if cc_mode.get(idx) != "DL_TIMER_CC_MODE_COMPARE":
            return {"unsupported": f"{idx} is not set to compare mode in this function (capture or unknown)"}
    texts = {"period": cfg["period"], "prescale": cfg.get("prescale", "0")}
    div_name = names.get("divideRatio", "")
    dm = re.search(r"DIVIDE_(\d+)$", div_name)
    texts["divide"] = dm.group(1) if dm else "1"           # divide ratio 1 when no setClockConfig names another
    for idx, (expr, _) in compares.items():
        texts["cmp:" + idx] = expr
    # a value that is a parameter of the function: evaluate each call site of the function instead
    uses_param = [k for k, v in texts.items() if any(re.search(rf"\b{re.escape(p)}\b", v) for p in params if p)]
    variants = [(None, texts)]
    if uses_param or (names.get("divideRatio") in params):
        sites = call_sites(text, function)
        if not sites:
            return {"unsupported": f"{', '.join(uses_param)} depend on parameters of {function} and no call of it was found in {source_rel}"}
        variants = []
        for ln, argv in sites:
            if len(argv) != len(params):
                return {"unsupported": f"call of {function} at line {ln} has {len(argv)} arguments, expected {len(params)}"}
            bound = dict(zip(params, argv))
            sub = {}
            for k, v in texts.items():
                for p, a in bound.items():
                    v = re.sub(rf"\b{re.escape(p)}\b", f"({a})", v)
                sub[k] = v
            dv = names.get("divideRatio")
            if dv in bound:
                m2 = re.search(r"DIVIDE_(\d+)$", bound[dv].strip())
                sub["divide"] = m2.group(1) if m2 else sub["divide"]
            variants.append((ln, sub))
    results = []
    for ln, sub in variants:
        vals = evaluate(project, build, source_rel, list(sub.values()))
        need = {k: vals.get(v) for k, v in sub.items()}
        missing = [k for k, v in need.items() if v is None]
        if missing:
            return {"unsupported": f"the compiler could not evaluate {', '.join(missing)}: {', '.join(sub[k] for k in missing)}"}
        load, prescale, divide = need["period"], need["prescale"], need["divide"]
        tick_hz = clock_hz / ((prescale + 1) * divide) if clock_hz else None
        events = [{"event": "zero", "tick": 0, "per_period": 1}]
        events += [{"event": "compare-up " + k[4:].replace("_INDEX", ""), "tick": v, "per_period": 1} for k, v in need.items() if k.startswith("cmp:")]
        events.append({"event": "load", "tick": load, "per_period": 1})
        results.append({"call_site_line": ln, "period_ticks": load + 1, "period_register": load, "prescale": prescale, "divide": divide,
                        "tick_hz": tick_hz, "period_seconds": (load + 1) / tick_hz if tick_hz else None, "events": events})
    return {"instance": instance, "function": function, "mode": "periodic-up", "clock_hz": clock_hz, "clock_source": cfg.get("clockSel", ""), "file": str(tu), "line": line or 1,
            "backend": backend, "variants": results}
