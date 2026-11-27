import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
PDF = Path.home() / "llm-wiki/RAW/am2754-q1.pdf"


@unittest.skipUnless(PDF.is_file(), "AM275x datasheet missing")
class Pdf(unittest.TestCase):
    def test_a_document_line_becomes_a_doc_fact_with_its_page(self):
        # AM275x 2026-11-26: the unused-oscillator wiring is document text and had no fact
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.run([sys.executable, str(HERE / "pdf_facts.py"), str(PDF), "find", r"WKUP_LFOSC0 is not used"], capture_output=True, text=True, timeout=600, env={**os.environ, "LEDGER_DIR": d})
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("p.99", p.stdout)
            sys.path.insert(0, str(HERE.parent / "ledger"))
            import ledger
            facts = ledger._read(Path(d), ledger.FACTS)
            self.assertTrue(any(f["kind"] == "doc" and f.get("page") == 99 for f in facts), facts)

    def test_find_lists_every_matching_page_with_its_section_before_any_text(self):
        # AM275x v2r2: the pages with the answer were past the shown blocks
        p = subprocess.run([sys.executable, str(HERE / "pdf_facts.py"), str(PDF), "find", "oscillator", "--limit", "1"], capture_output=True, text=True, timeout=600)
        head = p.stdout.split("am2754-q1.pdf p.", 1)[0]
        self.assertIn("ALL pages that match", head)
        self.assertRegex(head, r"p\.95: .*6\.12\.4\.1\.2")
        self.assertRegex(head, r"p\.99: .*Not Used")

    def test_two_searches_of_one_page_do_not_conflict(self):
        # AM275x v2r3: FACT CONFLICT between two blocks of the same page
        with tempfile.TemporaryDirectory() as d:
            for grep in ("Not Used", "LVCMOS"):
                subprocess.run([sys.executable, str(HERE / "pdf_facts.py"), str(PDF), "pages", "99", "--grep", grep], capture_output=True, text=True, timeout=600, env={**os.environ, "LEDGER_DIR": d})
            r = subprocess.run([sys.executable, str(HERE.parent / "ledger/ledger.py"), "verify", "--replay", "0"], capture_output=True, text=True, timeout=600, env={**os.environ, "LEDGER_DIR": d})
            self.assertNotIn("FACT CONFLICT", r.stdout)

    def test_too_many_pages_is_refused(self):
        p = subprocess.run([sys.executable, str(HERE / "pdf_facts.py"), str(PDF), "pages", "1-30"], capture_output=True, text=True, timeout=600)
        self.assertEqual(p.returncode, 2)


if __name__ == "__main__":
    unittest.main()
