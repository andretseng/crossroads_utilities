#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""ADC count -> engineering unit, for a C function that converts an AM13E230x ADC result: `y = (raw - offset) * sf` or `y = raw * sf`,
where raw comes from DL_ADC_readResult (directly or through an inline wrapper). For each conversion it prints the scale factor as this
build computes it (every write and struct initializer of the scale member, followed to literal values), where the offset is written (a
run-time measurement is said to be one), and the result range over the converter's counts.

Idc_A run 32 (2026-12-03): the 110 A full scale of DRV8300_CURRENT_SF was written as a +-110 A range (it is 110 A peak-to-peak, about
+-55 A only when the offset is at mid-scale), and the current offset was assumed to be 2048 (it is measured at run time).

  adc_scale.py PROJECT --build B FILE FUNCTION

One family: AM13E230x DriverLib (dl_adc.h DL_ADC_readResult). The converter resolution is 12 bits (AM13E230x datasheet SPRSPC3A, ADC
section: "resolution of 12 bits"); the RESULT field DL_ADC_readResult masks is 16 bits wide (0xFFFF), so the code alone does not fix the
count range. Traced writes: direct assignments and struct initializers found by the compiler in the build's C files; copies of whole
structs, pointer aliases and memcpy are not followed. Standard library only.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "firmware"))
sys.path.insert(0, str(HERE.parent.parent / "ledger"))

READ = "DL_ADC_readResult"
BITS = 12
BITS_SOURCE = 'AM13E230x datasheet SPRSPC3A, ADC section: "resolution of 12 bits"'
DEPTH = 6


def kids(n):
    return n.get("inner") or []


def strip(n):
    while n.get("kind") in ("ParenExpr", "ImplicitCastExpr", "CStyleCastExpr") and kids(n):
        n = kids(n)[0]
    return n


def walk(n):
    yield n
    for c in kids(n):
        yield from walk(c)


def calls(n):
    """Names of functions called in n."""
    out = []
    for x in walk(n):
        if x.get("kind") == "CallExpr" and kids(x):
            ref = next((y for y in walk(kids(x)[0]) if y.get("kind") == "DeclRefExpr"), None)
            if ref:
                out.append((ref.get("referencedDecl") or {}).get("name"))
    return out


def record(type_: dict) -> str:
    """'struct _X_' for a struct value or pointer type (qualifiers and the pointer removed)."""
    t = type_.get("desugaredQualType") or type_.get("qualType") or ""
    t = re.sub(r"\b(const|volatile)\b", "", t).replace("*", "")
    t = re.sub(r"\(unnamed (?:struct |union )?at ", "(unnamed at ", t)       # clang writes both spellings for one type
    return " ".join(t.split())


def key_of(lvalue: dict):
    """(record, field) that names a written or read member: `a->b.c` -> (type of a->b, 'c'); `a.off.value[0]` -> (type of a, 'off'),
    because a member read through a subscript (value[0]) is the container of the quantity, not its name. None when no member."""
    n, subscripted = strip(lvalue), False
    while True:
        if n.get("kind") == "ArraySubscriptExpr" and kids(n):
            n, subscripted = strip(kids(n)[0]), True
        elif n.get("kind") == "MemberExpr" and kids(n):
            if subscripted:
                n, subscripted = strip(kids(n)[0]), False
                continue
            return record(kids(n)[0].get("type") or {}), n.get("name")
        else:
            return None


# --------------------------------------------------------------------------- the build's writes

class Writes:
    """Every assignment to a member and every struct-initializer field in the build's C files: {(record, field): [write]}."""

    def __init__(self, project: Path, build: str):
        import c_facts, call_chain, platforms, project_facts
        builddir, _ = c_facts.resolve_build(project_facts, project, build)
        self.by_key: dict = {}
        self.typedefs: dict = {}                                     # typedef name -> the type it names
        self.files = 0
        seen = set()
        for src in call_chain.build_sources(project, builddir):
            if src.suffix != ".c" or src == project:
                continue
            try:
                rel = src.relative_to(project).as_posix()
            except ValueError:
                rel = str(src)
            try:
                comp, flags = project_facts.compile_command(project, build, source=rel if not rel.startswith("/") else src.name)
                ac, af, _ = platforms.ast_compiler(comp, flags)
                ast = c_facts._parse_concatenated_json(c_facts.run_ast_dump(ac, af, str(src), "", builddir))
            except Exception:
                continue
            self.files += 1
            self._scan(ast, str(src), seen)

    @classmethod
    def from_asts(cls, asts):
        """Writes of already dumped ASTs: [(ast, file name)]."""
        w = cls.__new__(cls)
        w.by_key, w.typedefs, w.files, seen = {}, {}, 0, set()
        for ast, file in asts:
            w.files += 1
            w._scan(ast, file, seen)
        return w

    def _scan(self, ast, this_file, seen):
        fields, by_id, typedefs = {}, {}, []                         # record type text -> [field names]
        for top in ast:
            for n in walk(top):
                if n.get("kind") == "TypedefDecl" and n.get("name"):
                    self.typedefs.setdefault(n["name"], record(n.get("type") or {}))
                    typedefs.append(n)
                if n.get("kind") == "RecordDecl" and n.get("completeDefinition"):
                    names = [f.get("name") for f in kids(n) if f.get("kind") == "FieldDecl"]
                    by_id[n.get("id")] = names
                    if n.get("name"):
                        fields[f"{n.get('tagUsed', 'struct')} {n['name']}"] = names
        for t in typedefs:                                           # `typedef struct {...} X;`: clang names the struct `struct X`
            ref = next((x.get("ownedTagDecl") or x.get("decl") for x in walk(t) if (x.get("ownedTagDecl") or x.get("decl") or {}).get("id") in by_id), None)
            if ref:
                fields.setdefault(f"struct {t['name']}", by_id[ref["id"]])
                fields.setdefault(t["name"], by_id[ref["id"]])
        state = {"file": this_file}

        placed = {}

        def track(n):
            """Clang writes a file name only when it differs from the previous location printed (loc, then range begin, then range
            end; spelling before expansion), so every location is read in that order. Returns where the node begins."""
            def read(l):
                for part in (l.get("spellingLoc"), l.get("expansionLoc")) if ("spellingLoc" in l or "expansionLoc" in l) else (l,):
                    if part and part.get("file"):
                        state["file"] = part["file"]
            read(n.get("loc") or {})
            b = (n.get("range") or {}).get("begin") or {}
            read(b)
            at = (state["file"], (b.get("expansionLoc") or b).get("offset"))
            read((n.get("range") or {}).get("end") or {})
            placed[id(n)] = at
            return at

        def where(n):
            return placed.get(id(n)) or track(n)

        def add(key, rhs, n, fn, label):
            file, off = where(n)
            if key is None or off is None or (file, off, key) in seen:
                return
            seen.add((file, off, key))
            self.by_key.setdefault(key, []).append({"file": file, "offset": off, "function": fn, "rhs": rhs, "label": label})

        def init_list(il, fn, n_for_loc):
            t = record(il.get("type") or {})
            names = fields.get(t) or fields.get(self.typedefs.get(t, ""))
            if not names:
                return
            for name, value in zip(names, kids(il)):
                track(value)
                v = strip(value)
                if v.get("kind") == "InitListExpr":
                    init_list(v, fn, value)
                else:
                    add((t, name), value, value, fn, f".{name} (initializer)")

        def visit(n, fn):
            track(n)
            k = n.get("kind")
            if k == "FunctionDecl" and any(c.get("kind") == "CompoundStmt" for c in kids(n)):
                fn = n.get("name")
            if k == "BinaryOperator" and n.get("opcode") == "=" and len(kids(n)) == 2:
                add(key_of(kids(n)[0]), kids(n)[1], n, fn, "assignment")
            elif k == "CompoundAssignOperator" and len(kids(n)) == 2:
                add(key_of(kids(n)[0]), None, n, fn, f"compound assignment {n.get('opcode')}")
            elif k == "VarDecl":
                for c in kids(n):
                    if strip(c).get("kind") == "InitListExpr":
                        init_list(strip(c), fn, c)
            for c in kids(n):
                visit(c, fn)

        for top in ast:
            visit(top, None)


    def norm(self, key):
        """The key with a typedef name replaced by the struct it names (one struct is written as both)."""
        if key is None:
            return None
        t, hops = key[0], 0
        while t in self.typedefs and self.typedefs[t] != t and hops < 8:
            t, hops = self.typedefs[t], hops + 1
        return t, key[1]


_CACHE: dict = {}


def build_writes(project: Path, build: str) -> Writes:
    """Writes of the build, scanned once per process."""
    key = (str(project), build)
    if key not in _CACHE:
        _CACHE[key] = Writes(project, build)
    return _CACHE[key]


def line_text(file: str, offset: int) -> tuple[int, str]:
    raw = Path(file).read_bytes()
    line = raw[:offset].count(b"\n") + 1
    text = raw.decode("utf-8", errors="replace").splitlines()[line - 1]
    return line, " ".join(re.sub(r"//.*|/\*.*?\*/", "", text).split())


def fmt(v: float) -> str:
    return f"{v:.6g}"


class Resolver:
    """The value of an expression from literals and members that the build writes exactly once with such an expression."""

    def __init__(self, writes: Writes):
        self.w = writes

    def value(self, n, depth, trail):
        n = strip(n)
        k = n.get("kind")
        if k in ("FloatingLiteral", "IntegerLiteral"):
            return float(n.get("value"))
        if k == "UnaryOperator" and kids(n) and n.get("opcode") in ("-", "+"):
            v = self.value(kids(n)[0], depth, trail)
            return None if v is None else (-v if n["opcode"] == "-" else v)
        if k == "BinaryOperator" and len(kids(n)) == 2 and n.get("opcode") in ("+", "-", "*", "/"):
            a, b = (self.value(c, depth, trail) for c in kids(n))
            if a is None or b is None or (n["opcode"] == "/" and b == 0):
                return None
            return {"+": a + b, "-": a - b, "*": a * b, "/": a / b if b else None}[n["opcode"]]
        key = key_of(n)
        return None if key is None else self.member(key, depth + 1, trail)

    def member(self, key, depth, trail):
        key = self.w.norm(key)
        found = [w for k, ws in self.w.by_key.items() if self.w.norm(k) == key for w in ws]
        rows = []
        for w in found:
            line, text = line_text(w["file"], w["offset"])
            scope = "initializer" if "initializer" in w["label"] else f"{w['function'] or 'file scope'}()"
            rows.append((w, f"{Path(w['file']).name}:{line} {scope}: {text}"))
        if len(found) != 1 or depth > DEPTH or found[0]["rhs"] is None:
            why = "no direct write or initializer found" if not found else f"{len(found)} writes" if len(found) > 1 else "not a plain assignment"
            trail.append((depth, f"{key[1]} ({key[0]}): not one build constant ({why})" + "".join(f"\n        {r}" for _, r in rows)))
            return None
        at = len(trail)
        trail.append(None)
        v = self.value(found[0]["rhs"], depth, trail)
        trail[at] = (depth, f"{key[1]} ({key[0]}) = {fmt(v) if v is not None else 'not a constant'}   <- {rows[0][1]}")
        return v


# --------------------------------------------------------------------------- the conversions in one function

def build_definition(project: Path, build: str, file: str):
    """find_def for adc_reads: a function's AST node as this build compiles it, or None."""
    import func_actions

    def find(name):
        try:
            return func_actions.definition(project, build, file, name)[0]
        except Exception:
            return None
    return find


def call_locals(fn: dict) -> dict:
    """{local variable: callee} for locals assigned from a function call."""
    out = {}

    for n in walk(fn):
        target = rhs = None
        if n.get("kind") == "BinaryOperator" and n.get("opcode") == "=" and len(kids(n)) == 2:
            left = strip(kids(n)[0])
            if left.get("kind") == "DeclRefExpr":
                target, rhs = (left.get("referencedDecl") or {}).get("name"), strip(kids(n)[1])
        elif n.get("kind") == "VarDecl" and kids(n):
            target, rhs = n.get("name"), strip(kids(n)[-1])
        if target and rhs and rhs.get("kind") == "CallExpr":
            name = (calls(rhs) or [None])[0]
            if name:
                out[target] = name
    return out


def is_adc_read(name: str, find_def, known: dict) -> bool:
    """The callee is DL_ADC_readResult or its definition (find_def(name) -> AST node or None) calls it."""
    if name == READ:
        return True
    if name not in known:
        callee = find_def(name)
        known[name] = bool(callee) and READ in calls(callee)
    return known[name]


def conversions(fn: dict, reads: dict, line_of) -> list[dict]:
    """Assignments `y = (raw - offset) * sf` / `y = raw * sf` (either operand order) whose raw is an ADC read local."""
    def raw_name(n):
        n = strip(n)
        return (n.get("referencedDecl") or {}).get("name") if n.get("kind") == "DeclRefExpr" else None

    out = []
    for n in walk(fn):
        if n.get("kind") != "BinaryOperator" or n.get("opcode") != "=" or len(kids(n)) != 2:
            continue
        rhs = strip(kids(n)[1])
        if rhs.get("kind") != "BinaryOperator" or rhs.get("opcode") != "*":
            continue
        for a, b in (kids(rhs), kids(rhs)[::-1]):
            a = strip(a)
            raw = offset = None
            if raw_name(a) in reads:
                raw = raw_name(a)
            elif a.get("kind") == "BinaryOperator" and a.get("opcode") == "-" and raw_name(kids(a)[0]) in reads:
                raw, offset = raw_name(kids(a)[0]), kids(a)[1]
            if raw:
                b_ = (n.get("range") or {}).get("begin") or {}
                at = line_of((b_.get("expansionLoc") or b_).get("offset"))
                out.append({"line": at, "lhs": kids(n)[0], "raw": raw, "callee": reads[raw], "offset": offset, "sf": b})
                break
    return out


def describe(fn: dict, text: str, line_of, find_def, get_writes) -> list[tuple[int, str]]:
    """[(line, sentence)] for each ADC conversion in fn; [] when there is none. get_writes() gives the build's Writes and is called only
    when a conversion is found (scanning the build takes about a minute)."""
    from c_unparse import Unparser
    locals_ = call_locals(fn)
    known: dict = {}
    found = [c for c in conversions(fn, locals_, line_of) if is_adc_read(c["callee"], find_def, known)] if locals_ else []
    if not found:
        return []
    render = Unparser(text.encode("utf-8", errors="surrogateescape"))
    src = lambda n: " ".join(render.text(n)[0].split())
    writes = get_writes()
    res = Resolver(writes)
    full = 2 ** BITS
    out, said = [], {}
    for c in found:
        lhs, sf_text = src(c["lhs"]), src(c["sf"])
        head = (f"ADC SCALE {fn.get('name')}() line {c['line']}: `{lhs} = " + (f"({c['raw']} - {src(c['offset'])})" if c["offset"] else c["raw"])
                + f" * {sf_text}`, {c['raw']} = {c['callee']}() (raw ADC RESULT count, {READ}).")
        key = key_of(c["sf"])
        if key not in said:
            trail: list = []
            sf = res.member(key, 0, trail) if key else res.value(c["sf"], 0, trail)
            chain = "".join(f"\n    {'  ' * d}{t}" for d, t in filter(None, trail))
            said[key] = (sf, chain)
            first = True
        else:
            first = False
        sf, chain = said[key]
        parts = [head]
        if first:
            parts.append(f"  Scale `{sf_text}` as this build writes it (followed to literals; float32 on the target, printed to 6 digits):{chain}")
        if sf is None:
            parts.append(f"  The scale is not one build constant, so no range is computed here.")
            out.append((c["line"], "\n".join(parts)))
            continue
        same = (key, key_of(c["offset"]) if c["offset"] is not None else None)
        if same in said:
            parts.append(f"  Scale, offset and range: as for line {said[same]} above.")
            out.append((c["line"], "\n".join(parts)))
            continue
        said[same] = c["line"]
        if c["offset"] is not None:
            okey = key_of(c["offset"])
            if first or okey not in said:
                otrail: list = []
                ov = res.member(okey, 0, otrail) if okey else res.value(c["offset"], 0, otrail)
                said[okey] = ov
                parts.append(f"  Offset `{src(c['offset'])}` is in counts (it is subtracted from the raw count). "
                             + (f"Build constant: {fmt(ov)}." if ov is not None else
                                "It is NOT a build constant: every write is listed below; a write computed while the code runs (e.g. from filtered "
                                "readings at zero current) is a measurement on the board, so its value is not in the code:")
                             + "".join(f"\n    {t}" for _, t in filter(None, otrail) if ov is None))
            lo, hi = 0, full - 1
            ex = full // 2
            parts.append(f"  Range: the converter gives raw {lo}..{hi} ({BITS} bits, {BITS_SOURCE}). One count = {fmt(sf)}; {full} counts span "
                         f"{fmt(abs(sf) * full)} peak-to-peak ({full}*|sf|), not +-{fmt(abs(sf) * full)}. Result = (raw - offset)*sf: raw {lo} -> "
                         f"-offset*sf, raw {hi} -> ({hi} - offset)*sf. Computed for offset {ex} counts (mid-scale, an illustration only): "
                         f"{fmt((lo - ex) * sf)} .. {fmt((hi - ex) * sf)}; for offset {full // 4}: {fmt((lo - full // 4) * sf)} .. "
                         f"{fmt((hi - full // 4) * sf)}. The two ends are +-{fmt(abs(sf) * full / 2)} only when the offset is at mid-scale.")
        else:
            parts.append(f"  Range: the converter gives raw 0..{full - 1} ({BITS} bits, {BITS_SOURCE}). No offset is subtracted, so the result "
                         f"runs from 0 to {fmt((full - 1) * sf)} (one count = {fmt(sf)}); it is 0 only at raw 0.")
        if sf < 0:
            parts.append("  The scale is negative: a larger raw count gives a smaller (more negative) result; the sign comes from the "
                         "scale factor written above, not from the converter.")
        parts.append(f"  Traced: direct assignments and struct initializers in {writes.files} compiled C files; whole-struct copies, pointer "
                     "aliases and memcpy are not followed.")
        out.append((c["line"], "\n".join(parts)))
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="adc_scale.py")
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("file"); p.add_argument("function")
    a = p.parse_args(argv)
    import c_facts, func_actions
    project = Path(a.project).expanduser().resolve()
    try:
        fn, defined_in, text = func_actions.definition(project, a.build, a.file, a.function)
    except Exception as e:
        print(f"adc_scale: {e}", file=sys.stderr)
        return 2
    rows = describe(fn, text, c_facts._make_offset_to_line(text), build_definition(project, a.build, a.file), lambda: build_writes(project, a.build))
    if not rows:
        print(f"adc_scale: {a.function}() has no `raw * sf` or `(raw - offset) * sf` assignment whose raw comes from {READ}; nothing is claimed")
        return 1
    for _, s in rows:
        print(s)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
