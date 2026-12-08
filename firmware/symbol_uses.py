#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""symbol_uses.py PROJECT --build B SYMBOL [SYMBOL ...] [--json] : every place the code of this build uses a symbol (linker symbol, global variable, function, enumerator), found by the compiler (2026-11-25).

Boot memory map v2r1: "where does the code use `_rom_end`, `__StackTop`, `__data_load__` and for what" was answered by text search, or not at all. The compiler's AST of every source file of the
build holds each reference (`DeclRefExpr`) with the function it is in and its source position, macros and `#if` branches already resolved (a reference in a branch this build does not compile does not
exist for the compiler). The tool prints, for each use: the function, file:line and the source line without its comment. Comments are never searched.
  - the sources are the .c files of the build (its dependency files); the AST comes from the build's compiler (for a GCC build the TI Arm Clang front end with the build's flags, as the other AST tools)
  - a symbol that only an assembly file or the linker script uses is reported as "no compiled C code uses it"
  - the linked address of the symbol: `link_facts.py PROJECT --build B symbol NAME`
Every use is a ledger fact. Standard library only."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "ledger"))
import c_facts  # noqa: E402
import call_chain  # noqa: E402
import ledger  # noqa: E402
import platforms  # noqa: E402
import project_facts  # noqa: E402


def code_of(line: str) -> str:
    import re
    return re.sub(r"/\*.*?\*/", "", re.sub(r"//.*", "", line)).strip()


def record_fields(ast) -> dict:
    """{struct type key: [field names in declaration order]} from the RecordDecl definitions, keyed by `struct NAME` and by the
    typedef id that names the struct (InitListExpr carries desugaredQualType and typeAliasDeclId, never the field names)."""
    by_id, by_key, typedefs = {}, {}, []

    def walk(n):
        if isinstance(n, dict):
            if n.get("kind") == "RecordDecl" and n.get("completeDefinition"):
                fields = [x.get("name", "") for x in n.get("inner", []) or [] if x.get("kind") == "FieldDecl"]
                by_id[n.get("id")] = fields
                if n.get("name"):
                    by_key[f"{n.get('tagUsed', 'struct')} {n['name']}"] = fields
            if n.get("kind") == "TypedefDecl":
                typedefs.append(n)
            for c in n.get("inner", []) or []:
                walk(c)
    for n in ast:
        walk(n)
    for t in typedefs:                       # typedef struct {...} NAME: the record is found through the typedef's own id
        decl = None
        stack = list(t.get("inner", []) or [])
        while stack and decl is None:
            x = stack.pop()
            decl = (x.get("decl") or {}).get("id") if x.get("kind") == "RecordType" else None
            stack += x.get("inner", []) or []
        if decl in by_id:
            by_key[t.get("id")] = by_id[decl]
    return by_key


def uses_in(ast, names: set | None, this_file: str):
    """[(symbol, function, file, line)] for compiled references to `names` (every reference when names is None).
    A field set by a struct initializer (`.gdVolSF = DRV8300_VOLTAGE_SF`, or positionally) is a use of that field at the line of its value
    (2026-12-04: the designated initializer that sets gdVolSF was missing, so the value's origin looked unwritten)."""
    out = []
    last_file = this_file
    line_maps = {}
    fields_of = record_fields(ast)

    def line_of(begin, node_file):
        use_loc = begin.get("expansionLoc") or begin  # macro use: invocation site
        file = Path(use_loc.get("file") or begin.get("file") or node_file).resolve()
        if use_loc.get("line") is not None:
            return file, use_loc["line"]
        if use_loc.get("offset") is not None and file.is_file():
            if file not in line_maps:
                line_maps[file] = c_facts._make_offset_to_line(file.read_text(errors="replace"))
            return file, line_maps[file](use_loc["offset"])
        return file, None

    def init_list(n, fn, node_file):
        t = n.get("type") or {}
        fields = fields_of.get(t.get("typeAliasDeclId")) or fields_of.get(t.get("desugaredQualType") or t.get("qualType"))
        if not fields:
            return
        kids = n.get("inner", []) or []
        if n.get("field"):                   # union initializer: clang names the member
            pairs = [(n["field"].get("name"), kids[0])] if kids else []
        else:
            pairs = list(zip(fields, kids))
        for name, k in pairs:
            if k.get("kind") == "ImplicitValueInitExpr" or not name or (names is not None and name not in names):
                continue
            file, line = line_of((k.get("range") or {}).get("begin") or {}, node_file)
            if line is not None:
                out.append((name, fn, str(file), line))

    def walk(n, fn, parent_file):
        nonlocal last_file
        if isinstance(n, dict):
            begin = (n.get("range") or {}).get("begin") or {}
            loc = n.get("loc") or {}
            # Clang omits a repeated file in AST locations. A header's later
            # references must keep that header, not inherit the including .c.
            explicit_file = loc.get("file") or begin.get("file") or (begin.get("expansionLoc") or {}).get("file")
            node_file = explicit_file or last_file or parent_file
            if explicit_file:
                last_file = explicit_file
            if n.get("kind") == "FunctionDecl" and n.get("name") and any(x.get("kind") == "CompoundStmt" for x in n.get("inner", []) or []):
                fn = n["name"]
            if n.get("kind") == "InitListExpr":
                init_list(n, fn, node_file)
            if n.get("kind") in ("DeclRefExpr", "MemberExpr"):
                nm = ((n.get("referencedDecl") or {}).get("name")
                      if n.get("kind") == "DeclRefExpr" else n.get("name"))
                if names is None or nm in names:
                    file, line = line_of(begin, node_file)
                    if line is not None:
                        out.append((nm, fn, str(file), line))
            for c in n.get("inner", []) or []:
                walk(c, fn, node_file)
    for n in ast:
        walk(n, None, None)
    return out


CACHE = Path.home() / ".cache" / "utilities" / "symbol_uses"
CACHE_VERSION = "2"   # 2: struct initializer fields


def deps_key(builddir: Path, src: Path, ac: str, af) -> str | None:
    """A key for this translation unit's reference index: compiler, flags, and the size and mtime of every file its dependency
    file (.d) of this build lists. None when no .d names this source (then nothing is cached). 2026-12-03: every call dumped and
    parsed the AST of all 41 files again (54 s per call in the Idc_A runs)."""
    import hashlib
    for dep in builddir.rglob(src.stem + ".d"):
        try:
            content = dep.read_text(errors="replace").replace("\\\n", " ")
        except OSError:
            continue
        first = next((row for row in content.splitlines() if ":" in row and not row.lstrip().startswith("#")), "")
        files = [Path(t) if Path(t).is_absolute() else builddir / t for t in first.split(":", 1)[1].split()] if ":" in first else []
        if not any(f.resolve() == src.resolve() for f in files if f.suffix == ".c"):
            continue
        stamp = []
        for f in files:
            try:
                st = f.stat()
            except OSError:
                return None
            stamp.append((str(f.resolve()), st.st_mtime_ns, st.st_size))
        return hashlib.sha256(json.dumps([CACHE_VERSION, ac, af, str(src.resolve()), sorted(stamp)]).encode()).hexdigest()
    return None


def tu_uses(project: Path, build: str, builddir: Path, src: Path, rel: str) -> list:
    """Every compiled reference in this translation unit as [(name, function, file, line)], from the cache when its files did not change."""
    comp, flags = project_facts.compile_command(project, build, source=rel if not rel.startswith("/") else src.name)
    ac, af, backend = platforms.ast_compiler(comp, flags)
    key = deps_key(builddir, src, ac, af)
    path = CACHE / f"{key}.json" if key else None
    if path and path.is_file():
        try:
            return [tuple(x) for x in json.loads(path.read_text())]
        except (OSError, ValueError):
            pass
    ast = c_facts._parse_concatenated_json(c_facts.run_ast_dump(ac, af, str(src), "", builddir))
    found = uses_in(ast, None, str(src))
    if path:
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{__import__('os').getpid()}.tmp")
        tmp.write_text(json.dumps(found))
        tmp.replace(path)
    return found


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="symbol_uses.py")
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("symbols", nargs="+"); p.add_argument("--json", action="store_true")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    argv_rec = sys.argv[1:] if argv is None else list(argv)
    me = str(Path(__file__).resolve())
    project = Path(a.project).expanduser().resolve()
    names = set(a.symbols)
    try:
        builddir, _ = c_facts.resolve_build(project_facts, project, a.build)
    except Exception as e:
        print(f"symbol_uses: {e}", file=sys.stderr); return 2
    sources = [s for s in call_chain.build_sources(project, builddir) if s.suffix == ".c" and s != project]
    if not sources:
        print("symbol_uses: no .c sources found for this build (it was never built?)", file=sys.stderr); return 2
    found, scanned = [], 0
    for src in sources:
        try:
            rel = src.relative_to(project).as_posix()
        except ValueError:
            rel = str(src)
        try:
            refs = tu_uses(project, a.build, builddir, src, rel)
        except Exception as e:
            print(f"symbol_uses: skipped {src.name}: {str(e)[:120]}", file=sys.stderr); continue
        scanned += 1
        for nm, fn, file, ln in refs:
            if nm not in names:
                continue
            lines = Path(file).read_text(errors="replace").splitlines()
            found.append({"symbol": nm, "function": fn, "file": file, "line": ln, "code": code_of(lines[ln - 1]) if 1 <= ln <= len(lines) else ""})
    uniq, keys = [], set()
    for u in sorted(found, key=lambda x: (x["symbol"], x["file"], x["line"])):
        k = (u["symbol"], u["file"], u["line"])
        if k not in keys:
            keys.add(k); uniq.append(u)
    for u in uniq:
        where = f"{Path(u['file']).name}:{u['line']}"
        u["fact"] = ledger.record_fact("symbol_uses", argv_rec, "derived", u["file"], u["line"], u["line"], f"use of {u['symbol']}", f"{u['function'] or 'file scope'}() {where}: {u['code']}",
                                       text=f"{u['symbol']} is used in {u['function'] or 'file scope'}() at {where}: {u['code']}", name=f"{u['function']}()" if u["function"] else "", build=a.build, tool_path=me)
    missing = [s for s in a.symbols if s not in {u["symbol"] for u in uniq}]
    if a.json:
        print(json.dumps({"uses": uniq, "no_compiled_c_use": missing, "files_scanned": scanned}, indent=1)); return 0
    for u in uniq:
        print(f"{('[' + u['fact'] + '] ') if u['fact'] else ''}{u['symbol']}  {u['function'] or 'file scope'}()  {Path(u['file']).name}:{u['line']}:  {u['code']}")
    if uniq:
        print(f"(scope: explicit identifier references in {scanned} compiled C files only; does not rule out pointer/struct-alias access, assembly/linker/debugger reads, or board hardware)")
    for s in missing:
        print(f"{s}: no compiled C code of this build ({scanned} source files) uses it; the linker script or an assembly file may (read those with link_facts.py / asm_view.py)")
    if missing:
        print(f"(scope: explicit identifier references in {scanned} compiled C files only. A pad or peripheral can still be used by hardware routing that "
              "no C code names (input/output X-BAR, comparator to trip zone, ADC trigger): pin_facts.py PROJECT --build B lists each pad's route, "
              "syscfg_graph.py PROJECT --build B from NODE follows one)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
