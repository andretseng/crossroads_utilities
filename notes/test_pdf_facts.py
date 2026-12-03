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
        self.assertRegex(head, r"ALL pages of am2754-q1\.pdf that match \(\d+ of \d+ pages\)")
        self.assertRegex(head, r"p\.95: .*6\.12\.4\.1\.2")
        self.assertRegex(head, r"p\.99: .*Not Used")

    def test_nothing_found_tells_the_model_to_stop_not_to_infer(self):
        # Idc_A 2026-12-02: a part feature the datasheet does not contain was described anyway (run 10 DRV8300 65%/100%)
        p = subprocess.run([sys.executable, str(HERE / "pdf_facts.py"), str(PDF), "find", "zzqxnonexistentphrase"], capture_output=True, text=True, timeout=600)
        self.assertEqual(p.returncode, 3)
        self.assertIn("NOT FOUND", p.stdout)
        self.assertIn("write nothing about it in the answer", p.stdout)

    def test_too_many_pages_is_refused(self):
        p = subprocess.run([sys.executable, str(HERE / "pdf_facts.py"), str(PDF), "pages", "1-30"], capture_output=True, text=True, timeout=600)
        self.assertEqual(p.returncode, 2)


if __name__ == "__main__":
    unittest.main()


class Outline(unittest.TestCase):
    """2026-12-03: project_facts prints this outline instead of a harness gate forcing a datasheet read."""
    def test_headings_once_with_first_page_and_no_toc_lines(self):
        import pdf_facts as P
        pages = ["1 Features\nx", "Contents  8.3 Feature Description ........ 14", "8.3 Feature Description\ntext", "8.3 Feature Description\n8.3.1 Mode Pin\n"]
        orig = P.pages_of
        P.pages_of = lambda pdf: pages
        try:
            out = P.outline(Path("/x.pdf"))
        finally:
            P.pages_of = orig
        # single-number headings ("1 Features") are not headings to headings_for (its rule, unchanged)
        self.assertEqual(out, ["p.3  8.3 Feature Description", "p.4  8.3.1 Mode Pin"])
