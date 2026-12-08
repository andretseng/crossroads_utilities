#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""func_formulas.py PROJECT --build B FILE FUNCTION [FUNCTION ...] : what each function WRITES OUT (through pointers, members, arrays, globals, return),
with its local variables replaced by their expressions, so the meaning of an output is read from the code and not from its name.
A local that depends on a branch or loop keeps its name and every place that sets it is listed. func_actions.py prints this too.
Pi 2026-11-27 (Idc_A): pwmVabc_pu was called a duty from its name; the writer is SVGEN_runCom (v - common mode) and the user is HAL_writePWMData.
Expressions are rebuilt from the compiler's AST (c_unparse.py): macros expanded, object-like macro names kept. Functions it calls are read too, with the caller's arguments (--depth, default 1). A local that something else can change (address taken, array, struct
part written, volatile variable) is never substituted. A write with a constant mask says which bits it sets, clears or replaces (bit_notes.py). Standard library only."""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "ledger"))
import bit_notes  # noqa: E402
import c_facts  # noqa: E402
from c_unparse import Unparser, walk  # noqa: E402

LOOPS = ("ForStmt", "WhileStmt", "DoStmt")
CAP = 600
MAX_FOLLOWED = 20
COLLECTED: list[dict] = []        # unconditional values of every function read in this call, for forms_equiv.py


def is_assign(node) -> bool:
    op = str(node.get("opcode", ""))
    return node.get("kind") in ("BinaryOperator", "CompoundAssignOperator") and op.endswith("=") and op not in ("==", "!=", "<=", ">=")


def is_step(node) -> bool:
    return node.get("kind") == "UnaryOperator" and node.get("opcode") in ("++", "--")


def ref(node):
    """The declaration a plain name refers to (through parentheses and casts), else None."""
    while isinstance(node, dict) and node.get("kind") in ("ParenExpr", "ImplicitCastExpr") and node.get("inner"):
        node = node["inner"][0]
    return node.get("referencedDecl") if isinstance(node, dict) and node.get("kind") == "DeclRefExpr" else None


def line_offset(node: dict) -> int | None:
    """Where the statement is in the file that holds the function: for macro text, where the macro is used."""
    begin = (node.get("range") or {}).get("begin") or {}
    return (begin.get("expansionLoc") or begin).get("offset")


def written_by_macro(node: dict) -> bool:
    r = node.get("range") or {}
    b, e = (r.get("begin") or {}).get("expansionLoc"), (r.get("end") or {}).get("expansionLoc")
    return bool(b and e and b.get("offset") == e.get("offset"))


def base_local(node):
    """The variable an element or member belongs to without going through a pointer: s.a, arr[1], s.v[2] -> s / arr."""
    while isinstance(node, dict) and node.get("inner"):
        kind = node.get("kind")
        if kind == "MemberExpr" and not node.get("isArrow"):
            node = node["inner"][0]
        elif kind == "ParenExpr":
            node = node["inner"][0]
        elif kind == "ArraySubscriptExpr":
            under = node["inner"][0]
            if under.get("kind") == "ImplicitCastExpr" and under.get("castKind") == "ArrayToPointerDecay":
                node = under["inner"][0]
            else:
                return None
        else:
            return None
    return node.get("referencedDecl") if isinstance(node, dict) and node.get("kind") == "DeclRefExpr" else None


def aliased(fn: dict) -> set[str]:
    """Variables something else can change: address taken, an array used as a pointer, a part written. Their value is never substituted."""
    out, indexed = set(), set()
    for n in walk(fn):
        inner = n.get("inner") or []
        if not inner:
            continue
        d = None
        if n.get("kind") == "UnaryOperator" and n.get("opcode") == "&":
            d = base_local(inner[0]) or ref(inner[0])
        elif (is_assign(n) or is_step(n)) and not ref(inner[0]):
            d = base_local(inner[0])
        elif n.get("kind") == "ArraySubscriptExpr" and inner[0].get("castKind") == "ArrayToPointerDecay":
            indexed.add(id(inner[0]))
        elif n.get("kind") == "ImplicitCastExpr" and n.get("castKind") == "ArrayToPointerDecay" and id(n) not in indexed:
            d = base_local(inner[0]) or ref(inner[0])
        if d:
            out.add(d.get("id"))
    return out


def formulas(fn: dict, text: str, line_of, params: dict | None = None, ks: dict | None = None) -> tuple[list[dict], dict[str, list[dict]], list[dict]]:
    """(outputs [{line, cond, text}], {kept local: [{line, cond, text}]}, calls [{line, cond, name, args}]).
    params: {parameter name: (argument text, atom, bit tree)} when the function is read as called from somewhere."""
    data = text.encode("utf-8", errors="surrogateescape")
    decls = {n["id"]: n for n in walk(fn) if n.get("kind") in ("VarDecl", "ParmVarDecl") and n.get("id")}
    hidden = aliased(fn)
    local = {i for i, n in decls.items() if i not in hidden and n.get("storageClass") not in ("static", "extern")
             and "volatile" not in str(n.get("type", {}).get("qualType", ""))}
    jumps = any(n.get("kind") in ("GotoStmt", "IndirectGotoStmt") for n in walk(fn))        # control flow this walk does not follow: substitute nothing
    outputs: list[dict] = []
    calls: list[dict] = []
    sets: dict[str, list[dict]] = {}

    def render(node, env):
        """The expression with known locals replaced: {text, refs (locals left as names), mem (reads memory), atom (one unit), tree (for bit_notes)}."""
        used = {"refs": set(), "mem": False, "volatile": False}
        for n in walk(node):
            kind = n.get("kind")
            if kind == "ImplicitCastExpr" and n.get("castKind") == "LValueToRValue" and "volatile" in str((n.get("inner") or [{}])[0].get("type", {}).get("qualType", "")):
                used["volatile"] = True
            if kind in ("MemberExpr", "ArraySubscriptExpr", "CallExpr") or (kind == "UnaryOperator" and n.get("opcode") == "*"):
                used["mem"] = True

        def lookup(n):
            d = n.get("referencedDecl") or {}
            if d.get("kind") not in ("VarDecl", "ParmVarDecl"):
                return None
            i = d.get("id")
            if i not in decls or i not in local:
                used["mem"] = True
                return None
            known = env.get(i)
            if known:
                used["refs"] |= known["refs"]
                used["mem"] = used["mem"] or known["mem"]
                used["volatile"] = used["volatile"] or known.get("volatile", False)
                return known["text"], known["atom"]
            used["refs"].add(i)
            return None

        unparser = Unparser(data, lookup)
        used["text"], used["atom"] = unparser.text(node)
        used["tree"] = bit_notes.tree(node, lambda n: unparser.text(n)[0], lambda n: (env.get((n.get("referencedDecl") or {}).get("id")) or {}).get("tree"), ks or {})
        return used

    def forget(env, ids=(), memory=False):
        ids = set(ids)
        for k in [k for k, v in env.items() if k in ids or v["refs"] & ids or (memory and v["mem"])]:
            del env[k]

    def changed(node):
        """(locals this statement can change, can it change memory?)"""
        ids, memory = set(), False
        for n in walk(node):
            if is_assign(n) or is_step(n):
                d = ref((n.get("inner") or [{}])[0])
                if d and d.get("id") in local:
                    ids.add(d["id"])
                else:
                    memory = True
            elif n.get("kind") == "VarDecl":
                ids.add(n.get("id"))
            elif n.get("kind") in ("CallExpr", "GCCAsmStmt", "MSAsmStmt"):
                memory = True
        return ids, memory

    def line(node):
        at = line_offset(node)
        return line_of(at) if at is not None else 0

    def store(i, node, value, env, cond, frozen, shown_as=None):
        sets.setdefault(i, []).append({"line": line(node), "cond": list(cond), "text": shown_as or value["text"]})
        forget(env, [i])
        if value.get("volatile"):                   # a second hardware read may differ: an earlier one is no longer shown as the same expression
            for k in [k for k, v in env.items() if v.get("volatile")]:
                del env[k]
        alias = re.fullmatch(r"\([\w ]+\*+\)\(?\w+\)?", value["text"])      # obj = (T *)handle: a second name, kept as the code writes it
        if i in local and not (frozen or jumps or alias) and i not in value["refs"] and len(value["text"]) <= CAP:
            env[i] = dict(value)

    def out(node, cond, shown, refs=(), bits=""):
        outputs.append({"line": line(node), "cond": list(cond), "text": shown, "refs": set(refs), "macro": written_by_macro(node), "bits": bits})

    def run(node, env, cond, frozen):
        if not isinstance(node, dict) or not node.get("kind"):
            return
        kind, inner = node["kind"], node.get("inner") or []
        if kind == "CompoundStmt":
            for child in inner:
                run(child, env, cond, frozen)
        elif kind == "DeclStmt":
            for child in inner:
                if child.get("kind") == "VarDecl" and child.get("inner"):
                    value = render(child["inner"][-1], env)
                    run(child["inner"][-1], env, cond, frozen)
                    store(child["id"], child, value, env, cond, frozen)
                    if child["id"] in hidden:
                        out(child, cond, f"{child.get('name')} = {value['text']}", value["refs"])
        elif kind == "IfStmt" and len(inner) >= 2:
            test = render(inner[0], {})["text"]
            run(inner[0], env, cond, frozen)
            for branch, label in zip(inner[1:3], (f"if ({test})", f"else of if ({test})")):
                run(branch, dict(env), cond + [label], frozen)
            ids, memory = changed(node)
            forget(env, ids, memory)
        elif kind in LOOPS or kind == "SwitchStmt":
            ids, memory = changed(node)
            if kind == "DoStmt" and len(inner) == 2 and render(inner[1], {})["text"] == "0":     # do { } while (0): a macro body, runs once
                run(inner[0], env, cond, frozen)
                return
            forget(env, ids, memory)                       # a later pass sees what an earlier one wrote
            inside = dict(env)
            label = f"{'switch' if kind == 'SwitchStmt' else 'loop'} at line {line(node)}"
            for child in inner:                            # switch: a case can fall into the next, so nothing set inside is substituted
                run(child, inside, cond + [label], frozen or kind == "SwitchStmt")
            forget(env, ids, memory)
        elif kind == "ReturnStmt" and inner:
            value = render(inner[0], env)
            out(node, cond, f"return {value['text']}", value["refs"])
            run(inner[0], env, cond, frozen)
        elif is_assign(node) and len(inner) == 2:
            op, target, source = node["opcode"], inner[0], inner[1]
            d = ref(target)
            value = render(source, env)
            run(source, env, cond, frozen)
            if d and d.get("id") in local:
                i = d["id"]
                if op == "=":
                    store(i, node, value, env, cond, frozen)
                else:
                    old, written = env.get(i), f"{d.get('name')} {op} {value['text']}"
                    if old and op[:-1] in bit_notes.BINARY:                 # tmp &= ~M; tmp |= v: keep composing the temporary
                        right = value["text"] if value["atom"] else f"({value['text']})"
                        left = old["text"] if old["atom"] else f"({old['text']})"
                        store(i, node, {"text": f"{left} {op[:-1]} {right}", "atom": False, "refs": old["refs"] | value["refs"],
                                        "mem": old["mem"] or value["mem"], "volatile": bool(value.get("volatile")), "tree": bit_notes.join(op[:-1], old["tree"], value["tree"])}, env, cond, frozen, written)
                    else:
                        sets.setdefault(i, []).append({"line": line(node), "cond": list(cond), "text": written})
                        forget(env, [i])
            else:
                left = render(target, env)
                size = bit_notes.width(target, ks or {})
                out(node, cond, f"{left['text']} {op} {value['text']}", left["refs"] | value["refs"], bit_notes.note(op, left["text"], value["tree"], size))
                forget(env, memory=True)
        elif is_step(node) and inner:
            d = ref(inner[0])
            if d and d.get("id") in local:
                sets.setdefault(d["id"], []).append({"line": line(node), "cond": list(cond), "text": f"{d.get('name')}{node['opcode']}"})
                forget(env, [d["id"]])
            else:
                out(node, cond, f"{render(inner[0], env)['text']}{node['opcode']}")
                forget(env, memory=True)
        elif kind == "CallExpr" and inner:
            args = [render(a, env) for a in inner[1:]]
            for child in inner:
                run(child, env, cond, frozen)
            callee = ref(inner[0]) or {}
            calls.append({"line": line(node), "cond": list(cond), "name": callee.get("name", "") if callee.get("kind") == "FunctionDecl" else "",
                          "called": render(inner[0], env)["text"], "args": [a["text"] for a in args], "values": args,
                          })
            forget(env, memory=True)
        elif kind == "ConditionalOperator" or node.get("opcode") in ("&&", "||"):      # parts of it may not run
            for child in inner:
                run(child, dict(env), cond, frozen)
            ids, memory = changed(node)
            forget(env, ids, memory)
        else:
            for child in inner:
                run(child, env, cond, frozen)
            if kind in ("GCCAsmStmt", "MSAsmStmt"):
                out(node, cond, "inline assembly (what it writes is not read here: asm_view.py)")
                forget(env, memory=True)

    body = next((c for c in fn.get("inner") or [] if c.get("kind") == "CompoundStmt"), None)
    start = {}
    for n in fn.get("inner") or []:
        if n.get("kind") == "ParmVarDecl" and params and n.get("name") in params and n.get("id") in local:
            given = params[n["name"]]
            start[n["id"]] = {"text": given["text"], "atom": given["atom"], "tree": given["tree"], "refs": set(), "mem": False}
    run(body, start, [], False)
    # every local still named in an output (or in what sets such a local) gets its settings listed
    kept: dict[str, list[dict]] = {}
    todo = [i for o in outputs for i in o["refs"]]
    seen = set()
    while todo:
        i = todo.pop()
        if i in seen or i not in sets or i in hidden:
            continue
        seen.add(i)
        kept[decls[i].get("name", "?")] = sets[i]
        for s in sets[i]:
            todo += [j for j, n in decls.items() if j in sets and j not in seen and re.search(rf"(?<![\w.>]){re.escape(n.get('name', ''))}\b", s["text"])]
    return outputs, kept, calls


def where(row: dict) -> str:
    return f"[{' > '.join(row['cond'])}] " if row["cond"] else ""


def report(project: str, build: str, argv: list[str], defined_in: str, name: str, fn: dict, text: str,
           params: dict | None = None, depth: int = 1, through: tuple = (), budget: list | None = None, ks: dict | None = None) -> None:
    """Print and record (as func_formulas facts) what one function writes; then the inline / local functions it gives pointers to."""
    import func_actions
    import ledger
    budget = [MAX_FOLLOWED] if budget is None else budget
    ks = func_actions.type_sizes(Path(project), build, defined_in) if ks is None else ks
    outputs, kept, calls = formulas(fn, text, c_facts._make_offset_to_line(text), params, ks)
    chain = " -> ".join(through + (name,))
    lines = text.splitlines()
    rows = []
    for o in outputs:
        via = f"   (macro: {' '.join(lines[o['line'] - 1].split())[:100]})" if o["macro"] and 0 < o["line"] <= len(lines) else ""
        shown = o["text"] if len(o["text"]) <= CAP else o["text"][:CAP] + " …(cut: read the line with firmware_facts.py)"
        rows.append((o, f"{where(o)}{shown}{'   => ' + o['bits'] if o['bits'] else ''}{via}"))
    for local, settings in kept.items():
        rows += [(x, f"{where(x)}local {local} is set: {x['text']}") for x in settings]
    if not rows:                    # recorded too: "the function was read" has to be in the ledger (ledger.py required)
        at = c_facts._make_offset_to_line(text)(line_offset(fn) or 0)
        ledger.record_fact("func_formulas", argv, "absent", defined_in, at, at, f"{chain}() writes", "no value written that this tool shows",
                           name=f"{name}()", build=build, tool_path=str(Path(__file__).resolve()))
        print(f"{chain}(): no value written that this tool shows ({Path(defined_in).name})")
    if rows:
        print(f"{chain}(): values written out, local variables replaced by their expressions ({Path(defined_in).name})"
              + (" ; parameters replaced by the caller's arguments" if through else "")
              + ". DERIVED, NOT the source text: to quote code, read the lines with firmware_facts.py")
    for row, sentence in rows:
        m = re.match(r"local (\w+) is set: (.*)$", sentence)
        if not row["cond"]:                                       # unconditional values only, for forms_equiv
            if m:
                COLLECTED.append({"label": m.group(1), "local": m.group(1), "expr": m.group(2), "scope": chain, "file": defined_in, "line": row["line"]})
            elif " = " in row["text"] and not re.search(r"[+\-*/|&^<>]=\s", row["text"].split(" = ")[0] + " = "):
                lhs, rhs = row["text"].split(" = ", 1)
                COLLECTED.append({"label": f"{chain}() {lhs.strip()} (line {row['line']})", "expr": rhs, "scope": chain, "file": defined_in, "line": row["line"]})
        subject = f"{chain}() formula {hashlib.sha1(sentence.encode()).hexdigest()[:8]}"     # one line can write several values
        fid = ledger.record_fact("func_formulas", argv, "derived", defined_in, row["line"], row["line"], subject, sentence,
                                 text=sentence, name=f"{name}()", build=build, tool_path=str(Path(__file__).resolve()))
        print(f"{'[' + fid + '] ' if fid else ''}DERIVED (not source) line {row['line']}  {sentence}")
    if not through:                                               # the probe of this function's own code, as firmware_facts reads print it
        import relations
        for _, line in relations.probe_lines(fn, text, name, 0):
            pid = ledger.record_fact("func_formulas", argv, "derived", defined_in, 0, 0, f"{name}() probe {hashlib.sha1(line.encode()).hexdigest()[:8]}",
                                     line, text=line, name=f"{name}()", build=build, tool_path=str(Path(__file__).resolve()))
            print(f"{'[' + pid + '] ' if pid else ''}{line}")
    missed, done = [], set()
    for c in calls:
        key = (c["name"], tuple(c["args"]))
        if not c["name"]:
            missed.append(f"line {c['line']}: call through a pointer {c['called']} (call_chain.py / symbol_uses.py)")
            continue
        if key in done or depth <= 0 or c["name"] in through + (name,) or re.match(r"HW_RD_REG|_?DebugP_|__", c["name"]):
            continue
        done.add(key)
        if budget[0] <= 0:
            missed.append(f"line {c['line']}: {c['name']}() (more than {MAX_FOLLOWED} calls: run this tool on it)")
            continue
        try:
            inner_fn, inner_file, inner_text = func_actions.definition(Path(project), build, defined_in, c["name"])
        except (LookupError, c_facts.EvalError) as exc:
            missed.append(f"line {c['line']}: {c['name']}() has no body to read here")
            continue
        budget[0] -= 1
        names = [p.get("name") for p in inner_fn.get("inner") or [] if p.get("kind") == "ParmVarDecl"]
        where_called = f" [{' > '.join(c['cond'])}]" if c["cond"] else ""
        print(f"line {c['line']}{where_called} calls {c['name']}({', '.join(c['args'])[:300]})")
        report(project, build, argv, inner_file, c["name"], inner_fn, inner_text, dict(zip(names, c["values"])), depth - 1, through + (name,), budget, ks)
    for m in dict.fromkeys(missed):
        print(f"{chain}(): not followed: {m}")


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="func_formulas.py")
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("file"); p.add_argument("functions", nargs="+")
    p.add_argument("--depth", type=int, default=1, help="how many levels of called functions are read too")
    args = p.parse_args(a)
    import func_actions
    project = Path(args.project).expanduser().resolve()
    status = 0
    COLLECTED.clear()
    for name in args.functions:
        try:
            fn, defined_in, text = func_actions.definition(project, args.build, args.file, name)
        except LookupError as exc:
            print(f"func_formulas: {exc}", file=sys.stderr); status = 3
            import ledger
            ledger.record_fact("func_formulas", a, "absent", "", 0, 0, f"{name}() writes", f"not readable: {str(exc)[:200]}",
                               name=f"{name}()", build=args.build, tool_path=str(Path(__file__).resolve()))
            continue
        report(str(project), args.build, a, defined_in, name, fn, text, depth=args.depth)
    equivalent_forms(project, args.build)
    return status


def equivalent_forms(project: Path, build: str) -> None:
    """ZERO-SUM / EQUIVALENT FORM / SAME VALUE lines over everything printed above (forms_equiv.py); macros evaluated by the build compiler."""
    import json
    import subprocess
    import forms_equiv
    macros = sorted({n for r in COLLECTED for n in re.findall(r"\b[A-Z][A-Z0-9_]*\b", r["expr"])})
    if not COLLECTED:
        return
    values = {}
    if macros:
        first = COLLECTED[0]

        def ev(names):
            try:
                res = subprocess.run([sys.executable, str(HERE / "c_eval.py"), str(project), "--build", build, "--at", f"{first['file']}:{first['line']}", *names, "--json"],
                                     capture_output=True, text=True, timeout=300)
                for r in json.loads(res.stdout or "{}").get("results", []):
                    if isinstance(r.get("value"), (int, float)):
                        values[r["expr"]] = float(r["value"])
            except (subprocess.SubprocessError, ValueError):
                pass
        ev(macros)
        if not values:                                   # one name the compiler cannot evaluate fails the whole call: one at a time
            for n in macros:
                ev([n])
    lines = forms_equiv.analyse(COLLECTED, values)
    if lines:
        print("RELATIONS BETWEEN THE VALUES ABOVE (evaluated at random input values, real arithmetic; the program's own rounding is not modelled):")
        for s in lines:
            print("  " + s)


if __name__ == "__main__":
    raise SystemExit(main())
