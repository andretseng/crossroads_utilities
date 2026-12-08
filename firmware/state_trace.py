#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Trace integer state values through AST-selected C guards using the build compiler."""
from __future__ import annotations
import argparse, json, re, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import c_facts, project_facts

def nodes(node):
    if isinstance(node, dict):
        yield node
        for child in node.get("inner", []) or []:
            yield from nodes(child)

def refs(node, var):
    return [n for n in nodes(node) if n.get("kind") == "DeclRefExpr" and
            (n.get("referencedDecl") or {}).get("name") == var]

def constant_condition(expr: str) -> bool | None:
    """True / False for a condition that is only an integer, !integer, or one comparison of two integers; None for anything else (the compiler decides it)."""
    m = re.fullmatch(r"\s*(!?)\s*(-?\d+)\s*", expr)
    if m:
        return (int(m.group(2)) == 0) if m.group(1) else int(m.group(2)) != 0
    m = re.fullmatch(r"\s*(-?\d+)\s*(==|!=|<=|>=|<|>)\s*(-?\d+)\s*", expr)
    if not m:
        return None
    a, op, b = int(m.group(1)), m.group(2), int(m.group(3))
    return {"==": a == b, "!=": a != b, "<=": a <= b, ">=": a >= b, "<": a < b, ">": a > b}[op]


def eval_guard(cond, var, value, source, compiler, flags, build):
    start, end = c_facts._node_offset(cond)
    if start is None or end is None:
        return None, []
    edits = []
    dependencies = []
    for n in refs(cond, var):
        a, b = c_facts._node_offset(n)
        if a is None or b is None: continue
        parent_unary = next((p for p in nodes(cond) if p.get("kind") == "UnaryOperator" and
                             p.get("opcode") in ("++", "--") and n in (p.get("inner") or [])), None)
        if parent_unary:
            x, y = c_facts._node_offset(parent_unary)
            post = parent_unary.get("isPostfix", False)
            delta = 1 if parent_unary.get("opcode") == "++" else -1
            edits.append((x, y, str(value if post else value + delta)))
        else:
            edits.append((a, b, str(value)))
    for n in nodes(cond):
        if n.get("kind") == "DeclRefExpr":
            name = (n.get("referencedDecl") or {}).get("name")
            if name and name != var and name not in dependencies: dependencies.append(name)
    data = source.encode("utf-8", errors="surrogateescape")      # AST offsets are bytes: with one non-ASCII character before it the cut text shifted and every guard was "DEPENDS"
    expr = data[start:end]
    for a,b,repl in sorted(edits, reverse=True): expr = expr[:a-start] + str(repl).encode() + expr[b-start:]
    expr = expr.decode("utf-8", errors="replace")
    known = constant_condition(expr)                       # "!0", "3 != 10": the compiler call took seconds each (func_actions 222 s, 2026-11-27)
    if known is not None:
        return known, dependencies
    # c_eval's backend is the compiler oracle; context is supplied by its CLI at this source line.
    line = c_facts._make_offset_to_line(source)(start)
    proc = subprocess.run([sys.executable, str(HERE / "c_eval.py"), str(PROJECT), "--build", BUILD,
                           "--source", str(SOURCE_REL), "--at", f"{SOURCE_REL}:{line}", expr, "--json"],
                          cwd=build, capture_output=True, text=True, timeout=300)
    if proc.returncode: return None, dependencies
    try: return bool(json.loads(proc.stdout)["results"][0]["value"]), dependencies
    except Exception: return None, dependencies

DECIDED = re.compile(r"^guard (.*) \(line (\d+) (TRUE|FALSE)")


def summary(var: str, rows: list[dict]) -> str:
    """The branches the variable alone decides, with consecutive start values grouped and counted: 'n=1..8 (8 values): ... n < 10 TRUE'
    (softuart v2r29 2026-11-27: with one long row per value the model answered '9 data bits' and 'stop at the 11th event')."""
    groups = []
    for r in rows:
        sig = [f"{m.group(1)} {m.group(3)} (line {m.group(2)})" for m in map(DECIDED.match, r["trace"].split("; ")) if m]
        key = ", ".join(dict.fromkeys(sig)) or "no branch decided by this variable"
        if groups and groups[-1][2] == key and r["value"] == groups[-1][1] + 1:
            groups[-1][1] = r["value"]
        else:
            groups.append([r["value"], r["value"], key])
    parts = [f"{var}={a}" + (f"..{b}" if b != a else "") + f" ({b - a + 1} value{'s' if b != a else ''}): {k}" for a, b, k in groups]
    return f"Branches decided by {var} at the START of one pass (counted): " + " | ".join(parts)


def run_trace(project, build_name, source_rel, function, var, values):
    global PROJECT, BUILD, SOURCE_REL
    PROJECT, BUILD, SOURCE_REL = project.resolve(), build_name, source_rel
    builddir, facts = c_facts.resolve_build(project_facts, project, build_name)
    compiler, flags = project_facts.compile_command(project, build_name, source=source_rel)
    if not compiler: raise RuntimeError("could not determine build compiler")
    if facts.get("family") and facts["family"] not in ("clang", "gnu"): raise RuntimeError("AST tracing unavailable for this compiler family")
    from linked_resources import resolve_in_project
    source_path = resolve_in_project(project, source_rel)
    if source_path is None: raise FileNotFoundError(f"no linked or project source {source_rel}")
    SOURCE_REL = str(source_path)
    backend = c_facts._load_platforms().ast_compiler(compiler, flags)[2]
    ast = c_facts.run_ast_dump(compiler, flags, str(source_path), function, builddir)
    decls = c_facts._parse_concatenated_json(ast)
    fn = next((d for d in decls if d.get("kind")=="FunctionDecl" and d.get("name")==function and any(n.get("kind")=="CompoundStmt" for n in nodes(d))), None)
    if not fn: raise RuntimeError(f"function {function!r} not found")
    source = source_path.read_bytes().decode("utf-8", errors="surrogateescape")
    if not refs(fn, var): raise RuntimeError(f"variable {var!r} not found in {function}")
    walker = c_facts._LineWalker(c_facts._make_offset_to_line(source))
    def line(node): return c_facts._node_line(node, walker)

    def simulate(stmt, state, events, terminal=None, depth=0):
        """Walk one structured statement, stopping each path at its first loop transfer."""
        if not isinstance(stmt, dict) or terminal or depth > 120:
            return [(state, events, terminal)]
        kind = stmt.get("kind")
        if kind == "CompoundStmt":
            paths=[(state,events,terminal)]
            for child in stmt.get("inner",[]) or []:
                nxt=[]
                for s,e,t in paths:
                    if t: nxt.append((s,e,t))
                    else: nxt.extend(simulate(child,s,e,None,depth+1))
                paths=nxt
            return paths
        if kind == "IfStmt":
            inner=stmt.get("inner") or []
            cond=inner[0] if inner else {}
            then=inner[1] if len(inner)>1 else None
            other=inner[2] if len(inner)>2 else None
            mentions=bool(refs(cond,var))
            result,deps=eval_guard(cond,var,state,source,compiler,flags,builddir)
            old=state
            for un in nodes(cond):
                if un.get("kind")=="UnaryOperator" and un.get("opcode") in ("++","--") and refs(un,var):
                    state += 1 if un.get("opcode")=="++" else -1
            info=f"{line(stmt)}" if line(stmt) is not None else "?"
            condname = c_facts._source_text(cond,source) or "guard"
            condname="guard " + condname
            deps_text=f" on {','.join(deps)}" if deps and result is None else ""
            if result is True:
                mark=f"{condname} (line {info} TRUE" + (f", {var} {old}->{state}" if state!=old else "") + ")"
                return simulate(then,state,events+[mark],None,depth+1)
            if result is False:
                mark=f"{condname} (line {info} FALSE" + (f", {var} {old}->{state}" if state!=old else "") + ")"
                return simulate(other,state,events+[mark],None,depth+1) if other else [(state,events+[mark],None)]
            mark=f"{condname} (line {info} DEPENDS{deps_text}" + (f", {var} {old}->{state}" if state!=old else "") + ")"
            yes=simulate(then,state,events+["if taken: "+mark],None,depth+1)
            no=simulate(other,state,events+["if not taken: "+mark],None,depth+1) if other else [(state,events+["if not taken: "+mark],None)]
            return yes+no
        if kind in ("ContinueStmt","BreakStmt","ReturnStmt"):
            term={"ContinueStmt":"continue (end of iteration)","BreakStmt":"break","ReturnStmt":"return"}[kind]
            return [(state,events+[f"line {line(stmt)} {term}"],term)]
        if kind in ("BinaryOperator","CompoundAssignOperator") and stmt.get("opcode") in ("=","+=","-="):
            inner=stmt.get("inner") or []
            code=c_facts._source_text(stmt,source) or ""
            if len(inner)>1 and refs(inner[0],var):
                rhs=inner[1]; txt=c_facts._source_text(rhs,source) or ""
                number=c_facts._int_literal_value(rhs)
                deps=[]
                if number is None:
                    value,deps=eval_guard(rhs,var,state,source,compiler,flags,builddir)
                    number=int(value) if value is not None else None
                if number is not None:
                    state=(number if stmt.get("opcode")=="=" else state+number if stmt.get("opcode")=="+=" else state-number)
                    events=events+[f"line {line(stmt)} {var} becomes {state}"]
                else: events=events+[f"line {line(stmt)} {var} assignment depends on {','.join(deps)}"]
            elif "*buf" in code and stmt.get("opcode")=="=":
                events=events+[f"line {line(stmt)} stores byte ({code.strip()})"]
            return [(state,events,None)]
        return [(state,events,None)]

    # Select the function's loop body, which defines the state-machine iteration boundary.
    loop=next((n for n in nodes(fn) if n.get("kind") in ("ForStmt","WhileStmt","DoStmt")),None)
    if loop is None: raise RuntimeError(f"function {function!r} has no loop body")
    loop_children=loop.get("inner") or []
    loop_body=next((n for n in reversed(loop_children) if n.get("kind")=="CompoundStmt"),None)
    if loop_body is None: raise RuntimeError("loop body not found")
    rows=[]
    for initial in values:
        paths=simulate(loop_body,initial,[],None)
        seen,ends={},[]                                      # each event once, whatever path it is on: listing every path gave 16 K characters per value
        for final,events,terminal in paths:
            if not any(var in e or "DEPENDS" in e for e in events): continue
            for e in events: seen.setdefault(re.sub(r"\s+"," ",re.sub(r"^(?:if (?:not )?taken: )+","",e)),None)
            if final!=initial and final not in ends: ends.append(final)
        traces=["; ".join(seen) + (f"; {var} ends at {' or '.join(map(str,ends))}" if ends else "")] if seen else []
        first,last=c_facts._node_line(fn,walker),fn.get("range",{}).get("end",{}).get("line") or c_facts._node_line(fn,walker)
        value=" ".join(traces) or "no state guards found"     # one line per start value of the loop pass
        rows.append({"value":initial,"trace":value,"first":first,"last":last,"backend":backend})
        sys.path.insert(0,str(HERE.parent/"ledger")); import ledger
        rows[-1]["fact"]=ledger.record_fact("state_trace",sys.argv[1:],"trace",str(source_path),first or 1,last or first or 1,
                          f"{function}:{var}={initial}",value,text=value,name=function+"()",build=build_name)
    if rows:
        text=summary(var,rows)
        rows[0]["summary"]=text
        rows[0]["summary_fact"]=ledger.record_fact("state_trace",sys.argv[1:],"trace",str(source_path),rows[0]["first"] or 1,rows[0]["last"] or rows[0]["first"] or 1,
                          f"{function}:{var} summary",text,text=text,name=function+"()",build=build_name)
    return rows

def main():
    p=argparse.ArgumentParser(); p.add_argument("project"); p.add_argument("--build",required=True); p.add_argument("file"); p.add_argument("function"); p.add_argument("var"); p.add_argument("--values",default="0..16"); p.add_argument("--json",action="store_true")
    a=p.parse_args(); project=Path(a.project).expanduser().resolve()
    m=re.fullmatch(r"\s*(\d+)\s*(?:\.\.|-|:)\s*(\d+)\s*",a.values)
    if not m: p.error("--values is FIRST..LAST, for example --values 0..10")
    lo,hi=int(m.group(1)),int(m.group(2)); a.file=re.sub(r":\d+(?:-\d+)?$","",a.file)
    try: rows=run_trace(project,a.build,a.file,a.function,a.var,range(lo,hi+1))
    except Exception as e: print(f"state_trace: {e}",file=sys.stderr); return 2
    if a.json: print(json.dumps(rows,indent=2))
    else:
        print(f"backend: {rows[0]['backend'] if rows else 'unknown'}")
        print(f"{a.var} | Taken path summary")
        for r in rows: print(f"{'['+r['fact']+'] ' if r.get('fact') else ''}{a.var}={r['value']} | {r['trace']}")
        if rows and rows[0].get("summary"): print(f"{'['+rows[0]['summary_fact']+'] ' if rows[0].get('summary_fact') else ''}{rows[0]['summary']}")      # last: it survives `| tail`
    return 0
if __name__=="__main__": raise SystemExit(main())
