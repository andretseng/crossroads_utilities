"""GNU C constant-expression evaluation using the compiler's emitted assembly."""
from __future__ import annotations
import re
import subprocess
import tempfile
from pathlib import Path
from . import CompileError
from .clang import _shlex_split, _write_probe_cexpr

def evaluate(compiler, args, exprs, includes, workdir):
    with tempfile.TemporaryDirectory(prefix='c_eval_gnu_') as td:
        probe=_write_probe_cexpr(Path(td),exprs,includes)
        cmd=[compiler,*(_shlex_split(args) if args else []),'-S','-o','-',str(probe)]
        p=subprocess.run(cmd,cwd=str(workdir),capture_output=True,text=True,timeout=300)
        if p.returncode or re.search(r'\berror:',p.stderr): raise CompileError(p.stderr or 'gcc assembly evaluation failed')
        found={}; current=None; words=[]
        for line in p.stdout.splitlines()+["__end_probe:"]:
            m=re.search(r"__e(\d+):",line)
            if m:
                current=int(m.group(1)); words=[]; continue
            if current is not None:
                if not words and re.search(r"^\s*\.(?:zero|space|skip)\s+\d+", line):    # a zero value is emitted as zero-fill, not as .word (2026-11-25: c_eval could not say 0)
                    found[current]=0; current=None; continue
                q=re.search(r"^\s*\.(quad|word|long)\s+(-?(?:0x[0-9a-fA-F]+|\d+))",line)
                if q:
                    width={"quad":8,"long":4,"word":4}[q.group(1)]
                    words.append((int(q.group(2),0),width))
                    if sum(w for _,w in words)>=8:
                        value=sum((v & ((1<<(8*w))-1)) << (8*sum(x for _,x in words[:i])) for i,(v,w) in enumerate(words[:2]))
                        if value & (1<<63): value-=1<<64
                        found[current]=value; current=None
        if len(found)!=len(exprs): raise CompileError(f'gcc emitted {len(found)} constants, expected {len(exprs)}')
        return [found[i] for i in range(1,len(exprs)+1)]

def evaluate_one(compiler,args,expr,includes,workdir):
    return evaluate(compiler,args,[expr],includes,workdir)[0]
