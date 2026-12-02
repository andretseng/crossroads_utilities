#!/usr/bin/env python3
"""Unit tests for fact_blocks.py (dependency closure, deduplication, and size cap)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fact_blocks


class FactBlocksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()) / "facts.jsonl"
        rows = [
            {"id": "F1", "kind": "value", "subject": "P", "value": 1666, "file": "/p/a.c", "first": 10, "text": "P = 1666"},
            {"id": "F2", "kind": "line", "file": "/p/svgen.h", "first": 165, "text": "compiled: *pVa = va_pu - vcom_pu;"},
            {"id": "F3", "kind": "derived", "file": "/p/svgen.h", "first": 160, "subject": "source relation", "text": "SOURCE RELATION: sum = (-3)*vcom_pu"},
            {"id": "F4", "kind": "call", "file": "/p/main.c", "first": 169, "name": "updateGlobalVariables()", "text": "main() calls step() [> 60]"},
            {"id": "F5", "kind": "value", "subject": "P", "value": 1666, "file": "/p/a.c", "first": 10, "text": "P = 1666"},
            {"id": "F6", "kind": "derived", "file": "/p/main.c", "first": 169, "name": "updateGlobalVariables()", "subject": "updateGlobalVariables() interrupt masking", "text": "Snapshot coherence: not established"},
            {"id": "F7", "kind": "derived", "file": "/p/svgen.h", "first": 400, "name": "unrelatedHelper()", "subject": "setter of x", "text": "unrelated setter"},
        ]
        self.tmp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    def test_expand_ids_and_dependency_closure(self):
        facts = fact_blocks.load_facts(self.tmp)
        ids, added = fact_blocks.close_dependencies(facts, ["F2", "F4"])
        self.assertEqual(added, ["F3", "F6"])
        self.assertNotIn("F7", added)
        out = fact_blocks.render_blocks(facts, ids)
        self.assertIn("### Derived Relations, Hardware Context & Concurrency", out)
        self.assertIn("**[F3]** `svgen.h:160`: SOURCE RELATION: sum = (-3)*vcom_pu", out)
        self.assertIn("**[F6]** `main.c:169`", out)

    def test_summary_dedup_priority_and_byte_cap(self):
        facts = fact_blocks.load_facts(self.tmp)
        sids = fact_blocks.summary_ids(facts)
        # F5 duplicates F1 and is dropped; derived (F3, F6, F7) come before call (F4) and value (F1).
        self.assertEqual(sids, ["F3", "F6", "F7", "F4", "F1"])
        page1 = fact_blocks.render_blocks(facts, sids, max_bytes=180, offset=0)
        self.assertIn("F3", page1)
        self.assertIn("[TRUNCATED:", page1)
        self.assertIn("--offset", page1)

    def test_missing_id_raises(self):
        with self.assertRaises(KeyError):
            fact_blocks.render_blocks(fact_blocks.load_facts(self.tmp), ["F999"])

    def test_cli_out_writes_artifact(self):
        out_path = self.tmp.parent / "blocks.md"
        rc = fact_blocks.main(["F2", "--ledger", str(self.tmp), "--out", str(out_path)])
        self.assertEqual(rc, 0)
        text = out_path.read_text(encoding="utf-8")
        self.assertIn("auto-included 1 prerequisite derived fact(s): F3", text)
        self.assertIn("**[F3]** `svgen.h:160`: SOURCE RELATION: sum = (-3)*vcom_pu", text)

    def test_out_prints_the_final_answer_note_but_does_not_write_it_to_the_file(self):
        import contextlib, io
        out_path = self.tmp.parent / "blocks2.md"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(fact_blocks.main(["F2", "--ledger", str(self.tmp), "--out", str(out_path)]), 0)
        self.assertIn("do not write fact ids", buf.getvalue())
        self.assertIn(str(out_path), buf.getvalue())
        self.assertTrue(buf.getvalue().rstrip().endswith("in the answer text."))      # last thing the model reads before it writes
        self.assertNotIn("do not write fact ids", out_path.read_text(encoding="utf-8"))

    def test_browsing_without_out_has_no_note(self):
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(fact_blocks.main(["F2", "--ledger", str(self.tmp)]), 0)
        self.assertNotIn("do not write fact ids", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
