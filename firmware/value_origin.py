#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""value_origin.py PROJECT --build B NAME [NAME ...] [--depth N] [--json] : where the value of a struct field, global or local comes from,
followed backwards through every assignment and initializer of the build, one tree per owner (2026-12-04).

Why: Pi runs of 2026-12-04 spent most of their tool calls reading code in 60-line pieces to chase one value back to its constant
(VdcBus_V <- voltage_sf <- gdVolSF <- DRV8300_VOLTAGE_SF = 110.30332259/4096; pwmPeriod <- USER_M1_PWM_TBPRD_NUM; CMPC <- gateDriverDelay).
The compiler's AST of every compiled source holds each assignment `LHS = RHS` and each struct initializer; this tool lists them and recurses
into the fields and variables the RHS reads. Fields are told apart by the struct they belong to (three structs carry a field named voltage_sf).

NAME is a field (`voltage_sf`), `Struct.field` (`_HAL_ADCData_t_.voltage_sf`, as printed), a global, or `function():local`.
A right-hand side with no variable in it is evaluated by the build's compiler (c_eval.py) at its own line, so macros come with their value.
Scope, printed with every answer: plain assignments (`=`, `+=` ...) and initializers only. NOT followed: writes through a pointer passed to a
function (`f(&obj)`), memcpy, `*ptr = x` (that writes the pointee; overwrite_trace.py covers register writes), assembly, a debugger.
Standard library only; clang-family AST (tiarmclang, clang); fails loudly on a build without one."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import c_facts  # noqa: E402
import call_chain  # noqa: E402
import platforms  # noqa: E402
import project_facts  # noqa: E402
import symbol_uses  # noqa: E402

CACHE = Path.home() / ".cache" / "utilities" / "value_origin"
CACHE_VERSION = "8"
ASSIGN = {"=", "+=", "-=", "*=", "/=", "%=", "<<=", ">>=", "&=", "|=", "^="}
MAX_WRITES = 8
GENERIC = 6          # more writer functions than this: a shared container type, not expanded below the top


def fill_files(ast, first: str) -> None:
    """clang's JSON omits `file` (and `line`) in a location when it equals the previous location written, in document order. Put the file
    back into every location, so a header's code is not attributed to the file before it (2026-12-04: hal_3sh_foc_interface.h:106 came out
    as hal.h). `includedFrom` does not change the current file."""
    cur = first

    def visit(x):
        nonlocal cur
        if isinstance(x, dict):
            if "offset" in x and ("col" in x or "tokLen" in x):
                if x.get("file"):
                    cur = x["file"]
                else:
                    x["file"] = cur
                x.pop("line", None)          # recomputed from the offset in its own file
            for k, v in x.items():
                if k != "includedFrom":
                    visit(v)
        elif isinstance(x, list):
            for v in x:
                visit(v)
    visit(ast)


def strip(n):
    while isinstance(n, dict) and n.get("kind") in ("ImplicitCastExpr", "ParenExpr", "CStyleCastExpr") and n.get("inner"):
        n = n["inner"][0]
    return n


class TU:
    """One translation unit: field owners, function-local declarations, and the writes found in it."""

    def __init__(self, ast, src: str):
        self.src = src
        self.owner = {}          # FieldDecl id -> record name
        self.locals = set()      # decl ids of parameters and non-static locals
        self.texts = {}
        self.writes = []
        fill_files(ast, src)
        self.fields_of = symbol_uses.record_fields(ast)
        self._records(ast)
        self.last_file = src
        for n in ast:
            self._walk(n, None)

    # ---- records -------------------------------------------------------------------------------------------------
    def _records(self, ast):
        named = {}
        typedefs = []

        def walk(n):
            if isinstance(n, dict):
                if n.get("kind") == "RecordDecl":
                    for x in n.get("inner", []) or []:
                        if x.get("kind") == "FieldDecl":
                            self.owner[x.get("id")] = n.get("name") or n.get("id")
                    named[n.get("id")] = n.get("name")
                if n.get("kind") == "TypedefDecl":
                    typedefs.append(n)
                for c in n.get("inner", []) or []:
                    walk(c)
        for n in ast:
            walk(n)
        for t in typedefs:               # an unnamed struct is called by its typedef name
            stack = list(t.get("inner", []) or [])
            while stack:
                x = stack.pop()
                if x.get("kind") == "RecordType":
                    rid = (x.get("decl") or {}).get("id")
                    if rid in named and not named[rid]:
                        for fid, o in list(self.owner.items()):
                            if o == rid:
                                self.owner[fid] = t.get("name")
                    break
                stack += x.get("inner", []) or []

    # ---- positions and text --------------------------------------------------------------------------------------
    def _loc(self, n):
        r = n.get("range") or {}
        b, e = r.get("begin") or {}, r.get("end") or {}
        b = b.get("expansionLoc") or b
        e = e.get("expansionLoc") or e
        f = b.get("file") or (n.get("loc") or {}).get("file") or self.last_file
        z = (e.get("offset") or 0) + (e.get("tokLen") or 0) if e.get("file", f) == f else None
        return f, b.get("offset"), z, None

    def _text(self, file, a, z):
        if a is None or z is None or z <= a:
            return ""
        if file not in self.texts:
            try:
                self.texts[file] = Path(file).read_bytes()
            except OSError:
                self.texts[file] = b""
        return " ".join(self.texts[file][a:z].decode(errors="replace").split())

    def _line(self, file, offset, line):
        if line is not None:
            return line
        if offset is None:
            return None
        if file not in self.texts:
            self._text(file, 0, 1)
        return self.texts[file][:offset].count(b"\n") + 1

    # ---- keys ----------------------------------------------------------------------------------------------------
    def _local_base(self, n, fn):
        """`fn():x` when the chain reaches a local x through `.` and `[]` only (Idc.value[0] is local Idc, not every MATH_Vec2's .value:
        2026-12-04 task 9 run pulled 103 unrelated writes into the chain)."""
        n = strip(n)
        while n.get("kind") in ("MemberExpr", "ArraySubscriptExpr") and n.get("inner"):
            if n.get("kind") == "MemberExpr" and n.get("isArrow"):
                return None
            n = strip(n["inner"][0])
        if n.get("kind") == "DeclRefExpr" and (n.get("referencedDecl") or {}).get("id") in self.locals:
            return self._declref(n, fn)
        return None

    def _key(self, n, fn, lhs):
        """Keys a reference chain names: a member `Owner.field` (a subscripted array member names its parent too), a global, or `fn():local`."""
        n = strip(n)
        local = self._local_base(n, fn)
        if local:
            return [local]
        keys = []
        if n.get("kind") == "ArraySubscriptExpr":
            base = strip(n["inner"][0])
            if base.get("kind") == "MemberExpr":
                parent = strip(base["inner"][0]) if base.get("inner") else {}
                if parent.get("kind") == "MemberExpr":
                    keys.append(self._member(parent))
                    if lhs:
                        keys.append(self._member(base))
                    return keys
                if parent.get("kind") == "DeclRefExpr" and not lhs and base.get("isArrow"):   # read p->arr[i]: the field, and p as the lead to the instance
                    k = self._declref(parent, fn)
                    return [self._member(base)] + ([k] if k else [])
                return [self._member(base)]
            if base.get("kind") == "DeclRefExpr":
                return [self._declref(base, fn)]
            return []
        if n.get("kind") == "MemberExpr":
            return [self._member(n)]
        if n.get("kind") == "DeclRefExpr":
            k = self._declref(n, fn)
            return [k] if k else []
        return []

    def _member(self, n):
        return f"{self.owner.get(n.get('referencedMemberDecl'), '?')}.{n.get('name')}"

    def _declref(self, n, fn):
        d = n.get("referencedDecl") or {}
        if d.get("kind") not in ("VarDecl", "ParmVarDecl"):
            return None
        return f"{fn}():{d.get('name')}" if d.get("id") in self.locals else d.get("name")

    def _reads(self, n, fn, out):
        """Keys the RHS reads: the outermost reference of every chain; calls are named as calls."""
        if not isinstance(n, dict):
            return
        k = n.get("kind")
        if k == "CallExpr":
            callee = strip(n["inner"][0]) if n.get("inner") else {}
            name = (callee.get("referencedDecl") or {}).get("name")
            if name:
                out.append(f"call:{name}")
            for c in (n.get("inner") or [])[1:]:
                self._reads(c, fn, out)
            return
        if k in ("MemberExpr", "DeclRefExpr", "ArraySubscriptExpr"):
            keys = self._key(n, fn, lhs=False)
            if keys:
                out += keys
                if k == "ArraySubscriptExpr" and len(n.get("inner", [])) > 1:
                    self._reads(n["inner"][1], fn, out)
                return
        for c in n.get("inner", []) or []:
            self._reads(c, fn, out)

    # ---- the walk ------------------------------------------------------------------------------------------------
    def _walk(self, n, fn):
        if not isinstance(n, dict):
            return
        k = n.get("kind")
        if k == "FunctionDecl" and any(x.get("kind") == "CompoundStmt" for x in n.get("inner", []) or []):
            fn = n.get("name")
            for x in n.get("inner", []) or []:
                if x.get("kind") == "ParmVarDecl":
                    self.locals.add(x.get("id"))
        if k == "VarDecl" and fn and n.get("storageClass") != "static":
            self.locals.add(n.get("id"))
        if k in ("BinaryOperator", "CompoundAssignOperator") and n.get("opcode") in ASSIGN and len(n.get("inner", [])) == 2:
            lhs, rhs = n["inner"]
            self._write(self._key(lhs, fn, lhs=True), rhs, fn, n.get("opcode"))
        exprs = [x for x in n.get("inner", []) or [] if x.get("kind") not in ("FullComment", "AlignedAttr", "SectionAttr", "UsedAttr")] if k == "VarDecl" else []
        if k == "VarDecl" and n.get("init") and exprs:
            init = exprs[-1]
            if strip(init).get("kind") == "InitListExpr":
                self._init_list(strip(init), fn, f"{n.get('name')}")
            else:
                key = f"{fn}():{n.get('name')}" if fn and n.get("storageClass") != "static" else n.get("name")
                self._write([key], init, fn, "=")
        for c in n.get("inner", []) or []:
            self._walk(c, fn)

    def _init_list(self, n, fn, var) -> list:
        """Record the fields an initializer list sets; return their keys (a field that holds a nested list is recorded as set by it,
        reading the fields inside: 2026-12-04, adcVoltageCfg came out as never written)."""
        t = n.get("type") or {}
        if (t.get("desugaredQualType") or t.get("qualType") or "").rstrip().endswith("]"):     # array: one element per kid
            keys = []
            for i, kid in enumerate(n.get("inner", []) or []):
                kid = strip(kid)
                if kid.get("kind") == "InitListExpr":
                    keys += self._init_list(kid, fn, f"{var}[{i}]")
            return keys
        fields = self.fields_of.get(t.get("typeAliasDeclId")) or self.fields_of.get(t.get("desugaredQualType") or t.get("qualType"))
        if not fields:
            return []
        owner = (t.get("desugaredQualType") or t.get("qualType") or "").replace("struct ", "").replace("union ", "")
        kids = n.get("inner", []) or []
        pairs = [(n["field"].get("name"), kids[0])] if n.get("field") and kids else list(zip(fields, kids))
        keys = []
        for name, kid in pairs:
            kid = strip(kid)
            if kid.get("kind") == "ImplicitValueInitExpr":
                continue
            key = f"{owner}.{name}"
            keys.append(key)
            if kid.get("kind") == "InitListExpr":
                inner = sorted(set(self._init_list(kid, fn, f"{var}.{name}")))
                file, a, _, _ = self._loc(kid)
                self.writes.append({"key": key, "fn": fn, "file": file, "line": self._line(file, a, None), "op": "init",
                                    "rhs": "{ initializer list }", "reads": inner, "var": f"{var}.{name}"})
                continue
            self._write([key], kid, fn, "init", var=f"{var}.{name}")
        return keys

    def _write(self, keys, rhs, fn, op, var=None):
        keys = [k for k in keys if k]
        if not keys:
            return
        file, a, z, line = self._loc(rhs)
        reads = []
        self._reads(rhs, fn, reads)
        text = self._text(file, a, z)
        for key in keys:
            self.writes.append({"key": key, "fn": fn, "file": file, "line": self._line(file, a, line), "op": op,
                                "rhs": text, "reads": sorted(set(reads)), "var": var})


def tu_writes(project: Path, build: str, builddir: Path, src: Path, rel: str) -> list:
    comp, flags = project_facts.compile_command(project, build, source=rel if not rel.startswith("/") else src.name)
    ac, af, _ = platforms.ast_compiler(comp, flags)
    key = symbol_uses.deps_key(builddir, src, ac, af)
    path = CACHE / f"{CACHE_VERSION}-{key}.json" if key else None
    if path and path.is_file():
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            pass
    ast = c_facts._parse_concatenated_json(c_facts.run_ast_dump(ac, af, str(src), "", builddir))
    found = TU(ast, str(src)).writes
    if path:
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{__import__('os').getpid()}.tmp")
        tmp.write_text(json.dumps(found))
        tmp.replace(path)
    return found


def c_value(project: Path, build: str, file: str, line: int, expr: str):
    r = subprocess.run([sys.executable, str(HERE / "c_eval.py"), str(project), "--build", build, "--at", f"{file}:{line}", expr, "--json"],
                       capture_output=True, text=True, timeout=120, cwd=str(project))
    try:
        return json.loads(r.stdout)["results"][0]["value"]
    except (ValueError, KeyError, IndexError):
        return None


def matches(key: str, want: str) -> bool:
    return key == want or key.endswith("." + want) or (key.endswith("():" + want) and "()" not in want)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("names", nargs="+")
    p.add_argument("--depth", type=int, default=6); p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    project = Path(a.project).expanduser().resolve()
    try:
        builddir, _ = c_facts.resolve_build(project_facts, project, a.build)
    except Exception as e:
        print(f"value_origin: {e}", file=sys.stderr); return 2
    sources = [s for s in call_chain.build_sources(project, builddir) if s.suffix == ".c" and s != project]
    if not sources:
        print("value_origin: no .c sources found for this build (it was never built?)", file=sys.stderr); return 2
    writes = []
    for src in sources:
        try:
            rel = src.relative_to(project).as_posix()
        except ValueError:
            rel = str(src)
        try:
            writes += tu_writes(project, a.build, builddir, src, rel)
        except Exception as e:
            print(f"value_origin: skipped {src.name}: {str(e)[:120]}", file=sys.stderr)
    by_key, seen_w = {}, set()
    for w in writes:                         # a header's writes appear once per including file
        sig = (w["key"], w["file"], w["line"], w["rhs"])
        if sig not in seen_w:
            seen_w.add(sig); by_key.setdefault(w["key"], []).append(w)
    values = {}

    def rel(f):
        try:
            return Path(f).resolve().relative_to(project).as_posix()
        except ValueError:
            return f

    def tree(key, depth, shown, ind, at=None):
        lines = []
        ws = sorted(by_key.get(key, []), key=lambda w: (rel(w["file"]), w["line"] or 0))
        if "():" in key and at and len(ws) > 1:      # a local read at (file, line): the nearest earlier assignment in that function
            before = [w for w in ws if w["file"] == at[0] and (w["line"] or 0) < at[1]]
            if before:
                lines.append(f"{ind}{key}: nearest assignment before line {at[1]} shown; {len(ws) - 1} other assignment(s) of it in the "
                             "function (branches and loops are not resolved: c_facts.py)")
                ws = before[-1:]
                shown = set(shown)
        if not ws:
            hint = "a parameter: its value comes from the callers (call_chain.py / when_runs.py)" if "():" in key else \
                   "no assignment or initializer in the compiled code (see scope)"
            return [f"{ind}{key}: {hint}"]
        if key in shown and "():" not in key:
            return lines + [f"{ind}{key}: shown above"]
        writers = {w["fn"] for w in ws}
        if ind and "():" not in key and len(writers) > GENERIC:      # a container type written everywhere (MATH_Vec2.value)
            return lines + [f"{ind}{key}: written in {len(ws)} places by {len(writers)} functions (a shared container type; which instance "
                            f"is meant comes from the pointer or variable beside it, not followed)"]
        shown.add(key)
        for w in ws[:MAX_WRITES]:
            op = "=" if w["op"] in ("=", "init") else w["op"]
            where = f"{w['fn'] + '()' if w['fn'] else 'initializer of ' + (w['var'] or '?')}  {rel(w['file'])}:{w['line']}"
            vars_read = [r for r in w["reads"] if not r.startswith("call:")]
            calls = [r[5:] for r in w["reads"] if r.startswith("call:")]
            val = ""
            if not vars_read and not calls and w["rhs"] and w["rhs"] != "{ initializer list }":
                ck = (w["file"], w["line"], w["rhs"])
                if ck not in values:
                    values[ck] = c_value(project, a.build, w["file"], w["line"], w["rhs"])
                val = f"   [= {values[ck]}, c_eval]" if values[ck] is not None else ""
            lines.append(f"{ind}{key} {op} {w['rhs']}{val}   ({where})")
            for c in calls:
                lines.append(f"{ind}    {c}(): its return value (func_formulas.py PROJECT --build B FILE {c})")
            if depth > 1:
                for r in vars_read:
                    if r != key:
                        lines += tree(r, depth - 1, shown, ind + "    ", (w["file"], w["line"] or 0))
            elif vars_read:
                lines.append(f"{ind}    ... depth limit: {', '.join(vars_read)} not followed (--depth)")
        if len(ws) > MAX_WRITES:
            lines.append(f"{ind}    ... {len(ws) - MAX_WRITES} more writes of {key} (symbol_uses.py PROJECT --build B {key.split('.')[-1].split(':')[-1]})")
        return lines

    out, result = [], {}
    for given in a.names:
        name = given
        if re.search(r"->|\.", given) and not re.fullmatch(r"\w+\.\w+", given) or re.fullmatch(r"[a-z]\w*\.\w+", given) and not any(k.startswith(given.split(".")[0] + ".") for k in by_key):
            # a C expression (objSets->overCurrent_A, obj.adcData.VdcBus_V): the field is the last name (2026-12-04 task 9: Pi passed
            # 'objSets->overCurrent_A' and got "no assignment")
            name = re.split(r"->|\.", given.replace(" ", ""))[-1]
            out.append(f"{given}: read as field {name}")
        keys = sorted(k for k in by_key if matches(k, name))
        if not keys:
            field = name.split(".")[-1]
            near = sorted(k for k in by_key if k.endswith("." + field) or k.endswith("():" + field) or k == field)
            out.append(f"{name}: no assignment or initializer of it in the compiled code of this build (see scope)"
                       + (f"; written under these names: {', '.join(near)}" if near and near != [name] else ""))
            continue
        if len(keys) > 1:
            out.append(f"{name}: {len(keys)} different variables/fields carry this name; one tree each: {', '.join(keys)}")
        for k in keys:
            t = tree(k, a.depth, set(), "")
            result[k] = t
            out += t + [""]
    scope = ("(scope: assignments and initializers in the AST of %d compiled C files; NOT followed: writes through a pointer passed to a function, "
             "memcpy, `*ptr = x` (register writes: overwrite_trace.py), assembly, debugger. A field is told apart by its struct; which object "
             "instance a pointer reaches is not resolved)" % len(sources))
    if a.json:
        print(json.dumps({"trees": result, "scope": scope}, indent=1)); return 0
    print("\n".join(out).rstrip())
    print(scope)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
