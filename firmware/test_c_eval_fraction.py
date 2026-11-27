import json, subprocess, sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
B = Path.home() / "workspace_ccstheia/drone/escape32_boot_mspm0g3507_gcc"


@unittest.skipUnless(B.is_dir(), "MSPM0 boot project missing")
class Fraction(unittest.TestCase):
    def test_a_floating_result_keeps_its_fraction_and_integer_division_stays_integer(self):
        # softuart v2r17 2026-11-26: the timeout 0.5 s was printed as 0
        p = subprocess.run([sys.executable, str(HERE / "c_eval.py"), str(B), "--build", "Debug", "--source", "src/io.c", "100.0 * 8 * 50000 / 80000000", "100 * 8 * 50000 / 80000000",
                            "100 * 8 * 50000 / 80000", "80000000.0 / 38400", "7.0", "--json"], capture_output=True, text=True, timeout=600)
        self.assertEqual(p.returncode, 0, p.stderr)
        v = [r["value"] for r in json.loads(p.stdout[p.stdout.index("{"):])["results"]]
        self.assertEqual(v[:3], [0.5, 0, 500])
        self.assertAlmostEqual(v[3], 2083.333333, places=3)          # this build compiles constants in single precision: the compiler's own value
        self.assertEqual(v[4], 7)

    def test_the_timer_tools_truncate_as_a_register_does_and_the_view_keeps_the_fraction(self):
        sys.path.insert(0, str(HERE))
        import mspm0_timer
        v = mspm0_timer.evaluate(B, "Debug", "src/io.c", ["80000000.0 / 38400", "100 + 1"])
        self.assertEqual((v["80000000.0 / 38400"], v["100 + 1"]), (2083, 101))
        self.assertNotIn("evaluated.append((line,start,end,expr,int(value)))", (HERE / "firmware_facts.py").read_text())


class ToolNames(unittest.TestCase):
    def test_state_trace_facts_are_accepted_by_the_ledger(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ledger"))
        import ledger
        self.assertIn("trace", ledger.KINDS)             # state_trace crashed with "unknown fact kind" in 20 runs


if __name__ == "__main__":
    unittest.main()
