#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""formula_view.py : the equations behind the claims of $LEDGER_DIR, written by the program from the build, for the answer to carry as they are.
For every function that holds a line a claim rests on: what that line writes, locals replaced by their expressions. Also show functions that
read or write values those lines use, with unverified pointers to peripheral configuration and chip notes. Standard library only."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "firmware"))
sys.path.insert(0, str(HERE.parent / "notes"))
import ledger  # noqa: E402

MAX_ROWS = 40
MAX_CONSUMERS = 4
MAX_CONSUMER_ROWS = 8
MAX_CANDIDATES = 24
KEYWORDS = ("if", "for", "while", "switch", "return", "sizeof", "__attribute__", "defined")
MEMBER = re.compile(r"\b[A-Za-z_]\w*(?:(?:->|\.)\s*[A-Za-z_]\w*)+")


def without_comments(source: str) -> str:
    return re.sub(r"/\*.*?\*/|//[^\n]*", lambda m: " " + "\n" * m.group().count("\n"), source, flags=re.S)


def enclosing(path: str, line: int) -> str:
    """The name on the nearest definition header above a line (checked against the compiler's function afterwards)."""
    rows = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    for i in range(min(line, len(rows)) - 1, -1, -1):
        row = rows[i]
        if not row or row[0] in " \t#/*{}" or row.rstrip().endswith(";"):
            continue
        for m in re.finditer(r"\b([A-Za-z_]\w*)\s*\(", re.sub(r"__attribute__\s*\(\(.*?\)\)", "", row)):
            if m.group(1) not in KEYWORDS:
                return m.group(1)
    return ""


def compiled_files(project: Path, build: str) -> list[Path]:
    """Project C and headers named by this build's dependency files."""
    import c_facts
    import project_facts
    builddir, _ = c_facts.resolve_build(project_facts, project, build)
    files = set()
    for dep in Path(builddir).rglob("*.d"):
        for token in dep.read_text(errors="replace").replace("\\\n", " ").split():
            path = (Path(builddir) / token.rstrip(":")).resolve()
            if path.suffix in (".c", ".h") and project in path.parents and path.is_file():
                files.add(path)
    return sorted(files)


def member_keys(expr: str) -> set[tuple[str, ...]]:
    """The terminal member path of each expression; ignore receiver variable names."""
    out = set()
    for m in MEMBER.finditer(expr):
        parts = re.split(r"->|\.", re.sub(r"\s+", "", m.group()))
        out.add(tuple(parts[-2:]) if len(parts) > 2 else (parts[-1],))
    return out


def read_keys(equation: str) -> set[tuple[str, ...]]:
    """Members read on the right of a displayed equation, never its destination."""
    right = equation.split(" = ", 1)[-1] if " = " in equation else equation
    return member_keys(right)


def address_aliases(files: list[Path]) -> dict[str, str]:
    """Member pointers assigned the address of another member (A = &obj->...->B)."""
    aliases = {}
    assignment = re.compile(r"(\b[A-Za-z_]\w*(?:(?:->|\.)\w+)+)\s*=\s*&\s*(\b[A-Za-z_]\w*(?:(?:->|\.)\w+)+)")
    for path in files:
        source = without_comments(path.read_text(encoding="utf-8", errors="replace"))
        for m in assignment.finditer(source):
            left = re.split(r"->|\.", m.group(1))[-1]
            right = re.split(r"->|\.", m.group(2))[-1]
            if left != right:
                aliases[left] = right
    return aliases


def expanded_keys(keys: set[tuple[str, ...]], aliases: dict[str, str]) -> set[tuple[str, ...]]:
    out = set(keys)
    for key in keys:
        first = key[0]
        for _ in range(3):
            first = aliases.get(first, "")
            if not first:
                break
            out.add((first, *key[1:]))
    return out


def writers(project: Path, build: str, names: set[str]) -> dict[str, str]:
    """{callee: file} for calls that hand over &...->NAME: where a used value gets written."""
    found: dict[str, str] = {}
    for path in compiled_files(project, build):
        text = without_comments(path.read_text(encoding="utf-8", errors="replace"))
        for m in re.finditer(r"\b([A-Za-z_]\w*)\s*\(([^;{}]*?&[^;{}]*?);", text):
            if m.group(1) in KEYWORDS:
                continue
            for arg in re.findall(r"&\s*[A-Za-z_]\w*(?:(?:->|\.)\w+|\[[^\]]*\])+", m.group(2)):
                chain = [x for x in re.findall(r"(?:->|\.)(\w+)", arg) if x != "value"]
                if chain and chain[-1] in names:
                    found.setdefault(m.group(1), str(path))
    return found


def consumer_equations(project: Path, build: str, keys: set[tuple[str, ...]], skip: set[tuple[str, str]]) -> dict[tuple[str, str], tuple]:
    """Compiler equations in other functions whose RHS reads a cited member, including an address alias."""
    import c_facts
    import func_actions
    import func_formulas
    files = compiled_files(project, build)
    original = set(keys)
    keys = expanded_keys(keys, address_aliases(files))
    candidates = {}
    for path in files:
        source = without_comments(path.read_text(encoding="utf-8", errors="replace"))
        for line, row in enumerate(source.splitlines(), 1):
            matched = member_keys(row) & keys
            if matched:
                name = enclosing(str(path), line)
                if name and (str(path), name) not in skip:
                    key = (str(path), name)
                    candidates[key] = max(candidates.get(key, 0), 2 if matched - original else 1)
    found = []
    for path, name in sorted(candidates, key=lambda item: (-candidates[item], item[0], item[1]))[:MAX_CANDIDATES]:
        try:
            fn, defined_in, source = func_actions.definition(project, build, path, name)
            outputs, _, calls = func_formulas.formulas(fn, source, c_facts._make_offset_to_line(source))
        except (LookupError, OSError, c_facts.EvalError):
            continue
        rows = [o for o in outputs if read_keys(o["text"]) & keys]
        if rows:
            modules = peripheral_modules(rows, calls)
            found.append((bool(modules), str(defined_in), name, rows[:MAX_CONSUMER_ROWS // MAX_CONSUMERS], calls, modules))
    found.sort(key=lambda item: (-int(item[0]), item[1], item[2]))
    return {(path, name): (rows, calls, modules) for _, path, name, rows, calls, modules in found[:MAX_CONSUMERS]}


def peripheral_modules(rows: list[dict], calls: list[dict]) -> list[str]:
    """Driver modules receiving a value written by a displayed equation."""
    destinations = {re.split(r"->|\.", re.sub(r"\[[^]]*\]", "", o["text"].split(" = ", 1)[0]))[-1] for o in rows if " = " in o["text"]}
    modules = set()
    for call in calls:
        name = call.get("name", "")
        m = re.match(r"^(?:DL|CSL)_([A-Za-z0-9]+)_(?:set|write)\w*", name, re.I)
        if m and any(re.search(rf"\b{re.escape(dest)}\b", " ".join(call.get("args", []))) for dest in destinations):
            modules.add(m.group(1).upper())
    return sorted(modules)


def peripheral_pointer(project: Path, module: str) -> str:
    """One unverified reading pointer; neither configuration nor vault text is a fact here."""
    config = []
    for path in sorted(project.rglob("*.syscfg")):
        if "SDKDocs" in path.parts:
            continue
        rows = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for instance_line, line in enumerate(rows, 1):
            m = re.search(rf"\bconst\s+(\w+)\s*=\s*{re.escape(module)}\.addInstance\s*\(", line, re.I)
            if not m:
                continue
            settings = [i for i, row in enumerate(rows, 1) if re.match(rf"\s*{re.escape(m.group(1))}\.", row)]
            config.append(f"{path.relative_to(project)}:{instance_line}-{max(settings, default=instance_line)} ({m.group(1)})")
    import doc_lookup
    notes = [str(p) for folder in doc_lookup.chip_dirs(str(project)) for p in sorted(folder.glob("*.md")) if module.casefold() in p.name.casefold()]
    if not config and not notes:
        return ""
    parts = ([".syscfg " + ", ".join(config[:2])] if config else []) + (["chip note " + ", ".join(notes[:2])] if notes else [])
    return f"- knowledge, not evidence: read it: {module} " + "; ".join(parts)


def zero_point(equation: str) -> str:
    """A note in front of an equation whose right-hand side cannot show the zero point of an operand family (relations.shift_families)."""
    import relations
    rhs = equation.split(" = ", 1)[1] if " = " in equation else ""
    fams = relations.shift_families(rhs) if rhs else []
    return "".join(f"[unchanged when one value is added to every {fam}: members (0.2, 0.5, 0.9) and (-0.3, 0.0, 0.4) give the same result, "
                   f"so this expression is not evidence of their zero point (midpoint, rail or other reference level); that needs the code that "
                   f"produces {fam}] " for fam in fams)


def view(d: Path, cited: set[str] | None = None) -> str:
    """cited: the facts of one claim (checked while it is written: without the settings of locals); default: every fact."""
    import bit_notes  # noqa: F401
    import c_facts
    import func_actions
    import func_formulas
    facts = ledger._read(d, ledger.FACTS)
    by_id = {f["id"]: f for f in facts}
    brief = cited is not None
    if cited is None:
        cited = set(by_id)
    source = next((f for f in facts if f.get("tool") == "firmware_facts" and "--build" in (f.get("argv") or [])), None)
    if not source:
        return ""
    argv = source["argv"]
    build = argv[argv.index("--build") + 1]
    project = Path(argv[0] if os.path.isabs(argv[0]) else os.path.join(source.get("cwd") or ".", argv[0])).resolve()
    wanted: dict[tuple[str, str], set[int] | None] = {}           # (file, function) -> cited lines, or None: everything it writes
    for i in sorted(cited, key=lambda x: int(x[1:]) if x[1:].isdigit() else 0):
        f = by_id.get(i)
        if not f or not str(f["cite"]["file"]).endswith((".c", ".h")) or not f["cite"]["first"]:
            continue
        name = enclosing(f["cite"]["file"], f["cite"]["first"])
        if name:
            wanted.setdefault((f["cite"]["file"], name), set()).add(f["cite"]["first"])
    targets = set().union(*(read_keys(str(by_id[i].get("value", ""))) for i in cited if i in by_id))
    try:
        consumers = consumer_equations(project, build, targets, set(wanted)) if targets else {}
    except (OSError, SystemExit, c_facts.EvalError):
        consumers = {}
    for key in consumers:
        wanted.setdefault(key, None)
    for name, f in ledger.address_calls(facts, cited).items():
        wanted.setdefault((f["cite"]["file"], name), None)
    # members the cited lines read (->name, .name)
    used = {n for i in cited if i in by_id for n in re.findall(r"(?:->|\.)\s*([A-Za-z_]\w*)", str(by_id[i].get("value", "")))} - {"value"}
    try:
        written = writers(project, build, used)
    except (OSError, SystemExit, c_facts.EvalError):              # no readable build folder: the cited lines are still shown
        written = {}
    for name, path in list(written.items())[:8]:
        if not any(n == name for _, n in wanted):
            wanted[(path, name)] = None
    blocks, total, sizes, done, pointed = [], 0, None, set(), set()
    for (path, name), lines in wanted.items():
        consumer = consumers.get((path, name))
        if consumer:
            defined_in, outputs, kept, calls, modules = path, consumer[0], {}, consumer[1], consumer[2]
        else:
            try:
                fn, defined_in, text = func_actions.definition(project, build, path, name)
            except (LookupError, OSError, c_facts.EvalError):
                continue
            if sizes is None:
                sizes = func_actions.type_sizes(project, build, defined_in)
            outputs, kept, calls = func_formulas.formulas(fn, text, c_facts._make_offset_to_line(text), ks=sizes)
            if lines is not None:
                outputs = [o for o in outputs if any(o["line"] - 2 <= n <= o["line"] + 2 for n in lines)]
            elif (defined_in, name) in done:
                continue
            modules = peripheral_modules(outputs, calls)
        rows = [f"- line {o['line']}  {zero_point(o['text'])}{func_formulas.where(o)}{o['text'][:400]}" + (f"  => {o['bits']}" if o["bits"] else "") for o in outputs]
        if lines is None and not brief:
            rows += [f"- line {s['line']}  {func_formulas.where(s)}local {k} = {s['text'][:300]}" for k, settings in kept.items() for s in settings]
        rows = [r for r in rows if (defined_in, r) not in done]
        done |= {(defined_in, r) for r in rows} | {(defined_in, name)}
        if not rows or total >= MAX_ROWS:
            continue
        rows = rows[:MAX_ROWS - total]
        total += len(rows)
        head = f"### {name}()  ({Path(defined_in).name})" + (": reads a value used above" if consumer else ": writes a value used above, through an address" if lines is None else "")
        for module in modules:
            if module not in pointed:
                pointer = peripheral_pointer(project, module)
                if pointer:
                    rows.append(pointer)
                    pointed.add(module)
        blocks.append("\n".join([head, *rows]))
    if not blocks:
        return ""
    return "## Equations in the code (written by the program from the build; local variables replaced by their expressions)\n\n" + "\n\n".join(blocks)


SHOWN = "equations_shown.json"
CARD_ROWS = 16


def card(d: Path, fact_ids: set[str]) -> str:
    """Printed after lines are read: what they compute and who writes the values they use, each equation once per ledger.
    Information, never a condition: nothing waits for it (holding claims for it cost the claims themselves, v2r57)."""
    seen = set(json.loads((d / SHOWN).read_text())) if (d / SHOWN).is_file() else set()
    out, head, last, count, pointers, tool_facts = [], "", "", 0, 0, 0
    for line in view(d, fact_ids).splitlines():
        if line.startswith("### "):
            head = line[4:]
        elif ((line.startswith("- line ") and count < CARD_ROWS) or
              (line.startswith("- knowledge, not evidence: read it:") and pointers < 2) or
              (line.startswith("- tool fact ") and tool_facts < 3)) and head + " | " + line not in seen:
            seen.add(head + " | " + line)
            if head != last:
                out.append(head + ":"); last = head
            out.append(line[:420])
            if line.startswith("- tool fact "):
                tool_facts += 1
            elif line.startswith("- knowledge, not evidence:"):
                pointers += 1
            else:
                count += 1
    if not out:
        return ""
    (d / SHOWN).write_text(json.dumps(sorted(seen), indent=1))
    return ("\nWhat these lines compute (written by the program: local variables replaced by their expressions; also functions that read "
            "or write a value used here). Configuration and note pointers are knowledge, not evidence. A variable means what its equation says, "
            "whatever its name says:\n" + "\n".join(out))


if __name__ == "__main__":
    folder = ledger.folder()
    if folder is None:
        raise SystemExit("formula_view: LEDGER_DIR is not set")
    print(view(folder))
