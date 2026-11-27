import sys
import unittest
from pathlib import Path

import timer_events
import syscfg_run


class MSPM0Facts(unittest.TestCase):
    def test_boot_timer_facts(self):
        source = Path("/home/andre/workspace_ccstheia/escape32_msp/boot/src/io.c")
        if not source.is_file(): self.skipTest("linked MSPM0 boot source missing")
        import mspm0_timer
        proj = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_mspm0g3507_gcc")
        if not proj.is_dir(): self.skipTest("MSPM0 boot project missing")
        bit = mspm0_timer.model(proj, "Debug", "io.c", "initio", "TIMG7", 80_000_000)["variants"][0]
        self.assertEqual((bit["period_ticks"], bit["events"][1]["tick"]), (2083, 1041))       # period = LOAD+1 ticks, as in the AM13 model; LOAD is 2082
        sites = mspm0_timer.model(proj, "Debug", "io.c", "tima1_arm", "TIMA1", 80_000_000)["variants"]   # one result per call site of the helper
        rx = next(v for v in sites if v["divide"] == 8)
        self.assertEqual((rx["prescale"], rx["divide"], rx["period_ticks"]), (99, 8, 50000)); self.assertAlmostEqual(rx["period_seconds"], 0.5)
        tx = next(v for v in sites if v["divide"] == 1)
        self.assertEqual((tx["prescale"], tx["period_ticks"]), (0, 2083))

    def test_auto_model_and_ledger_facts(self):
        # no --model: the MSPM0 DriverLib timer calls select the MSPM0 model; the numbers become ledger facts (a claim can cite them)
        import json, os, subprocess, tempfile
        proj = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_mspm0g3507_gcc")
        if not proj.is_dir(): self.skipTest("MSPM0 boot project missing")
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, LEDGER_DIR=d)
            p = subprocess.run([sys.executable, str(Path(timer_events.__file__)), str(proj), "--build", "Debug", "--source", "io.c", "--function", "initio",
                                "--instance", "TIMG7", "--clock", "80000000"], capture_output=True, text=True, env=env, timeout=300)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("period 2083 ticks (LOAD 2082)", p.stdout); self.assertIn("once per period at tick 1041", p.stdout)
            facts = [json.loads(l) for l in open(Path(d) / "facts.jsonl")]
            self.assertTrue(any(f.get("value") == 1041 and "compare" in f["subject"] for f in facts))

    def test_syscfg_run_fact_paths_are_stable(self):
        # DShot v2r4 2026-11-25: generated files of an MSPM0 build live in Debug/ (no Debug/syscfg): the fact path was a random /tmp workspace, so 495 replays failed
        import json, os, subprocess, tempfile
        proj = Path("/home/andre/workspace_ccstheia/drone/escape32_mspm0g3507_gcc")
        if not proj.is_dir(): self.skipTest("MSPM0 app project missing")
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.run([sys.executable, str(Path(syscfg_run.__file__)), ".", "--build", "Debug", "facts"], capture_output=True, text=True,
                               env=dict(os.environ, LEDGER_DIR=d), cwd=str(proj), timeout=300)
            self.assertEqual(p.returncode, 0, p.stderr)
            files = {json.loads(l)["file"] for l in open(Path(d) / "facts.jsonl")}
            self.assertTrue(files and all(f.startswith(str(proj)) for f in files), files)

    def test_generated_syspll_clock(self):
        generated = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_mspm0g3507_gcc/Debug/excluded")
        if not generated.is_dir(): self.skipTest("generated MSPM0 build missing")
        fact, missing = syscfg_run.mspm0_mclk(generated)
        self.assertIsNone(missing)
        self.assertEqual(fact["value"], "80000000")


if __name__ == "__main__": unittest.main()
