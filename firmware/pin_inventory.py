#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""pin_inventory.py <project-dir> [--check <note.md|page.html>]

The pins a SysConfig project uses, made by the program, not by the model:
- every pin name the .syscfg mentions (assign, channel, mux select, suggested solution, xbar source ...),
- every pin the project source routes itself (IOMUX_PINCM_<pin> / IOMUX_<pin>_<function> in .c/.h, the build folders and docs skipped),
- the reserved debug pins of the package (a pin table must say they are taken),
each with its package pin number from the SysConfig device data (device and package from the .syscfg header).
--check: lists the inventory pins the note does not name, and table rows whose pin number differs from the device data.
Exit 1 when the check finds a gap. Python 3 standard library only.
"""
import argparse, glob, html, json, os, re, sys

SKIP_DIRS = {".git", "__pycache__", "SDKDocs", "Debug", "Release", "node_modules", ".theia", ".settings", "driverlib"}   # driverlib: a vendor copy, not the project's code


def device_data(header):
    dev = re.search(r'--device\s+"([^"]+)"', header)
    pkg = re.search(r'--package\s+"([^"]+)"', header)
    ver = re.search(r'"tool"\s*:\s*"(\d+\.\d+)', header)
    if not dev or not pkg:
        sys.exit("pin_inventory: the .syscfg header has no --device / --package")
    dev, pkg = dev.group(1), pkg.group(1)
    found = glob.glob(os.path.expanduser(f"~/ti/**/sysconfig_*/dist/deviceData/{dev}/{dev}.json"), recursive=True)
    if not found:
        sys.exit(f"pin_inventory: no SysConfig device data for {dev} under ~/ti")
    want = ver.group(1) if ver else ""
    found.sort(key=lambda p: (want and f"sysconfig_{want}" in p, p), reverse=True)
    return dev, pkg, found[0]


def load(path, pkg):
    d = json.load(open(path))
    pins = d["devicePins"]; pins = pins if isinstance(pins, dict) else {p["id"]: p for p in pins}
    pack = [p for p in (d["packages"].values() if isinstance(d["packages"], dict) else d["packages"]) if p.get("name") == pkg]
    if not pack:
        sys.exit(f"pin_inventory: package {pkg} not in {path}")
    ball = {e["devicePinID"]: e["ball"] for e in pack[0]["packagePin"]}
    by_name = {}
    for pid, p in pins.items():
        if pid in ball:
            by_name[p["name"]] = ball[pid]
    # the reserved debug pins: peripheral pins named DEBUG_* and the device pin they mux onto
    ppins = d["peripheralPins"]; ppins = ppins if isinstance(ppins, dict) else {p["id"]: p for p in ppins}
    dbg = {}
    muxes = d["muxes"].values() if isinstance(d["muxes"], dict) else d["muxes"]
    for m in muxes:
        for s in m.get("muxSetting", []):
            nm = ppins.get(s.get("peripheralPinID"), {}).get("name", "")
            dp = m.get("devicePinID")
            if nm.startswith("DEBUG") and dp in ball:
                dbg[pins[dp]["name"]] = nm
    # devices whose debug port has its own pins (no mux): the JTAG / SWD pins of the package are taken as well
    for pid, p in pins.items():
        if pid in ball and re.fullmatch(r"(?:TCK|TMS|TDI|TDO|TRSTn?|SWDIO|SWCLK|EMU[01])(?:_\w+)?", p["name"]):
            dbg.setdefault(p["name"], "DEBUG_" + p["name"])
    return by_name, dbg


PIN_NAME = re.compile(r"^(?:P[A-Z]\d{1,2}|GPIO\d{1,3})$")      # a port pin of TI MCUs (PA26) or a numbered GPIO pin (GPIO47)


def short(name):  # "PC16_X1" -> "PC16"; names without "_" stay
    return name.split("_")[0]


def build_defines(proj, config):
    """the macros a CCS build configuration defines (its compiler DEFINE option in .cproject); None when there is no such configuration"""
    p = os.path.join(proj, ".cproject")
    if not config or not os.path.exists(p):
        return None
    s = open(p, encoding="utf-8", errors="replace").read()
    m = re.search(rf'<configuration [^>]*name="{re.escape(config)}"(.*?)</configuration>', s, re.S)
    if not m:
        sys.exit(f"pin_inventory: no build configuration {config} in {p}")
    out = {}
    for o in re.finditer(r'<option [^>]*superClass="[^"]*compilerID\.DEFINE"[^>]*>(.*?)</option>', m.group(1), re.S):
        for v in re.findall(r'value="([^"$][^"]*)"', o.group(1)):
            k, _, val = v.partition("=")
            out[k] = val or "1"
    for k in undefined_names(m.group(1)):      # the compiler gets -D first, then -U: an undefined macro is not defined in this build
        out.pop(k, None)
    return out


def undefined_names(block):
    """the macros a build configuration undefines (its compiler U option in .cproject, passed as -U after the -D options)"""
    return {v.partition("=")[0] for o in re.finditer(r'<option [^>]*superClass="[^"]*compilerID\.U"[^>]*>(.*?)</option>', block, re.S)
            for v in re.findall(r'value="([^"$][^"]*)"', o.group(1))}


def build_define_names(proj):
    """every macro name any build configuration of the project defines: with one configuration chosen, the others' names are decided (not defined)"""
    p = os.path.join(proj, ".cproject")
    if not os.path.exists(p):
        return set()
    s = open(p, encoding="utf-8", errors="replace").read()
    names = set()
    for o in re.finditer(r'<option [^>]*superClass="[^"]*compilerID\.DEFINE"[^>]*>(.*?)</option>', s, re.S):
        names |= {v.partition("=")[0] for v in re.findall(r'value="([^"$][^"]*)"', o.group(1))}
    return names


def preprocess(files, defines, decided=()):
    """A small preprocessor for the project's own conditionals: which lines a build compiles, and the object-like macros it ends
    with. #ifdef / #ifndef / #if / #elif / #else / #endif and #define. A name the project defines somewhere (or the build defines)
    is decided; a name it never defines (an SDK or compiler macro) leaves the branch open: every branch of that chain counts, so no
    code is dropped on a guess. {file: set of active line numbers}, {macro: value}, resolve."""
    macros, active = dict(defines), {}
    hdrs = sorted(f for f in files if f.endswith(".h")) + sorted(f for f in files if not f.endswith(".h"))
    known = set(defines) | set(decided)
    for f in hdrs:
        known |= set(re.findall(r"(?m)^\s*#\s*define\s+(\w+)", open(f, encoding="utf-8", errors="replace").read()))

    def value(expr):
        """True / False, or None when the expression names a macro the project never defines"""
        unknown = [False]

        def dfn(m):
            n = m.group(1) or m.group(2)
            if n in macros:
                return "1"
            if n not in known:
                unknown[0] = True
            return "0"
        e = re.sub(r"defined\s*\(\s*(\w+)\s*\)|defined\s+(\w+)", dfn, expr)

        def ident(m):
            v = resolve(m.group(0))
            if v is None and m.group(0) not in known and m.group(0) not in ("and", "or", "not"):
                unknown[0] = True
            return str(v) if v is not None else "0"
        e = re.sub(r"\b[A-Za-z_]\w*\b", ident, e)
        if unknown[0]:
            return None
        e = e.replace("&&", " and ").replace("||", " or ").replace("!", " not ").replace("not =", "!=")
        try:
            return bool(eval(e, {"__builtins__": {}}))
        except Exception:
            return None

    def resolve(name, depth=0):
        v = macros.get(name)
        if v is None or depth > 8:
            return None
        v = re.sub(r"//.*|/\*.*?\*/", "", str(v)).strip().strip("()").rstrip("uUlL")
        if re.fullmatch(r"0[xX][0-9a-fA-F]+|\d+", v):
            return int(v, 0)
        if re.fullmatch(r"[A-Za-z_]\w*", v):
            return resolve(v, depth + 1)
        return None

    def name_cond(name, want_defined):
        if name in macros:
            return want_defined
        return (not want_defined) if name in known else None

    for f in hdrs:
        on, stack = set(), []          # stack of [this branch active, a branch of this chain was taken for sure, parent active]
        cur = True
        for n, raw in enumerate(open(f, encoding="utf-8", errors="replace"), 1):
            l = raw.strip()
            m = re.match(r"#\s*(ifdef|ifndef|if|elif|else|endif)\b\s*(.*)", l)
            if m:
                kw, rest = m.groups()
                rest = re.sub(r"//.*|/\*.*?\*/", "", rest).strip()
                if kw in ("ifdef", "ifndef", "if"):
                    c = name_cond(rest.split()[0], kw == "ifdef") if kw != "if" else value(rest)
                    if kw == "ifndef" and c is None:
                        c = True                  # an include guard or a default: the usual case is "not defined yet"
                    act = cur and (c is not False)
                    stack.append([act, c is True, cur]); cur = act
                elif kw == "elif" and stack:
                    _a, taken, par = stack[-1]
                    c = None if taken else value(rest)
                    act = par and not taken and (c is not False)
                    stack[-1] = [act, taken or c is True, par]; cur = act
                elif kw == "else" and stack:
                    _a, taken, par = stack[-1]
                    stack[-1] = [par and not taken, True, par]; cur = par and not taken
                elif kw == "endif" and stack:
                    cur = stack.pop()[2]
                continue
            if cur:
                on.add(n)
                d = re.match(r"#\s*define\s+(\w+)(?!\()\s*(.*)", l)
                if d:
                    macros[d.group(1)] = re.sub(r"//.*|/\*.*?\*/", "", d.group(2)).strip() or "1"
        active[f] = on
    return active, macros, resolve


def pinmap(ddpath, dev):
    """the PINCM index and the IOMUX function values of each pin, from the SDK pin map header of the device (none when not found)"""
    hits =glob.glob(os.path.expanduser(f"~/ti/**/source/device/{dev.lower()}/include/hw/hw_pinmap.h"), recursive=True)
    if not hits:
        return {}, {}
    s = open(sorted(hits)[-1], encoding="utf-8", errors="replace").read()
    index = {int(v): p for p, v in re.findall(r"IOMUX_PINCM_([A-Z]+\d+)\s*=\s*(\d+)", s)}
    funcs = {}
    for p, f, v in re.findall(r"#define\s+IOMUX_([A-Z]+\d+)_(\w+)\s+(\d+)U?", s):
        funcs.setdefault(p, {})[int(v)] = f
    return index, funcs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("--config", help="the CCS build configuration the product uses: its defines decide which #if branches count")
    ap.add_argument("--check")
    ap.add_argument("--ref", action="append", default=[], help="folder of reference notes (another project, an older version): the lines that name each pin are listed")
    a = ap.parse_args()
    proj = os.path.abspath(os.path.expanduser(a.project))
    cfgs = sorted(glob.glob(os.path.join(proj, "*.syscfg")))
    if not cfgs:
        sys.exit("pin_inventory: no .syscfg in " + proj)
    # every configuration file of the project (a board may split its pins over several); the first one with a device header names the device
    rows_src = []                                  # (file name, line number, line) over all files
    for c in cfgs:
        rows_src += [(os.path.basename(c), i, l) for i, l in enumerate(open(c, encoding="utf-8", errors="replace").read().split("\n"), 1)]
    cfg = next((c for c in cfgs if re.search(r"--device\s+\"", open(c, encoding="utf-8", errors="replace").read()[:3000])), cfgs[0])
    text = "\n".join(l for _f, _i, l in rows_src)
    dev, pkg, ddpath = device_data(open(cfg, encoding="utf-8", errors="replace").read()[:3000])
    balls, debug = load(ddpath, pkg)
    names = {}                                     # pin name (full, and its port-pin short form) -> package pin
    for n, b in balls.items():
        for k in {n, short(n)}:
            if PIN_NAME.match(k):
                names.setdefault(k, b)
    cfg_names = tuple(os.path.basename(c) for c in cfgs)
    inv = {}  # pin -> list of "source:line text"
    pinvars = {}  # pin -> syscfg variables whose lines name it
    names_of = {}  # syscfg variable -> its $name (and the $name of pin sub-objects)
    for line in text.split("\n"):
        m = re.match(r"\s*(\w+)\.\$name\s*=\s*\"([^\"]+)\"", line)  # the instance's own name only (not its pins' names)
        if m and not m.group(2).startswith("drivers_"):
            names_of.setdefault(m.group(1), []).append(m.group(2))
    for fname, n, line in rows_src:
        v = re.match(r"\s*(\w+)\.", line)
        if line.lstrip().startswith(("*", "/*", "//")):
            continue
        if re.match(r"\s*[\w.\[\]\"]+\.\$?name\s*=", line):
            continue        # a name (uart2.$name = "SIG_UART_PA26") is not a pin assignment, even when it spells a pin
        for q in re.findall(r'"([^"]+)"', line):
            for tok in re.split(r"[_\s,/]+", q):
                if tok in names:
                    inv.setdefault(tok, []).append(f"{fname}:{n}: {line.strip()[:90]}")
                    if v:
                        pinvars.setdefault(tok, set()).add(v.group(1))
                        # a pin line inside an associatedPins[k] block: the $name of that element names the pin
                        # the name given to the same object (adc1.SOC0.channel -> adc1.SOC0.name): a channel or a pin of a group has its own name
                        obj = re.match(r"\s*([\w.\[\]\"]+)\.\$?\w+\s*=", line)
                        if obj and obj.group(1).count(".") >= 1:
                            nm = re.search(rf"^\s*{re.escape(obj.group(1))}\.\$?name\s*=\s*\"([^\"]+)\"", text, re.M)
                            if nm and not nm.group(1).startswith("drivers_"):
                                pinvars[tok].add("=" + nm.group(1))
                        k = re.match(r"\s*\w+\.associatedPins\[(\d+)\]", line)
                        if k:  # one pin of a pin group: its own name, not the group's (the group holds unrelated pins)
                            pinvars[tok].discard(v.group(1))
                            em = re.search(rf"{v.group(1)}\.associatedPins\[{k.group(1)}\]\.\$name\s*=\s*\"([^\"]+)\"", text)
                            if em: pinvars[tok].add("=" + em.group(1))
                        # a pin routed into an input crossbar: the instances that select that crossbar input use it too
                        x = re.search(rf"^{v.group(1)}\.\w*[Ii]nput\s*=\s*\"\w*?(INPUT\d+)\"", text, re.M)
                        if x:
                            for c in re.finditer(rf"^(\w+)\.\w*[Ii]nput\s*=\s*\"\w*_INPUT\w*?{x.group(1)[5:]}\"", text, re.M):
                                if c.group(1) != v.group(1) and re.search(r"XBAR" + x.group(1)[5:] + r"\b|INPUTXBAR" + x.group(1)[5:], text.split("\n")[[i for i, l in enumerate(text.split("\n")) if l.startswith(c.group(1) + ".")][0]] + c.group(0)):
                                    pinvars[tok].add(c.group(1))
    code_files = []
    # analog inputs: an ADC object assigned to an instance (ADC0, ADCA) with a channel (ADC_CH_ADCIN4) reads the package pin that the device
    # data names for that pair (ADC0_AIN4 on one family, "A4/B8" on another): those pins are used too, without a mux line of their own
    analog = {}
    for n, b in balls.items():
        for t in re.split(r"[,/\s]+", n):
            if t:
                analog.setdefault(t, (n, b))
    inst_of = {v: i for v, i in re.findall(r'(?m)^\s*(\w+)\.(?:ADC|peripheral)\.\$(?:assign|suggestSolution)\s*=\s*"(ADC\w*)"', text)}
    for fname, n, line in rows_src:
        m = re.match(r'\s*(\w+)\.\w*[Cc]hannel\w*\s*=\s*"\w*?ADCIN(\d+)"', line)
        if m and m.group(1) in inst_of:
            inst, ch = inst_of[m.group(1)], m.group(2)
            for tok in (f"{inst}_AIN{ch}", f"{inst[-1]}{ch}" if re.fullmatch(r"ADC[A-Z]", inst) else ""):
                if tok and tok in analog:
                    names.setdefault(tok, analog[tok][1])
                    inv.setdefault(tok, []).append(f"{fname}:{n}: {line.strip()[:70]} -> analog input {tok} (device pin {analog[tok][0]}, {inst} channel {ch})")
                    pinvars.setdefault(tok, set()).add(m.group(1))
                    break
    for d, dirs, fs in os.walk(proj):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.lower().startswith(("debug", "release"))]   # build output folders, any case
        code_files += [os.path.join(d, f) for f in fs if f.endswith((".c", ".h"))]
    defines = build_defines(proj, a.config)
    active, macros, resolve = preprocess(code_files, defines or {}, build_define_names(proj) if defines is not None else ())   # unknown macros keep both branches
    live = lambda p, n: n in active.get(p, set())                         # a line the build compiles (as far as the project's macros tell)
    pincm, funcs = pinmap(ddpath, dev)
    routed_fn = {}   # function name (UC0_RX_SCL_SCLK) -> [(pin, where, enclosing function)] set by the code itself
    cfg_sig = {}     # signal (UC0_RX) -> [(pin, where)] the configuration assigns
    # a pin named in a #define counts only when the build uses that macro (a board header can define many pin settings it never applies)
    pending = {}                                   # macro name -> [(pin, entry)]

    def add(tok, entry, line):
        d = re.match(r"\s*#\s*define\s+(\w+)", line)
        if d:
            pending.setdefault(d.group(1), []).append((tok, entry))
        else:
            inv.setdefault(tok, []).append(entry)

    for p in code_files:
        for n, line in enumerate(open(p, encoding="utf-8", errors="replace"), 1):
            if not live(p, n):
                continue
            if line.lstrip().startswith(("//", "*", "/*")):
                continue
            for tok in re.findall(r"IOMUX_(?:PINCM_)?([A-Z]+\d+)", line):
                if tok in names:
                    add(tok, f"{os.path.relpath(p, proj)}:{n}: {line.strip()[:90]}", line)
            # a pin-mux value named in the code (GPIO_0_EPWM1_A: pin GPIO0, function EPWM1_A), set with the driver's pin-config call
            for num in re.findall(r"\bPIN_GPIO(\d{1,3})\b", line):          # a pin table in the project's own code (MCU+ SDK Pinmux_config arrays)
                tok = f"GPIO{num}"
                if tok in names:
                    add(tok, f"{os.path.relpath(p, proj)}:{n}: {line.strip()[:70]} -> {tok} in a pin table of the code", line)
            for num, func in re.findall(r"\bGPIO_(\d{1,3})_(\w+)", line):
                tok = f"GPIO{num}"
                if tok in names:
                    add(tok, f"{os.path.relpath(p, proj)}:{n}: {line.strip()[:70]} -> {tok} function {func}", line)
            # a pin routed by writing the IOMUX register with an index the build's macros give (PINCM[IO_PAD] = function)
            w = re.search(r"PINCM\s*\[\s*(\w+)\s*\]\s*=\s*([^;]+);", line)
            if w and pincm:
                idx = int(w.group(1)) if w.group(1).isdigit() else resolve(w.group(1))
                pin = pincm.get(idx) if idx is not None else None
                if pin in names:
                    vals = [resolve(t) for t in re.findall(r"\b[A-Za-z_]\w*\b", w.group(2))]
                    fn = next((funcs.get(pin, {}).get(v) for v in vals if v is not None and funcs.get(pin, {}).get(v)), None)
                    src = open(p, encoding="utf-8", errors="replace").read().split("\n")
                    owner = next((re.match(r"^[\w\s\*]+?\b(\w+)\s*\(", src[j]).group(1) for j in range(n - 1, -1, -1)
                                  if re.match(r"^[A-Za-z_][\w\s\*]*\b\w+\s*\([^;]*\)\s*\{?\s*$", src[j]) and not src[j].startswith(("if", "for", "while", "switch"))), "")
                    inv.setdefault(pin, []).append(f"{os.path.relpath(p, proj)}:{n}: {line.strip()[:70]} -> {pin} " + (f"function {fn}" if fn else "pad setting only")
                                                   + (f", in {owner}()" if owner else "") + f" ({w.group(1)} = {idx}, build {a.config})")
                    if fn:
                        routed_fn.setdefault(fn, []).append((pin, f"{os.path.relpath(p, proj)}:{n}", owner))
    cache = {f: open(f, encoding="utf-8", errors="replace").read().split("\n") for f in code_files}
    live_lines = [(f, i + 1, l) for f, lines in cache.items() for i, l in enumerate(lines) if live(f, i + 1) and not l.lstrip().startswith(("//", "*", "/*"))]
    for _round in range(4):
        if not pending:
            break
        nxt = {}
        for name, entries in pending.items():
            pat = re.compile(rf"\b{re.escape(name)}\b")
            for f, i, l in live_lines:
                if not pat.search(l) or re.match(rf"\s*#\s*define\s+{re.escape(name)}\b", l):
                    continue
                alias = re.match(r"\s*#\s*define\s+(\w+)", l)
                if alias:
                    nxt.setdefault(alias.group(1), []).extend(entries)
                else:
                    for tok, entry in entries:
                        inv.setdefault(tok, []).append(entry)
                        inv[tok].append(f"{os.path.relpath(f, proj)}:{i}: {l.strip()[:80]} -> {tok} set through {name}")
        pending = {k: v for k, v in nxt.items() if k not in pending}

    def guard_of(lines, i):
        """the nearest enclosing if/case/#if line above line i (a mode or condition the use depends on)"""
        depth, pp = 0, 0
        for j in range(i - 1, max(-1, i - 80), -1):
            l = lines[j]
            if re.match(r"\s*#\s*endif", l):
                pp += 1; continue
            if re.match(r"\s*#\s*(if|ifdef|ifndef|elif|else)\b", l):
                if pp == 0:
                    return l.strip()[:70]          # the #if / #elif / #else branch that holds line i
                if re.match(r"\s*#\s*if", l):
                    pp -= 1
                continue
            if pp:
                continue                            # inside a closed #if block above: not the line's own branch
            depth += l.count("}") - l.count("{")
            if depth < 0:  # the block that holds line i opens here; its condition is on this line or the one above ("{" alone)
                for c in (l, lines[j - 1] if j > 0 else ""):
                    if re.search(r"\b(if|case|switch|else|while|for)\b", c):
                        return c.strip()[:70]
                return ""
        return ""

    def uses(pin):
        """code lines that use the configuration names of this pin (the instance macro or the pin's own name), max 3"""
        out, seen = [], set()
        tags = set()
        for var in pinvars.get(pin, ()):
            if var.startswith("="):
                tags.add(var[1:])
            else:
                tags.update(names_of.get(var, []))
        for tag in sorted(tags):
            pat = re.compile(rf"\b\w*{re.escape(tag)}\w*\b")
            for f, lines in cache.items():
                for i, l in enumerate(lines):
                    if pat.search(l) and live(f, i + 1) and not l.lstrip().startswith(("//", "*", "/*", "#")) and (f, i) not in seen:
                        seen.add((f, i)); g = guard_of(lines, i)
                        out.append(f"{tag}: {os.path.relpath(f, proj)}:{i + 1}: {l.strip()[:70]}" + (f"   [under: {g}]" if g else ""))
                        if len(out) >= 3:
                            return out
        return out

    conds = {}
    compare = {}   # reference folder -> [(pin, same|differs|not in the reference, reference value, where)]
    refs =[os.path.abspath(os.path.expanduser(r)) for r in a.ref]
    ref_cache = {}

    def ref_lines(r, pin):
        if r not in ref_cache:
            ref_cache[r] = [(f, open(f, encoding="utf-8", errors="replace").read().split("\n")) for f in sorted(glob.glob(os.path.join(r, "*.md")))]
        out = []
        for f, lines in ref_cache[r]:
            for i, l in enumerate(lines, 1):
                if re.search(rf"(?<![A-Za-z0-9]){pin}(?!\d)", l):
                    head = ""
                    if l.lstrip().startswith("|"):      # a table row: its header says which column is which (an older and a newer value side by side)
                        for j in range(i - 2, max(-1, i - 80), -1):
                            if re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[j]) and j > 0:
                                hdr = lines[j - 1].strip()
                                head = f" (columns: {hdr[:120]}, header at line {j})"
                                # the column of the reference itself: the header cell that shares a word with the reference folder's name
                                # (a porting note lists the original and the ported value side by side; the folder is the ported one)
                                cols = [c.strip() for c in hdr.strip("|").split("|")]
                                vals = [c.strip() for c in l.strip().strip("|").split("|")]
                                fw = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9]{3,}", os.path.basename(r))}
                                own = [k for k, c in enumerate(cols) if any(w in c.lower() for w in fw)]
                                if len(own) == 1 and own[0] < len(vals) and len(cols) == len(vals):
                                    head += f"; value of this reference ({cols[own[0]]}): {vals[own[0]].replace('**', '')}"
                                break
                            if not lines[j].lstrip().startswith("|"):
                                break
                    out.append(f"{os.path.basename(f)}:{i}: {l.strip()[:140]}{head}")
        out.sort(key=lambda x: "(columns:" not in x)        # table rows with their header first
        return out[:4]

    print(f"PIN INVENTORY {os.path.basename(proj)}  device {dev}  package {pkg}  (pin numbers: {ddpath})"
          + (f"  build {a.config}: defines {', '.join(sorted(defines))}" if defines is not None else ""))
    # who applies the configuration's pin lines: the generated pin-mux init, called by the project's own code
    callers = [f"{os.path.relpath(f, proj)}:{i + 1}: {l.strip()[:70]}" for f, lines in cache.items() for i, l in enumerate(lines)
               if re.search(r"\b(?:SYSCFG_DL_(?:Pinmux_)?init|Board_init|PinMux_init|Pinmux_init|System_init)\s*\(\s*\)\s*;", l) and live(f, i + 1) and not l.lstrip().startswith(("//", "*"))]
    print("CONFIGURATION PINS APPLIED BY: " + ("; ".join(callers) if callers else "no call of the generated pin-mux init in the project code (the configuration's pin lines may not be applied)"))
    # ho_pin_am261 r8: the configuration names the instance (epwm1) but not the device signal; SysConfig's generated pin-mux file says it
    # ("/* EPWM2_B -> GPIO48 (B2) */", made from the device data), so the answer had to guess EPWM2_B.
    gen_sig = {}
    for root, _dirs, files in os.walk(proj):
        for fn in files:
            if fn.startswith("ti_") and fn.endswith(".c") and "pinmux" in fn:
                fp = os.path.join(root, fn)
                for k, l in enumerate(open(fp, encoding="utf-8", errors="replace"), 1):
                    g = re.match(r"^\s*/\*\s*(\w+)\s*->\s*(\w+)\s*\((\w+)\)\s*\*/", l)
                    if g:
                        gen_sig.setdefault(g.group(2), []).append(f"{g.group(1)} ({os.path.relpath(fp, proj)}:{k}, generated by SysConfig)")
    for pin in sorted(inv, key=lambda x: int(names[x]) if names[x].isdigit() else 999):
        srcs = inv[pin]
        cfgs = [x for x in srcs if x.startswith(cfg_names)]
        print(f"{pin:6} pin {names[pin]:>4}  {srcs[0]}" + (f"  (+{len(srcs) - 1} more)" if len(srcs) > 1 else ""))
        for extra in cfgs[1:4]:
            print("         also set: " + extra)
        tags = sorted({v[1:] for v in pinvars.get(pin, ()) if v.startswith("=")} | {t for v in pinvars.get(pin, ()) if not v.startswith("=") for t in names_of.get(v, [])})
        if tags:
            print("         names: " + ", ".join(tags))
        insts = []   # the hardware instance the configuration object resolves to (outputxbar1 -> OUTPUTXBAR2, mcpwm1 -> MCPWM4)
        for v in sorted(x for x in pinvars.get(pin, ()) if not x.startswith("=")):
            m = re.search(rf"^{re.escape(v)}\.peripheral\.\$(?:assign|suggestSolution)\s*=\s*\"([^\"]+)\"", text, re.M)
            if m and m.group(1) not in ("ANALOG",):
                insts.append(f"{v} -> {m.group(1)}")
        if insts:
            print("         instance: " + ", ".join(insts))
        for sig in list(dict.fromkeys(gen_sig.get(pin, [])))[:2]:
            print("         signal: " + sig)
        # proj_softuart r1/r3: "timerCapture1 ... ccp0Pin = PA26" was read as channel CCP1 from the instance's name; the channel is the
        # field: ccp<n>Pin is capture/compare channel CCP<n> of the instance
        for x in cfgs:
            c = re.search(r":\s*(\w+)\.peripheral\.ccp(\d+)Pin\.\$assign", x)
            if c:
                hw = next((i.split(" -> ")[1] for i in insts if i.startswith(c.group(1) + " ")), c.group(1))
                print(f"         channel: CCP{c.group(2)} of {hw} (field ccp{c.group(2)}Pin; the number in the name {c.group(1)} is not the channel)")
        for x in cfgs:      # the signal this configuration gives the pin (uart2 rxPin -> UC0 RX), to find a signal on two pins
            s = re.search(r":\s*(\w+)\.peripheral\.(rx|tx)Pin\.\$assign", x)
            if s:
                hw = next((i.split(" -> ")[1] for i in insts if i.startswith(s.group(1) + " ")), "")
                if hw:
                    cfg_sig.setdefault(f"{hw}_{s.group(2).upper()}", []).append((pin, x.split(": ")[0]))
        for src in srcs[1:]:
            if not src.startswith(cfg_names):
                print("         routed in code: " + src)
        for hint in dict.fromkeys(uses(pin)):
            print("         used: " + hint)
            g = re.search(r"\[under: (.*)\]$", hint)
            if g and re.search(r"\b(if|case|switch)\b|#\s*if", g.group(1)):  # a mode or flag decides; a loop condition does not
                conds.setdefault(pin, set()).update(t for t in re.findall(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b|\b[A-Z]{4,}\b", g.group(1)) if t not in ("NULL", "TRUE", "FALSE"))
        mine = " ".join([srcs[0]] + cfgs + tags + insts + [h.split(":")[0] for h in uses(pin)]).upper()
        for r in refs:
            rl = ref_lines(r, pin)
            for line in rl:
                print("         ref: " + line)
            # the reference's own value for this pin, from a table row that names the pin first, compared with this project:
            # the same function when a name or value of the reference cell appears in this project's lines for the pin
            own = [l for l in rl if "value of this reference" in l]
            own.sort(key=lambda l: not re.search(rf":\d+: \|\s*\**{pin}\**\s*\|", l))
            if own:
                m = re.search(r"value of this reference \(([^)]*)\): (.*)$", own[0])
                val, where = m.group(2).strip(), own[0].split(": ")[0]
                toks = [t.upper() for t in re.findall(r"[A-Za-z][A-Za-z0-9_]{1,}", val) if t.upper() not in ("GPIO", "OUTPUT", "INPUT", "PIN", "IN", "OUT")]
                free = not toks or re.search(r"空閒|空闲|閒置|free|unused|idle|none|^[—\-–]+$", val, re.I)
                same = (not free) and any(t in mine for t in toks)
                verdict = "same" if same else "differs"
                compare.setdefault(r, []).append((pin, verdict, val, where))
                print(f"         compare ({os.path.basename(r)}): the reference says \"{val}\" ({where}, column {m.group(1)}) -> {verdict}")
            elif r:
                compare.setdefault(r, []).append((pin, "not in the reference", "", ""))
                print(f"         compare ({os.path.basename(r)}): no row of the reference tables gives this pin's value -> not in the reference")
    for r, rows in compare.items():
        diff = [f"{p} (the reference: {v}, {w})" for p, s, v, w in rows if s == "differs"]
        none = [p for p, s, _v, _w in rows if s == "not in the reference"]
        print(f"COMPARE {os.path.basename(r)}: differs: {', '.join(diff) or 'none'}; not in the reference: {', '.join(none) or 'none'}; "
              f"same: {', '.join(p for p, s, _v, _w in rows if s == 'same') or 'none'}")
    for pin, sig in sorted(debug.items()):
        print(f"{short(pin):6} pin {balls[pin]:>4}  reserved debug pin {sig}" + ("  ALSO USED ABOVE" if short(pin) in inv else ""))
    # one signal on two pins: the configuration puts it on one pin, the code routes it to another (which pin holds it depends on
    # whether that code has run yet)
    for sigl, cpins in sorted(cfg_sig.items()):
        for fn, routes in routed_fn.items():
            if fn.startswith(sigl + "_") or fn == sigl:
                for rp, where, owner in routes:
                    for cp, cwhere in cpins:
                        if cp != rp:
                            print(f"CONFLICT {sigl}: the configuration puts it on {cp} ({cwhere}, applied at boot by the pin-mux init), "
                                  f"the code routes it to {rp} ({where}" + (f", in {owner}()" if owner else "") + f"); until that code runs, {sigl} is on {cp}")
    if not a.check:
        return
    doc = open(a.check, encoding="utf-8", errors="replace").read()
    if a.check.endswith((".html", ".htm")):
        doc = re.sub(r"</t[dh]>", " | ", doc, flags=re.I)
        doc = re.sub(r"</tr>", "\n", doc, flags=re.I)
        doc = html.unescape(re.sub(r"<[^>]+>", " ", doc))
    gaps = 0
    wanted = set(inv) | {short(p) for p in debug}
    for pin in sorted(wanted):
        if not re.search(rf"(?<![A-Za-z0-9]){pin}(?!\d)", doc):
            gaps += 1
            why = "reserved debug pin" if pin not in inv else inv[pin][0]
            print(f"MISSING {pin} (pin {names[pin]}): {why}")
    for line in doc.split("\n"):
        cells = [c.strip(" `*") for c in line.split("|")]
        pins = [c for c in cells if re.fullmatch(r"[A-Z]+\d+(?:[_/]\w+)?", c) and short(c.replace("/", "_")) in names]
        nums = [c for c in cells if re.fullmatch(r"\d{1,3}", c)]
        if len(pins) == 1 and nums:
            pin = short(pins[0].replace("/", "_"))
            if names[pin] not in nums:
                gaps += 1
                print(f"WRONG NUMBER {pin}: the row says {','.join(nums)}, the device data says {names[pin]}: {line.strip()[:100]}")
    # the role: a pin the code uses only under a condition (a mode, a flag) is described with that condition
    doclines = doc.split("\n")
    for pin, toks in sorted(conds.items()):
        near = " ".join(l for l in doclines if re.search(rf"(?<![A-Za-z0-9]){pin}(?!\d)", l))
        if toks and not any(t in near for t in toks):
            gaps += 1
            print(f"ROLE {pin}: the code uses it only under {', '.join(sorted(toks))} (see `used:` above); no line of the note that names {pin} says so")
    print(f"PINCHECK: inventory={len(wanted)} gaps={gaps}")
    sys.exit(1 if gaps else 0)


if __name__ == "__main__":
    main()
