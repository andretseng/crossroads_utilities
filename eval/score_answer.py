#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""score_answer.py -- deterministic evidence scorer for firmware code-analysis answers.

Checks an answer markdown file against a session's evidence (ledger facts.jsonl and/or Pi session .jsonl)
and an optional question JSON:
  (a) UNSUPPORTED: files, functions, C identifiers, and numbers in the answer not found in tool output
      (with number normalization, rounding/unit scaling, and explicit on-line arithmetic recomputation).
  (b) REQUIRED FACTS: coverage of required_facts from the question JSON.
  (c) FORBIDDEN HITS: matches against known-wrong forbidden statements in the question JSON.

Standard library only. Project-agnostic (no domain- or project-specific strings).

CLI:
  python3 score_answer.py ANSWER.md [--ledger LEDGER_DIR_OR_JSONL] [--session SESSION.jsonl]
                                    [--question QUESTION.json] [--json]
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

# Standard C keywords/types, math functions, units, and common English/doc tokens ignored as C identifiers.
C_KEYWORDS = {
    "auto", "break", "case", "char", "const", "continue", "default", "do", "double", "else", "enum",
    "extern", "float", "for", "goto", "if", "inline", "int", "long", "register", "restrict", "return",
    "short", "signed", "sizeof", "static", "struct", "switch", "typedef", "union", "unsigned", "void",
    "volatile", "while", "bool", "true", "false", "NULL", "size_t", "ptrdiff_t", "int8_t", "uint8_t",
    "int16_t", "uint16_t", "int32_t", "uint32_t", "int64_t", "uint64_t", "float32_t", "float64_t",
    "__attribute__", "always_inline", "static_assert",
}

STD_FUNCS = {
    "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "sinf", "cosf", "tanf", "atan2f", "acosf",
    "sqrt", "sqrtf", "fabs", "fabsf", "abs", "fmax", "fmaxf", "fmin", "fminf", "max", "min", "sum",
    "clamp", "sign", "hypot", "exp", "log", "pow", "round", "floor", "ceil", "trunc", "assert",
    "printf", "memset", "memcpy", "if", "for", "while", "switch", "return", "sizeof",
}

COMMON_ACRONYMS = {
    "AC", "DC", "ADC", "PWM", "FOC", "ISR", "MCU", "CPU", "DMA", "GPIO", "SPI", "I2C", "UART", "CAN",
    "LED", "RAM", "ROM", "DSP", "FPU", "TMU", "PLL", "LPF", "HPF", "BPF", "IIR", "FIR", "RMS", "KCL",
    "KVL", "EMF", "BEMF", "SVM", "SVPWM", "DPWM", "MOSFET", "IGBT", "FET", "TRM", "SDK", "HAL", "API",
    "CLI", "JSON", "PDF", "CSV", "NaN", "Inf", "IEEE", "LSB", "MSB", "SOC", "EOC", "IRQ", "NVIC",
    "SYSCLK", "TBCLK", "MCLK", "TBPRD", "CMPA", "CMPB", "CMPC", "CMPD", "CMPCS", "RED", "FED", "DB",
    "PI", "PID", "PR", "MTPA", "FWC", "ESMO", "FAST", "IPD", "DTC", "VCOM", "UTF", "ASCII", "TODO",
    "NOTE", "STAGE", "CHECK", "RANGE", "PASS", "FAIL", "EQUAL", "HIGH", "LOW", "OFF", "ON", "NO", "YES",
    "OK", "ID", "RHS", "LHS", "AST", "HW", "SW", "UI", "IO", "CSA", "MHz", "kHz", "GHz", "mHz",
}

FILE_RE = re.compile(
    r"(?<![\w.-])(?:[A-Za-z0-9_./-]*[/\\])?([A-Za-z0-9_.-]+\.(?:c|h|cc|cpp|hpp|s|S|asm|syscfg|pdf|cmd|a|json))\b"
)
FUNC_CALL_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{2,})\s*\(")
IDENT_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{2,})\b")
HEX_RE = re.compile(r"\b0[xX][0-9a-fA-F]+\b")
NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_.])([+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)(?!\s*\.\d)(?![A-Za-z0-9_])"
)
UNIT_AFTER_RE = re.compile(
    r"^\s*(MHz|kHz|Hz|ms|us|µs|μs|ns|s|mV|kV|V|mA|kA|A|mW|kW|W|mΩ|kΩ|Ω|Ohm|rad/s|rad|deg|°|%|counts?|ticks?|bits?|bytes?)\b"
)
ARITH_LINE_RE = re.compile(
    r"([+-]?\d+(?:\.\d+)?)\s*([*/×·+-])\s*([+-]?\d+(?:\.\d+)?)\s*(?:=|≈|->|→|⇒)\s*([+-]?\d+(?:\.\d+)?)"
)

TRIVIAL_INTS = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 16, 32, 64, 100, 180, 360}
SI_SCALES = (1.0, 1e3, 1e-3, 1e6, 1e-6, 1e9, 1e-9, 1e2, 1e-2)


def load_ledger(path: Path) -> list[str]:
    """Read all text/subject/value/file/name fields from facts.jsonl."""
    p = path / "facts.jsonl" if path.is_dir() else path
    if not p.is_file():
        raise FileNotFoundError(f"ledger file not found: {p}")
    chunks: list[str] = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        for key in ("text", "subject", "value", "file", "name", "build"):
            val = obj.get(key)
            if val is not None and val != "":
                chunks.append(str(val))
    return chunks


def load_session(path: Path) -> list[str]:
    """Read all non-error toolResult texts from a Pi session .jsonl."""
    if not path.is_file():
        raise FileNotFoundError(f"session file not found: {path}")
    chunks: list[str] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("type") != "message":
            continue
        msg = obj.get("message") or {}
        if msg.get("role") != "toolResult" or msg.get("isError"):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = "\n".join(
                str(c.get("text", "")) for c in content if isinstance(c, dict) and c.get("type") == "text"
            )
        else:
            continue
        if re.search(r"^\s*(?:bash|read|grep|write|edit)\s+refused:", text, re.I | re.M):
            continue
        chunks.append(text)
    return chunks


def parse_evidence(chunks: list[str]) -> dict:
    """Build normalized evidence sets (files, idents, numbers) from tool output chunks."""
    full_text = "\n".join(chunks)
    files = {Path(m.group(1)).name for m in FILE_RE.finditer(full_text)}
    idents = {m.group(1) for m in IDENT_RE.finditer(full_text)}
    nums: set[float] = set()
    for m in HEX_RE.finditer(full_text):
        try:
            nums.add(float(int(m.group(0), 16)))
        except ValueError:
            pass
    for m in NUM_RE.finditer(re.sub(r"(\d)[fFuUlL]+\b", r"\1", full_text)):   # C suffixes: 0.925f, 2048U
        try:
            v = float(m.group(1))
            if math.isfinite(v):
                nums.add(v)
                nums.add(abs(v))
        except ValueError:
            pass
    return {"files": files, "idents": idents, "nums": nums, "text": full_text}


def is_code_like_ident(tok: str, in_code: bool) -> bool:
    """True when a token looks like a C identifier rather than plain English prose."""
    if tok in C_KEYWORDS or tok in STD_FUNCS or tok in COMMON_ACRONYMS:
        return False
    if len(tok) < 3:
        return False
    if re.fullmatch(r"F\d+", tok):
        return False  # ledger fact ID
    if not in_code and re.fullmatch(r"[A-Za-z]_[A-Za-z0-9]{1,2}", tok):
        return False  # prose math subscript notation (e.g. x_k, a_1, v_dc)
    if "_" in tok:
        return True
    if any(c.isupper() for c in tok[1:]) and any(c.islower() for c in tok):
        return True  # camelCase / PascalMixed like pwmPeriod, VdcBus
    if tok.isupper() and len(tok) >= 4 and any(c.isdigit() for c in tok):
        return True  # e.g. ADC0, MCPWM4, DRV8300
    if in_code and any(c.isdigit() for c in tok) and any(c.isalpha() for c in tok):
        return True
    return False


def _close(a: float, b: float, rel_tol: float = 2.5e-3) -> bool:
    if a == b:
        return True
    if b == 0:
        return abs(a) <= 1e-9
    return abs(a - b) <= rel_tol * max(abs(a), abs(b))


def number_supported(val: float, raw: str, unit: str, ev_nums: set[float], derived: set[float]) -> bool:
    """Check whether `val` is supported by evidence numbers (direct, rounding, SI scale, 1/x, or explicit arithmetic)."""
    av = abs(val)
    if "." not in raw and "e" not in raw.lower() and int(av) in TRIVIAL_INTS and not unit:
        return True
    for d in derived:
        if _close(val, d) or _close(av, abs(d)):
            return True
    # Direct or rounding match (tighter for integers, 0.25% for decimals)
    is_int = "." not in raw and "e" not in raw.lower()
    tol = 1e-9 if is_int else 2.5e-3
    for e in ev_nums:
        if _close(val, e, tol) or _close(av, abs(e), tol):
            return True
    # SI prefix scaling (e.g. 200 MHz <-> 200000000, 16.66 us <-> 0.00001666)
    for scale in SI_SCALES:
        if scale == 1.0:
            continue
        sv = av * scale
        for e in ev_nums:
            if e != 0 and _close(sv, abs(e), 2.5e-3):
                return True
    # Reciprocal (Hz <-> period in s/ms/us/ns)
    if av > 0 and unit in ("Hz", "kHz", "MHz", "s", "ms", "us", "µs", "μs", "ns"):
        inv = 1.0 / av
        for scale in (1.0, 1e3, 1e-3, 1e6, 1e-6, 1e9, 1e-9):
            sv = inv * scale
            for e in ev_nums:
                if e != 0 and _close(sv, abs(e), 2.5e-3):
                    return True
    return False


def extract_answer_tokens(answer: str) -> dict:
    """Extract candidate files, functions, C identifiers, and numbers from an answer markdown."""
    files: dict[str, list[int]] = {}
    funcs: dict[str, list[int]] = {}
    idents: dict[str, list[int]] = {}
    numbers: list[tuple[int, str, float, str]] = []
    explicit_arith: list[tuple[float, str, float, float]] = []

    in_fence = False
    for lineno, raw_line in enumerate(answer.splitlines(), 1):
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        # Remove markdown links URLs so file:///... paths don't create fake tokens
        line = re.sub(r"\]\((?:file|https?)://[^)]+\)", "]", raw_line)
        # Strip leading markdown heading / list numbering / stage labels / section refs
        clean = re.sub(r"^\s*(?:#{1,6}\s+)?(?:Stage\s+\d+\b|\d+\.\s+|\(\d+\)\s+)", "", line, flags=re.I)
        clean = re.sub(r"\b(?:Stage|Step|Section|Table|Figure|Run)\s+\d+(?:\.\d+)*\b", "", clean, flags=re.I)
        clean = re.sub(r"§\s*\d+(?:\.\d+)*", "", clean)
        clean = re.sub(r"\bp\.\s*\d+(?:-\d+)?\b", "", clean)

        # Files
        for m in FILE_RE.finditer(line):
            bn = Path(m.group(1)).name
            if bn.lower().endswith(".md"):
                continue
            files.setdefault(bn, []).append(lineno)

        # Functions
        for m in FUNC_CALL_RE.finditer(line):
            fn = m.group(1)
            if fn not in C_KEYWORDS and fn not in STD_FUNCS and is_code_like_ident(fn, True):
                funcs.setdefault(fn, []).append(lineno)

        # Backticked / fenced code spans vs prose
        code_spans = [line] if in_fence else re.findall(r"`([^`]+)`", line)
        for span in code_spans:
            for m in IDENT_RE.finditer(span):
                tok = m.group(1)
                if is_code_like_ident(tok, True):
                    idents.setdefault(tok, []).append(lineno)
        if not in_fence:
            prose = re.sub(r"`[^`]+`", " ", clean)
            for m in IDENT_RE.finditer(prose):
                tok = m.group(1)
                if is_code_like_ident(tok, False):
                    idents.setdefault(tok, []).append(lineno)

        # Explicit on-line arithmetic A op B = C
        for m in ARITH_LINE_RE.finditer(clean):
            try:
                a, op, b, c = float(m.group(1)), m.group(2), float(m.group(3)), float(m.group(4))
                explicit_arith.append((a, op, b, c))
            except ValueError:
                pass

        # Numbers (skip hex inside comments/prose, handle decimals & integers)
        # Remove identifiers containing digits (e.g. ADC0, MCPWM4, DRV8300, float32_t) and line ranges (L10-L20)
        num_text = re.sub(r"\b[A-Za-z_][A-Za-z0-9_]*\b", " ", clean)
        num_text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", num_text)  # ISO dates
        for m in NUM_RE.finditer(num_text):
            raw = m.group(1)
            try:
                val = float(raw)
            except ValueError:
                continue
            if not math.isfinite(val):
                continue
            um = UNIT_AFTER_RE.match(num_text[m.end():])
            unit = um.group(1) if um else ""
            numbers.append((lineno, raw, val, unit))

    return {
        "files": files,
        "funcs": funcs,
        "idents": idents,
        "numbers": numbers,
        "explicit_arith": explicit_arith,
    }


def compute_derived_numbers(explicit_arith: list[tuple[float, str, float, float]], ev_nums: set[float]) -> set[float]:
    """If an answer writes `a op b = c` and both a and b are supported, allow the recomputed result."""
    derived: set[float] = set()
    ops = {
        "+": lambda a, b: a + b,
        "-": lambda a, b: a - b,
        "*": lambda a, b: a * b,
        "×": lambda a, b: a * b,
        "·": lambda a, b: a * b,
        "/": lambda a, b: (a / b) if b != 0 else float("nan"),
    }
    for a, op, b, c in explicit_arith:
        a_ok = any(_close(abs(a), abs(e), 2.5e-3) for e in ev_nums) or int(abs(a)) in TRIVIAL_INTS
        b_ok = any(_close(abs(b), abs(e), 2.5e-3) for e in ev_nums) or int(abs(b)) in TRIVIAL_INTS
        if a_ok and b_ok and op in ops:
            res = ops[op](a, b)
            if math.isfinite(res) and _close(res, c, 5e-3):
                derived.add(c)
                derived.add(abs(c))
    return derived


def normalize_text(text: str) -> str:
    """Normalize Unicode minus/multiplication punctuation so numeric & regex checks are format-agnostic."""
    return text.replace("\u2212", "-").replace("\u2013", "-").replace("\u2011", "-")


MATCH_FORMS = [(r"\\([*_])", r"\1"),                                   # markdown escapes: 0.5\*sum -> 0.5*sum
               (r"\\(?:t|d)?frac\{?1\}?\{?2\}?|½", "0.5"),                # \tfrac12, \frac{1}{2}, ½
               (r"\\sum(?:_\{?k\}?)?|Σ_\{?k\}?|sum_k\b", "Σ"),
               (r"\\cdot|\\times|×", "·"), (r"_\{([^{}]*)\}", r"_\1"), (r"[`$]", ""), (r"\\text\{([^{}]*)\}", r"\1")]


def match_form(text: str) -> str:
    """The answer as the bank patterns read it: one spelling for sums, halves, products and subscripts, so a fact written in
    LaTeX, Markdown-escaped or Unicode form is found like its plain form (2026-12-03: holdout MISS/HIT were spelling only)."""
    text = normalize_text(text)
    for a, b in MATCH_FORMS:
        text = re.sub(a, b, text)
    return text


NEGATION = re.compile(r"(?:\bnot|\bno|\bnever|\bNOT|n't|\bwithout|\brather than|\binstead of)\W{0,3}(?:\w+\W{1,3}){0,2}$", re.I)


def score_unsupported(answer: str, evidence: dict) -> dict:
    """Part (a): find files, functions, C identifiers, and numbers not in tool output."""
    answer = normalize_text(answer)
    toks = extract_answer_tokens(answer)
    ev_files = evidence["files"]
    ev_idents = evidence["idents"]
    ev_nums = evidence["nums"]
    derived = compute_derived_numbers(toks["explicit_arith"], ev_nums)

    unsup_files = {f: lines for f, lines in sorted(toks["files"].items()) if f not in ev_files}
    unsup_funcs = {f: lines for f, lines in sorted(toks["funcs"].items()) if f not in ev_idents}
    unsup_idents = {
        i: lines
        for i, lines in sorted(toks["idents"].items())
        if i not in ev_idents and i not in unsup_funcs
    }

    unsup_nums_map: dict[str, list[int]] = {}
    for lineno, raw, val, unit in toks["numbers"]:
        if not number_supported(val, raw, unit, ev_nums, derived):
            key = f"{raw} {unit}".strip()
            unsup_nums_map.setdefault(key, []).append(lineno)

    return {
        "files": unsup_files,
        "functions": unsup_funcs,
        "identifiers": unsup_idents,
        "numbers": unsup_nums_map,
    }


def score_question(answer: str, question: dict, evidence_text: str = "") -> dict:
    """Parts (b) and (c): check required_facts coverage and forbidden hits. A forbidden match is not a hit when it is negated
    ("not +-110 A"), when its line matches one of the item's `except` patterns (the correct form, e.g. the true-current identity), or when
    the matched words are a quote of the session's tool output (the tool said it, with its conditions)."""
    answer = match_form(answer)
    ev_form = match_form(evidence_text) if evidence_text else ""
    req_results = []
    for rf in question.get("required_facts", []):
        pats = rf.get("patterns") or []
        if pats:
            matched_all = all(re.search(p, answer, re.I | re.S) is not None for p in pats)
        elif "value" in rf and isinstance(rf["value"], (int, float)):
            target = float(rf["value"])
            matched_all = any(
                _close(abs(float(m.group(1))), abs(target), 5e-3)
                for m in NUM_RE.finditer(answer)
            )
        else:
            key_toks = [t for t in IDENT_RE.findall(rf.get("statement", "")) if is_code_like_ident(t, False)]
            matched_all = bool(key_toks) and all(t in answer for t in key_toks[:3])
        req_results.append({
            "id": rf["id"],
            "kind": rf.get("kind", ""),
            "covered": matched_all,
            "statement": rf["statement"],
        })

    forb_hits = []
    lines = answer.splitlines()
    for fb in question.get("forbidden", []):
        pats = fb.get("patterns") or []
        if not pats:
            continue
        hit_locs = []
        excepts = fb.get("except") or []
        for p in pats:
            for idx, ln in enumerate(lines, 1):
                m = re.search(p, ln, re.I)
                if not m:
                    continue
                if NEGATION.search(ln[:m.start()]) or any(re.search(x, ln, re.I) for x in excepts):
                    continue
                quote = re.sub(r"\s+", " ", m.group(0)).strip()
                if ev_form and len(quote) >= 12 and quote in re.sub(r"\s+", " ", ev_form):
                    continue
                hit_locs.append({"line": idx, "excerpt": ln.strip()[:140]})
                break
        if hit_locs:
            forb_hits.append({
                "statement": fb["statement"],
                "why": fb.get("why", ""),
                "matches": hit_locs,
            })

    covered = sum(1 for r in req_results if r["covered"])
    total = len(req_results)
    return {
        "question_id": question.get("id", ""),
        "required_covered": covered,
        "required_total": total,
        "coverage_pct": round(100.0 * covered / total, 1) if total else 100.0,
        "required": req_results,
        "forbidden_hits": forb_hits,
    }


def format_report(answer_path: str, unsup: dict | None, qres: dict | None) -> str:
    out = [f"# Score report: {Path(answer_path).name}"]
    if unsup is not None:
        out.append("## (a) UNSUPPORTED (not in session tool outputs)")
        for cat in ("files", "functions", "identifiers", "numbers"):
            items = unsup[cat]
            out.append(f"- {cat} ({len(items)}): " + (
                ", ".join(f"{k} (L{v[0]})" for k, v in list(items.items())[:25]) + (" ..." if len(items) > 25 else "")
                if items else "none"
            ))
    if qres is not None:
        out.append(f"## (b) REQUIRED FACTS ({qres['question_id']}): {qres['required_covered']}/{qres['required_total']} ({qres['coverage_pct']}%)")
        for r in qres["required"]:
            mark = "OK" if r["covered"] else "MISS"
            out.append(f"- [{mark}] {r['id']} ({r['kind']}): {r['statement']}")
        out.append(f"## (c) FORBIDDEN HITS: {len(qres['forbidden_hits'])}")
        for h in qres["forbidden_hits"]:
            loc = f"L{h['matches'][0]['line']}: {h['matches'][0]['excerpt']}"
            out.append(f"- [HIT] {h['statement']}  ({loc})")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Deterministic scorer for firmware analysis answers.")
    ap.add_argument("answer", help="Path to answer markdown file")
    ap.add_argument("--ledger", help="Path to ledger directory or facts.jsonl")
    ap.add_argument("--session", help="Path to Pi session .jsonl")
    ap.add_argument("--question", help="Path to question JSON from bank")
    ap.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    args = ap.parse_args(argv)

    ans_path = Path(args.answer)
    if not ans_path.is_file():
        print(f"score_answer: answer file not found: {ans_path}", file=sys.stderr)
        return 2
    answer = ans_path.read_text(encoding="utf-8", errors="replace")

    chunks: list[str] = []
    try:
        if args.ledger:
            chunks.extend(load_ledger(Path(args.ledger)))
        if args.session:
            chunks.extend(load_session(Path(args.session)))
    except FileNotFoundError as e:
        print(f"score_answer: {e}", file=sys.stderr)
        return 2

    unsup = score_unsupported(answer, parse_evidence(chunks)) if chunks else None
    qres = None
    if args.question:
        qpath = Path(args.question)
        if not qpath.is_file():
            print(f"score_answer: question file not found: {qpath}", file=sys.stderr)
            return 2
        qres = score_question(answer, json.loads(qpath.read_text(encoding="utf-8")), "\n".join(chunks))

    if args.as_json:
        print(json.dumps({"answer": str(ans_path), "unsupported": unsup, "question": qres}, indent=2))
    else:
        print(format_report(str(ans_path), unsup, qres))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
