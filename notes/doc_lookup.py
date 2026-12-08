#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""doc_lookup.py PROJECT --build B [--source FILE] IDENT [IDENT ...] : what the documents say about a register or field.

--source is the C file whose macros name the identifier; default: the build's SysConfig-generated .c file. A register name alone
prints the register and every field with its full description (2026-12-04 e63 runs: the model paged the TRM 51 times for field
encodings that this tool holds, because --source was required and a register name printed only its title line).

IDENT is what the code writes: an SDK field/value macro (GPTIMER_CTRCTL_REPEAT_REPEAT_1, CSL_EPWM_TBCTL_CTRMODE_MASK),
a register path (TIMG4->COUNTERREGS.CTRCTL), REG.FIELD (CTRCTL.REPEAT) or a register name (CCPD).
The build's own macro dump (the source's compile command, -dM / --preproc_macros) splits it into register and field
and gives the field's bit range. Vault notes of this chip (專業領域/<chip>/*.md) are printed as
knowledge, not evidence. SDK header descriptions and indexed TRM/datasheet lines remain ledger facts of kind `doc`.
Register-address matching against TRM / Register Addendum tables comes with the PDF converter (later).
Never infers: a line is returned as written. Output `[F12] <source>: file:line: text`. Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "firmware"))
sys.path.insert(0, str(HERE.parent / "ledger"))
import ledger  # noqa: E402
import project_facts as PF  # noqa: E402
import platforms  # noqa: E402
import register_index as RI  # noqa: E402

VAULT = Path(os.environ.get("VAULT", os.path.expanduser("~/llm-wiki")))
MAX_LINES = 5
FIELD_SUFFIX = ("_MASK", "_M")


# ---------- the build's macros ----------

def macro_dump(project: Path, build: str, source: str) -> tuple[dict, list[str]]:
    """({name: body}, include dirs) of the macros the source sees in this build."""
    compiler, flags = PF.compile_command(project, build, source=source)
    family = platforms.for_compiler(compiler)["family_kind"]
    src = str((project / source).resolve())
    with tempfile.TemporaryDirectory(prefix="doc_lookup_") as tmp:
        if family == "ti_legacy":
            out = Path(tmp) / "m.txt"
            subprocess.run([compiler, *flags, f"--preproc_macros={out}", src], cwd=project / build,
                           capture_output=True, text=True, timeout=300)
            text = out.read_text(errors="replace") if out.is_file() else ""
        else:
            text = subprocess.run([compiler, *flags, "-E", "-dM", src], cwd=project / build,
                                  capture_output=True, text=True, timeout=300).stdout
    defs = {}
    for line in text.splitlines():
        m = re.match(r"#define\s+(\w+)(?:\([^)]*\))?\s*(.*)$", line.strip())
        if m:
            defs[m.group(1)] = m.group(2).strip()
    incs = [re.sub(r"^(-I|--include_path=)", "", f) for f in flags if f.startswith(("-I", "--include_path="))]
    return defs, [i if os.path.isabs(i) else str((project / build / i).resolve()) for i in incs]


def known_names(project: Path, build: str, source: str) -> dict:
    """{"fields": [field macro prefixes], "registers": [register prefixes]} of the build, cached in the ledger folder."""
    d = ledger.folder()
    cache = d / f"regnames_{build}.json" if d else None
    if cache and cache.is_file():
        return json.loads(cache.read_text())
    defs, incs = macro_dump(project, build, source)
    fields = sorted({n[: -len(s)] for n in defs for s in FIELD_SUFFIX if n.endswith(s) and len(n) > len(s)})
    # a register is the immediate parent of a field macro (GPTIMER_CTRCTL_REPEAT -> GPTIMER_CTRCTL); a module name is not one
    regs = {f.rsplit("_", 1)[0] for f in fields if "_" in f}
    short = set()
    for r in regs:
        t = r.split("_")
        short.update("_".join(t[k:]) for k in range(1, len(t)) if len("_".join(t[k:])) >= 3 and not "_".join(t[k:]).isdigit())
    out = {"fields": fields, "registers": sorted(regs), "short": sorted(short)}
    # With a register document for this chip, a name counts as a register only when the document has it (as a register or
    # as the end of one: CTRCTL, EPWM_TBCTL -> TBCTL). Without one, the macro-derived names stand (v2r4 2026-11-24: CLK and
    # TIMG4 were taken for registers).
    sdk_incs = [i for i in incs if not str(i).startswith(str(project))]
    indexed = set()
    for _doc, _meta, regs_doc in index_docs(" ".join(sdk_incs)):
        for r in regs_doc:
            for nm in (r["register"], r.get("base_name") or ""):
                parts = nm.split("_")
                indexed.update("_".join(parts[k:]) for k in range(len(parts)))
    if indexed:
        out["short"] = sorted(s for s in short if s in indexed)
        out["indexed"] = True
    if cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(out))
    return out


def split(ident: str, names: dict) -> dict:
    """{"register": [candidate short names, longest first], "field": str, "macro": field macro prefix or ""}."""
    ident = ident.strip()
    if "->" in ident or ("." in ident and not re.fullmatch(r"[A-Z][A-Z0-9_]*\.[A-Z][A-Z0-9_]*", ident)):
        reg = re.sub(r"\[.*?\]", "", re.split(r"->|\.", ident)[-1])
        return {"register": [reg], "field": "", "macro": ""}
    if "." in ident:
        reg, field = ident.split(".", 1)
        return {"register": [reg], "field": field, "macro": ""}
    fields = set(names["fields"])
    toks = ident.split("_")
    macro = next(("_".join(toks[:k]) for k in range(len(toks), 0, -1) if "_".join(toks[:k]) in fields), "")
    regs = set(names["registers"])
    base = macro or ident
    btoks = base.split("_")
    reg_prefix = next(("_".join(btoks[:k]) for k in range(len(btoks) - (1 if macro else 0), 0, -1) if "_".join(btoks[:k]) in regs), "")
    if not reg_prefix:
        return {"register": [ident], "field": "", "macro": ""}
    field = base[len(reg_prefix) + 1:] if macro else ""
    rt = reg_prefix.split("_")
    cands = ["_".join(rt[k:]) for k in range(len(rt)) if not "_".join(rt[k:]).isdigit()]
    return {"register": cands, "field": field, "macro": macro}


# ---------- sources ----------

def chip_dirs(hint: str) -> list[Path]:
    """Vault chip folders whose name matches the device in the build's paths (AM13Ex <- am13e230x)."""
    root = VAULT / "專業領域"
    out = []
    for d in sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []:
        key = re.sub(r"(ex|x)$", "", re.match(r"[A-Za-z0-9]+", d.name).group(0).lower()) if re.match(r"[A-Za-z0-9]+", d.name) else ""
        if len(key) >= 4 and key in hint.lower():
            out.append(d)
    return out


def vault_lines(dirs: list[Path], regs: list[str], field: str) -> list[tuple[Path, int, str, str]]:
    found = []
    for reg in regs:
        pats = ([rf"\b{re.escape(reg)}\.{re.escape(field)}\b", rf"(?=.*\b{re.escape(reg)}\b)(?=.*\b{re.escape(field)}\b)"] if field else []) \
            + [rf"\b{re.escape(reg)}\b"]
        for level, pat in enumerate(pats):
            for d in dirs:
                for note in sorted(d.glob("*.md")):
                    for n, line in enumerate(note.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                        if re.search(pat, line) and line.strip():
                            found.append((note, n, line.strip(), f"{reg}.{field}" if field and level < 2 else reg))
            if found:
                return found[:MAX_LINES]
    return []


def header_description(macro: str, incs: list[str]) -> tuple[str, int, str] | None:
    """(file, line, text) of the field's _MASK define in the SDK headers, with its comment."""
    for suf in FIELD_SUFFIX:
        r = subprocess.run(["grep", "-rnm1", "--include=*.h", "-E", rf"^\s*#\s*define\s+{macro}{suf}\b", *[i for i in incs if os.path.isdir(i)]],
                           capture_output=True, text=True, timeout=60).stdout.splitlines()
        if r:
            f, n, text = r[0].split(":", 2)
            if "/*" in text and "*/" not in text:          # a comment that goes on over the next lines
                rows = Path(f).read_text(errors="replace").splitlines()
                k = int(n)
                while k < len(rows) and "*/" not in text:
                    text += " " + rows[k].strip()
                    k += 1
            return f, int(n), re.sub(r"\s+", " ", text.strip())
    return None


SOURCES = HERE / "register_index_sources.json"
PDF_DIR = Path(os.environ.get("TRM_PDF_DIR", Path.home() / "llm-wiki/RAW"))


def chip_key(chip: str) -> str:
    return re.sub(r"(ex|x)$", "", chip)


def ensure_indexes(hint: str, d: Path) -> None:
    """Build every register index of register_index_sources.json whose chip matches the build and that is missing in d, from its
    PDF (2026-12-07: on a machine without ~/.local/share/register_index, doc_lookup found no index and printed 'register index:
    none' for every register). One stderr line per document says what was done; a missing PDF is said, never skipped silently."""
    if not SOURCES.is_file():
        return
    for src in json.loads(SOURCES.read_text())["sources"]:
        key = chip_key(src["chip"])
        if len(key) < 4 or key not in hint.lower() or (d / f"{src['doc'].lower()}.meta.json").is_file():
            continue
        pdf = PDF_DIR / src["pdf"]
        if not pdf.is_file():
            print(f"register index {src['doc']} ({src['chip']}) is missing and its PDF is not at {pdf}: register facts from this "
                  f"document are not available (put the PDF there or set TRM_PDF_DIR)", file=sys.stderr)
            continue
        same = hashlib.sha256(pdf.read_bytes()).hexdigest() == src["pdf_sha256"]
        t0 = time.time()
        r = subprocess.run([sys.executable, str(HERE / "register_index.py"), "build", str(pdf), "--out", str(d)],
                           capture_output=True, text=True, timeout=1800)
        if r.returncode:
            print(f"register index {src['doc']} is missing and building it from {pdf} failed (exit {r.returncode}): "
                  f"{(r.stderr or r.stdout).strip()[-300:]}", file=sys.stderr)
            continue
        print(f"register index {src['doc']} was missing: built from {pdf} in {time.time() - t0:.0f} s"
              + ("" if same else " (this PDF differs from the one recorded in register_index_sources.json: check its revision)"),
              file=sys.stderr)


def index_docs(hint: str) -> list[tuple[str, dict, list[dict]]]:
    """(doc, meta, registers) of every built register index whose chip matches the build (am261x <- .../am261x/...)."""
    out = []
    d = RI.DEFAULT_DIR
    ensure_indexes(hint, d)
    for meta_p in sorted(d.glob("*.meta.json")) if d.is_dir() else []:
        meta = json.loads(meta_p.read_text())
        key = chip_key(meta.get("chip", ""))
        if len(key) >= 4 and key in hint.lower():
            out.append((meta["doc"], meta, RI.load(meta_p.name[: -len(".meta.json")], d)))
    return out


def index_by_name(regs: list[dict], cands: list[str], field: str) -> list[tuple[dict, dict | None]]:
    """Registers named like the code's register (EPWM_TBCTL <- CSL_EPWM_TBCTL / TBCTL), the field when one is given."""
    for c in cands:                                   # longest candidate first: the most specific name wins
        hits = [r for r in regs if c in (r["register"], r.get("base_name")) or r["register"].endswith("_" + c)
                or (r.get("base_name") or "").endswith("_" + c)]
        if hits:
            out = []
            for r in hits[:5]:
                fs = [f for f in r["fields"] if f["name"] == field] if field else [None]
                out += [(r, f) for f in fs]
            return out
    return []


def address_of(project: Path, build: str, source: str, expr: str) -> int | None:
    """The build's compiler evaluates the address expression with every macro of the source in scope (c_eval --at)."""
    n = len((project / source).read_text(errors="replace").splitlines())
    r = subprocess.run([sys.executable, str(HERE.parent / "firmware" / "c_eval.py"), str(project), "--build", build,
                        "--at", f"{source}:{n + 1}", f"(unsigned long)({expr})", "--json"],
                       capture_output=True, text=True, timeout=300, env={k: v for k, v in os.environ.items() if k != "LEDGER_DIR"})
    try:
        return int(json.loads(r.stdout)["results"][0]["value"])
    except (ValueError, KeyError, IndexError):
        return None


FULL = 1500    # a field description is printed whole (encodings such as SOCA_SEL options were cut at 220 characters)


def bits(mask_text: str) -> str:
    m = re.search(r"0[xX]([0-9A-Fa-f]+)", mask_text or "")
    if not m:
        return ""
    v = int(m.group(1), 16)
    if not v:
        return ""
    lo = (v & -v).bit_length() - 1
    hi = v.bit_length() - 1
    return f"[{hi}:{lo}]" if hi != lo else f"[{lo}]"


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        project = Path(args[0]).expanduser().resolve()
        build = args[args.index("--build") + 1]
    except (IndexError, ValueError):
        print(__doc__.splitlines()[0], file=sys.stderr)
        return 2
    if "--source" in args:
        source = re.sub(r":\d+(?:-\d+)?$", "", args[args.index("--source") + 1])
    else:
        gen = sorted((project / build / "syscfg").glob("*.c")) if (project / build / "syscfg").is_dir() else []
        if not gen:
            print(f"doc_lookup: no SysConfig-generated .c under {build}/syscfg; give --source FILE (a C file of the build)", file=sys.stderr)
            return 2
        source = gen[0].relative_to(project).as_posix()
    idents = [a for i, a in enumerate(args[1:], 1) if not a.startswith("--") and args[i - 1] not in ("--build", "--source")]
    defs, incs = macro_dump(project, build, source)
    names = known_names(project, build, source)
    me = str(Path(__file__).resolve())
    sdk_incs = [i for i in incs if not str(i).startswith(str(project))]    # the chip comes from the SDK paths, not the project's
    dirs = chip_dirs(" ".join(sdk_incs))
    rc = 0
    docs = index_docs(" ".join(sdk_incs))
    for ident in idents:
        if ident.startswith("@"):                     # an address expression: exact match in the register index
            addr = address_of(project, build, source, ident[1:])
            print(f"== {ident}: address {hex(addr) if addr is not None else '(not evaluated)'} (register index: {', '.join(d for d, _, _ in docs) or 'none'})")
            hits = [(doc, meta, r, inst) for doc, meta, regs in docs for r, inst in (RI.by_address(regs, addr) if addr is not None else [])]
            for doc, meta, r, inst in hits:
                for f in [None] + [x for x in r["fields"] if not x["name"].startswith("RESERVED")]:
                    subj = r["register"] + (f".{f['name']}" if f else "")
                    text = (f"{r['register']} ({inst}, offset {hex(r['offset'])}, reset {r['reset']}h): {r['description']}" if not f
                            else f"{subj} [{f['bits']}] {f['type']} reset {f['reset']}: {f['description']}")
                    fid = ledger.record_fact("doc_lookup", args, "doc", meta["pdf"], r["page"] or 0, r["page"] or 0, subj, text, text=text,
                                             name=subj, tool_path=me, extra={"source": doc, "match": "address", "address": addr, "page": r["page"]})
                    print(f"{'[' + fid + '] ' if fid else ''}{doc} p.{r['page']}: {text[:220]}")
            if not hits:
                ledger.record_fact("doc_lookup", args, "absent", "", 0, 0, ident, "", tool_path=me,
                                   text=f"no register of {', '.join(d for d, _, _ in docs) or 'any index'} at {ident}")
                print(f"absent: no indexed register at {ident}")
                rc = 1
            continue
        s = split(ident, names)
        reg = s["register"][-1]                          # the short name (CTRCTL, not GPTIMER_CTRCTL)
        subject = f"{reg}.{s['field']}" if s["field"] else reg
        mask = defs.get(s["macro"] + "_MASK", defs.get(s["macro"] + "_M", "")) if s["macro"] else ""
        b = bits(mask)
        print(f"== {ident}: register {reg}" + (f", field {s['field']} {b}" if s["field"] else "") + f" (chip notes: {', '.join(d.name for d in dirs) or 'none'})")
        found_doc = False
        for doc, meta, regs in docs:                  # the register document, by name (no base address in the identifier)
            for r, f in index_by_name(regs, s["register"], s["field"]):
                found_doc = True
                rows = [f] if f else [None] + [x for x in r["fields"] if not x["name"].startswith("RESERVED")]
                for f in rows:                         # a register alone: the register line and every field
                    subj = r["register"] + (f".{f['name']}" if f else "")
                    text = (f"{subj} [{f['bits']}] {f['type']} reset {f['reset']}: {f['description']}" if f
                            else f"{r['register']} (offset {hex(r['offset'])}, reset {r['reset']}h): {r['description']}")
                    fid = ledger.record_fact("doc_lookup", args, "doc", meta["pdf"], r["page"] or 0, r["page"] or 0, subj, text, text=text,
                                             name=subj, tool_path=me, extra={"source": doc, "match": "name", "page": r["page"]})
                    print(f"{'[' + fid + '] ' if fid else ''}{doc} p.{r['page']}: {text[:FULL]}")
        hits = vault_lines(dirs, s["register"], s["field"])
        for note, n, text, subj in hits:
            print(f"vault (knowledge, not evidence): {note.name}:{n}: {text}")
        if s["macro"]:
            h = header_description(s["macro"], incs)
            if h:
                desc = re.sub(r"^.*?/\*\s*!?<?\s*|\s*\*/\s*$", "", h[2]) if "/*" in h[2] else ""
                fid = ledger.record_fact("doc_lookup", args, "doc", h[0], h[1], h[1], subject, desc or h[2], text=h[2], name=subject,
                                         tool_path=me, extra={"source": "sdk-header", "match": "address", "bits": b})
                print(f"{'[' + fid + '] ' if fid else ''}sdk-header {b}: {os.path.basename(h[0])}:{h[1]}: {desc or h[2]}")
        if not found_doc and not hits and not s["macro"]:
            print(f"absent: no document line names {subject} (vault knowledge is not evidence); check the TRM / Register Addendum")
            rc = 1
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
