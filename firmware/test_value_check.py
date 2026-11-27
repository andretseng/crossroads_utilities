"""Acceptance tests for value_check.py (Claude 2026-11-24): the count is made by a program from the tool logs."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE / "value_check.py"
BOOT = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_lp-am13e230x")


def check(answer, log_dir):
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
        f.write(answer)
    proc = subprocess.run([sys.executable, str(TOOL), f.name, str(log_dir), "--json"], capture_output=True, text=True, timeout=120)
    return json.loads(proc.stdout)


class Synthetic(unittest.TestCase):
    def setUp(self):
        self.log = Path(tempfile.mkdtemp())
        data = {"cites": [{"cite": "src/x.c:10-12", "lines": [
            {"line": 10, "compiled": True, "code": "CC = HALF;", "comment": "Half-bit time 66 us", "expanded": "CC = 417;"},
            {"line": 11, "compiled": True, "code": "LOAD = 0x340;", "comment": "", "expanded": None}],
            "functions": [{"name": "f", "first_line": 3, "last_line": 99, "conditionals": [{"line": 12, "then_value": 16}]}]}]}
        (self.log / "1_firmware_facts.json").write_text(json.dumps({"tool": "firmware_facts", "argv": ["--build", "B", "src/x.c:777"], "data": data}))

    def kinds(self, answer):
        return {(r["number"], r["kind"]) for r in check(answer, self.log)["numbers"]}

    def test_classes(self):
        k = self.kinds("CC is 417, LOAD is 832 (0x340 hex), low is 0x10.\nThe bit takes 66 us.\nIt took 500 ms.\n")
        self.assertIn(("417", "from_tool"), k)
        self.assertIn(("832", "from_tool"), k)          # 832 == 0x340: compared by value
        self.assertIn(("0x10", "from_tool"), k)         # 16 from the ?: value
        self.assertIn(("66", "from_comment"), k)        # only in a comment
        self.assertIn(("500", "other"), k)

    def test_not_counted(self):
        # citations, line ranges, headings, list numbers, section refs and tool line numbers are not values
        rows = check("## 3. Receive\n1. see src/x.c:10-12 and lines 3–99, §5\n2. range 34–55\n", self.log)["numbers"]
        self.assertEqual(rows, [])
        self.assertEqual(self.kinds("function f spans 99 lines"), {("99", "other")})   # 99 is a position in the log
        self.assertEqual(self.kinds("value 777"), {("777", "other")})                   # 777 is only in argv


@unittest.skipUnless((BOOT / "Release_TIMER/makefile").is_file(), "escape32_boot missing")
class Real(unittest.TestCase):
    def test_firmware_facts_logs_what_it_shows(self):
        log = Path(tempfile.mkdtemp())
        env = {**__import__("os").environ, "FACTS_LOG_DIR": str(log)}
        subprocess.run([sys.executable, str(HERE / "firmware_facts.py"), str(BOOT), "--build", "Release_TIMER", "src/io.c:178"],
                       capture_output=True, text=True, timeout=600, env=env, check=True)
        k = {(r["number"], r["kind"]) for r in check("LACT low is 0x00000010 and high is 8.", log)["numbers"]}
        self.assertEqual(k, {("0x00000010", "from_tool"), ("8", "from_tool")})


if __name__ == "__main__":
    unittest.main()
