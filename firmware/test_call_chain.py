import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE=Path(__file__).resolve().parent
BOOT=Path("/home/andre/workspace_ccstheia/drone/escape32_boot_lp-am13e230x")

def run(project,file,function,*opts):
    return subprocess.run([sys.executable,str(HERE/"call_chain.py"),str(project),"--build","Release_TIMER",file,function,*opts,"--json"],capture_output=True,text=True,timeout=600)

@unittest.skipUnless((BOOT/"Release_TIMER/makefile").is_file(),"escape32_boot missing")
class CallChain(unittest.TestCase):
    def test_syscfg_chain_and_clock(self):
        p=run(BOOT,"src/io.c","initio","--depth","2","--clock-hz","32000000")
        self.assertEqual(p.returncode,0,p.stderr)
        rows=json.loads(p.stdout)["calls"]
        self.assertTrue(any(r["caller"]=="initio" and r["callee"]=="SYSCFG_DL_SYSTICK_init" for r in rows))
        call=next(r for r in rows if r["callee"]=="DL_SYSTICK_init")
        self.assertEqual((call["call"],call["file"],call["line"]),("DL_SYSTICK_init(16000000)","Release_TIMER/syscfg/ti_sdk_dl_config.c",235))
        self.assertEqual(call["derived"]["seconds"],0.5)

    def test_depths_and_unknown(self):
        one=run(BOOT,"src/io.c","initio","--depth","1")
        two=run(BOOT,"src/io.c","initio","--depth","2")
        self.assertEqual(one.returncode,0,one.stderr); self.assertEqual(two.returncode,0,two.stderr)
        self.assertGreater(len(json.loads(two.stdout)["calls"]),len(json.loads(one.stdout)["calls"]))
        bad=run(BOOT,"src/io.c","missing_function","--depth","1")
        self.assertNotEqual(bad.returncode,0); self.assertIn("not found",bad.stderr)

    def test_clock_from_ledger(self):
        with tempfile.TemporaryDirectory(prefix="call_chain_ledger_") as d:
            root=Path(d)
            (root/"runs.jsonl").write_text(json.dumps({"id":"R1","tool":"syscfg_run","version":"","argv":[],"cwd":"","time":""})+"\n")
            (root/"facts.jsonl").write_text(json.dumps({"id":"F1","run":"R1","kind":"value","subject":"MCLK_FREQ_HZ","value":32000000,"file":"","first":0,"name":"MCLK_FREQ_HZ"})+"\n")
            (root/"snapshot.json").write_text("{}")
            env=dict(os.environ,LEDGER_DIR=d)
            p=subprocess.run([sys.executable,str(HERE/"call_chain.py"),str(BOOT),"--build","Release_TIMER","src/io.c","initio","--depth","2","--clock-from-ledger","--json"],capture_output=True,text=True,timeout=600,env=env)
            self.assertEqual(p.returncode,0,p.stderr)
            data=json.loads(p.stdout)
            call=next(r for r in data["calls"] if r["callee"]=="DL_SYSTICK_init")
            self.assertEqual(call["derived"]["seconds"],0.5)
            facts=[json.loads(line) for line in (root/"facts.jsonl").read_text().splitlines()]
            self.assertIn("call",[f["kind"] for f in facts])
            self.assertIn("derived",[f["kind"] for f in facts])

    def test_clock_found_in_the_ledger_without_a_flag_and_unknown_says_ticks(self):
        # v2r19 2026-11-25: the model read DL_SYSTICK_init(16000000) as 16 MHz because no clock was given
        with tempfile.TemporaryDirectory(prefix="call_chain_auto_") as d:
            root=Path(d)
            (root/"runs.jsonl").write_text(json.dumps({"id":"R1","tool":"syscfg_run","version":"","argv":[],"cwd":"","time":""})+"\n")
            (root/"facts.jsonl").write_text(json.dumps({"id":"F1","run":"R1","kind":"value","subject":"MCLK_FREQ_HZ","value":32000000,"file":"","first":0,"name":"MCLK_FREQ_HZ"})+"\n")
            (root/"snapshot.json").write_text("{}")
            run=lambda env: subprocess.run([sys.executable,str(HERE/"call_chain.py"),str(BOOT),"--build","Release_TIMER","src/io.c","initio","--depth","2"],capture_output=True,text=True,env=env)
            p=run(dict(os.environ,LEDGER_DIR=d))
            self.assertEqual(p.returncode,0,p.stderr); self.assertIn("16000000 / 32000000.0 = 0.5 s",p.stdout)
        with tempfile.TemporaryDirectory(prefix="call_chain_none_") as d:
            p=run(dict(os.environ,LEDGER_DIR=d))
            self.assertIn("in TICKS, not a frequency",p.stdout)

    def test_a_clock_given_by_hand_loses_to_the_project_clock(self):
        # v2r26 2026-11-25: --clock-hz 16000000 (a guess) gave "1.0 s"; the ledger's MCLK_FREQ_HZ is 32 MHz
        with tempfile.TemporaryDirectory(prefix="call_chain_hand_") as d:
            root=Path(d)
            (root/"runs.jsonl").write_text(json.dumps({"id":"R1","tool":"syscfg_run","version":"","argv":[],"cwd":"","time":""})+"\n")
            (root/"facts.jsonl").write_text(json.dumps({"id":"F1","run":"R1","kind":"value","subject":"MCLK_FREQ_HZ","value":32000000,"file":"","first":0,"name":"MCLK_FREQ_HZ"})+"\n")
            (root/"snapshot.json").write_text("{}")
            p=subprocess.run([sys.executable,str(HERE/"call_chain.py"),str(BOOT),"--build","Release_TIMER","src/io.c","initio","--depth","2","--clock-hz","16000000"],capture_output=True,text=True,env=dict(os.environ,LEDGER_DIR=d))
            self.assertEqual(p.returncode,0,p.stderr); self.assertIn("0.5 s",p.stdout); self.assertNotIn("1.0 s",p.stdout); self.assertIn("using the ledger value",p.stderr)

    def test_inline_function_body_in_a_header_is_followed(self):
        # 2026-11-25: DL_SYSTICK_init is `static inline` in a driverlib header: it was reported "no body"
        p=run(BOOT,"Release_TIMER/syscfg/ti_sdk_dl_config.c","SYSCFG_DL_SYSTICK_init","--depth","3","--clock-hz","32000000")
        self.assertEqual(p.returncode,0,p.stderr); self.assertIn("dl_systick.h",p.stdout); self.assertIn("SysTick->LOAD",p.stdout); self.assertIn("period - ",p.stdout)

    def test_temporary_two_level_ast_chain(self):
        clang=shutil.which("clang")
        ast_flags=[]
        if not clang:
            sys.path.insert(0,str(HERE)); import project_facts
            clang,ast_flags=project_facts.compile_command(BOOT,"Release_TIMER",source="src/io.c")
        self.assertTrue(clang)
        with tempfile.TemporaryDirectory(prefix="call_chain_test_") as d:
            src=Path(d)/"chain.c"
            src.write_text("int leaf(int x) { return x + 1; }\nint middle(int x) { return leaf(x); }\nint root(int x) { return middle(x); }\n")
            proc=subprocess.run([clang,*ast_flags,"-fsyntax-only","-Xclang","-ast-dump=json",str(src)],capture_output=True,text=True)
            self.assertEqual(proc.returncode,0,proc.stderr)
            sys.path.insert(0,str(HERE)); import c_facts,call_chain
            tu=c_facts._parse_concatenated_json(proc.stdout)[0]
            funcs={n["name"]:n for n in tu.get("inner",[]) or [] if n.get("kind")=="FunctionDecl" and n.get("name")}
            text=src.read_text()
            a=call_chain.call_rows(funcs["root"],text,"chain.c","root")
            b=call_chain.call_rows(funcs["middle"],text,"chain.c","middle")
            self.assertEqual(a[0]["callee"],"middle"); self.assertEqual(b[0]["callee"],"leaf")

if __name__=="__main__": unittest.main()
