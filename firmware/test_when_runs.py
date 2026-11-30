#!/usr/bin/env python3
"""How often a value is computed must come from the callers: Idc_A 2026-11-28, "every control loop" for a function main() calls when a counter passes 60."""
import os, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
AM13 = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"


@unittest.skipUnless((AM13 / "Debug" / "makefile").is_file(), "AM13 Debug build not present")
class Callers(unittest.TestCase):
    def test_the_chain_reaches_main_with_the_condition_its_value_and_who_counts(self):
        env = {**os.environ, "LEDGER_DIR": tempfile.mkdtemp()}
        r = subprocess.run([sys.executable, str(HERE / "when_runs.py"), str(AM13), "--build", "Debug", "updateGlobalVariables"], capture_output=True, text=True, timeout=600, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        last = r.stdout.strip().splitlines()[-1]
        for part in ("main() calls FOC_runLowPriorityStateMachine()", "timerCntFOCCtrlISR > LOW_PRIORITY_WAIT_TIME_1ms", "LOW_PRIORITY_WAIT_TIME_1ms = 60", "stepped in ADC0_INT1_IRQHandler()"):
            self.assertIn(part, last)


if __name__ == "__main__":
    unittest.main()
