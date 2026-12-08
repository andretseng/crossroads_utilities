import os
import subprocess
import tempfile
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


HERE = Path(__file__).resolve().parent
E63 = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"


@unittest.skipUnless((E63 / "Debug/syscfg").is_dir(), "e63 Debug build missing")
class RegisterFieldsWithoutPaging(unittest.TestCase):
    """2026-12-04 e63 runs: 51 TRM page reads for field encodings this tool holds (--source was required; a register name printed one line)."""

    def run_tool(self, *idents):
        return subprocess.run([sys.executable, str(HERE / "doc_lookup.py"), str(E63), "--build", "Debug", *idents],
                              capture_output=True, text=True, timeout=300, cwd=str(E63))

    def test_source_defaults_to_the_generated_file(self):
        r = self.run_tool("SOCSEL.SOCA_SEL")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("SPRUJF2A p.1265: SOCSEL.SOCA_SEL [4:0]", r.stdout)

    def test_register_name_lists_every_field(self):
        out = self.run_tool("TZSEL").stdout
        self.assertIn("TZSEL.OST2 [17]", out)
        self.assertIn("TZSEL.CBC1 [0]", out)

    def test_field_encoding_is_printed_whole(self):
        out = self.run_tool("SOCSEL.SOCA_SEL").stdout
        self.assertIn("counter equal to CMPC when the timer is incrementing", out)


@unittest.skipUnless((E63 / "Debug/syscfg").is_dir(), "e63 Debug build missing")
class MissingIndexIsBuilt(unittest.TestCase):
    """2026-12-07: the index lives in ~/.local/share/register_index and is absent on a new machine; doc_lookup then found nothing."""

    def run_tool(self, index_dir, pdf_dir, *idents):
        env = dict(os.environ, REGISTER_INDEX_DIR=str(index_dir), TRM_PDF_DIR=str(pdf_dir))
        return subprocess.run([sys.executable, str(HERE / "doc_lookup.py"), str(E63), "--build", "Debug", *idents],
                              capture_output=True, text=True, timeout=600, cwd=str(E63), env=env)

    def test_a_missing_index_is_built_from_the_pdf_and_gives_the_same_answer(self):
        pdfs = Path(os.environ.get("TRM_PDF_DIR", Path.home() / "llm-wiki/RAW"))
        if not (pdfs / "sprujf2a.pdf").is_file():
            self.skipTest(f"AM13 TRM PDF not at {pdfs}")
        with tempfile.TemporaryDirectory() as d:
            r = self.run_tool(d, pdfs, "SOCSEL.SOCA_SEL")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("register index SPRUJF2A was missing: built from", r.stderr)
            self.assertIn("SPRUJF2A p.1265: SOCSEL.SOCA_SEL [4:0]", r.stdout)
            self.assertTrue((Path(d) / "sprujf2a.jsonl").is_file())
            self.assertNotIn("SPRUJ94B", r.stderr)                       # only the build's own chip is built
            again = self.run_tool(d, pdfs, "SOCSEL.SOCA_SEL")           # built once: the second run finds it
            self.assertNotIn("was missing", again.stderr)

    def test_a_missing_pdf_is_said_not_skipped(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as empty:
            r = self.run_tool(d, empty, "SOCSEL.SOCA_SEL")
            self.assertIn("register index SPRUJF2A (am13e230x) is missing and its PDF is not at", r.stderr)
            self.assertNotIn("SPRUJF2A p.1265", r.stdout)
