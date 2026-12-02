#!/usr/bin/env python3
"""Relations a program can state about source lines, so a model does not derive them: the sum of values written through output
pointers, and the smallest integer that satisfies an `x > N` branch. Anything unsupported is left out.
"""
from fractions import Fraction

from c_unparse import Unparser, walk

REAL = ("float", "double", "long double")


def kids(n):
    return n.get("inner") or []


def type_of(n):
    t = n.get("type") or {}
    return t.get("desugaredQualType") or t.get("qualType", "")


def affine(n):
    """{variable name or '': Fraction} of a floating expression in real arithmetic; None for anything else (casts, memory, calls)."""
    k, c = n.get("kind"), kids(n)
    if "volatile" in type_of(n):
        return None
    if k == "ParenExpr" or (k == "ImplicitCastExpr" and n.get("castKind") == "LValueToRValue"):
        return affine(c[0])
    if k in ("FloatingLiteral", "IntegerLiteral"):
        return {"": Fraction(str(n["value"]))}
    if k == "DeclRefExpr" and type_of(n).replace("const ", "") in REAL:
        d = n.get("referencedDecl") or {}
        return {d["name"]: Fraction(1)} if d.get("kind") in ("VarDecl", "ParmVarDecl") else None
    if k == "UnaryOperator" and n.get("opcode") == "-":
        a = affine(c[0])
        return None if a is None else {v: -x for v, x in a.items()}
    if k == "BinaryOperator" and type_of(n) in REAL:
        a, b, op = affine(c[0]), affine(c[1]), n.get("opcode")
        if a is None or b is None:
            return None
        if op in ("+", "-"):
            return {v: a.get(v, 0) + (b.get(v, 0) if op == "+" else -b.get(v, 0)) for v in {**a, **b}}
        if op == "*" and set(a) <= {""}:
            return {v: x * a.get("", 0) for v, x in b.items()}
        if op in ("*", "/") and set(b) <= {""} and (op == "*" or b.get("")):
            return {v: x * b.get("", 0) if op == "*" else x / b[""] for v, x in a.items()}
    return None


def line_at(n, line_of):
    b = (n.get("range") or {}).get("begin") or {}
    off = (b.get("expansionLoc") or b).get("offset")
    return None if off is None else line_of(off)


def declared_name(n):
    while n.get("kind") in ("ImplicitCastExpr", "ParenExpr"):
        n = kids(n)[0]
    return (n.get("referencedDecl") or {}).get("name") if n.get("kind") == "DeclRefExpr" else None


def single_definitions(fn):
    """{local: affine form} for floating locals that hold one value: given once, by the declaration or a top-level `=`, address never
    taken, from variables that are themselves given only once (parameters never)."""
    body = next((n for n in kids(fn) if n.get("kind") == "CompoundStmt"), {})
    params = {n.get("name") for n in kids(fn) if n.get("kind") == "ParmVarDecl"}
    local, given, escaped, top = {}, {}, set(), {}
    for n in walk(body):
        k = n.get("kind")
        if k == "VarDecl":
            local[n.get("name")] = n
            if n.get("init"):
                given[n["name"]] = given.get(n["name"], 0) + 1
        elif k == "CompoundAssignOperator" or (k == "BinaryOperator" and n.get("opcode") == "=") or (
                k == "UnaryOperator" and n.get("opcode") in ("++", "--")):
            name = declared_name(kids(n)[0])
            given[name] = given.get(name, 0) + 1
        elif k == "UnaryOperator" and n.get("opcode") == "&":
            escaped.add(declared_name(kids(n)[0]))
    for stmt in kids(body):
        if stmt.get("kind") == "DeclStmt":
            top.update({d.get("name"): kids(d)[-1] for d in kids(stmt) if d.get("init") and kids(d)})
        elif stmt.get("kind") == "BinaryOperator" and stmt.get("opcode") == "=":
            top[declared_name(kids(stmt)[0])] = kids(stmt)[1]

    def fixed(name):
        if name in escaped:
            return False
        return (name in params and not given.get(name)) or (name in local and given.get(name) == 1)

    out = {}
    for name, value in top.items():
        decl = local.get(name)
        if not decl or decl.get("storageClass") or type_of(decl).replace("const ", "") not in REAL or not fixed(name):
            continue
        form = affine(value)
        if form is not None and all(fixed(v) for v in form if v):
            out[name] = form
    return out


def replaced(form, definitions, used):
    """The form with every defined local written out; the names replaced are added to `used`."""
    out = {}
    for name, x in form.items():
        if name in definitions:
            used.add(name)
            for v, y in replaced(definitions[name], definitions, used).items():
                out[v] = out.get(v, 0) + x * y
        else:
            out[name] = out.get(name, 0) + x
    return out


def write_runs(fn, line_of):
    """([run, ...], number of `*pointer = ...` assignments in the function); a run is the consecutive top-level `*out = expr;` statements, one per
    output pointer, as [(pointer name, affine form, line)]."""
    body = next((n for n in kids(fn) if n.get("kind") == "CompoundStmt"), {})
    runs, run = [], []
    for stmt in kids(body):
        item = None
        if stmt.get("kind") == "BinaryOperator" and stmt.get("opcode") == "=":
            lhs, rhs = kids(stmt)
            if lhs.get("kind") == "UnaryOperator" and lhs.get("opcode") == "*":
                ref = kids(lhs)[0]
                while ref.get("kind") in ("ImplicitCastExpr", "ParenExpr"):
                    ref = kids(ref)[0]
                d = ref.get("referencedDecl") or {}
                form = affine(rhs)
                if d.get("kind") == "ParmVarDecl" and type_of(lhs) in REAL and form is not None:
                    item = (d["name"], form, line_at(stmt, line_of))
        if item:
            run.append(item)
        elif run:
            runs.append(run); run = []
    runs.append(run)
    written = [n for n in walk(fn) if n.get("kind") == "BinaryOperator" and n.get("opcode") == "="
               and kids(n)[0].get("kind") == "UnaryOperator" and kids(n)[0].get("opcode") == "*"]
    return runs, len(written)


def written_sum(fn, line_of):
    """(first line, last line, sentence) for consecutive top-level `*out = expr;` statements, one per output pointer; else None."""
    runs, written = write_runs(fn, line_of)
    for run in runs:
        names = [name for name, _, _ in run]
        if len(run) < 2 or len(set(names)) != len(run) or written != len(run):
            continue
        total = {}
        for _, form, _ in run:
            for v, x in form.items():
                total[v] = total.get(v, 0) + x
        used = set()
        total = replaced(total, single_definitions(fn), used)
        terms = " + ".join(f"({x})*{v}" if v else f"({x})" for v, x in total.items() if x) or "0"
        zero = "" if terms == "0" else f"unreduced sum: {terms}; whether this vanishes under the program's constraints is not established; "
        through = f"; locals assigned once are replaced by their expressions: {', '.join(sorted(used))}" if used else ""
        return (run[0][2], run[-1][2], f"{fn.get('name')}(): " + " + ".join("*" + n for n in names) + f" = {terms}  [{zero}sum of the right-hand sides as "
                f"written, real arithmetic, distinct pointers{through}; the value of each term is not established here]")
    return None


def transform_scale(fn, line_of):
    """(first line, last line, sentence) when a function writes exactly two output pointers as linear forms of two or three floating inputs and
    their squares keep a fixed ratio on zero-sum inputs (a Clarke-type transform): states that ratio, so the scale (amplitude-invariant 2/3, or
    power-invariant 1) is read from the program and not remembered. Else None."""
    runs, written = write_runs(fn, line_of)
    for run in runs:
        if len(run) != 2 or written != 2 or len({n for n, _, _ in run}) != 2:
            continue
        used = set()
        forms = [replaced(f, single_definitions(fn), used) for _, f, _ in run]
        names = []
        for f in forms:
            names += [v for v, x in f.items() if v and x and v not in names]
        if len(names) not in (2, 3) or any(f.get("") for f in forms):
            continue
        samples = [(1, -1, 0), (1, 1, -2), (2, -1, -1)] if len(names) == 3 else [(1, 0), (0, 1), (1, 1)]
        ratios = []
        for pt in samples:
            val = dict(zip(names, pt))
            if len(names) == 2:
                third = -sum(pt)
            out = [sum(float(x) * val.get(v, 0) for v, x in f.items() if v) for f in forms]
            den = sum(p * p for p in pt) + (third * third if len(names) == 2 else 0)
            ratios.append((out[0] ** 2 + out[1] ** 2) / den)
        if max(ratios) - min(ratios) > 1e-4 * max(ratios):
            continue
        k = Fraction(ratios[0]).limit_denominator(60)
        if abs(float(k) - ratios[0]) > 1e-4:
            continue
        kind = {Fraction(2, 3): "amplitude-invariant (outputs keep the amplitude of a balanced sinusoid)", Fraction(1): "power-invariant"}.get(k, "scale not 2/3 or 1")
        third = "" if len(names) == 3 else f" (the third phase is taken as -({names[0]}+{names[1]}))"
        x, y = (n for n, _, _ in run)
        return (run[0][2], run[-1][2], f"{fn.get('name')}(): *{x}^2 + *{y}^2 = ({k})*({' + '.join(n + '^2' for n in names)}"
                f"{' + (-(' + names[0] + '+' + names[1] + '))^2' if len(names) == 2 else ''}) when {'+'.join(names) if len(names) == 3 else 'the three inputs'} sum to 0{third}; "
                f"so for two such triples p, q: p_a*q_a + p_b*q_b + p_c*q_c = ({1 / k})*(p_{x}*q_{x} + p_{y}*q_{y}): {kind}  "
                f"[real arithmetic from the written expressions; that the program's phase quantities sum to 0 is its own assumption and is not established here]")
    return None


def strict_minimums(fn, source, line_of):
    """[(if line, last line of the branch, sentence)] for `if (integer > N)` with a literal (or macro-literal) N >= 0."""
    render = Unparser(source.encode("utf-8", errors="surrogateescape"))
    out = []
    for n in walk(fn):
        if n.get("kind") != "IfStmt" or len(kids(n)) < 2:
            continue
        test = kids(n)[0]
        while test.get("kind") == "ParenExpr":
            test = kids(test)[0]
        if test.get("kind") != "BinaryOperator" or test.get("opcode") != ">":
            continue
        left, right = kids(test)
        if any(w in type_of(left) for w in ("float", "double", "*")):
            continue
        cast = False
        while right.get("kind") in ("ParenExpr", "ConstantExpr") or (right.get("kind") in ("ImplicitCastExpr", "CStyleCastExpr")
                                                                     and right.get("castKind") in ("IntegralCast", "NoOp")):
            cast = cast or right.get("kind") != "ParenExpr" and right.get("castKind") == "IntegralCast"
            right = kids(right)[0]
        if right.get("kind") != "IntegerLiteral":
            continue
        limit = int(right["value"])
        if cast and limit > 127:          # a cast could change a larger value
            continue
        at = line_at(n, line_of)
        last = max([x for x in (line_at(m, line_of) for m in walk(kids(n)[1])) if x] or [at])
        out.append((at, last, f"{fn.get('name')}() line {at}: `{render.text(kids(n)[0])[0]}` has limit {limit} and is strict: true only when the "
                    f"left side is >= {limit + 1}, not {limit}  [says nothing about how often the test runs or how the counter changes]"))
    return out


def block(project, build, path, first, last):
    """Relation sentences for the functions that own lines first..last of one source file."""
    import c_facts
    import func_actions
    from formula_view import enclosing
    names = []
    for line in range(first, last + 1):
        name = enclosing(str(path), line)
        if name and name not in names:
            names.append(name)
    out = []
    for name in names[:6]:
        try:
            fn, defined_in, text = func_actions.definition(project, build, str(path), name)
        except (LookupError, c_facts.EvalError):
            continue
        if str(defined_in) != str(path) and not str(path).endswith(str(defined_in)):
            continue
        line_of = c_facts._make_offset_to_line(text)
        found = [written_sum(fn, line_of), transform_scale(fn, line_of)] + strict_minimums(fn, text, line_of)
        out += [(a, f"SOURCE RELATION {s}") for a, b, s in filter(None, found) if a <= last and b >= first]
    return out
