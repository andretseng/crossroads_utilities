#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Join compiler-derived register writes, decoded fields, and document lookup results."""
from __future__ import annotations
import argparse, contextlib, io, json, re, shlex, sys
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE)); sys.path.insert(0,str(HERE.parent/"notes")); sys.path.insert(0,str(HERE.parent/"ledger"))
import config_calls, project_facts, platforms, reg_decode, c_facts, ledger
from linked_resources import resolve_in_project
import doc_lookup

def register_name(target): return re.split(r"->|\.",target)[-1].split("[")[0]

def choose_register_macro(reg,defs,index_fields=None):
    options={}
    for macro in defs:
        if not macro.endswith("_MASK"): continue
        parts=macro[:-5].split("_")
        for i in range(1,len(parts)):
            prefix="_".join(parts[:i]); field="_".join(parts[i:])
            if prefix==reg or prefix.endswith("_"+reg): options.setdefault(prefix,set()).add(field)
    if not options: return None,[]
    if index_fields:
        scores={p:len(fields & index_fields) for p,fields in options.items()}
        best=max(scores.values())
        winners=[p for p,s in scores.items() if s==best and best>0]
        if len(winners)==1: return winners[0],sorted(options)
    if len(options)==1: return next(iter(options)),sorted(options)
    return None,sorted(options)

def _doc_line(line): return re.sub(r"^\[F\d+\]\s*", "", line.strip())

def _address_records(lines,reg,instance):
    pattern=re.compile(r"^\S+\s+p\.\d+:\s+(\w+)\s+\(([^,]+),\s+offset")
    return [(m.group(1),m.group(2),line) for line in lines if (m:=pattern.match(_doc_line(line)))]

def _module_rows(docsets,instance,reg):
    modules=set(); exact=[]
    for doc,meta,regs in docsets:
        for r in regs:
            if any(i.get("name")==instance for i in r.get("instances",[])):
                modules.add(r.get("module"))
                if r.get("register")==reg: exact.append((doc,meta,r))
    return modules,exact

def _record_index_doc(doc,meta,r,f=None):
    subj=r["register"]+(f".{f['name']}" if f else "")
    value=(f"{subj} [{f['bits']}] {f['type']} reset {f['reset']}: {f['description']}" if f else
           f"{r['register']} (offset {hex(r['offset'])}, reset {r['reset']}h): {r['description']}")
    ledger.record_fact("doc_lookup",["write_meaning",subj],"doc",meta["pdf"],r["page"] or 0,r["page"] or 0,
                       subj,value,text=value,name=subj,tool_path=str(Path(doc_lookup.__file__).resolve()),
                       extra={"source":doc,"match":"name","page":r["page"]})
    return f"{doc} p.{r['page']}: {value}"

def docs_for(project,build,source,idents):
    if not idents: return {}
    buf=io.StringIO()
    args=[str(project),"--build",build,"--source",source,*dict.fromkeys(idents)]
    with contextlib.redirect_stdout(buf): doc_lookup.main(args)
    blocks={}; current=None
    for line in buf.getvalue().splitlines():
        if line.startswith("== "):
            current=line[3:].split(":",1)[0]; blocks[current]=[]
        elif current is not None and line.strip():
            untagged=re.sub(r"^\[F\d+\]\s*", "", line.strip())
            if untagged.startswith(("SPRU","vault:","sdk-header ")): blocks[current].append(line.strip())
    return blocks

def collect(project,build,source,first,last):
    pf=config_calls._load_project_facts(); plats=config_calls._load_platforms(); backs=config_calls._load_backends()
    writes=config_calls.collect_file(pf,plats,backs,project,build,source,[])
    writes=[w for w in writes if w["kind"]=="register" and first<=w["line"]<=last]
    if not writes: raise RuntimeError(f"no register writes at {source}:{first}-{last}")
    compiler,flags=project_facts.compile_command(project,build,source=source)
    platform=platforms.for_compiler(compiler); family=platform["family_kind"]
    source_path=resolve_in_project(project,source)
    if source_path is None: raise FileNotFoundError(f"no linked or project source {source}")
    include=[str(source_path)]
    defs=reg_decode._dump_macros(compiler," ".join(flags),include,family,str(project/build))
    reg_decode.backends_evaluate=(backs.clang.evaluate if family=="clang" else backs.gnu_evaluate if family=="gnu" else backs.ti_legacy.evaluate)
    sdk_incs=[i for i in doc_lookup.macro_dump(project,build,source)[1] if not str(i).startswith(str(project))]
    docsets=doc_lookup.index_docs(" ".join(sdk_incs))
    out=[]; queries=[]; addr_keys={}
    for w in writes:
        reg=register_name(w["target"]); value=w["value_int"]
        instance=w["target"].split("->",1)[0]
        modules,index_regs=_module_rows(docsets,instance,reg)
        index_fields={f["name"] for _,_,r in index_regs for f in r.get("fields",[])}
        reg_macro,macro_candidates=choose_register_macro(reg,defs,index_fields)
        decoded=reg_decode.decode_register(reg_macro,value,defs,compiler," ".join(flags),include,str(project/build)) if value is not None and reg_macro else None
        if decoded is None: decoded={"register":reg_macro or reg,"value":value,"fields":[],"error":"register macro ambiguous or value has no field macros"}
        addr_key="@&"+w["target"]; addr_keys[w["line"]]=addr_key; queries.append((addr_key,addr_key))
        if reg_macro: queries.append((reg,reg_macro))
        if w["op"]!="=":
            rhs_names=set(re.findall(r"\b[A-Za-z_]\w*\b",w["value"] or ""))
            decoded["fields"]=[f for f in decoded.get("fields",[]) if any(
                n==f"{reg_macro}_{f['field']}_MASK" or n==f"{reg_macro}_{f['field']}_M" or
                n.startswith(f"{reg_macro}_{f['field']}_") for n in rhs_names)]
            w["write_semantics"]="read-modify-write: other fields unchanged"
        for f in decoded.get("fields",[]):
            macro=f"{reg_macro}_{f['field']}"
            enum=f.get("name")
            queries.append((f"{reg}.{f['field']}",f"{macro}_{enum}" if enum else f"{reg}.{f['field']}"))
        w["register"]=reg; w["register_macro"]=reg_macro; w["macro_candidates"]=macro_candidates
        w["index_modules"]=sorted(m for m in modules if m); w["decoded"]=decoded
        out.append(w)
    docs=docs_for(project,build,source,[q for pair in queries for q in pair])
    for w in out:
        reg=w["register"]; decoded=w["decoded"]
        reg_macro=w["register_macro"]
        addr_lines=docs.get(addr_keys[w["line"]],[])
        addr_candidates=_address_records(addr_lines,reg,w["target"].split("->",1)[0])
        selected=[x for x in addr_candidates if x[0]==reg and x[1]==w["target"].split("->",1)[0]]
        if len(selected)==1:
            w["register_document"]=[selected[0][2]]; w["document_match"]="address"
            doc_register_fields=[line for line in addr_lines if _doc_line(line).startswith(f"{reg}.")]
        elif len(addr_candidates)>1:
            labels=sorted({f"{r} ({inst})" for r,inst,_ in addr_candidates})
            w["register_document"]=["ambiguous (candidates: "+", ".join(labels)+")"]
            w["document_match"]="ambiguous"
            doc_register_fields=[]
        elif modules and index_regs:
            exact=[(d,m,r) for d,m,r in index_regs if r["register"]==reg and (not modules or r.get("module") in modules)]
            if len(exact)==1:
                d,m,r=exact[0]; w["register_document"]=[_record_index_doc(d,m,r)]; w["document_match"]="module/name"
                doc_register_fields=[_record_index_doc(d,m,r,f) for f in r.get("fields",[]) if not f["name"].startswith("RESERVED")]
            elif len(exact)>1:
                w["register_document"]=["ambiguous (candidates: "+", ".join(sorted(f"{d}:{r['module']}.{r['register']}" for d,m,r in exact))+")"]
                w["document_match"]="ambiguous"; doc_register_fields=[]
            else:
                w["register_document"]=["no document text (no document match)"]; w["document_match"]="absent"; doc_register_fields=[]
        elif len(addr_candidates)==1:
            w["register_document"]=[addr_candidates[0][2]]; w["document_match"]="address"; doc_register_fields=[]
        else:
            w["register_document"]=["no document text (no document match)"]; w["document_match"]="absent"; doc_register_fields=[]
        w["read_modify_write"]=w.get("write_semantics")
        for f in decoded.get("fields",[]):
            macro=f"{reg_macro}_{f['field']}"
            q=(f"{macro}_{f['name']}" if macro+"_MASK" in defs and f.get("name") else f"{reg}.{f['field']}")
            field_match=[line for line in doc_register_fields if _doc_line(line).startswith(f"{reg}.{f['field']} ")]
            candidates=field_match or docs.get(q,[])+docs.get(f"{reg}.{f['field']}",[])
            f["document_text"]=list(dict.fromkeys(candidates)) or ["no document text"]
        w["document_queries"]=list(dict.fromkeys(q for _,q in queries))
    return out

def main():
    p=argparse.ArgumentParser();p.add_argument("project");p.add_argument("--build",required=True);p.add_argument("cite",help="FILE:LINE-LINE");p.add_argument("--json",action="store_true");a=p.parse_args()
    try:
        file,spans=a.cite.rsplit(":",1); project=Path(a.project).expanduser().resolve()
        pairs=[(int(x.split("-",1)[0]),int(x.split("-",1)[-1])) for x in spans.split(",")]
        rows,empty=[],[]
        for first,last in pairs:                              # a span without writes does not hide the writes of the others
            try: rows+=collect(project,a.build,file,first,last)
            except RuntimeError as e:
                if not str(e).startswith("no register writes"): raise
                empty.append(str(e))
        if not rows: raise RuntimeError("; ".join(empty))
        for e in empty: print(f"write_meaning: {e}",file=sys.stderr)
    except Exception as e: print(f"write_meaning: {e}",file=sys.stderr);return 2
    for w in rows:
        w["fact"]=ledger.record_fact("write_meaning",sys.argv[1:],"write",str(resolve_in_project(project,file) or (project/file).resolve()),w["line"],w["line"],w["target"],w["value_int"] if w["value_int"] is not None else w["value"],text=f"{w['target']} {w['op']} {w['value']}",name=w["function"]+"()",build=a.build)
    if a.json: print(json.dumps({"writes":rows},indent=2));return 0
    for w in rows:
        print(f"{w['file']}:{w['line']} {w['target']} {w['op']} {w['value']} = {w['value_int']!r}")
        if w.get("write_semantics"): print(f"  {w['write_semantics']}")
        print(f"  register: {'; '.join(w['register_document'])}")
        for f in w["decoded"].get("fields",[]):
            print(f"  {f['field']}={f['value']}"+(f" ({f['name']})" if f.get("name") else "")+": "+"; ".join(f["document_text"]))
    return 0
if __name__=="__main__": raise SystemExit(main())
