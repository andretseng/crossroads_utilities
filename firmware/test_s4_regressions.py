#!/usr/bin/env python3
"""S4 semantic regression tests against the AM13 Debug build (disabled-then-beep, offset warmup vs commit, HARDWARE CONTEXT ledger)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
AM13 = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"


@unittest.skipUnless((AM13 / "Debug" / "makefile").is_file(), "AM13 Debug build not present")
class S4Regressions(unittest.TestCase):
    def _run(self, tool: str, *args: str, ledger_dir: str | None = None) -> subprocess.CompletedProcess:
        env = {**os.environ}
        if ledger_dir:
            env["LEDGER_DIR"] = ledger_dir
        return subprocess.run([sys.executable, str(HERE / tool), str(AM13), "--build", "Debug", *args],
                              capture_output=True, text=True, timeout=600, env=env)

    def test_disabled_pwm_and_both_beep_branches_present(self):
        r = self._run("firmware_facts.py", "solutions/motor_control/common_files/app_lib/include/foc.h:455-478")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("HAL_getPwmEnableStatus", r.stdout)
        self.assertIn("active_beepval", r.stdout)
        self.assertIn("altbeep", r.stdout)

    def test_offset_calibration_separates_warmup_from_commit(self):
        r = self._run("firmware_facts.py", "solutions/motor_control/common_files/hal/foc_interface/source/hal_3sh_foc_interface.c:155-202")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("calibTickCnt", r.stdout)
        self.assertIn("offset_I_ad", r.stdout)
        self.assertNotIn("#if calibTickCnt", r.stdout)

    def test_hardware_context_recorded_as_derived_fact_and_closed_by_fact_blocks(self):
        ld = tempfile.mkdtemp()
        r = self._run("firmware_facts.py", "solutions/motor_control/common_files/hal/controller_interface/include/hal.h:310-340", ledger_dir=ld)
        self.assertEqual(r.returncode, 0, r.stderr)
        facts = [json.loads(ln) for ln in (Path(ld) / "facts.jsonl").read_text().splitlines() if ln.strip()]
        hw_facts = [f for f in facts if f.get("kind") == "derived" and f.get("subject") == "hardware context"]
        self.assertEqual(len(hw_facts), 1)
        line_fact = next(f for f in facts if f.get("kind") == "line")
        fb = subprocess.run([sys.executable, str(HERE / "fact_blocks.py"), line_fact["id"], "--ledger", str(Path(ld) / "facts.jsonl")],
                            capture_output=True, text=True, timeout=30)
        self.assertEqual(fb.returncode, 0, fb.stderr)
        self.assertIn("HARDWARE CONTEXT", fb.stdout)
        self.assertIn(hw_facts[0]["id"], fb.stdout)

    def test_hal_range_300_345_does_not_pull_single_shunt_into_hardware_context(self):
        r = self._run("firmware_facts.py", "solutions/motor_control/common_files/hal/controller_interface/include/hal.h:300-345")
        self.assertEqual(r.returncode, 0, r.stderr)
        hw_section = r.stdout.split("HARDWARE CONTEXT", 1)[-1]
        self.assertIn("HAL_writePWMData", hw_section)
        self.assertNotIn("HAL_singleShuntCompensation", hw_section)

    def test_overwrite_trace_compare_emits_hardware_context(self):
        ld = tempfile.mkdtemp()
        r = self._run("overwrite_trace.py", "compare", ledger_dir=ld)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("HARDWARE CONTEXT", r.stdout)
        self.assertIn("1 - 0.5*CmpA/P - 0.5*CmpB/P", r.stdout)
        facts = [json.loads(ln) for ln in (Path(ld) / "facts.jsonl").read_text().splitlines() if ln.strip()]
        self.assertTrue(any(f.get("kind") == "derived" and f.get("subject") == "hardware context" for f in facts))


if __name__ == "__main__":
    unittest.main()
