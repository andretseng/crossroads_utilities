import subprocess, sys, tempfile, unittest
from pathlib import Path
TOOL = Path(__file__).resolve().parent / "find_name.py"

class T(unittest.TestCase):
    def test_comments_are_not_searched_or_shown(self):
        d = Path(tempfile.mkdtemp()); (d / "src").mkdir()
        (d / "src" / "io.c").write_text("int x = IO_CC; // Half-bit time\n/* IO_CC in a comment */\nint y;\n")
        out = subprocess.run([sys.executable, str(TOOL), str(d), "IO_CC"], capture_output=True, text=True).stdout
        self.assertIn("io.c:1  int x = IO_CC;", out); self.assertNotIn("Half-bit", out); self.assertNotIn("io.c:2", out)
        self.assertIn("a locator, not evidence", out)
        miss = subprocess.run([sys.executable, str(TOOL), str(d), "Half"], capture_output=True, text=True).stdout
        self.assertIn("not in any C/C++ file", miss)

    def test_missing_project_path_exits_nonzero(self):
        r = subprocess.run([sys.executable, str(TOOL), "/nonexistent/project/path", "Idc_A"], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("does not exist", r.stderr)

if __name__ == "__main__":
    unittest.main()
