#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Run SysConfig as a calculator using project_facts or explicit CLI inputs."""
import argparse
import csv
import filecmp
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import project_facts  # noqa: E402
from sdk_inventory import DEFAULT_ROOT, inventory  # noqa: E402


IGNORED_SUFFIXES = {".obj", ".lst", ".o", ".d", ".dot", ".pp", ".rov.xs"}
PARAMETER_WORDS = ("BAUD", "IBRD", "FBRD", "PRESCAL", "DIV", "PERIOD", "LOAD")
DEFINE_RE = re.compile(r"^\s*#define\s+([A-Za-z_]\w*)\s+(.+?)\s*$")
STRUCT_RE = re.compile(r"\bstatic\s+const\s+([A-Za-z_]\w*(?:\s+[A-Za-z_]\w*)*)\s+([A-Za-z_]\w*)\s*=\s*\{")
FIELD_RE = re.compile(r"\.([A-Za-z_]\w*)\s*=\s*([^,\n}]+)")
IOMUX_FUNC_RE = re.compile(r"#define\s+(\w+)_IOMUX_FUNC\s+\(?IOMUX_(P[A-Z]\d+)_(\w+?)\)?\s*$")
PIN_RE = re.compile(r"Defines\s+for\s+([^:]+):.*?with\s+pinCMx\s+(\S+)\s+on\s+package\s+pin\s+(\S+)", re.I)
MSPM0_PIN_RE = re.compile(r"\b(DL_GPIO_(?:setPins|clearPins|togglePins|enableOutput|enableInput))\s*\(\s*(GPIO[A-Z0-9_]+)\s*,\s*(DL_GPIO_PIN_\w+)\s*\)")
C2000_PIN_RE = re.compile(r"\b(GPIO_(\d+)_\w+)\b|\bGPIO_setPinConfig\s*\(\s*(GPIO_\d+_[A-Z0-9_]+)")
PIN_RECOGNIZERS = ("am26_comment", "am13_iomux", "mspm0_driverlib", "c2000_driverlib")


def _strip_comment(value):
    return re.split(r"\s*(?://|/\*)", value, maxsplit=1)[0].strip()


def _numeric(value):
    compact = value.strip()
    while compact.startswith("(") and compact.endswith(")"):
        compact = compact[1:-1].strip()
    return bool(re.fullmatch(r"[-+]?(?:0[xX][0-9A-Fa-f]+|\d+)(?:[uUlLfF]+)?", compact))


def _entry(label, value, path, line, kind, **extra):
    row = {"label": label, "value": value, "file": path.as_posix(), "line": line, "kind": kind}
    row.update(extra)
    return row


def parse_generated(output_dir):
    """Extract clocks, numeric parameters, struct fields and pin comments."""
    output_dir = Path(output_dir)
    clocks, parameters, pins = [], [], []
    for path in sorted(item for item in output_dir.rglob("*") if item.is_file() and item.suffix.lower() in {".c", ".h", ".csv"}):
        relative = path.relative_to(output_dir)
        if path.suffix.lower() == ".csv" and path.name.lower() == "pinmux.csv":
            with path.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.reader(stream))
            header = next((i for i, row in enumerate(rows) if row[:3] == ["Pin", "Name", "Selected Mode"]), None)
            if header is not None:
                for row in rows[header + 1:]:
                    if len(row) < 4:
                        continue
                    package_pin, name, selected = row[:3]
                    # Preserve the selected pin mode when supplied, and available GPIO mux choices as options.
                    modes = [(selected, "selected")] if selected else []
                    modes.extend((mode, "option") for mode in row[3:] if re.fullmatch(r"GPIO\d+|(?:EPWM|SCIA|SCIB|SPI[A-B]|I2C[A-B]|MCAN|CAN[A-B])\w*", mode))
                    for mode, mode_kind in modes:
                        if not mode:
                            continue
                        pins.append(_entry(f"{name}:{mode}", f"{name} -> pin {package_pin} ({mode})", relative, 0,
                                           "pin" if mode_kind == "selected" else "pin_option",
                                           pad=name, package_pin=package_pin, function=mode, selected=mode_kind == "selected"))
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        for number, line in enumerate(lines, 1):
            match = DEFINE_RE.match(line)
            if match:
                name, value = match.group(1), _strip_comment(match.group(2))
                if re.search(r"_FREQ(?:_HZ)?$", name):
                    clocks.append(_entry(name, value, relative, number, "clock"))
                if any(word in name for word in PARAMETER_WORDS) and _numeric(value):
                    parameters.append(_entry(name, value, relative, number, "define"))
            match = IOMUX_FUNC_RE.search(line)
            if match:                       # AM13 style: #define GPIO_<SIG>_IOMUX_FUNC IOMUX_PA26_TIMG4_0_CCP0 (pad and function)
                pins.append(_entry(match.group(1), f"{match.group(2)} -> {match.group(3)}", relative, number, "pin",
                                   pad=match.group(2), function=match.group(3)))
            match = PIN_RE.search(line)
            if match:
                signal, pad, package_pin = (part.rstrip("*/") for part in match.groups())
                pins.append(_entry(signal, f"{pad} -> {package_pin}", relative, number, "pin",
                                   pad=pad, package_pin=package_pin))
            match = MSPM0_PIN_RE.search(line)
            if match:
                pins.append(_entry(match.group(3), f"{match.group(2)} -> {match.group(1)}", relative, number, "pin",
                                   pad=match.group(2), function=match.group(1)))
            match = C2000_PIN_RE.search(line)
            if match:
                token = match.group(1) or match.group(3)
                gpio = match.group(2) or re.search(r"GPIO_(\d+)_", token).group(1)
                pins.append(_entry(token, f"GPIO{gpio} -> {token}", relative, number, "pin", pad=f"GPIO{gpio}", function=token))
        for match in STRUCT_RE.finditer(text):
            opening = text.find("{", match.start())
            depth, end = 0, opening
            while end < len(text):
                if text[end] == "{":
                    depth += 1
                elif text[end] == "}":
                    depth -= 1
                    if depth == 0:
                        end += 1
                        break
                end += 1
            body = text[opening + 1:end - 1]
            for field in FIELD_RE.finditer(body):
                value = _strip_comment(field.group(2)).strip()
                prefix = re.sub(r"/\*.*?\*/|//[^\n]*", "", body[:field.start()], flags=re.S)
                if prefix.count("{") != prefix.count("}") or value.startswith("{"):
                    continue
                line = text.count("\n", 0, opening + 1 + field.start()) + 1
                parameters.append(_entry(f"{match.group(2)}.{field.group(1)}", value, relative, line,
                                         "struct", type=match.group(1)))
    values = {item["label"]: item for item in clocks + parameters + pins}
    generated = sorted(p.relative_to(output_dir).as_posix() for p in output_dir.rglob("*")
                       if p.is_file() and p.suffix.lower() in {".c", ".h", ".csv"})
    if not pins and generated:
        print(f"NOTE no pin recognizer matched {', '.join(generated)}", file=sys.stderr)
    return {"clocks": clocks, "parameters": parameters, "pins": pins, "values": values}


def mspm0_mclk(output_dir):
    """Derive MCLK only from an explicit MSPM0 SYSPLL configuration in generated code."""
    for path in Path(output_dir).rglob("*.c"):
        text = path.read_text(encoding="utf-8", errors="replace")
        if "DL_SYSCTL_configSYSPLL" not in text or "DL_SYSCTL_setMCLKSource" not in text:
            continue
        def field(name):
            match = re.search(rf"\.{name}\s*=\s*([^,}}]+)", text)
            return (match.group(1).strip(), text.count("\n", 0, match.start()) + 1) if match else (None, None)
        args = {name: field(name) for name in ("inputFreq", "qDiv", "pDiv", "rDivClk0", "rDivClk1", "rDivClk2x", "sysPLLMCLK")}
        ref = re.search(r"DL_SYSCTL_setSYSOSCFreq\s*\(\s*DL_SYSCTL_SYSOSC_FREQ_(BASE|4M|USER_TRIM)\s*\)", text)
        route = re.search(r"DL_SYSCTL_setMCLKSource\s*\([^;]*?DL_SYSCTL_HSCLK_SOURCE_SYSPLL", text, re.S)
        missing = [key for key, (value, _) in args.items() if value is None]
        if not ref: missing.append("SYSOSC frequency selection")
        if not route: missing.append("MCLK source selection")
        if missing:
            return None, f"MCLK_FREQ_HZ not recorded; missing input: {', '.join(missing)}"
        # MSPM0G3 TRM and DriverLib enums: SYSOSC BASE=32 MHz; PDIV_1 means /1;
        # QDIV register is encoded as multiplier-1; CLK0 divider is 2*(RDIVCLK0+1).
        osc = {"BASE": 32_000_000, "4M": 4_000_000}.get(ref.group(1))
        pdiv = {"DL_SYSCTL_SYSPLL_PDIV_1": 1, "DL_SYSCTL_SYSPLL_PDIV_2": 2,
                "DL_SYSCTL_SYSPLL_PDIV_4": 4, "DL_SYSCTL_SYSPLL_PDIV_8": 8}.get(args["pDiv"][0])
        outsel = args["sysPLLMCLK"][0]
        rd_name = {"DL_SYSCTL_SYSPLL_MCLK_CLK0": "rDivClk0", "DL_SYSCTL_SYSPLL_MCLK_CLK1": "rDivClk1",
                   "DL_SYSCTL_SYSPLL_MCLK_CLK2X": "rDivClk2x"}.get(outsel)
        if osc is None or pdiv is None or rd_name is None or not re.fullmatch(r"\d+[uUlL]*", args["qDiv"][0]) or not re.fullmatch(r"\d+[uUlL]*", args[rd_name][0]):
            return None, "MCLK_FREQ_HZ not recorded; missing input: unsupported SYSOSC/PLL enum or selected output divisor"
        qdiv, rdiv = int(re.sub(r"[uUlL]+$", "", args["qDiv"][0])), int(re.sub(r"[uUlL]+$", "", args[rd_name][0]))
        hz = osc * (qdiv + 1) // pdiv // (2 * (rdiv + 1))
        inputs = [{"name": "SYSOSC", "value": f"{osc} Hz", "file": path.name,
                   "line": text.count("\n", 0, ref.start()) + 1}]
        inputs += [{"name": k, "value": v, "file": path.name, "line": n} for k, (v, n) in args.items()]
        return {"label": "MCLK_FREQ_HZ", "value": str(hz), "file": path.name,
                "line": args["sysPLLMCLK"][1], "kind": "computed_clock", "inputs": inputs,
                "formula": "SYSOSC * (qDiv + 1) / pDiv / (2 * (selected rDiv + 1))"}, None
    return None, "MCLK_FREQ_HZ not recorded; missing input: generated SYSPLL/MCLK setup"


def diff_facts(before, after):
    """Only values present in both outputs whose rendered value changed."""
    changed = []
    for label in sorted(set(before["values"]) & set(after["values"])):
        old, new = before["values"][label], after["values"][label]
        if old["value"] != new["value"]:
            changed.append({"label": label, "old": old["value"], "new": new["value"],
                            "file": new["file"], "line": new["line"]})
    return changed


def compare_generated(generated, reference):
    generated, reference = Path(generated), Path(reference) if reference else None
    if reference is None:
        return {"status": "not available (explicit mode)", "files": [], "ignored": []}
    if not reference.is_dir():
        return {"status": f"reference directory missing: {reference}", "files": [], "ignored": []}
    ignored = sorted({path.relative_to(root).as_posix()
                      for root in (generated, reference)
                      for path in root.rglob("*")
                      if path.is_file() and any(path.name.lower().endswith(suffix)
                                                for suffix in IGNORED_SUFFIXES)})
    generated_files = {path.relative_to(generated): path for path in generated.rglob("*")
                       if path.is_file() and not any(path.name.lower().endswith(suffix)
                                                     for suffix in IGNORED_SUFFIXES)}
    reference_files = {path.relative_to(reference): path for path in reference.rglob("*")
                       if path.is_file() and not any(path.name.lower().endswith(suffix)
                                                     for suffix in IGNORED_SUFFIXES)}
    rows = []
    for name in sorted(set(generated_files) | set(reference_files)):
        if name not in reference_files:
            rows.append({"file": name.as_posix(), "difference": "generated only"})
        elif name not in generated_files:
            rows.append({"file": name.as_posix(), "difference": "reference only"})
        elif not filecmp.cmp(generated_files[name], reference_files[name], shallow=False):
            rows.append({"file": name.as_posix(), "difference": "content differs"})
    return {"status": "identical" if not rows else "different", "files": rows, "ignored": ignored}


def diagnostics(output, exit_code=0):
    lines = output.splitlines()
    errors = [line for line in lines if re.search(r"\berror\b(?!\(s\))", line, re.I)]
    if exit_code and not errors:
        errors = lines
    return {"errors": errors,
            "warnings": [line for line in lines if re.search(r"\bwarning\b", line, re.I)]}


def run_command(tokens, workspace, output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    try:
        completed = subprocess.run(tokens, cwd=workspace, text=True, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, check=False)
        code, output = completed.returncode, completed.stdout
    except OSError as error:
        code, output = 127, f"ERROR: {error}"
    elapsed = time.monotonic() - start
    return {"command": shlex.join(tokens), "exit_code": code, "elapsed_seconds": round(elapsed, 3),
            "output": output, **diagnostics(output, code)}


def _replace_output(tokens, output_dir):
    result = list(tokens)
    for index, token in enumerate(result[:-1]):
        if token in ("-o", "--output"):
            result[index + 1] = str(output_dir)
    return result


def _build_names(project):
    """Return CCS build directories declared by a project's .cproject."""
    try:
        return {entry["name"] for entry in project_facts.cproject_builds(project)}
    except (OSError, ValueError):
        return set()


def _copy_project(source_root, target_root):
    """Copy source material while excluding declared CCS build directories."""
    build_names = _build_names(source_root)

    def ignore(path, names):
        if Path(path) == source_root:
            return [name for name in names if name in build_names]
        return []

    shutil.copytree(source_root, target_root, ignore=ignore)


def _whatif_scripts(mode, workspace, assignments):
    """Copy script-containing projects, preserving project-relative resources."""
    result, replacements = list(mode["tokens"]), {}
    copied_roots = {}
    primary = mode.get("project")
    roots = []
    if primary:
        roots.append(Path(primary).resolve())
    for source in mode["scripts"]:
        parent = Path(source).resolve().parent
        if not any(parent == root or root in parent.parents for root in roots):
            roots.append(parent)
    for index, root in enumerate(roots):
        target_root = workspace / f"project_{index}_{root.name}"
        _copy_project(root, target_root)
        copied_roots[root] = target_root
    for index, source in enumerate(mode["scripts"]):
        source_path = Path(source).resolve()
        matching = max((root for root in roots if source_path == root or root in source_path.parents),
                       key=lambda path: len(path.parts))
        target = copied_roots[matching] / source_path.relative_to(matching)
        if not target.is_file():
            raise FileNotFoundError(f"SysConfig script not found: {source}")
        if index == 0:
            with target.open("a", encoding="utf-8") as stream:
                stream.write("\n// syscfg_run.py what-if\n")
                for assignment in assignments:
                    stream.write(assignment.rstrip(";") + ";\n")
        replacements[str(source)] = str(target)
    for index, token in enumerate(result):
        if token in replacements:
            result[index] = replacements[token]
    primary_copy = copied_roots.get(Path(primary).resolve()) if primary else None
    return result, primary_copy or next(iter(copied_roots.values()))


def _project_mode(project, build_name):
    project = Path(project).expanduser().resolve()
    entries = project_facts.cproject_builds(project)
    entry = next((item for item in entries if item["name"] == build_name), None)
    if entry is None:
        raise ValueError(f"unknown build {build_name!r}; builds: {[item['name'] for item in entries]}")
    installed = inventory([DEFAULT_ROOT])
    facts = project_facts.build_facts(project, entry, project_facts.syscfg_headers(project), installed)
    asks = []
    missing_sdks = [sdk["path"] for sdk in facts.get("sdks", [])
                    if not sdk.get("exists", True) and sdk.get("path")]
    missing_products = [path for path in (facts.get("sysconfig") or {}).get("product_jsons", [])
                        if not Path(path).is_file()]
    if missing_products:
        sdk_path = missing_sdks[0] if missing_sdks else str(Path(missing_products[0]).parent.parent)
        asks.append(f"install {sdk_path} or rebuild with an installed SDK")
    if facts["foreign"]:
        asks.append(f"rebuild {build_name} on this machine")
    if not facts["built"]:   # a stale build is used; only an empty build stops (user 2026-11-24)
        asks.append(f"build {build_name} in CCS, then run project_facts again")
    if asks:
        return {"blocked": True, "asks": asks, "project_facts": facts, "project": project}
    if not facts["sysconfig"] or not facts["sysconfig"]["regenerate"]:
        raise ValueError(f"build {build_name!r} has no SysConfig command")
    return {"blocked": False, "mode": f"project build ({build_name})", "project": project,
            "reference": project / build_name / "syscfg", "tokens": shlex.split(facts["sysconfig"]["regenerate"]),
            "scripts": facts["sysconfig"]["scripts"], "project_facts": facts}


def _explicit_mode(args):
    if not args.sysconfig or not args.product or not args.script:
        raise ValueError("explicit mode requires --sysconfig, --product, and --script")
    tokens = [args.sysconfig]
    for product in args.product:
        tokens += ["-s", product]
    for index, script in enumerate(args.script):
        tokens += ["--script", script]
        if index < len(args.context):
            tokens += ["--context", args.context[index]]
    if args.device:
        tokens += ["-d", args.device]
    tokens += ["-o", "/tmp/syscfg_run_output"]
    if args.compiler:
        tokens += ["--compiler", args.compiler]
    return {"blocked": False, "mode": "explicit CLI", "project": None, "reference": None,
            "tokens": tokens, "scripts": args.script}


def calculate(mode, action, assignments):
    workspace = Path(tempfile.mkdtemp(prefix="syscfg_run.", dir="/tmp"))
    result = {"mode": mode["mode"], "workspace": str(workspace), "action": action,
              "meaning": "meaning of encoded fields: check the SDK header / TRM (T3)"}
    base_output = workspace / "base_output"
    base_tokens = _replace_output(mode["tokens"], base_output)
    # Facts mode deliberately runs the original script. SysConfig reads it but
    # writes generated material only to the redirected output directory.
    base_cwd = Path(mode.get("project") or Path(mode["scripts"][0]).resolve().parent)
    base_run = run_command(base_tokens, base_cwd, base_output)
    result["base"] = base_run
    if base_run["exit_code"] == 0 and not base_run["errors"]:
        result["base"]["facts"] = parse_generated(base_output)
        clock, note = mspm0_mclk(base_output)
        result["base"]["mclk"] = clock
        result["base"]["mclk_note"] = note
        if clock:
            result["base"]["facts"]["clocks"].append(clock)
            result["base"]["facts"]["values"][clock["label"]] = clock
        result["base"]["regenerate"] = compare_generated(base_output, mode["reference"])
    if action == "whatif" and base_run["exit_code"] == 0 and not base_run["errors"]:
        whatif_output = workspace / "whatif_output"
        whatif_tokens, whatif_cwd = _whatif_scripts(mode, workspace / "whatif", assignments)
        whatif_tokens = _replace_output(whatif_tokens, whatif_output)
        whatif_run = run_command(whatif_tokens, whatif_cwd, whatif_output)
        result["whatif"] = whatif_run
        if whatif_run["exit_code"] == 0 and not whatif_run["errors"]:
            result["whatif"]["facts"] = parse_generated(whatif_output)
            result["diff"] = diff_facts(result["base"]["facts"], result["whatif"]["facts"])
    return result


def _diagnostic_markdown(title, lines):
    if not lines:
        return [f"## {title}", "", "- none"]
    return [f"## {title}", "", "```text", *lines, "```"]


def _facts_markdown(facts, heading):
    out = [f"## {heading}", "", "### Clocks", ""]
    out += [f"- {item['label']} = {item['value']} ({item['file']}:{item['line']})" for item in facts["clocks"]] or ["- none"]
    out += ["", "### Computed peripheral parameters", ""]
    out += [f"- {item['label']} = {item['value']} ({item['file']}:{item['line']})" for item in facts["parameters"]] or ["- none"]
    out += ["", "### Pins", ""]
    out += [f"- {item['label']} -> {item['value']} ({item['file']}:{item['line']})" for item in facts["pins"]] or ["- none"]
    return out


def render(result):
    if result.get("blocked"):
        out = ["# SysConfig run", "", "- mode: project build", "- SysConfig was not run"]
        out += [f"- ASK USER: {ask}" for ask in result["asks"]]
        return "\n".join(out) + "\n"
    out = ["# SysConfig run", "", f"- mode: {result['mode']}", f"- workspace: {result['workspace']}"]
    for label in ("base", "whatif"):
        if label not in result:
            continue
        run = result[label]
        out += [f"- {label} command: `{run['command']}`", f"- {label} exit code: {run['exit_code']}",
                f"- {label} time: {run['elapsed_seconds']:.3f} s"]
        out += [""] + _diagnostic_markdown(f"{label.upper()} ERRORS", run["errors"])
        out += [""] + _diagnostic_markdown(f"{label.upper()} WARNINGS", run["warnings"])
        if "facts" in run:
            if label == "base":
                check = run["regenerate"]
                out += ["", "## Regenerate check", "", f"- {check['status']}"]
                out += ["- ignored build outputs: " + (", ".join(check["ignored"]) or "none")]
                out += [f"- {item['file']}: {item['difference']}" for item in check["files"]]
            out += [""] + _facts_markdown(run["facts"], f"{label.capitalize()} facts")
            if run.get("mclk_note"):
                out += ["", f"- {run['mclk_note']}"]
            elif run.get("mclk"):
                out += ["", f"- MCLK_FREQ_HZ = {run['mclk']['value']} Hz; inputs: " + ", ".join(f"{x['name']}={x['value']} ({x['file']}:{x['line']})" for x in run['mclk']['inputs'])]
    if "diff" in result:
        out += ["", "## DIFF", ""]
        out += [f"- {item['label']}: {item['old']} -> {item['new']} ({item['file']}:{item['line']})"
                for item in result["diff"]] or ["- no parsed values changed"]
    out += ["", result["meaning"]]
    return "\n".join(out) + "\n"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", nargs="?")
    parser.add_argument("action", nargs="?")
    parser.add_argument("assignments", nargs="*")
    parser.add_argument("--build")
    parser.add_argument("--sysconfig")
    parser.add_argument("--product", action="append", default=[])
    parser.add_argument("--script", action="append", default=[])
    parser.add_argument("--context", action="append", default=[])
    parser.add_argument("--compiler")
    parser.add_argument("--device")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_intermixed_args(argv)
    if args.project in ("facts", "whatif"):
        shifted = [value for value in [args.action, *args.assignments] if value is not None]
        args.action, args.assignments, args.project = args.project, shifted, None
    if args.action is None:
        args.action = "facts"
    if args.action not in ("facts", "whatif"):
        parser.error("action must be facts or whatif")
    if args.action == "whatif" and not args.assignments:
        parser.error("whatif requires at least one assignment")
    return args


def main(argv=None):
    args = parse_args(argv)
    try:
        mode = _project_mode(args.project, args.build) if args.project and args.build else _explicit_mode(args)
        if mode.get("blocked"):
            result, status = mode, 3
        else:
            result = calculate(mode, args.action, args.assignments)
            run = result.get("whatif", result["base"])
            status = run["exit_code"] or (1 if run["errors"] else 0)
    except (OSError, ValueError) as error:
        result, status = {"error": str(error)}, 2
    L = _ledger()
    run = (result.get("whatif") or result.get("base") or {}) if isinstance(result, dict) else {}
    values = ((run.get("facts") or {}).get("values") or {}) if isinstance(run, dict) else {}
    if L and values and "whatif" not in result:        # a what-if is a calculation, not a fact of the project
        gen = Path(args.project).expanduser().resolve() / args.build / "syscfg" if args.project and args.build else None
        build_root = Path(args.project).expanduser().resolve() / args.build if args.project and args.build else None
        def where(f):
            if gen and (gen / f).is_file():
                return str(gen / f)                  # the build's own generated file, which the code compiles
            if build_root and f and build_root.is_dir():
                # MSPM0 / GCC builds keep the generated files in <build>/ or <build>/excluded/, not <build>/syscfg/ (DShot v2r4 2026-11-25: a random /tmp path per run made
                # 495 replays "not give this fact"): the file with that name in the build folder, else a path that does not change between runs
                hit = next((x for x in sorted(build_root.rglob(Path(f).name)) if x.is_file()), None)
                return str(hit) if hit else str(build_root / "syscfg_run_output" / f)
            return f
        items = list(values.values())
        ids = L.record_many("syscfg_run", [a for a in sys.argv[1:] if a != "--json"], str(Path(__file__).resolve()), [
            {"kind": "config", "file": where(v.get("file", "")), "first": v.get("line") or 0, "subject": v.get("label", k),
             "value": v.get("value", ""), "name": v.get("label", k), "text": f"{v.get('label', k)} = {v.get('value', '')} ({v.get('kind', '')})"}
            for k, v in values.items()])
        for v, i in zip(items, ids):
            v["fact"] = i
    if args.json:
        print(json.dumps(result, indent=1, default=str))
    elif "error" in result:
        print(f"ERROR: {result['error']}", file=sys.stderr)
    else:
        sys.stdout.write(render(result))
    return status



def _ledger():
    """The ledger module when a ledger is open ($LEDGER_DIR), else None (spec_ledger.md: tools write facts)."""
    import sys as _s
    from pathlib import Path as _P
    _s.path.insert(0, str(_P(__file__).resolve().parent.parent / "ledger"))
    import ledger as _l
    return _l if _l.folder() is not None else None

if __name__ == "__main__":
    raise SystemExit(main())
