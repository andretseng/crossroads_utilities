import subprocess, sys, tempfile, unittest, uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = Path("/tmp/pi_notes")
VAULT = Path.home() / "llm-wiki"


def run(*args):
    return subprocess.run([sys.executable, str(HERE / "vault_note.py"), *args, "--dry-run"], capture_output=True, text=True, timeout=600)


class VaultNote(unittest.TestCase):
    """2026-12-04: Pi's English report becomes a vault-format ZH-TW note only through deterministic checks; a failing note is not written."""
    def setUp(self):
        self.name = f"test_{uuid.uuid4().hex[:8]}.md"
        self.en = Path(tempfile.mkdtemp()) / "report.md"

    def tearDown(self):
        for f in (OUT / self.name, OUT / (self.name[:-3] + ".en.md")):
            f.unlink(missing_ok=True)

    def test_good_report_gets_frontmatter_and_is_written(self):
        self.en.write_text("# Trip path\n\nPB13 feeds TZ2 through INPUTXBAR2.\n", encoding="utf-8")
        r = run(str(self.en), "--title", "E63 trip", "--tags", "E63,MCPWM", "--source", "escape32 e63 Debug", "--name", self.name)
        self.assertEqual(r.returncode, 0, r.stderr)
        note = (OUT / self.name).read_text(encoding="utf-8")
        self.assertTrue(note.startswith("---\ntitle: E63 trip\ndate: "))
        self.assertIn("tags: [E63, MCPWM]", note)
        self.assertIn("source: escape32 e63 Debug", note)
        self.assertTrue((OUT / (self.name[:-3] + ".en.md")).is_file())

    def test_unresolved_wikilink_blocks_the_note(self):
        self.en.write_text("See [[No such note anywhere 9f3e]].\n", encoding="utf-8")
        r = run(str(self.en), "--title", "x", "--tags", "t", "--name", self.name)
        self.assertEqual(r.returncode, 3)
        self.assertIn("wikilink", r.stderr)
        self.assertFalse((OUT / self.name).exists())

    def test_missing_root_folder_is_refused(self):
        # 2026-12-04 Pi run passed --root /home/andre/workspace_ccsttheia/... (typo) and the note was still written
        self.en.write_text("body\n", encoding="utf-8")
        r = run(str(self.en), "--title", "x", "--tags", "t", "--name", self.name, "--root", "/nonexistent_ccsttheia_7d1")
        self.assertEqual(r.returncode, 2)
        self.assertIn("is not a folder", r.stderr)
        self.assertFalse((OUT / self.name).exists())

    def test_report_with_its_own_frontmatter_is_refused(self):
        self.en.write_text("---\ntitle: x\n---\nbody\n", encoding="utf-8")
        r = run(str(self.en), "--title", "x", "--tags", "t", "--name", self.name)
        self.assertEqual(r.returncode, 2)


@unittest.skipUnless((VAULT / "RAW/E63_Gan_ESC_2026_1203.pdf").is_file(), "vault RAW pdf missing")
class AttachmentLink(unittest.TestCase):
    """2026-12-04: [[RAW/x.pdf]] is a valid Obsidian link; note_check called it unresolved because it only indexed .md files."""
    def test_pdf_link_resolves(self):
        sys.path.insert(0, str(HERE))
        from note_check import _wikilink_findings
        self.assertEqual(_wikilink_findings("[[RAW/E63_Gan_ESC_2026_1203.pdf]] [[E63_Gan_ESC_2026_1203.pdf]]", VAULT), [])
        self.assertEqual(len(_wikilink_findings("[[RAW/none_7c1.pdf]]", VAULT)), 1)


if __name__ == "__main__":
    unittest.main()
