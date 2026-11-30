import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import doc_lookup


class DocLookupEvidence(unittest.TestCase):
    def test_vault_line_is_printed_without_a_fact_and_index_remains_a_fact(self):
        reg = {"register": "CTRCTL", "base_name": "CTRCTL", "fields": [],
               "offset": 0, "reset": "0", "description": "timer control", "page": 7}
        with (patch.object(doc_lookup, "macro_dump", return_value=({}, [])),
              patch.object(doc_lookup, "known_names", return_value={"fields": [], "registers": []}),
              patch.object(doc_lookup, "chip_dirs", return_value=[]),
              patch.object(doc_lookup, "index_docs", return_value=[("TRM", {"pdf": "trm.pdf"}, [reg])]),
              patch.object(doc_lookup, "vault_lines", return_value=[(Path("chip.md"), 12, "CTRCTL note", "CTRCTL")]),
              patch.object(doc_lookup.ledger, "record_fact", return_value="F1") as record):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                rc = doc_lookup.main(["/tmp/project", "--build", "Debug", "--source", "main.c", "CTRCTL"])
        self.assertEqual(rc, 0)
        self.assertIn("[F1] TRM p.7", output.getvalue())
        self.assertIn("vault (knowledge, not evidence): chip.md:12: CTRCTL note", output.getvalue())
        self.assertEqual(record.call_count, 1)
        self.assertEqual(record.call_args.args[3], "trm.pdf")

    def test_index_match_succeeds_without_a_vault_note(self):
        reg = {"register": "CTRCTL", "base_name": "CTRCTL", "fields": [],
               "offset": 0, "reset": "0", "description": "timer control", "page": 7}
        with (patch.object(doc_lookup, "macro_dump", return_value=({}, [])),
              patch.object(doc_lookup, "known_names", return_value={"fields": [], "registers": []}),
              patch.object(doc_lookup, "chip_dirs", return_value=[]),
              patch.object(doc_lookup, "index_docs", return_value=[("TRM", {"pdf": "trm.pdf"}, [reg])]),
              patch.object(doc_lookup, "vault_lines", return_value=[]),
              patch.object(doc_lookup.ledger, "record_fact", return_value="F1") as record):
            with contextlib.redirect_stdout(io.StringIO()):
                rc = doc_lookup.main(["/tmp/project", "--build", "Debug", "--source", "main.c", "CTRCTL"])
        self.assertEqual(rc, 0)
        self.assertEqual(record.call_count, 1)


if __name__ == "__main__":
    unittest.main()
