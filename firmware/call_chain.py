#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Follow compiler-AST calls across translation units in one CCS build."""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import c_facts, config_calls, project_facts

def walk(n):
    if isinstance(n,dict):
        yield n
        for c in n.get("inner",[]) or []: yield from walk(c)

def defs_in(ast, name):
    return [n for n in ast if n.get("kind")=="FunctionDecl" and n.get("name")==name and
            any(x.get("kind")=="CompoundStmt" for x in walk(n))]

def build_sources(entry,builddir):
    """Entry point and translation units named by this build's compiler dependency files."""
    paths={Path(entry).resolve()}
    for dep in builddir.rglob("*.d"):
        try:
            content=dep.read_text(errors="replace").replace("\\\n"," ")
            first=next((row for row in content.splitlines() if ":" in row and not row.lstrip().startswith("#")),"")
        except OSError: continue
        if ":" not in first: continue
        _,rest=first.split(":",1)
        for token in rest.split():
            candidate=Path(token)
            if candidate.suffix==".c":
                candidate=candidate if candidate.is_absolute() else builddir/candidate
                if candidate.is_file(): paths.add(candidate.resolve())
    return sorted(paths)

def find_fn(project, builddir, compiler, flags, name, candidates):
    for path in candidates:
        try:
            try: rel=path.resolve().relative_to(project.resolve()).as_posix()
            except ValueError: rel=str(path.resolve())
            ast=c_facts._parse_concatenated_json(c_facts.run_ast_dump(compiler,flags,str(path.resolve()),name,builddir))
            found=defs_in(ast,name)
            if found:
                src=path.read_bytes().decode("utf-8", errors="replace")
                fn=found[0]
                loc=fn.get("loc") or {}
                declared_file=loc.get("file")
                if declared_file and Path(declared_file).resolve()!=path.resolve():
                    continue
                # Keep only a definition whose body offsets actually belong to this file.
                offsets=[c_facts._node_offset(x) for x in walk(fn)]
                if any(a is not None and a < len(src.encode("utf-8")) for a,b in offsets): return fn,path,rel,src
        except (OSError, c_facts.EvalError):
            continue
    return None

def find_inline(compiler,flags,name,tu,builddir):
    """A function defined in a header (static inline: DL_*, driverlib, motor/power libraries) is not in any build .c file; the compiler's AST of the
    translation unit that calls it holds the definition and says which header it is in (2026-11-25: DL_SYSTICK_init reported 'no body')."""
    try: ast=c_facts._parse_concatenated_json(c_facts.run_ast_dump(compiler,flags,str(tu),name,builddir))
    except (OSError, c_facts.EvalError): return None
    for fn in defs_in(ast,name):
        hdr=(fn.get("loc") or {}).get("file")
        if hdr and Path(hdr).is_file():
            return fn,Path(hdr),str(Path(hdr).resolve()),Path(hdr).read_bytes().decode("utf-8", errors="replace")
    return None

def call_rows(fn,source,source_rel,parent):
    walker=c_facts._LineWalker(c_facts._make_offset_to_line(source)); out=[]
    for n in walk(fn):
        if n.get("kind")!="CallExpr": continue
        name=config_calls._callee_name(n)
        if not name: continue
        inner=n.get("inner") or []
        args=inner[1:]
        arg_text=[config_calls._source_text(a,source) or "?" for a in args]
        vals=[]
        for a in args:
            v=config_calls._int_literal_value(a)
            if v is None:
                lits=[config_calls._int_literal_value(x) for x in walk(a)]
                lits += [int(x["value"]) for x in walk(a) if x.get("kind")=="IntegerLiteral" and isinstance(x.get("value"),int)]
                lits=[x for x in lits if x is not None]
                v=lits[0] if len(lits)==1 else None
            vals.append(v)
        line=c_facts._node_line(n,walker)
        out.append({"caller":parent,"callee":name,"call":f"{name}({', '.join(arg_text)})","arguments":arg_text,
                    "argument_values":vals,"file":source_rel,"line":line})
    return out

def trace(project, build, file, function, depth, clock_hz=None):
    builddir,_=c_facts.resolve_build(project_facts,project,build)
    compiler,flags=project_facts.compile_command(project,build,source=file)
    if not compiler: raise RuntimeError("build compiler unavailable")
    platform=c_facts._load_platforms().for_compiler(compiler)
    backend=c_facts._load_platforms().ast_compiler(compiler,flags)[2]
    from linked_resources import resolve_in_project
    srcpath=resolve_in_project(project,file)
    if srcpath is None: raise FileNotFoundError(f"no linked or project source {file}")
    candidates=build_sources(srcpath,builddir)
    ast=c_facts._parse_concatenated_json(c_facts.run_ast_dump(compiler,flags,str(srcpath),function,builddir))
    defs=defs_in(ast,function)
    if not defs: raise RuntimeError(f"function {function!r} not found in {file}")
    src=srcpath.read_bytes().decode("utf-8", errors="replace")
    file=str(srcpath)
    queue=[(defs[0],src,file,function,0)]; seen=set(); rows=[]; writes=[]
    while queue:
        fn,body_source,body_file,parent,level=queue.pop(0)
        key=(parent,body_file,level)
        if key in seen: continue
        seen.add(key)
        calls=call_rows(fn,body_source,body_file,parent)
        walker=config_calls._LineWalker()
        for w in config_calls._extract_writes(fn,walker,body_source,[],compiler,flags,[],builddir,
                                               c_facts._load_backends(),body_file):
            w["file"]=body_file; w["depth"]=level; w["backend"]=backend
            writes.append(w)
        for row in calls:
            row["depth"]=level+1; row["backend"]=backend; rows.append(row)
            callee=find_fn(project,builddir,compiler,flags,row["callee"],candidates)
            if not callee:
                from linked_resources import resolve_in_project
                body_path=resolve_in_project(project,body_file)
                tu=body_path if body_path and body_path.suffix==".c" else srcpath
                callee=find_inline(compiler,flags,row["callee"],tu,builddir)
                if callee: row["inline_header"]=True
            if callee:
                cfn,cpath,crel,ctext=callee
                if level+1<depth: queue.append((cfn,ctext,crel,row["callee"],level+1))
                else: row["resolution"]="body found; depth limit"
            else:
                row["resolution"]="no body (header inline or not in build sources)"
    for row in rows:
        if clock_hz and ("SYSTICK" in row["callee"].upper() or "LOAD" in row["call"].upper()):
            ticks=next((v for v in row["argument_values"] if isinstance(v,int)),None)
            if ticks is not None:
                row["derived"]={"ticks":ticks,"clock_hz":clock_hz,"seconds":ticks/clock_hz}
    return rows,writes

def ledger_clock_of():
    """MCLK_FREQ_HZ recorded in the ledger by syscfg_run / pin facts, or None."""
    sys.path.insert(0,str(HERE.parent/"ledger"));import ledger
    if ledger.folder():
        for row in ledger._read(ledger.folder(),ledger.FACTS):
            if row.get("subject")=="MCLK_FREQ_HZ": return float(row.get("value"))
    return None

def main():
    p=argparse.ArgumentParser();p.add_argument("project");p.add_argument("--build",required=True);p.add_argument("file");p.add_argument("function");p.add_argument("--depth",type=int,default=2);p.add_argument("--clock-hz",type=float);p.add_argument("--clock-from-ledger",action="store_true");p.add_argument("--json",action="store_true");a=p.parse_args()
    project=Path(a.project).expanduser().resolve(); clock=a.clock_hz
    try:
        if a.clock_from_ledger or clock is None:           # the clock comes from the ledger by itself (v2r19 2026-11-25: 16000000 ticks was read as 16 MHz)
            import os
            from pathlib import Path as P
            sys.path.insert(0,str(HERE.parent/"ledger"));import ledger
            if ledger.folder():
                for row in ledger._read(ledger.folder(),ledger.FACTS):
                    if row.get("subject")=="MCLK_FREQ_HZ": clock=float(row.get("value"));break
        elif ledger_clock_of() is not None and ledger_clock_of()!=clock:      # v2r26 2026-11-25: the model passed --clock-hz 16000000 (a guess) and got "1.0 s"; the project's own clock fact is MCLK
            print(f"call_chain: --clock-hz {clock:g} differs from the project clock MCLK_FREQ_HZ {ledger_clock_of():g} in the ledger; using the ledger value (a clock given by hand is not evidence).",file=sys.stderr)
            clock=ledger_clock_of(); a.clock_hz=None
        comp,flgs=project_facts.compile_command(project,a.build,source=a.file)
        backend=c_facts._load_platforms().ast_compiler(comp,flgs)[2]
        rows,writes=trace(project,a.build,a.file,a.function,a.depth,clock)
    except Exception as e: print(f"call_chain: {e}",file=sys.stderr);return 2
    ids=[]
    sys.path.insert(0,str(HERE.parent/"ledger"));import ledger
    recorded_argv=list(sys.argv[1:])
    if "--clock-hz" in recorded_argv:
        i=recorded_argv.index("--clock-hz"); del recorded_argv[i:i+2]
    if clock is not None:           # the clock came from the ledger: record it in the command so a replay (verify) gives the same facts (v2r23: REPLAY F1426)
        recorded_argv+=["--clock-hz",str(clock)]
    clock_fact=None
    if clock is not None and ledger.folder():
        clock_fact=ledger.record_fact("call_chain",recorded_argv,"value","",0,0,"clock_hz",clock,
                                      text=f"clock_hz={clock} (provided to call_chain)",name="clock_hz",build=a.build)
    for r in rows:
        r["fact"]=None
        if ledger.folder():
            r["fact"]=ledger.record_fact("call_chain",recorded_argv,"call",str(project/r["file"]),r["line"] or 1,r["line"] or 1,
                f"{r['caller']}>{r['callee']}",r["call"],text=r["call"],name=r["callee"]+"()",build=a.build)
            if r.get("derived"):
                r["derived_fact"]=ledger.record_fact("call_chain",recorded_argv,"derived",str(project/r["file"]),r["line"] or 1,r["line"] or 1,
                    f"{r['callee']} duration",f"{r['derived']['ticks']} / {r['derived']['clock_hz']} = {r['derived']['seconds']} s",
                    text=f"inputs: ticks={r['derived']['ticks']}; clock_hz={r['derived']['clock_hz']}; fact ids={r['fact']},{clock_fact}",name=r["callee"]+"()",build=a.build)
    for w in writes:
        w["fact"]=None
        if ledger.folder():
            w["fact"]=ledger.record_fact("call_chain",recorded_argv,"call",str(project/w["file"]),w["line"] or 1,w["line"] or 1,
                f"{w['function']} register write {w['target']}",f"{w['target']} {w['op']} {w['value']}",
                text=f"{w['target']} {w['op']} {w['value']}",name=w["function"]+"()",build=a.build)
    if a.json: print(json.dumps({"calls":rows,"writes":writes,"clock":"unknown" if clock is None else clock,"backend":backend},indent=2))
    else:
        for r in rows:
            print(f"{r['depth']}: {r['caller']} -> {r['call']} @ {r['file']}:{r['line']}"+(f"; {r['resolution']}" if r.get("resolution") else ""))
            if r.get("derived"): print(f"   {r['derived']['ticks']} / {r['derived']['clock_hz']} = {r['derived']['seconds']} s")
        for w in writes: print(f"{w['depth']}: {w['function']} writes {w['target']} {w['op']} {w['value']} @ {w['file']}:{w['line']}")
        if clock is None: print("clock unknown: a period such as DL_SYSTICK_init(16000000) is in TICKS, not a frequency; run syscfg_run.py (MCLK_FREQ_HZ) in this ledger and call_chain again, or give --clock-hz")
    if not rows: print(f"call_chain: no calls found in {a.function}",file=sys.stderr)
    return 0
if __name__=="__main__": raise SystemExit(main())
