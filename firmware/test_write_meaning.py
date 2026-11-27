import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
BOOT=Path("/home/andre/workspace_ccstheia/drone/escape32_boot_lp-am13e230x")

def run(cite,env=None):
    return subprocess.run([sys.executable,str(HERE/"write_meaning.py"),str(BOOT),"--build","Release_TIMER",cite,"--json"],capture_output=True,text=True,timeout=600,env=env)

@unittest.skipUnless((BOOT/"Release_TIMER/makefile").is_file(),"escape32_boot missing")
class WriteMeaning(unittest.TestCase):
    def test_ctrctl_decodes_and_joins_am13_trm(self):
        with tempfile.TemporaryDirectory(prefix="write_meaning_facts_") as d:
            p=run("src/io.c:54-54",dict(os.environ,LEDGER_DIR=d))
            facts=[json.loads(line) for line in (Path(d)/"facts.jsonl").read_text().splitlines()]
            self.assertIn("write",[f["kind"] for f in facts])
            self.assertIn("doc",[f["kind"] for f in facts])
        self.assertEqual(p.returncode,0,p.stderr)
        row=json.loads(p.stdout)["writes"][0]
        self.assertEqual(row["value_int"],0x20002023)
        fields={f["field"]:f for f in row["decoded"]["fields"]}
        self.assertEqual(fields["CM"]["name"],"UP")
        self.assertEqual(fields["REPEAT"]["name"],"REPEAT_1")
        self.assertEqual(fields["EN"]["name"],"ENABLED")
        self.assertIn("CZC",fields)
        self.assertTrue(any("SPRUJF2A p." in line for line in row["register_document"]))
        for field in ("CM","REPEAT","EN","CZC"):
            self.assertTrue(any("SPRUJF2A p." in line for line in fields[field]["document_text"]))

    def test_ccact_and_ccctl_writes(self):
        p=run("src/io.c:44-46")
        self.assertEqual(p.returncode,0,p.stderr)
        rows=json.loads(p.stdout)["writes"]
        targets={r["register"] for r in rows}
        self.assertIn("CCCTL_01",targets); self.assertIn("CCACT_01",targets)
        self.assertTrue(all(r["decoded"]["fields"] for r in rows))

    def test_ctr_uses_instance_address_not_short_name(self):
        p=run("src/io.c:53-53")
        self.assertEqual(p.returncode,0,p.stderr)
        row=json.loads(p.stdout)["writes"][0]
        self.assertEqual(row["register_macro"],"GPTIMER_CTR")
        self.assertTrue(any("CTR (TIMG4," in d and "TIMER counter register" in d for d in row["register_document"]))
        self.assertFalse(any("I2CC Control Register" in d for d in row["register_document"]))
        self.assertEqual([f["field"] for f in row["decoded"]["fields"]],["CCTR"])

    def test_compound_write_only_reports_rhs_fields(self):
        p=run("src/io.c:51-51")
        self.assertEqual(p.returncode,0,p.stderr)
        row=json.loads(p.stdout)["writes"][0]
        self.assertEqual([f["field"] for f in row["decoded"]["fields"]],["CCOND"])
        self.assertEqual(row["write_semantics"],"read-modify-write: other fields unchanged")

    def test_ambiguous_short_register_macro(self):
        from write_meaning import choose_register_macro
        defs={"GPTIMER_CTR_CCTR_MASK":"0xffff","I2C_CTR_FRM_MASK":"1"}
        macro,candidates=choose_register_macro("CTR",defs)
        self.assertIsNone(macro)
        self.assertEqual(set(candidates),{"GPTIMER_CTR","I2C_CTR"})

    def test_register_without_document_text(self):
        with tempfile.TemporaryDirectory(prefix="write_meaning_no_docs_") as d:
            env=dict(os.environ,VAULT=d,REGISTER_INDEX_DIR=d)
            p=run("src/io.c:123-123",env)
        self.assertEqual(p.returncode,0,p.stderr)
        row=json.loads(p.stdout)["writes"][0]
        self.assertTrue(any("no document text" in text for text in row["register_document"]))

    def test_unknown_line_fails_loudly(self):
        p=run("src/io.c:9999-9999")
        self.assertNotEqual(p.returncode,0)
        self.assertIn("no register writes",p.stderr)

if __name__=="__main__": unittest.main()
