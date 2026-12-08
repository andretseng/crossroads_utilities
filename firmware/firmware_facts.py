#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""firmware_facts.py PROJECT [--build B] CITE [CITE ...] [--json]   (P1, spec_firmware_facts.md)

The facts of the cited source lines for one build, from the build's own compiler, in one view:
which lines the build compiles and their expanded text (preprocess.py), the function that holds them
and its if/else, ?: and assignment facts (c_facts.py), or for assembly what is assembled where
(asm_view.py). CITE = FILE:A or FILE:A-B, FILE relative to PROJECT or absolute.

Build rule (no model choice): --build B, else the one build that is built, up to date and not
foreign; otherwise exit 3 and ask the user. Exit 0 all facts given, 2 a tool error in a cite (the other
cites are still given), 3 ask the user. Standard library only; writes only under /tmp.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import facts_log  # noqa: E402
sys.path.insert(0, str(HERE.parent / "ledger"))
import ledger  # noqa: E402  (every item shown is also a fact of the run's ledger, when $LEDGER_DIR is set)
import platforms  # noqa: E402
import project_facts as PF  # noqa: E402
import c_facts  # noqa: E402

C_EXT = {".c", ".cc", ".cpp"}
H_EXT = {".h", ".hh", ".hpp"}
ASM_EXT = {".asm", ".s", ".sa"}            # compared lower-case, so ".S" is included
CACHE = Path(tempfile.gettempdir()) / "firmware_facts_cache"


def ask_user(lines):
    print("\n".join(lines))
    sys.exit(3)


# ---------- build ----------

def state(facts):
    if not facts["built"]:
        return "not built"
    if facts["foreign"]:
        return "built on another machine"
    if facts["stale"]:
        return "stale"
    return "up to date"


def choose_build(project, wanted):
    entries = PF.cproject_builds(project)
    if not entries:
        ask_user([f"ASK USER: no .cproject with builds in {project}"])
    installed = PF.inventory([PF.DEFAULT_ROOT])
    headers = PF.syscfg_headers(project)
    names = [e["name"] for e in entries]
    if wanted and wanted not in names:
        ask_user([f"ASK USER: no build {wanted!r}; builds: {', '.join(names)}"])
    allf = {e["name"]: PF.build_facts(project, e, headers, installed, platform.system())
            for e in entries if not wanted or e["name"] == wanted}
    # An existing build is used even when stale; only an empty (never built) or foreign build stops (user 2026-11-24).
    if wanted:
        facts, why = allf[wanted], "given with --build"
    else:
        usable = [n for n, f in allf.items() if state(f) in ("up to date", "stale")]
        fresh = [n for n in usable if state(allf[n]) == "up to date"]
        if len(fresh) == 1:
            facts, why = allf[fresh[0]], "the only up-to-date build"
        elif len(usable) == 1:
            facts, why = allf[usable[0]], "the only built build"
        else:
            ask_user([f"- {n}: {state(f)}" for n, f in allf.items()]
                     + [f"ASK USER: which build? {len(usable)} builds are built; pass --build"])
    if state(facts) in ("not built", "built on another machine"):
        ask_user([f"ASK USER: build {facts['name']} in CCS ({state(facts)}), then run firmware_facts again"])
    if facts["stale"]:
        why += "; stale: " + facts["stale"][0]
    return facts, why


# ---------- helpers ----------

def tool(name, *args):
    proc = subprocess.run([sys.executable, str(HERE / name), *map(str, args)], capture_output=True, text=True, timeout=900)
    data = None
    if proc.stdout.strip().startswith("{"):
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            pass
    return proc.returncode, data, (proc.stderr.strip() or proc.stdout.strip())[-600:]


def parse_cite(text):
    m = re.fullmatch(r"(.+?):(\d+)(?:-(\d+))?", text)
    if not m:
        return None
    a = int(m.group(2))
    return m.group(1), a, int(m.group(3) or a)


def compiled_sources(project, facts):
    """The sources the build compiles: CCS lists them in <build>/**/subdir_vars.mk, relative to the build folder
    (the compile recipes in subdir_rules.mk are pattern rules such as ../src/%.c, so they cannot say it)."""
    build_dir = project / facts["name"]
    out = set()
    for mk in build_dir.rglob("subdir_vars.mk"):
        for tok in re.findall(r'"?([^\s"\\]+\.(?:c|cc|cpp|asm|s|S|sa))"?', mk.read_text(errors="replace")):
            out.add((build_dir / tok).resolve())
    return out


def includers(project, facts, header):
    """The build's sources that include `header`, from the dependency files the compiler wrote (<build>/**/*.d)."""
    build_dir = project / facts["name"]
    out = []
    for d in sorted(build_dir.rglob("*.d")):
        toks = [x for x in d.read_text(errors="replace").replace("\\\n", " ").split() if not x.endswith(":") and x != "#"]
        paths = [(build_dir / x).resolve() for x in toks if x != "FIXED"]
        src = next((x for x in paths if x.suffix.lower() in C_EXT), None)
        if src and header in paths and src not in out:
            out.append(src)
    return out


# ---------- function ranges from the compiler's text AST (clang family) ----------

LOC = re.compile(r"(<built-in>|<scratch space>|<command line>|(?<![\w/.-])(?!line:|col:)[^:<>,\s'\"]+):(\d+):\d+|line:(\d+):\d+|col:\d+")
NAME = re.compile(r">\s+\S+\s+(?:(?:used|referenced|implicit|invalid|constexpr)\s+)*(\w+)\s+'")


def _ast_path(raw_file, build_dir):
    return (Path(raw_file) if Path(raw_file).is_absolute() else build_dir / raw_file).resolve()


def ast_functions(compiler, flags, build_dir, source, defined_in=None):
    """[(name, first, last)] of the functions DEFINED in `defined_in` (default `source`), from `-Xclang -ast-dump` (streamed)."""
    target = (defined_in or source).resolve()
    key = hashlib.sha1(json.dumps([compiler, flags, str(source), source.stat().st_mtime_ns, str(target), target.stat().st_mtime_ns]).encode()).hexdigest()
    cached = CACHE / f"{key}.json"
    if cached.is_file():
        return [tuple(x) for x in json.loads(cached.read_text())]
    ast_compiler, ast_flags, _backend = platforms.ast_compiler(compiler, flags)
    proc = subprocess.Popen([ast_compiler, *ast_flags, "-fsyntax-only", "-fno-color-diagnostics", "-Xclang", "-ast-dump", str(source)],
                            cwd=build_dir, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace")
    cur_file, cur_line, out, pending = None, None, [], None
    for line in proc.stdout:
        top = line.startswith(("|-FunctionDecl", "`-FunctionDecl"))
        if pending is not None and line[:1] in " |" and line[2:].startswith(("|-CompoundStmt", "`-CompoundStmt")):
            out.append(pending)                                   # a body: this is a definition
            pending = None
        elif pending is not None and line.startswith(("|-", "`-")):
            pending = None                                        # next top-level decl: it was a prototype
        begin = end = end_file = None
        for i, m in enumerate(LOC.finditer(line)):
            if m.group(1):
                cur_file, cur_line = m.group(1), int(m.group(2))
            elif m.group(3):
                cur_line = int(m.group(3))
            if top and i == 0:
                begin = (cur_file, cur_line)
            elif top and i == 1:
                end, end_file = cur_line, cur_file
        if top and begin and begin[0] and not begin[0].startswith("<") and _ast_path(begin[0], build_dir) == target:
            n = NAME.search(line)
            if n:
                last = end if (end is not None and end_file == begin[0] and end >= begin[1]) else begin[1]
                pending = (n.group(1), begin[1], last)
    proc.wait()
    if proc.returncode:
        raise RuntimeError(f"AST dump failed (exit {proc.returncode})")
    CACHE.mkdir(exist_ok=True)
    cached.write_text(json.dumps(out))
    return out


# ---------- per cite ----------

def norm(s):
    return re.sub(r"\s+", "", s or "")


def lines_of(project, build, rel, a, b, src_lines, via=None):
    """Rows with the code and its comment apart: a comment is what the author says, not evidence, so the
    code column never shows it (2026-11-24: a model took "Half-bit time" from a comment as the timer's rate)."""
    code, data, err = tool("preprocess.py", project, "--build", build, rel, "--lines", f"{a}-{b}", "--json",
                           *(["--via", via] if via else []))
    if code or not data:
        raise RuntimeError(f"preprocess.py exit {code}: {err}")
    split = facts_log.split_comments(src_lines)
    rows = []
    for r in data["lines"]:
        c, comment = split[r["line"] - 1]
        exp = facts_log.split_comments([r["expanded"]])[0][0] if r.get("expanded") else None
        rows.append({"line": r["line"], "compiled": r["compiled"], "code": c.strip(), "comment": comment,
                     "expanded": exp.strip() if exp else None})
    return rows


CONST_EXPR_KINDS = {"BinaryOperator", "UnaryOperator", "ConditionalOperator", "CStyleCastExpr",
                    "CXXStaticCastExpr", "CXXFunctionalCastExpr", "UnaryExprOrTypeTraitExpr"}


def constant_folds(project, build, rel, source_path, lines, function_names, compiler, flags):
    """Evaluate maximal compiler-AST constant expression nodes on cited lines with c_eval."""
    if not function_names:
        return
    build_dir=project/build
    source_text=source_path.read_text(encoding="utf-8",errors="replace")
    wanted_lines={r["line"] for r in lines if r.get("compiled")}
    walker=c_facts._LineWalker(c_facts._make_offset_to_line(source_text))
    candidates=[]; expression_roots=[]
    for name in function_names:
        ast_text=c_facts.run_ast_dump(compiler,flags,str(source_path),name,build_dir)
        decls=c_facts._parse_concatenated_json(ast_text)
        fn=next((d for d in decls if d.get("kind")=="FunctionDecl" and d.get("name")==name and
                 any(n.get("kind")=="CompoundStmt" for n in _walk_ast(d))),None)
        if not fn: continue
        for node in _walk_ast(fn):
            kind=node.get("kind")
            inner=node.get("inner") or []
            root=None
            if kind in ("BinaryOperator","CompoundAssignOperator") and node.get("opcode") in {"=","+=","-=","|=","&=","^=","<<=",">>=","*=","/=","%="} and len(inner)>1:
                root=inner[1]
            elif kind in ("IfStmt","WhileStmt","DoStmt","SwitchStmt") and inner:
                root=inner[0]
            elif kind=="ReturnStmt" and inner:
                root=inner[0]
            elif kind=="VarDecl" and inner and node.get("init"):
                root=inner[-1]
            if root is not None and c_facts._node_line(root,walker) in wanted_lines:
                ra,rb=c_facts._node_offset(root); rt=c_facts._source_text(root,source_text)
                if ra is not None and rb is not None and rt: expression_roots.append((c_facts._node_line(root,walker),ra,rb,rt.strip()))
            if kind not in CONST_EXPR_KINDS and not (kind=="DeclRefExpr" and
                    (node.get("referencedDecl") or {}).get("kind")=="EnumConstantDecl"):
                continue
            line=c_facts._node_line(node,walker)
            if line not in wanted_lines: continue
            # A bare integer token has no operation to fold; compiler AST wrappers around it do
            # not change that. Casts remain candidates because their target type can affect value.
            bare=node
            while bare.get("kind") in ("ParenExpr","ImplicitCastExpr") and bare.get("inner"):
                bare=bare["inner"][0]
            if bare.get("kind")=="IntegerLiteral": continue
            start,end=c_facts._node_offset(node)
            expr=c_facts._source_text(node,source_text)
            if start is None or end is None or not expr: continue
            candidates.append((line,start,end,expr.strip()))
    # Ask c_eval about candidate AST expressions, then retain maximal successful spans. A
    # variable-dependent parent can fail while a constant subexpression within it can still fold.
    evaluated=[]
    import c_eval
    ev=c_eval.Evaluator(project,build)                       # in-process `c_eval.py --at` (see c_eval.Evaluator)
    def evaluate(line,expr):
        return ev.value(rel,source_path,line,expr)
    blocked=[]
    for line,start,end,expr in sorted(set(expression_roots)):
        if evaluate(line,expr) is None: blocked.append((line,start,end))
    for line,start,end,expr in sorted(set(candidates)):
        if any(bl==line and a<=start and end<=b and (start,end)!=(a,b) for bl,a,b in blocked): continue
        value=evaluate(line,expr)
        if value is not None: evaluated.append((line,start,end,expr,value))
    maximal=[]
    for item in evaluated:
        line,start,end,expr,value=item
        if any(other[0]==line and other[1]<=start and other[2]>=end and
               (other[1],other[2])!=(start,end) for other in evaluated):
            continue
        if not any(x[0]==line and x[1]==start and x[2]==end for x in maximal): maximal.append(item)
    by_line={}
    for line,start,end,expr,value in sorted(maximal,key=lambda x:(x[0],x[1],x[2])):
        by_line.setdefault(line,[]).append({"expression":expr,"value_int":value,
                                            "hex":f"0x{value & ((1<<64)-1):X}" if isinstance(value,int) else "floating"})
    for row in lines:
        if row.get("compiled") and row["line"] in by_line:
            row["constant_values"]=by_line[row["line"]]


def _walk_ast(node):
    if isinstance(node,dict):
        yield node
        for child in node.get("inner",[]) or []: yield from _walk_ast(child)


def cite_facts(project, facts, family, compiler, flags, text):
    out = {"cite": text, "kind": None, "lines": [], "functions": [], "note": "", "error": ""}
    parsed = parse_cite(re.sub(r"^(?:FILE|CITE):", "", text))
    if not parsed:
        out["error"] = "not FILE:A or FILE:A-B"
        return out
    rel, a, b = parsed
    from linked_resources import resolve_in_project
    path = resolve_in_project(project, rel)
    if path is None or not path.is_file():
        from linked_resources import same_name_candidates
        cands, more = same_name_candidates(project, rel)
        out["error"] = f"no such file {rel}" + (f"; files with the same name in the project (candidates only, not checked against your cite): {', '.join(cands)}{' ...' if more else ''}" if cands else "")
        return out
    src = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if 1 <= a <= len(src) < b:                                # asked past the end: the lines that exist, and say so
        out["note"] = f"the file has {len(src)} lines: showing {a}-{len(src)}"
        b = len(src)
    if not 1 <= a <= b <= len(src):
        out["error"] = f"line range {a}-{b} is outside the file ({len(src)} lines)"
        return out
    ext = path.suffix.lower()
    build = facts["name"]
    try:
        if ext in ASM_EXT:
            out["kind"] = "assembly"
            code, data, err = tool("asm_view.py", project, "--build", build, rel, "--lines", f"{a}-{b}", "--json")
            if code or not data:
                raise RuntimeError(f"asm_view.py exit {code}: {err}")
            out["level"] = data.get("level")
            out["symbols"] = data.get("symbols", [])
            out["lines"] = data["lines"]
        elif ext in H_EXT:
            out["kind"] = "header"
            inc = includers(project, facts, path)
            if inc:
                out["via"] = str(inc[0])
                out["note"] = (f"header lines as compiled in {inc[0].relative_to(project) if inc[0].is_relative_to(project) else inc[0]}"
                               + (f"; also included by {len(inc) - 1} other source(s), which can differ: "
                                  + ", ".join(x.name for x in inc[1:6]) if len(inc) > 1 else ""))
            else:
                out["note"] = "no source of this build includes this header (per the build's .d files); preprocessed alone with the build's flags"
            out["lines"] = lines_of(project, build, rel, a, b, src, str(inc[0]) if inc else None)
            # 2026-12-07 run §48: a foc.h range inside a static inline function printed no function name; the model
            # invented `FOC_runCurrentPI`. Name the enclosing header functions from the including source's AST.
            if inc and family in ("clang", "gnu"):
                for name, first, last in ast_functions(compiler, flags, project / build, inc[0], defined_in=path):
                    if not (last < a or first > b):
                        out["functions"].append({"name": name, "first_line": first, "last_line": last,   # name and range only: no if/?: facts for headers
                                                 "ifs": [], "conditionals": [], "assignments": [], "increments": []})
        elif ext in C_EXT:
            out["kind"] = "c"
            if path not in compiled_sources(project, facts):
                raise RuntimeError(f"build {build} does not compile {rel} (no compile recipe for it)")
            out["lines"] = lines_of(project, build, rel, a, b, src)
            if family not in ("clang", "gnu"):
                out["note"] = f"AST facts not available for the {family} compiler family: no function range or if/?: facts"
                return out
            build_dir = project / build
            for name, first, last in ast_functions(compiler, flags, build_dir, path):
                if last < a or first > b:
                    continue
                code, data, err = tool("c_facts.py", project, "--build", build, rel, "--function", name, "--json")
                if code or not data:
                    raise RuntimeError(f"c_facts.py {name} exit {code}: {err}")
                fn = {"name": name, "first_line": first, "last_line": last}
                for k in ("ifs", "conditionals", "assignments", "increments"):
                    fn[k] = [x for x in data.get(k, []) if a <= x.get("line", 0) <= b]
                out["functions"].append(fn)
            constant_folds(project,build,rel,path,out["lines"],
                           [f["name"] for f in out["functions"]],compiler,flags)
            if not out["functions"]:
                out["note"] = "the lines are outside every function this build compiles (file scope, or a function in a branch the build drops)"
        else:
            out["error"] = f"no facts for {ext or 'this'} files"
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        out["error"] = str(e)
    return out


# ---------- text view ----------

def to_ledger(project, build, argv, cites):
    """Write each item of the view as a ledger fact and keep its id on the item (key "fact"). No ledger: nothing."""
    if ledger.folder() is None:
        return
    me = str(Path(__file__).resolve())
    for c in cites:
        parsed = parse_cite(c["cite"]) if not c.get("error") else None
        if not parsed:
            continue
        from linked_resources import resolve_in_project
        resolved = resolve_in_project(project, parsed[0])
        path = str(resolved or (project / parsed[0]).resolve())
        fns = c.get("functions", [])

        def name_at(line, code=""):
            m = re.match(r"\s*#\s*define\s+(\w+)", code or "")
            if m:
                return m.group(1)
            f = next((f for f in fns if f["first_line"] <= line <= f["last_line"]), None)
            return f"{f['name']}()" if f else ""

        def put(item, kind, first, last, subject, value, text=""):
            item["fact"] = ledger.record_fact("firmware_facts", argv, kind, path, first, last, subject, value, text=text,
                                              name=name_at(first, text), build=build, tool_path=me)
        for f in fns:
            item_f = f
            item_f["fact"] = ledger.record_fact("firmware_facts", argv, "function", path, f["first_line"], f["last_line"],
                                                f["name"], f"lines {f['first_line']}-{f['last_line']}", name=f"{f['name']}()",
                                                build=build, tool_path=me)
        for r in c.get("lines", []):
            if c.get("kind") == "assembly":
                put(r, "line", r["line"], r["line"], r.get("text", ""), "assembled" if r.get("assembled") else "not assembled",
                    text=r.get("text", ""))
            elif r.get("code"):
                state = {True: "compiled", False: "NOT compiled", None: "directive"}[r["compiled"]]
                val = r["expanded"] if (r["compiled"] and r.get("expanded")) else r["code"]
                if r["compiled"] and r.get("constant_values"):       # v2r25-27: models wrote CLK_CNT(38400) - 1 and never 832: the number belongs to the fact they cite
                    val += "  => " + ", ".join(str(x["value_int"]) for x in r["constant_values"])
                put(r, "line", r["line"], r["line"], r["code"], val, text=f"{state}: {r['code']}")
                for fold in r.get("constant_values",[]):
                    ledger.record_fact("firmware_facts",argv,"value",path,r["line"],r["line"],
                        f"{r['code']} expression {fold['expression']}",fold["value_int"],
                        text=f"{fold['expression']} => {fold['hex']} ({fold['value_int']})",
                        name=name_at(r["line"],r["code"]),build=build,tool_path=me)
        for f in fns:
            for x in f["ifs"]:
                v = f"then {x['then'][0]}-{x['then'][1]}" + (f", else {x['else'][0]}-{x['else'][1]}" if x.get("else") else "")
                put(x, "branch", x["line"], x["line"], f"if {x['condition']}", v)
            for x in f["conditionals"]:
                # the subject is the target the conditional is assigned to, else the conditional itself: a None subject made two conditionals on one line one fact identity
                # (DShot v2r3 2026-11-25: FACT CONFLICT + REPLAY mismatch on `if (++n < (a == 2 ? 1 : a == 1 ? 8 : N))`)
                put(x, "value", x["line"], x["line"], x["target"] or f"{x['condition']} ? {x['then']} : {x['else']}",
                    f"{x['condition']} ? {x['then']} ({x.get('then_value')}) : {x['else']} ({x.get('else_value')})")
            for x in f["assignments"]:
                path_s = " > ".join(f"if {s['if_line']} {s['arm']}" for s in x.get("path", [])) or "always"
                put(x, "branch", x["line"], x["line"], x["var"], f"{x['op']} {x['value']}"
                    + (f" (= {x['value_int']})" if x.get("value_int") is not None else "") + f" under {path_s}")
            for x in f["increments"]:
                put(x, "value", x["line"], x["line"], x.get("var", ""),
                    f"{x.get('op')} {'postfix' if x.get('postfix') else 'prefix'}"
                    + (f", inside the condition of line {x['in_condition_of']}" if x.get("in_condition_of") else ""))


def _fid(item):
    return f"[{item['fact']}] " if item.get("fact") else ""


def render(project, facts, why, family, compiler, cites):
    o = [f"# firmware facts: {project.name}, build {facts['name']} ({why})",
         f"compiler: {compiler} (family {family}; backend {platforms.ast_compiler(compiler, PF.compile_command(project, facts['name'])[1])[2] if family == 'gnu' else family}). Values below come from this compiler; comments are claims.", ""]
    for c in cites:
        o.append(f"## {c['cite']}")
        if c["error"]:
            o.append(f"ERROR: {c['error']}")
            o.append("")
            continue
        for f in c["functions"]:
            o.append(f"{_fid(f)}function {f['name']} lines {f['first_line']}-{f['last_line']}")
        if c["note"]:
            o.append(f"note: {c['note']}")
        if c["kind"] == "assembly":
            o.append(f"assembly ({c.get('level')}); symbols: " + (", ".join(f"{s['name']}={s['value']} (line {s['line']})" for s in c.get("symbols", [])) or "none"))
            for r in c["lines"]:
                where = f"{r.get('section')} @{r.get('address')}" if r.get("assembled") else "-"
                o.append(f"{_fid(r)}{r['line']}  {'yes' if r.get('assembled') else 'no '}  {where}  {r.get('text', '')}")
        else:
            # run 32 (2026-12-03): `   => expanded` on the code row was copied into the answer's C blocks, so the row carries the source text
            # only and the compiler's view goes on its own indented rows below it.
            o.append("line  compiled  code as written, comments removed; indented `expanded:` / `value:` rows are the compiler's view of the line above, not source text")
            for r in c["lines"]:
                if not r["code"] and r["comment"]:
                    continue                                         # a comment-only line: listed under Claims
                flag = {True: "yes", False: "NO", None: "?"}[r["compiled"]]
                o.append(f"{_fid(r)}{r['line']}  {flag}  {r['code']}")
                if r["compiled"] and r["expanded"] and norm(r["expanded"]) != norm(r["code"]):
                    o.append(f"      expanded: {r['expanded']}")
                for fold in r.get("constant_values",[]):
                    o.append(f"      value: {fold['expression']} = {fold['hex']} ({fold['value_int']})")
            writes = [r["line"] for r in c["lines"] if r["compiled"] and r["expanded"] and re.search(r"\w->[\w.\[\]\s^+*-]*\s[|&^]?=[^=]", r["expanded"])]
            if writes:                                           # v2r20: Ornith never asked what a field value means; the command is right here
                o.append(f"register writes on lines {', '.join(map(str, writes[:12]))}: what each field means (document facts) -> "
                         f"write_meaning.py {project} --build {facts['name']} {c['cite'].split(':')[0]}:{writes[0]}-{writes[-1]}")
            tw = [r for r in c["lines"] if r["compiled"] and r["expanded"] and re.search(r"COUNTERREGS\)?\s*\.\s*(?:LOAD|CC_\d+)|\bCC_\d+\s*\[", r["expanded"])]
            if tw:                                               # v2r23-26: every model wrote "a compare every half bit"; timer_events.py computes the events per period, and no model ran it
                fn = next((f["name"] for f in c["functions"] if f["first_line"] <= tw[0]["line"] <= f["last_line"]), "FUNCTION")
                inst = (re.search(r"\b(TIM\w+?)\s*->", tw[0]["expanded"]) or [None, "TIMGn"])[1]
                o.append(f"timer LOAD/compare writes on lines {', '.join(str(r['line']) for r in tw[:8])}: how often each compare fires and at which tick (once per period or not) -> "
                         f"timer_events.py {project} --build {facts['name']} --source {c['cite'].split(':')[0]} --function {fn} --instance {inst} --clock <MCLK Hz from syscfg_run>")
        for f in c["functions"]:
            for x in f["ifs"]:
                t = f"{_fid(x)}if {x['line']} `{x['condition']}`: then {x['then'][0]}-{x['then'][1]}"
                if x.get("else"):
                    t += f", else {x['else'][0]}-{x['else'][1]}"
                if x.get("else_if_line"):
                    t += f" (else-if at {x['else_if_line']})"
                if x.get("parent_if_line"):
                    t += f"; it is the else-if of {x['parent_if_line']}"
                o.append(t)
            for x in f["conditionals"]:
                tv = f" ({x['then_value']})" if x.get("then_value") is not None else ""
                ev = f" ({x['else_value']})" if x.get("else_value") is not None else ""
                o.append(f"{_fid(x)}?: {x['line']} {x['target']} = {x['condition']} ? {x['then']}{tv} : {x['else']}{ev}")
            for x in f["assignments"]:
                path = " > ".join(f"if {s['if_line']} {s['arm']}" for s in x.get("path", [])) or "always"
                val = f" = {x['value_int']}" if x.get("value_int") is not None and str(x["value_int"]) != x["value"] else ""
                o.append(f"{_fid(x)}set {x['line']} {x['var']} {x['op']} {x['value']}{val}   under: {path}")
            for x in f["increments"]:
                o.append(_fid(x) + "inc " + ", ".join(f"{k}={v}" for k, v in x.items() if k != "fact"))
        # comments are not printed unless a human asks (--show-comments): v2r13 2026-11-24: a stale `// IO_TIMER (PA27)` in the Claims list
        # beat the compiled PA26. No comment is a fact, and a model that never sees it cannot lean on it.
        claims = [r for r in c["lines"] if r.get("comment")] if SHOW_COMMENTS else []
        if claims:
            o.append("Claims (comments: what the author says, NOT evidence; check each against the code above):")
            o += [f"  {r['line']}: {r['comment']}" for r in claims]
        o.append("")
    return "\n".join(o)


SHOW_COMMENTS = False


# ---------- sizes of declared arrays (DShot v2r51 2026-11-27: "uint16_t buf[23]" was answered as "23 bytes") ----------

DECL = re.compile(r"^\s*(?:(?:static|volatile|const|extern)\s+)*(?:unsigned\s+|signed\s+)?(?:char|short|int|long|bool|float|double|\w+_t)\b[^;()]*\[")
MAX_ARRAYS = 8


def declared_arrays(code: str) -> list[str]:
    """The names of the arrays a one-line declaration declares ('uint16_t a, buf[32], t[3] = {..}' -> buf, t)."""
    if not DECL.match(code):
        return []
    head = re.sub(r"\{[^{}]*\}?", "", code)                  # names inside an initialiser are not declarations
    return [m.group(1) for m in re.finditer(r"([A-Za-z_]\w*)\s*\[", head)]


def array_sizes(project, build, argv, cites) -> list[str]:
    """One line (and fact) per file-scope array declared on a shown compiled line: elements, bytes per element, bytes in all, from the compiler."""
    out = []
    for c in cites:
        if c.get("error") or c.get("kind") != "c":
            continue
        rel = parse_cite(re.sub(r"^(?:FILE|CITE):", "", c["cite"]))[0]
        names: dict[str, int] = {}
        for r in c.get("lines", []):
            inside = any(f["first_line"] <= r["line"] <= f["last_line"] for f in c.get("functions", []))
            if r.get("compiled") is not False and not inside:
                for n in declared_arrays(r.get("code") or ""):
                    names.setdefault(n, r["line"])
        picked = list(names)[:MAX_ARRAYS]
        if not picked:
            continue
        exprs = [e for n in picked for e in (f"sizeof({n})", f"sizeof({n}[0])")]
        env = {k: v for k, v in os.environ.items() if k != "LEDGER_DIR"}
        p = subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "c_eval.py"), str(project), "--build", build, "--source", rel, *exprs, "--json"],
                           capture_output=True, text=True, timeout=300, env=env)
        try:
            got = {x["expr"]: x["value"] for x in json.loads(p.stdout)["results"]}
        except (ValueError, KeyError):
            continue
        from linked_resources import resolve_in_project
        path = str(resolve_in_project(project, rel) or rel)
        for n in picked:
            total, each = got.get(f"sizeof({n})"), got.get(f"sizeof({n}[0])")
            if not total or not each:
                continue
            text = f"{n}: {total // each} elements of {each} bytes = {total} bytes (sizeof, by the build compiler)"
            fid = None
            if ledger.folder() is not None:
                fid = ledger.record_fact("firmware_facts", argv, "value", path, names[n], names[n], f"{n} size", text, text=text, name=n, build=build,
                                         tool_path=str(Path(__file__).resolve()))
            out.append(f"{'[' + fid + '] ' if fid else ''}{text}")
    return out


def show_equations(ids):
    """The program's equations for the lines just read (formula_view.card); silent for a long range, a replay, or when it cannot read the build."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ledger"))
    import ledger
    folder = ledger.folder()
    ids = {i for i in ids if i}
    if folder is None or not ids or len(ids) > 80 or "ledger_replay_" in str(folder):
        return
    try:
        import formula_view
        text = formula_view.card(folder, ids)
    except (Exception, SystemExit):                      # an extra: the lines above are already printed
        return
    if text:
        print(text)


def _context_groups_for(project: Path, build: str, facts: dict, path: Path, rel: str, first: int, last: int) -> list[dict]:
    """Complete enclosing function texts for `path:first-last` when determinable from the build's AST; else the raw slice."""
    src_lines = path.read_text(errors="replace").splitlines()
    fallback = [{"code": "\n".join(src_lines[first - 1:last]), "where": "in the requested lines", "expanded": None}]
    ext = path.suffix.lower()
    if ext not in C_EXT | H_EXT:
        return fallback
    try:
        resolved = path.resolve()
        if ext in C_EXT:
            if resolved not in compiled_sources(project, facts):
                return fallback
            tu, tu_rel = resolved, rel
        else:
            inc = includers(project, facts, resolved)
            if not inc:
                return fallback
            tu = inc[0]
            tu_rel = str(tu.relative_to(project)) if tu.is_relative_to(project) else tu.name
        comp, flags = PF.compile_command(project, build, source=tu_rel)
        family = platforms.for_compiler(comp)["family_kind"]
        if family not in ("clang", "gnu"):
            return fallback
        funcs = [fn for fn in ast_functions(comp, flags, project / build, tu, defined_in=resolved)
                 if fn[1] <= last and fn[2] >= first]
    except (KeyError, RuntimeError, OSError, subprocess.SubprocessError):
        return fallback
    if not funcs:
        return fallback
    # a range that catches only `return; }` of the function before it asked for no statement of that function;
    # similarly, when multiple functions overlap, drop a partial neighbor whose overlap has no compare write.
    blank = re.sub(r"//[^\n]*|/\*.*?\*/", lambda m: "\n" * m.group().count("\n"), "\n".join(src_lines), flags=re.S).split("\n")
    asked = [fn for fn in funcs if re.sub(r"\breturn\s*;|[{}\s]", "", "".join(blank[max(first, fn[1]) - 1:min(last, fn[2])]))]
    funcs = asked or funcs
    if len(funcs) > 1:
        try:
            pwm = _pwm_adapter(project)
        except Exception:
            pwm = None
        with_cmp = [fn for fn in funcs if (min(last, fn[2]) - max(first, fn[1]) + 1 > (fn[2] - fn[1]) // 2)
                    or (pwm and pwm.CALL_NAME.search("\n".join(blank[max(first, fn[1]) - 1:min(last, fn[2])])))]
        funcs = with_cmp or funcs
    out = []
    for name, fn_a, fn_b in funcs:
        outside = fn_a < first or fn_b > last
        out.append({
            "function": name, "path": str(resolved),
            "code": "\n".join(src_lines[fn_a - 1:fn_b]),
            "where": f"in {name}() ({rel}:{fn_a}-{fn_b})" if outside else "in the requested lines",
            "expanded": f"{rel}:{first}-{last} -> {name}() ({rel}:{fn_a}-{fn_b})" if outside else None,
        })
    return out


def _pwm_adapter(project):
    """The PWM IP adapter of this project (utilities/periph/detect.py), None when it has no PWM IP; raises periph Unsupported otherwise."""
    sys.path.insert(0, str(HERE.parent / "periph"))
    import detect
    return detect.adapter(Path(project), "pwm")


def hardware_context(project, build, requests, facts=None) -> list[str]:
    """The PWM IP adapter's compare block for the requested source lines (expanded to enclosing functions when AST bounds exist); an extra, so a failure says so and never hides the lines."""
    from linked_resources import resolve_in_project
    facts = facts or {"name": build}
    groups, seen = [], {}
    for text in requests:
        parsed = parse_cite(text)
        if not parsed:
            continue
        rel, first, last = parsed[0], int(parsed[1]), int(parsed[2] or parsed[1])
        path = resolve_in_project(project, rel) or (Path(rel) if os.path.isabs(rel) else project / rel)
        if not path.is_file():
            continue
        for g in _context_groups_for(project, build, facts, path, rel, first, last):
            key = (str(path.resolve()), g["code"])
            if key not in seen:
                seen[key] = g
                groups.append(g)
            elif g["expanded"] is None:
                seen[key]["where"] = g["where"]
                seen[key]["expanded"] = None
    if not groups:
        return []
    try:
        pwm = _pwm_adapter(project)
        return pwm.block(project, build, groups) if pwm else []
    except (Exception, SystemExit) as e:
        return [f"HARDWARE CONTEXT not established ({str(e)[:120]}): do not state a compare-to-output relation from these lines"]


def source_relations(project, build, argv, requests) -> list[str]:
    """relations.py's sentences for the requested C lines, recorded as facts."""
    out = []
    for text in requests:
        parsed = parse_cite(text)
        if not parsed:
            continue
        rel, first, last = parsed[0], int(parsed[1]), int(parsed[2] if len(parsed) > 2 and parsed[2] else parsed[1])
        path = Path(rel) if os.path.isabs(rel) else project / rel
        if not path.is_file() or path.suffix not in (".c", ".h"):
            continue
        try:
            import relations
            found = relations.block(project, build, path, first, last)
        except (Exception, SystemExit) as e:
            out.append(f"SOURCE RELATION not established ({str(e)[:120]})")
            continue
        for at, sentence in found:
            fid = ledger.record_fact("firmware_facts", argv, "derived", str(path), at, at, "source relation", sentence,
                                     text=sentence, build=build, tool_path=str(Path(__file__).resolve()))
            out.append((f"[{fid}] " if fid else "") + sentence)
    return out


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    global SHOW_COMMENTS
    as_json = "--json" in args
    SHOW_COMMENTS = "--show-comments" in args          # for a human reader only; the skills never use it
    args = [x for x in args if x not in ("--json", "--show-comments")]
    build = None
    if "--build" in args:
        i = args.index("--build")
        build = args[i + 1] if i + 1 < len(args) else None
        del args[i:i + 2]
    if len(args) < 2 or args[0].startswith("-"):
        print(__doc__.splitlines()[0], file=sys.stderr)
        return 3
    project = Path(args[0]).expanduser().resolve()
    facts, why = choose_build(project, build)
    rel0 = next((parse_cite(c)[0] for c in args[1:] if parse_cite(c)), None)
    compiler, flags = PF.compile_command(project, facts["name"], source=rel0)
    try:
        family = platforms.for_compiler(compiler)["family_kind"]
    except KeyError:
        family = "unknown"
    cites = []
    for text in args[1:]:
        c_comp, c_flags = PF.compile_command(project, facts["name"], source=(parse_cite(text) or [None])[0])
        cites.append(cite_facts(project, facts, family, c_comp or compiler, c_flags or flags, text))
    ast_backend = platforms.ast_compiler(compiler, flags)[2] if family == "gnu" else family
    data = {"project": str(project), "build": {"name": facts["name"], "why": why, "compiler": compiler, "family": family, "backend": ast_backend},
            "cites": cites}
    run_argv = list(sys.argv[1:] if argv is None else argv)
    to_ledger(project, f"{facts['name']} ({compiler})", [x for x in run_argv if x != "--json"], cites)
    facts_log.record("firmware_facts", run_argv, data)
    sizes = array_sizes(project, facts["name"], [x for x in run_argv if x != "--json"], cites)
    context = hardware_context(project, facts["name"], args[1:], facts=facts)
    if context:
        ctx_path = next((str(Path(parse_cite(c)[0]) if os.path.isabs(parse_cite(c)[0]) else project / parse_cite(c)[0])
                         for c in args[1:] if parse_cite(c)), str(project))
        ctx_text = "\n".join(context)
        fid = ledger.record_fact("firmware_facts", [x for x in run_argv if x != "--json"], "derived", ctx_path, 0, 0,
                                 "hardware context", ctx_text, text=ctx_text, build=facts["name"],
                                 tool_path=str(Path(__file__).resolve()))
        if fid:
            context[0] = f"[{fid}] {context[0]}"
        data["hardware_context"] = context
    found = source_relations(project, facts["name"], [x for x in run_argv if x != "--json"], args[1:])
    if found:
        data["source_relations"] = found
    if as_json:
        print(json.dumps(data, indent=1))
    else:
        for line in context + found:
            print(line)
        print(render(project, facts, why, family, compiler, cites))
        for line in sizes:
            print(line)
        show_equations([f.get("fact") for c in cites for f in c.get("lines", [])])
    return 2 if any(c["error"] for c in cites) else 0


if __name__ == "__main__":
    raise SystemExit(main())
