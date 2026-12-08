#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""overwrite_trace.py PROJECT --build B PROP_REGEX [--json] : every place the code of this build sets a configuration property, so an
init value and a later runtime overwrite are seen side by side (2026-11-30).

Why: SysConfig writes `.periodValue = 10000` in a generated struct, then `HAL_setupPWMs()` writes `handle->pwmPeriod` (= 1666) into the same
timer. Reading only the generated init (or only the .syscfg) gives the wrong period. Nobody greps for this; the tool lists all setters.

A "setter" is found by the compiler's AST (macros and #if branches resolved, comments never searched), whose name matches PROP_REGEX (case-insensitive, `re.search`):
  - init    a struct initializer entry   `.periodValue = 10000`        (field name from the struct declaration)
  - assign  a member assignment          `cfg.pwmPeriod = EXPR`, `h->pwmPeriod = EXPR`, `reg->PERIOD |= EXPR`
  - call    a call whose callee matches  `DL_MCPWM_setTimeBasePeriodActive(base, h->pwmPeriod)`
Each setter shows its function, file:line and value text; an init row also names the object it initializes and that object's struct type
(`gADC_0_INT1_IntNConfig (DL_ADC_IntNConfig)`), because one field name (e.g. `trigger`) can sit in several struct types with different meanings; the value is evaluated by the compiler (c_eval) when it is a constant at that line.
Different evaluated values for matching setters are flagged OVERWRITE?: the tool cannot know which two setters reach the same register, so
read the list with the driver call that applies the struct (call_chain.py / when_runs.py give the order) and decide; it never states a winner.
Platform-neutral: no vendor API name is built in. Choose PROP_REGEX from the names in the register document or the driver API.
  - assign through a pointer member `*h->triggerSource = EXPR` (listed as `*triggerSource`); the row also names the member's initializers,
    the register each one points at (`&(...)->REG`), and the initialized value of a `h->field` right-hand side (after `||`).

Coverage is bounded and printed first: `status: ok | partial | no-match`, files scanned of files expected, skipped files, and sources of the
build that are not .c. Exit code 0 ok, 3 no match, 4 partial (rows are still printed). It is an inventory of matching writes only.
Every row is a ledger fact. Standard library only."""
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

ASSIGN_OPS = {"=", "|=", "&=", "^=", "<<=", ">>=", "+=", "-="}
LIMITS = ("Matching-write inventory only. This result does not establish shared hardware identity, execution order, final configuration, "
          "waveform, or physical meaning. Not covered: writes through a plain pointer variable, memcpy/DMA, assembly, libraries, non-.c sources.")


def _pointer_member(node: dict) -> str | None:
    """Member name of `*a->b` / `*a.b` used as a store target, else None."""
    if node.get("kind") != "UnaryOperator" or node.get("opcode") != "*":
        return None
    while node.get("inner"):
        node = node["inner"][0]
        if node.get("kind") == "MemberExpr":
            return node.get("name")
        if node.get("kind") not in ("ImplicitCastExpr", "ParenExpr", "CStyleCastExpr"):
            return None
    return None


def status_of(rows: list, scanned: int, expected: int) -> str:
    return "partial" if scanned < expected else ("ok" if rows else "no-match")


def _pos(loc: dict, file_lines):
    """(file, line) of an AST location, preferring the macro invocation site."""
    loc = loc or {}
    use = loc.get("expansionLoc") or loc
    return use.get("file"), use.get("line"), use.get("offset"), use


def _text(node: dict, source: str) -> str | None:
    rng = node.get("range") or {}
    b, e = rng.get("begin") or {}, rng.get("end") or {}
    b = b.get("expansionLoc") or b
    e = e.get("expansionLoc") or e
    if b.get("offset") is None or e.get("offset") is None:
        return None
    # clang offsets are BYTE offsets; `source` is bytes (a Chinese comment before the line shifts a str index)
    return source[b["offset"]:e["offset"] + (e.get("tokLen") or 0)].decode("utf-8", "replace").strip()


def _field_index(ast) -> tuple[dict, dict]:
    """({record id: [field names]}, {typedef/record id: record id}) from every RecordDecl in the AST."""
    fields, alias = {}, {}

    def walk(n):
        if isinstance(n, dict):
            k = n.get("kind")
            if k == "RecordDecl" and n.get("completeDefinition"):
                fields[n["id"]] = [c.get("name") for c in n.get("inner", []) or [] if c.get("kind") == "FieldDecl"]
            if k == "TypedefDecl":
                def find(x):
                    if isinstance(x, dict):
                        if x.get("ownedTagDecl"):
                            return x["ownedTagDecl"]["id"]
                        if x.get("kind") == "RecordType" and x.get("decl"):
                            return x["decl"]["id"]
                        for v in x.values():
                            r = find(v)
                            if r:
                                return r
                    elif isinstance(x, list):
                        for v in x:
                            r = find(v)
                            if r:
                                return r
                alias[n["id"]] = find(n.get("inner"))
            for v in n.get("inner") or []:              # declarations nest only in "inner" (walking every value took 41 s of 146 s)
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(ast)
    return fields, alias


def _ctype(qual):
    """Struct type spelling of an initializer list; anonymous types lose their file path."""
    return re.sub(r"\((?:unnamed|anonymous)[^)]*\)", "<anon>", qual) if qual else None


def _core(r: dict) -> str:
    """Where a setter sits: `fn()` / `file scope()`, or for an init row the initialized object and its type (with the function when local)."""
    if not r.get("container"):
        return f"{r['function'] or 'file scope'}()"
    typ = f" ({r['container_type']})" if r.get("container_type") else ""
    return (f"{r['function']}() " if r["function"] else "") + f"{r['container']}{typ}"


def writers_in(ast, prop_re: str, this_file: str, source_of=None):
    """[{kind, name, function, file, line, text}] for setters whose name matches prop_re. `source_of(file)` -> source text (default: read it)."""
    rx = re.compile(prop_re, re.I)
    fields, alias = _field_index(ast)
    out, cache = [], {}

    def source(file):
        if file not in cache:
            try:
                cache[file] = source_of(file) if source_of else Path(file).read_bytes()
            except OSError:
                cache[file] = b""
        return cache[file]

    state = {"last": this_file}

    def line_of(file, use):
        if use.get("line") is not None:
            return use["line"]
        if use.get("offset") is not None and file:
            return source(file)[:use["offset"]].count(b"\n") + 1
        return None

    def add(kind, name, fn, node_file, begin_node, text, **extra):
        file, _line, _off, use = _pos(((begin_node.get("range") or {}).get("begin")), None)
        file = file or node_file
        line = line_of(file, use)
        if line is not None:
            out.append({"kind": kind, "name": name, "function": fn, "file": str(Path(file).resolve()) if Path(file).exists() else file, "line": line, "text": text, **extra})

    def walk(n, fn, parent_file, own=None):
        if not isinstance(n, dict):
            return
        names = None
        begin = (n.get("range") or {}).get("begin") or {}
        loc = n.get("loc") or {}
        explicit = loc.get("file") or begin.get("file") or (begin.get("expansionLoc") or {}).get("file")
        node_file = explicit or state["last"] or parent_file
        if explicit:
            state["last"] = explicit
        if n.get("kind") == "FunctionDecl" and n.get("name") and any(x.get("kind") == "CompoundStmt" for x in n.get("inner", []) or []):
            fn = n["name"]
        kind = n.get("kind")
        inner = n.get("inner", []) or []
        if kind == "VarDecl" and n.get("name"):
            own = (n["name"], "")                      # object being declared; `own[1]` is the path inside it (.field / [i])
        elif kind == "CompoundLiteralExpr":
            own = ("<compound literal>", "")
        if kind in ("BinaryOperator", "CompoundAssignOperator") and n.get("opcode") in ASSIGN_OPS and len(inner) == 2:
            lhs = inner[0]
            while lhs.get("kind") in ("ImplicitCastExpr", "ParenExpr") and lhs.get("inner"):
                lhs = lhs["inner"][0]
            if lhs.get("kind") == "MemberExpr" and rx.search(lhs.get("name") or ""):
                f = node_file if not (begin.get("expansionLoc") or begin).get("file") else (begin.get("expansionLoc") or begin)["file"]
                text = _text(inner[1], source(f)) or ""
                add("assign", lhs["name"], fn, node_file, n, f"{n['opcode']} {text}")
            elif (member := _pointer_member(lhs)) and rx.search(member):
                f = node_file if not (begin.get("expansionLoc") or begin).get("file") else (begin.get("expansionLoc") or begin)["file"]
                add("assign", "*" + member, fn, node_file, n, f"{n['opcode']} {_text(inner[1], source(f)) or ''}")
        elif kind == "CallExpr" and inner:
            callee = inner[0]
            while callee.get("kind") in ("ImplicitCastExpr", "ParenExpr") and callee.get("inner"):
                callee = callee["inner"][0]
            nm = (callee.get("referencedDecl") or {}).get("name") if callee.get("kind") == "DeclRefExpr" else None
            if nm and rx.search(nm):
                f = (begin.get("expansionLoc") or begin).get("file") or node_file
                args = ", ".join(filter(None, (_text(a, source(f)) for a in inner[1:])))
                add("call", nm, fn, node_file, n, args)
        elif kind == "InitListExpr":
            t = n.get("type") or {}
            rid = alias.get(t.get("typeAliasDeclId")) or None
            names = fields.get(rid) if rid else None
            if names:
                for i, item in enumerate(inner):
                    if i < len(names) and names[i] and rx.search(names[i]) and item.get("kind") != "ImplicitValueInitExpr":
                        f = ((item.get("range") or {}).get("begin") or {}).get("file") or node_file
                        add("init", names[i], fn, node_file, item, _text(item, source(f)) or "",
                            **({"container": own[0] + own[1], "container_type": _ctype(t.get("qualType"))} if own else {}))
        for i, c in enumerate(inner):
            co = own
            if kind == "InitListExpr" and own and c.get("kind") == "InitListExpr":
                nm = names[i] if names and i < len(names) and names[i] else None
                co = (own[0], own[1] + (f".{nm}" if nm else f"[{i}]"))
            walk(c, fn, node_file, co)

    for n in ast:
        walk(n, None, None)
    return out


def flag_values(rows: list[dict]) -> bool:
    """True when matching setters carry two or more different evaluated constants."""
    vals = {r["value"] for r in rows if r.get("value") is not None}
    return len(vals) > 1


_EVALUATORS: dict = {}


def _eval(project: Path, build: str, file: str, line: int, expr: str):
    """Compiler value of `expr` as seen at file:line, or None (in-process `c_eval.py --at`, see c_eval.Evaluator)."""
    import c_eval
    try:
        rel = Path(file).resolve().relative_to(project).as_posix()
    except ValueError:
        rel = file
    ev = _EVALUATORS.setdefault((str(project), build), c_eval.Evaluator(project, build))
    from linked_resources import resolve_in_project
    path = resolve_in_project(project, rel) or Path(file)
    return ev.value(rel, path, line, expr)


def _emit_compare_context(project: Path, build: str, argv_rec: list[str], uniq: list[dict], ledger, me: str) -> list[str]:
    """When matched calls include compare writes of the project's PWM IP adapter, compute and record HARDWARE CONTEXT."""
    import firmware_facts
    try:
        pwm = firmware_facts._pwm_adapter(project)
    except Exception as e:
        return [f"HARDWARE CONTEXT not established: {str(e)[:400]}"]
    if not pwm:
        return []
    cmp_rows = [r for r in uniq if r["kind"] == "call" and pwm.is_compare_call(r["name"])]
    if not cmp_rows:
        return []
    spans: dict[tuple[str, str], list[int]] = {}
    for r in cmp_rows:
        spans.setdefault((r["file"], r.get("function", "")), []).append(int(r["line"]))
    cites = [f"{f}:{min(ls)}-{max(ls)}" for (f, _fn), ls in spans.items()]
    ctx = firmware_facts.hardware_context(project, build, cites)
    if ctx:
        ctx_text = "\n".join(ctx)
        fid = ledger.record_fact("overwrite_trace", argv_rec, "derived", cmp_rows[0]["file"], 0, 0,
                                 "hardware context", ctx_text, text=ctx_text, build=build, tool_path=me)
        if fid:
            ctx[0] = f"[{fid}] {ctx[0]}"
    return ctx


CACHE = Path.home() / ".cache" / "utilities" / "overwrite_trace"


def pointer_target(project: Path, build: str, r: dict, every: list[dict]) -> str | None:
    """For `assign *member = EXPR`: the initializers of that pointer member in this build, the register each one points at
    (`&(...)->REG`), and, when EXPR is `x->field`, the initializers of that field with their compiler-evaluated values.
    2026-12-07 runs 46 and 51: the write `*pwmDownCountTriggerSource = handle->gateDriverDelay` and the init
    `.pwmDownCountTriggerSource = &(...)->CMPCS` were printed apart; Qwen4 did not join them and wrote "no runtime write to CMPC"."""
    if r["kind"] != "assign" or not r["name"].startswith("*"):
        return None
    member = r["name"][1:]
    seen, targets = set(), []
    for x in every:
        k = (x["file"], x["line"], x.get("container"))
        if x["kind"] == "init" and x["name"] == member and k not in seen:
            seen.add(k)
            reg = re.search(r"^\s*&.*->\s*(\w+)\s*$", x["text"])
            targets.append(f"{x.get('container') or '?'} {Path(x['file']).name}:{x['line']} = {x['text']}"
                           + (f" -> register {reg.group(1)}" if reg else " (not a `&...->REG` address: target not resolved)"))
    if not targets:
        return f"pointer member {member}: no initializer found in this build; which register it reaches is not established"
    out = (f"stores through pointer member {member}; its initializers in this build ({len(targets)}): " + "; ".join(targets)
           + ". This write reaches that register when the handle passed is the initialized object.")
    rhs = r["text"].split(" ", 1)[1].strip() if " " in r["text"] else ""
    fld = re.fullmatch(r"\w+\s*(?:->|\.)\s*(\w+)", rhs)
    if fld:
        vals, seen = [], set()
        for x in every:
            k = (x["file"], x["line"], x.get("container"))
            if x["kind"] == "init" and x["name"] == fld.group(1) and k not in seen:
                seen.add(k)
                v = _eval(project, build, x["file"], x["line"], x["text"])
                vals.append(f"{x.get('container') or '?'} {Path(x['file']).name}:{x['line']} = {x['text']}" + (f" => {v}" if v is not None else ""))
        out += (f" Value {rhs}: initializers of {fld.group(1)}: " + "; ".join(vals) + "." if vals
                else f" Value {rhs}: no initializer of {fld.group(1)} found in this build.")
    return out


def tu_writers(project: Path, build: str, builddir: Path, src: Path, rel: str) -> list:
    """Every setter row of this translation unit (writers_in with a pattern that matches every name), from the cache when none of
    its files changed (key: symbol_uses.deps_key). The caller filters by its pattern; every row's name was matched by the same test."""
    import c_facts, platforms, project_facts, symbol_uses
    comp, flags = project_facts.compile_command(project, build, source=rel if not rel.startswith("/") else src.name)
    ac, af, _backend = platforms.ast_compiler(comp, flags)
    key = symbol_uses.deps_key(builddir, src, ac, af)
    path = CACHE / f"{key}.json" if key else None
    if path and path.is_file():
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            pass
    ast = c_facts._parse_concatenated_json(c_facts.run_ast_dump(ac, af, str(src), "", builddir))
    found = writers_in(ast, "", str(src))
    if path:
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{__import__('os').getpid()}.tmp")
        tmp.write_text(json.dumps(found))
        tmp.replace(path)
    return found


def application_calls(project: Path, build: str, api: "re.Pattern[str]", limit: int = 20) -> tuple[list[dict], int]:
    """Calls whose name matches `api` in compiled sources outside the build's generated syscfg/ folder: the writes the
    application makes after (or instead of) the generated init. Returns (rows, files that could not be scanned)."""
    import c_facts, call_chain, project_facts
    builddir, _ = c_facts.resolve_build(project_facts, project, build)
    rows, failed = [], 0
    for src in (s for s in call_chain.build_sources(project, builddir) if s.suffix == ".c" and "syscfg" not in s.parts):
        try:
            rel = src.relative_to(project).as_posix()
        except ValueError:
            rel = str(src)
        try:
            found = tu_writers(project, build, builddir, src, rel)
        except Exception:
            failed += 1; continue
        rows += [r for r in found if r["kind"] == "call" and api.search(r["name"])]
    seen, uniq = set(), []                      # a header's inline function appears once per translation unit that includes it
    for r in sorted(rows, key=lambda r: (r["file"], r["line"], r["name"])):
        if (k := (r["file"], r["line"], r["name"])) not in seen:
            seen.add(k); uniq.append(r)
    rows = uniq
    return rows[:limit] + ([{"more": len(rows) - limit}] if len(rows) > limit else []), failed


def main(argv=None) -> int:
    import c_facts, call_chain, ledger, platforms, project_facts
    ap = argparse.ArgumentParser(prog="overwrite_trace.py")
    ap.add_argument("project"); ap.add_argument("--build", required=True); ap.add_argument("prop_regex")
    ap.add_argument("--json", action="store_true"); ap.add_argument("--no-eval", action="store_true", help="skip the compiler evaluation of values")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    argv_rec = sys.argv[1:] if argv is None else list(argv)
    me = str(Path(__file__).resolve())
    project = Path(a.project).expanduser().resolve()
    try:
        builddir, _ = c_facts.resolve_build(project_facts, project, a.build)
    except Exception as e:
        print(f"overwrite_trace: {e}", file=sys.stderr); return 2
    built = [s for s in call_chain.build_sources(project, builddir) if s != project]
    sources = [s for s in built if s.suffix == ".c"]
    not_c = sorted(s.name for s in built if s.suffix != ".c")
    if not sources:
        print("overwrite_trace: no .c sources found for this build (it was never built?)", file=sys.stderr); return 2
    rows, scanned, skipped, every = [], 0, [], []
    for src in sources:
        try:
            rel = src.relative_to(project).as_posix()
        except ValueError:
            rel = str(src)
        try:
            found = tu_writers(project, a.build, builddir, src, rel)
        except Exception as e:
            skipped.append(f"{src.name}: {str(e)[:120]}"); continue
        scanned += 1
        every.extend(found)
        rx = re.compile(a.prop_regex, re.I)
        rows.extend(r for r in found if rx.search(r["name"][1:] if r["kind"] == "assign" and r["name"].startswith("*") else r["name"]))
    uniq, keys = [], set()
    for r in sorted(rows, key=lambda x: (x["file"], x["line"], x["name"], x["kind"])):
        k = (r["file"], r["line"], r["name"], r["kind"], r["text"], r.get("container"))
        if k not in keys:
            keys.add(k); uniq.append(r)
    for r in uniq:
        r["value"] = None
        if not a.no_eval and r["kind"] in ("init", "assign"):
            expr = r["text"].split(" ", 1)[1] if r["kind"] == "assign" and " " in r["text"] else r["text"]
            r["value"] = _eval(project, a.build, r["file"], r["line"], expr) if expr else None
        where = f"{Path(r['file']).name}:{r['line']}"
        r["fact"] = ledger.record_fact("overwrite_trace", argv_rec, "derived", r["file"], r["line"], r["line"], f"setter of {r['name']}",
                                       f"{r['kind']} {r['name']} in {_core(r)} {where}: {r['text']}" + (f" = {r['value']}" if r["value"] is not None else ""),
                                       text=f"{r['kind']} setter of {r['name']} in {_core(r)} at {where}: {r['text']}" + (f" (value {r['value']})" if r["value"] is not None else ""),
                                       name=f"{r['function']}()" if r["function"] else "", build=a.build, tool_path=me,
                                       extra={"container": r["container"], "container_type": r.get("container_type")} if r.get("container") else None)
    if not a.no_eval:
        for r in uniq:
            r["through"] = pointer_target(project, a.build, r, every)
    differs = flag_values(uniq)
    hw_ctx = _emit_compare_context(project, a.build, argv_rec, uniq, ledger, me) if not a.no_eval else []
    status = status_of(uniq, scanned, len(sources))
    code = {"ok": 0, "no-match": 3, "partial": 4}[status]
    if a.json:
        print(json.dumps({"status": status, "limitations": LIMITS, "files_expected": len(sources), "files_scanned": scanned, "skipped_files": skipped,
                          "not_c_sources": not_c, "matched_count": len(uniq), "setters": uniq, "overwrite_suspected": differs,
                          **({"hardware_context": hw_ctx} if hw_ctx else {})}, indent=1)); return code
    print(f"status: {status}; scanned {scanned} of {len(sources)} .c files; {len(uniq)} rows")
    print(LIMITS)
    for s in skipped:
        print(f"skipped {s}")
    if not_c:
        print(f"not scanned (not .c): {', '.join(not_c[:8])}{' ...' if len(not_c) > 8 else ''}")
    for r in uniq:
        v = f"  => {r['value']}" if r["value"] is not None else ""
        print(f"{('[' + r['fact'] + '] ') if r['fact'] else ''}{r['kind']:6} {r['name']}  {_core(r)}  {Path(r['file']).name}:{r['line']}:  {r['text']}{v}"
              + (f"  || {r['through']}" if r.get("through") else ""))
    import sys as _sys
    from pathlib import Path as _P
    _sys.path.insert(0, str(_P(__file__).resolve().parent.parent / "foc"))
    import deadtime_voltage_error
    if any(deadtime_voltage_error.applies(r["name"], r["text"]) for r in uniq):
        print(deadtime_voltage_error.SENTENCE)
    if not uniq:
        print(f"no compiled setter matching /{a.prop_regex}/ in {scanned} source files; try a broader regex or the register-level name")
    if differs:
        print("OVERWRITE?: matching setters carry different constants (see => values). Whether two of them reach the same register is for you to establish: "
              "find the driver call that applies each struct/handle (symbol_uses.py) and the order (call_chain.py / when_runs.py).")
    for line in hw_ctx:
        print(line)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
