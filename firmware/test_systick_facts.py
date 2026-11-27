import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
BOOT = Path.home() / "workspace_ccstheia/drone/escape32_boot_lp-am13e230x"


def run(*a, env=None):
    return subprocess.run([sys.executable, str(HERE / "systick_facts.py"), str(BOOT), "--build", "Release_TIMER", *a], capture_output=True, text=True, env=env, timeout=600)


class SysTick(unittest.TestCase):
    def test_period_is_ticks_clock_from_the_ledger_wins(self):
        # v2r26 2026-11-25: DL_SYSTICK_init(16000000) read as 16 MHz -> "1.0 s"; the body is an inline function in a driverlib header
        with tempfile.TemporaryDirectory() as d:
            Path(d, "runs.jsonl").write_text(json.dumps({"id": "R1", "tool": "syscfg_run", "version": "", "argv": [], "cwd": "", "time": ""}) + "\n")
            Path(d, "facts.jsonl").write_text(json.dumps({"id": "F1", "run": "R1", "kind": "value", "subject": "MCLK_FREQ_HZ", "value": 32000000, "file": "", "first": 0, "name": "MCLK_FREQ_HZ"}) + "\n")
            Path(d, "snapshot.json").write_text("{}")
            p = run("--clock-hz", "16000000", "--json", env=dict(os.environ, LEDGER_DIR=d))
            self.assertEqual(p.returncode, 0, p.stderr)
            o = json.loads(p.stdout)
            self.assertEqual(o["period_ticks"], 16000000)
            self.assertEqual(o["timeout_seconds"], 0.5)
            self.assertTrue(o["clksource_set"])
            self.assertIn("period - ", o["reload"])
            self.assertIn("using the ledger value", p.stderr)

    def test_unknown_clock_gives_no_seconds(self):
        p = run(env={k: v for k, v in os.environ.items() if k != "LEDGER_DIR"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("clock unknown", p.stdout)
        self.assertNotIn(" s (", p.stdout)


if __name__ == "__main__":
    unittest.main()
