import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOOT = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_lp-am13e230x")

@unittest.skipUnless((BOOT / "Release_TIMER/makefile").is_file(), "escape32_boot missing")
class StateTrace(unittest.TestCase):
    def test_postfix_and_prefix_temporary_c(self):
        compiler = shutil.which("clang") or shutil.which("cc")
        self.assertIsNotNone(compiler, "C compiler required")
        with tempfile.TemporaryDirectory(prefix="state_trace_test_") as d:
            root = Path(d)
            src, exe = root / "probe.c", root / "probe"
            src.write_text("int post(int n) { return !n++; }\n"
                           "int pre(int n) { return !++n; }\n"
                           "int main(void) { return !(post(0) == 1 && pre(0) == 0); }\n")
            build = subprocess.run([compiler, str(src), "-o", str(exe)], capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, "postfix must test old n; prefix must test incremented n")

    def test_recvbuf_state_values(self):
        p = subprocess.run([sys.executable, str(HERE / "state_trace.py"), str(BOOT), "--build", "Release_TIMER",
                            "src/io.c", "recvbuf", "n", "--values", "0..10", "--json"], capture_output=True,
                           text=True, timeout=600)
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = {x["value"]: x["trace"] for x in json.loads(p.stdout)}
        self.assertIn("guard !n++ (line 132 TRUE, n 0->1)", rows[0])
        self.assertIn("continue (end of iteration)", rows[0])
        self.assertNotIn("line 137", rows[0])
        for value in range(1, 9):
            self.assertIn("guard n < 10 (line 137 TRUE)", rows[value])
            self.assertIn("line 140 continue (end of iteration)", rows[value])
            self.assertNotIn("line 142", rows[value])
        self.assertIn("guard !n++ (line 132 FALSE, n 9->10)", rows[9])
        self.assertIn("guard n < 10 (line 137 FALSE)", rows[9])
        self.assertIn("guard !p (line 142 DEPENDS on p)", rows[9])
        self.assertIn("stores byte", rows[9])
        self.assertIn("n == 10 (line 130 TRUE)", rows[10])
        self.assertIn("line 130 continue (end of iteration)", rows[10])

    def test_human_path_rows(self):
        p = subprocess.run([sys.executable, str(HERE / "state_trace.py"), str(BOOT), "--build", "Release_TIMER",
                            "src/io.c", "recvbuf", "n", "--values", "0..10"], capture_output=True,
                           text=True, timeout=600)
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = {line.split(" | ",1)[0]:line for line in p.stdout.splitlines() if " | " in line}
        self.assertIn("guard !n++", rows.get("n=0", ""))
        self.assertIn("end of iteration", rows.get("n=0", ""))
        self.assertIn("guard !p", rows.get("n=9", ""))
        self.assertIn("stores byte", rows.get("n=9", ""))

    def test_unknown_var_fails_loudly(self):
        p = subprocess.run([sys.executable, str(HERE / "state_trace.py"), str(BOOT), "--build", "Release_TIMER",
                            "src/io.c", "recvbuf", "missing_state", "--values", "0..0"], capture_output=True,
                           text=True, timeout=600)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("not found", p.stderr)

    def test_summary_groups_and_counts_the_start_values(self):
        sys.path.insert(0, str(HERE))
        import state_trace
        def row(v, small): return {"value": v, "trace": f"guard n != 10 (line 1 TRUE); guard n < 10 (line 2 {small}, n {v}->{v + 1}); guard p (line 3 DEPENDS on p)"}
        text = state_trace.summary("n", [row(v, "TRUE") for v in range(1, 9)] + [row(9, "FALSE")])
        self.assertIn("n=1..8 (8 values): n != 10 TRUE (line 1), n < 10 TRUE (line 2)", text)
        self.assertIn("n=9 (1 value): n != 10 TRUE (line 1), n < 10 FALSE (line 2)", text)
        self.assertNotIn("DEPENDS", text)

    def test_no_semantic_labels_for_n10(self):
        p = subprocess.run([sys.executable, str(HERE / "state_trace.py"), str(BOOT), "--build", "Release_TIMER",
                            "src/io.c", "recvbuf", "n", "--values", "10..10"], capture_output=True,
                           text=True, timeout=600)
        self.assertEqual(p.returncode, 0, p.stderr)
        row=next(line for line in p.stdout.splitlines() if line.startswith("n=10 |"))
        for label in ("start-bit", "data-bit", "stop-bit"):
            self.assertNotIn(label,row)

class Constants(unittest.TestCase):
    def test_only_plain_constant_conditions_are_decided_without_the_compiler(self):
        sys.path.insert(0, str(HERE))
        from state_trace import constant_condition as c
        self.assertEqual([c("!0"), c("!3"), c("0 != 10"), c("10 < 10"), c("9 < 10")], [True, False, True, False, True])
        for other in ("!n", "5 < LIMIT", "1 && 0", "(unsigned)-1 > 0", "p"):
            self.assertIsNone(c(other), other)


if __name__ == "__main__": unittest.main()
