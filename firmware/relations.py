#!/usr/bin/env python3
"""Relations a program can state about source lines, so a model does not derive them: the sum of values written through output
pointers, and the smallest integer that satisfies an `x > N` branch. Anything unsupported is left out.
"""
import re
import sys
from pathlib import Path
from fractions import Fraction

from c_unparse import Unparser, walk

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "foc"))   # FOC theory checks
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "periph"))   # peripheral IP detection and adapters (detect.py)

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


def products(n):
    """[(coefficient, variable, variable)] when a floating expression is a sum of products of two floating variables, else None."""
    k, c = n.get("kind"), kids(n)
    if k == "ParenExpr" or (k == "ImplicitCastExpr" and n.get("castKind") == "LValueToRValue"):
        return products(c[0])
    if k == "UnaryOperator" and n.get("opcode") == "-":
        p = products(c[0])
        return None if p is None else [(-x, a, b) for x, a, b in p]
    if k == "BinaryOperator" and type_of(n) in REAL:
        op = n.get("opcode")
        if op in ("+", "-"):
            a, b = products(c[0]), products(c[1])
            return None if a is None or b is None else a + (b if op == "+" else [(-x, p, q) for x, p, q in b])
        if op == "*":
            a, b = affine(c[0]), affine(c[1])
            if a and b and len(a) == 1 and len(b) == 1 and "" not in a and "" not in b and a.keys() != b.keys():
                (u, x), (v, y) = a.items().__iter__().__next__(), b.items().__iter__().__next__()
                return [(x * y, u, v)]
    return None


def clamp_sign_note(firsts, seconds):
    """For a three-term sum of products: computed examples showing that limiting one operand set (a clamp) can move the result either way,
    with the other set summing to zero in both cases. Idc_A runs 11-18: 'the estimate over-reports at high modulation' was written without a sign
    condition and was false for other current sets."""
    def total(w, x):
        return sum(a * b for a, b in zip(w, x))
    lim = 0.32
    clamp = lambda w: [max(-lim, min(lim, a)) for a in w]
    rows = []
    for w, x in (([0.45, -0.225, -0.225], [5.0, -2.5, -2.5]), ([0.45, -0.30, -0.45], [1.0, -5.0, 4.0]), ([0.45, -0.225, -0.225], [-5.0, 2.5, 2.5])):
        full, cut = total(w, x), total(clamp(w), x)
        rows.append(f"{firsts} = {w}, {seconds} = {x}: unlimited {full:.4g}, limited {cut:.4g} ({'larger' if full > cut else 'smaller'} than limited)")
    return (f"; if {', '.join(firsts)} are limited to +-{lim} (a clamp), the change Sum (limited - unlimited)*operand has no fixed sign "
            f"(computed, each second set sums to 0): " + "; ".join(rows) + ". A statement that limiting makes this result larger or smaller needs "
            f"the operating condition (signs of both sets) under which it holds")


def sensitivity(fn, source, line_of):
    """(line, last line, sentence) for `lhs = a*b + c*d + ...` (two or more products of floating variables): the partial derivative of the written
    expression with respect to each operand, so a change in one operand (a measurement error, an offset) is read from the program and not
    reasoned from a rearranged form. Else None."""
    render = Unparser(source.encode("utf-8", errors="surrogateescape"))
    for n in walk(fn):
        if n.get("kind") != "BinaryOperator" or n.get("opcode") != "=" or type_of(n) not in REAL:
            continue
        left, right = kids(n)
        terms = products(right)
        if not terms or len(terms) < 2:
            continue
        partial = {}
        for x, u, v in terms:
            partial.setdefault(u, []).append(f"({x})*{v}" if x != 1 else v)
            partial.setdefault(v, []).append(f"({x})*{u}" if x != 1 else u)
        if len(partial) != 2 * len(terms):        # every operand appears in exactly one term
            continue
        at = line_at(n, line_of)
        last = line_at(kids(n)[1], line_of) or at
        deriv = "; ".join(f"d/d{k} = {' + '.join(v)}" for k, v in partial.items())
        firsts, seconds = [u for _, u, _ in terms], [v for _, _, v in terms]
        shift = (f"; adding the same value c to every one of {', '.join(firsts)} changes the result by c*({' + '.join(f'({x})*{v}' if x != 1 else v for x, _, v in terms)}), "
                 f"and to every one of {', '.join(seconds)} by c*({' + '.join(f'({x})*{u}' if x != 1 else u for x, u, _ in terms)}): the change is 0 only when that sum is 0")
        if len(terms) == 3 and all(x == 1 for x, _, _ in terms):
            p, q, c = (0.3, 0.1, -0.1), (1.0, -0.4, -0.6), 0.1           # first set sums to 0.3, second set sums to 0
            base = sum(a * b for a, b in zip(p, q))
            by_second = sum(a * (b + c) for a, b in zip(p, q)) - base
            by_first = sum((a + c) * b for a, b in zip(p, q)) - base
            shift += (f". Computed: {', '.join(firsts)} = {p} (sum {sum(p):.3g}), {', '.join(seconds)} = {q} (sum {abs(sum(q)):.3g}), c = {c}: "
                      f"adding c to every one of {', '.join(seconds)} changes the result by {by_second:.3g}, adding it to every one of "
                      f"{', '.join(firsts)} by {abs(by_first):.3g}; the result is unchanged by a common shift of one set only when the OTHER set sums to 0, "
                      f"so it is invariant in both only when both sums are 0")
            shift += clamp_sign_note(firsts, seconds)
        return (at, last, f"{fn.get('name')}() line {at}: `{render.text(left)[0]}` = sum of products ({' + '.join(f'({x})*{u}*{v}' if x != 1 else f'{u}*{v}' for x, u, v in terms)}); "
                f"partial derivatives of the written expression, the other operands held fixed: {deriv}{shift}  [exact for a change in one operand because each operand "
                f"enters once; so an error e in an operand changes the result by its partial derivative times e, and errors e_k in several operands by the sum of (partial derivative)*e_k; Which operands are measurements or commands, "
                f"and whether they change together, is not established here]")
    return None


def linear(n, render):
    """{operand text: Fraction} for a floating expression that is a sum of constant multiples of operands (variables, members, array elements);
    the key '' holds a constant term. None for anything else."""
    k, c = n.get("kind"), kids(n)
    if "volatile" in type_of(n):
        return None
    if k == "ParenExpr" or (k == "ImplicitCastExpr" and n.get("castKind") in ("LValueToRValue", "FloatingCast", "NoOp")):
        return linear(c[0], render)
    if k in ("FloatingLiteral", "IntegerLiteral"):
        return {"": Fraction(str(n["value"]))}
    if type_of(n).replace("const ", "") not in REAL:
        return None
    if k == "DeclRefExpr":
        d = n.get("referencedDecl") or {}
        return {d["name"]: Fraction(1)} if d.get("kind") in ("VarDecl", "ParmVarDecl") else None
    if k in ("MemberExpr", "ArraySubscriptExpr"):
        return {render.text(n)[0]: Fraction(1)}
    if k == "UnaryOperator" and n.get("opcode") == "-":
        a = linear(c[0], render)
        return None if a is None else {v: -x for v, x in a.items()}
    if k == "BinaryOperator":
        op = n.get("opcode")
        a, b = linear(c[0], render), linear(c[1], render)
        if a is None or b is None:
            return None
        if op in ("+", "-"):
            return {v: a.get(v, 0) + (b.get(v, 0) if op == "+" else -b.get(v, 0)) for v in {**a, **b}}
        if op == "*" and set(a) <= {""}:
            return {v: x * a.get("", 0) for v, x in b.items()}
        if op in ("*", "/") and set(b) <= {""} and (op == "*" or b.get("")):
            return {v: x * b.get("", 0) if op == "*" else x / b[""] for v, x in a.items()}
    return None


def shift_invariance(fn, source, line_of):
    """(line, last line, sentence) for `lhs = form` or `lhs = factor * form` where the form is a sum of constant multiples of two or more operands whose
    coefficients add to zero and with no constant term: adding the same value to every operand leaves the result unchanged, so the expression can
    neither depend on nor establish the zero point (reference level) of those operands. Else None."""
    render = Unparser(source.encode("utf-8", errors="surrogateescape"))
    for n in walk(fn):
        if n.get("kind") == "VarDecl" and kids(n) and type_of(n).replace("const ", "") in REAL and n.get("name"):
            left_text, right = n["name"], kids(n)[-1]
        elif n.get("kind") == "BinaryOperator" and n.get("opcode") == "=" and type_of(n) in REAL:
            left_text, right = render.text(kids(n)[0])[0], kids(n)[1]
        else:
            continue
        while right.get("kind") in ("ParenExpr", "ImplicitCastExpr"):
            right = kids(right)[0]
        form, factor = linear(right, render), None
        if form is None or len([v for v in form if v]) < 2:
            if right.get("kind") == "BinaryOperator" and right.get("opcode") in ("*", "/"):
                a, b = kids(right)
                for cand, other in ((a, b), (b, a)):
                    f = linear(cand, render)
                    if f is not None and len([v for v in f if v]) >= 2 and (right.get("opcode") == "*" or cand is a):
                        form, factor = f, other
                        break
            if factor is None:
                continue
        names = [v for v in form if v]
        if len(names) < 2 or form.get("") or sum(form[v] for v in names) != 0 or not any(form.values()):
            continue
        if factor is not None and any(re.search(r"(?<![\w.])" + re.escape(v) + r"(?![\w])", render.text(factor)[0]) for v in names):
            continue
        at = line_at(n, line_of)
        terms = " + ".join(f"({form[v]})*{v}" for v in names)
        return (at, line_at(right, line_of) or at, f"{fn.get('name')}() line {at}: `{left_text}` depends on {', '.join(names)} only through "
                f"{terms}, whose coefficients add to 0: adding the same value to all of them leaves the result unchanged  [so this expression cannot depend on, "
                f"and cannot show, the zero point (reference level) of {', '.join(names)}; another source must establish it]")
    return None



OPERAND = re.compile(r"[A-Za-z_]\w*(?:\s*(?:->|\.)\s*[A-Za-z_]\w*|\s*\[\s*\d+\s*\])*")
SAFE = re.compile(r"^[v\d\s.+\-*/()eE]*$")


def shift_families(rhs):
    """Operand families of an equation text (the same name with different constant indexes, e.g. pVin->value[0..2]) that the right-hand side depends
    on only through a combination unchanged when one value is added to every member: such an expression cannot show their zero point. Checked
    numerically (two random points, every family with two or more members); a text that is not plain arithmetic gives []."""
    import random
    names, order = {}, []
    def name_of(m):
        tok = re.sub(r"\s+", "", m.group(0))
        if rhs[m.end():].lstrip().startswith("("):
            return m.group(0)                                         # a function call: left as text, the expression is then not arithmetic
        if re.fullmatch(r"\d", tok[0]):
            return m.group(0)
        if tok not in names:
            names[tok] = f"v{len(names)}"; order.append(tok)
        return names[tok]
    expr = OPERAND.sub(name_of, re.sub(r"(?<=\d)[fFuUlL]+\b", "", rhs))
    if not SAFE.match(expr) or not order:
        return []
    families = {}
    for tok in order:
        if re.search(r"\[\d+\]$", tok):
            families.setdefault(re.sub(r"\[\d+\]$", "[#]", tok), []).append(names[tok])
    out = []
    for fam, members in families.items():
        if len(members) < 2:
            continue
        ok = True
        for seed in (1, 2):
            rnd = random.Random(seed)
            env = {names[t]: rnd.uniform(0.3, 2.0) for t in order}
            try:
                base = eval(expr, {"__builtins__": {}}, env)
                shifted = eval(expr, {"__builtins__": {}}, {**env, **{m: env[m] + 0.37 for m in members}})
                moved = eval(expr, {"__builtins__": {}}, {**env, members[0]: env[members[0]] + 0.37})
            except (ArithmeticError, SyntaxError, NameError, TypeError):
                return []
            scale = max(1.0, abs(base))
            if abs(shifted - base) > 1e-9 * scale or abs(moved - base) <= 1e-9 * scale:
                ok = False
        if ok:
            out.append(fam)
    return out


def open_block(source, first, last):
    """(last, last, sentence) when lines first..last end inside a block that continues: a `{` opened in the range is closed later, or a chained
    `else` follows the range. The sentence names the line where the block ends. None when the range is closed."""
    lines = source.splitlines()
    literal = re.compile(r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""")
    clean = [literal.sub('""', re.sub(r"//.*", "", ln)) for ln in lines]
    joined = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), "\n".join(clean), flags=re.S).split("\n")
    if last > len(joined) or first < 1:
        return None
    depth = 0
    for ln in joined[first - 1:last]:
        depth += ln.count("{") - ln.count("}")
    end, n = last, last
    def next_code(i):
        while i < len(joined) and not joined[i].strip():
            i += 1
        return i
    while True:
        if depth <= 0:
            i = next_code(n)
            if i < len(joined) and re.match(r"\s*else\b", joined[i]):
                depth, n = 0, i
                started = False
                while n < len(joined):
                    depth += joined[n].count("{") - joined[n].count("}")
                    started = started or "{" in joined[n] or (";" in joined[n] and depth == 0)
                    n += 1
                    if started and depth <= 0:
                        break
                end = n
                continue
            break
        while n < len(joined) and depth > 0:
            depth += joined[n].count("{") - joined[n].count("}")
            n += 1
        end = n
    if end == last:
        return None
    return (last, last, f"lines {first}-{last} end inside code that continues to line {end} (a block opened in the range closes later, or an `else` "
            f"follows): read {first}-{end} before quoting or describing this code; a quote of {first}-{last} alone leaves out what follows")


def probe_lines(fn, text, name, at):
    """transform_probe's measurements for a function whose inputs it can drive (a three-phase set, a two-axis vector, an angle); nothing when it
    finds no such inputs or the function uses code it does not execute."""
    import transform_response as transform_probe
    src = text.encode("utf-8", errors="surrogateescape")
    try:
        _, read, _ = transform_probe.execute(fn, src, {})
        if not transform_probe.guess_roles(read):
            return []
        return [(at, line) for line in transform_probe.probe(fn, src, name=name)]
    except (transform_probe.Unsupported, ArithmeticError, ValueError, RecursionError):
        return []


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
        found = [written_sum(fn, line_of), transform_scale(fn, line_of), sensitivity(fn, text, line_of), shift_invariance(fn, text, line_of)] + strict_minimums(fn, text, line_of)
        out += [(a, f"SOURCE RELATION {s}") for a, b, s in filter(None, found) if a <= last and b >= first]
        sens = found[2]
        if sens and sens[0] <= last and sens[1] >= first:      # Idc_A runs 11-34: sentences, and a CHECK command nobody ran, did not stop "residual = K*sum"; numbers in the output do
            try:
                rel = Path(path).resolve().relative_to(Path(project).resolve())
            except ValueError:
                rel = path
            ops = re.findall(r"d/d(\S+) =", sens[2])
            import line_error
            try:
                out.append((sens[0], line_error.default_battery(str(project), build, f"{rel}:{sens[0]}", ops[0::2], ops[1::2])))
            except (Exception, SystemExit) as e:
                out.append((sens[0], f"LINE ERROR not computed ({str(e)[:160]})"))
            print_ops = " ".join(f"{o}=<value>" for o in ops)
            out.append((sens[0], f"CHECK a formula of your own for what an error or offset in these operands does to this result before writing it: "
                                 f"python3 {Path(__file__).resolve().parent / 'line_error.py'} {project} --build {build} "
                                 f"{rel}:{sens[0]} --at {print_ops} --error <operand>=<error> ... --claim '<your formula for the change, in these operand names>'"))
        out += probe_lines(fn, text, name, line_at(fn, line_of) or first)
        import apparent_power_check as magnitude_fact
        out += [(a, f"SOURCE RELATION {s_}") for a, b, s_ in magnitude_fact.magnitude_products(fn, text, line_of) if a <= last and b >= first]
        import divzero_fact
        out += [(a, f"SOURCE RELATION {s_}") for a, b, s_ in divzero_fact.divisions(fn, text, line_of) if a and a <= last and b >= first]
        import detect                                      # ../periph: the ADC IP adapter gives ADC count -> unit for the conversions in the requested lines
        try:
            adc = detect.adapter(Path(project), "adc")
        except detect.Unsupported as e:
            adc = None
            if "ADC" in text:
                out.append((line_at(fn, line_of) or first, f"ADC SCALE not established: {e}"))
        if adc:
            out += [(a, s_) for a, s_ in adc.describe(fn, text, line_of, adc.build_definition(project, build, str(path)),
                                                       lambda: adc.build_writes(project, build)) if first <= a <= last]
    try:
        cut = open_block(Path(path).read_text(encoding="utf-8", errors="replace"), first, last)
    except OSError:
        cut = None
    if cut:
        out.append((cut[0], f"RANGE {cut[2]}"))
    return out
