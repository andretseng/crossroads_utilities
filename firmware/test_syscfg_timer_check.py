import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
B = Path.home() / "workspace_ccstheia/drone/escape32_boot_mspm0g3507_gcc"


class TimerCheck(unittest.TestCase):
    def test_runtime_timers_agree_with_syscfg_timer_module(self):
        # 2026-11-25: the boot project sets its timers at run time; SysConfig's Timer module computes the same LOAD for the same period (user: use SysConfig more)
        if not B.is_dir():
            self.skipTest("MSPM0 boot project missing")
        p = subprocess.run([sys.executable, str(HERE / "syscfg_timer_check.py"), str(B), "--build", "Debug", "--source", "io.c", "--function", "tima1_arm", "--instance", "TIMA1",
                            "--clock", "80000000", "--json"], capture_output=True, text=True, timeout=600)
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = json.loads(p.stdout)
        self.assertEqual(sorted((r["compiler_load"], r["syscfg_load"]) for r in rows), [(2082, 2082), (49999, 49999)])
        self.assertTrue(all(r["verdict"] == "agree" for r in rows))

    def test_a_wrong_clock_records_no_fact_and_names_the_right_one(self):
        # v2r4 2026-11-26: the wrong-clock run left facts that conflicted with the correct run
        if not B.is_dir():
            self.skipTest("MSPM0 boot project missing")
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.run([sys.executable, str(HERE / "syscfg_timer_check.py"), str(B), "--build", "Debug", "--source", "io.c", "--function", "tima1_arm", "--instance", "TIMA1",
                                "--clock", "32000000"], capture_output=True, text=True, timeout=600, env={**os.environ, "LEDGER_DIR": d})
            self.assertEqual(p.returncode, 4, p.stdout + p.stderr)
            self.assertIn("80000000", p.stderr)
            f = Path(d) / "facts.jsonl"
            self.assertNotIn("cross-check", f.read_text() if f.exists() else "")


if __name__ == "__main__":
    unittest.main()
