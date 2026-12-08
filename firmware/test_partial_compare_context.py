#!/usr/bin/env python3
"""A source range that ended inside a compare write lost HARDWARE CONTEXT (Idc_A 2026-12-01); the enclosing function is used, never a neighbour."""
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJ = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"
HAL = "solutions/motor_control/common_files/hal/controller_interface/include/hal.h"


def run_facts(fw_dir: Path, project: Path, cite: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(fw_dir / "firmware_facts.py"), str(project), "--build", "Debug", cite],
        capture_output=True,
        text=True,
        timeout=300,
    )


@unittest.skipUnless((PROJ / "Debug/makefile").is_file(), "project Debug build missing")
def without_runtime_writes(text):
    """The output without the RUNTIME WRITES (MCPWM) block (its header line and the indented lines under it)."""
    out, skip = [], False
    for line in text.splitlines():
        if line.startswith("RUNTIME WRITES"):
            skip = True
            continue
        if skip and line.startswith("  "):
            continue
        skip = False
        out.append(line)
    return "\n".join(out)


class PartialRangeCompareContextTest(unittest.TestCase):
    def test_a_range_ending_inside_a_call_still_gets_the_context(self):
        # Line 330 ends mid-call before `);` on line 331, and lines 332-341 hold the sibling compare writes.
        cite = f"{HAL}:310-330"

        after = run_facts(HERE, PROJ, cite)
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertIn("HARDWARE CONTEXT", after.stdout)
        self.assertIn("so high fraction = 1 - 1*C/P", after.stdout)
        self.assertIn(f"Context expanded beyond requested range: {cite} -> HAL_writePWMData() ({HAL}:310-343)", after.stdout)
        self.assertNotIn("in the requested lines", after.stdout)

    def test_a_range_that_only_catches_the_end_of_the_function_before_does_not_pull_it_in(self):
        # 305-340 starts at `return; }` of HAL_runSingleShuntCompensation(); Pi then said the 3-shunt write goes through it (Idc_A 2026-12-01).
        r = run_facts(HERE, PROJ, f"{HAL}:305-340")
        self.assertEqual(r.returncode, 0, r.stderr)
        context = r.stdout.split("HARDWARE CONTEXT", 1)[1]
        self.assertIn("compare write in HAL_writePWMData()", context)
        self.assertNotIn("HAL_runSingleShuntCompensation", context)

    def test_neighbouring_function_is_not_pulled_in(self):
        # Requesting only inside HAL_writePWMData() (310-330) must not pull in neighbouring
        # HAL_runSingleShuntCompensation() (262-307) or HAL_forcePWMLow() (349-374).
        after_write = run_facts(HERE, PROJ, f"{HAL}:310-330")
        self.assertEqual(after_write.returncode, 0, after_write.stderr)
        self.assertIn("HAL_writePWMData()", after_write.stdout)
        # The RUNTIME WRITES (MCPWM) list (2026-12-03) names every function of the build that calls DL_MCPWM_set*, HAL_forcePWMLow()
        # among them, on purpose; what must not appear is the neighbour's code, so that list is left out of this check.
        context = without_runtime_writes(after_write.stdout)
        self.assertNotIn("HAL_runSingleShuntCompensation", context)
        self.assertNotIn("HAL_forcePWMLow", context)
        self.assertIn("HAL_forcePWMLow()", after_write.stdout.split("RUNTIME WRITES (MCPWM)")[-1])

        # Requesting only inside HAL_runSingleShuntCompensation() (300-307) must not pull in HAL_writePWMData() (310-343).
        after_ss = run_facts(HERE, PROJ, f"{HAL}:300-307")
        self.assertEqual(after_ss.returncode, 0, after_ss.stderr)
        self.assertIn("HAL_runSingleShuntCompensation()", after_ss.stdout)
        self.assertNotIn("HAL_writePWMData", after_ss.stdout)
        self.assertNotIn("__fsat", after_ss.stdout)                      # a clamp of the neighbouring HAL_writePWMData()
        self.assertNotIn("minCMPValue", after_ss.stdout)
        self.assertIn("DCLINK_SS_runPWMCompensation", after_ss.stdout.split("compare write in HAL_runSingleShuntCompensation()")[-1])

    def test_fallback_when_enclosing_function_cannot_be_determined(self):
        # Lines outside any function (or in an unknown/non-compiled file) keep today's raw-slice behaviour.
        sys.path.insert(0, str(HERE))
        try:
            import firmware_facts as FF
            # Lines 50-65 of hal.h are declarations/globals outside any function body.
            facts, _ = FF.choose_build(PROJ, "Debug")
            groups = FF._context_groups_for(PROJ, "Debug", facts, PROJ / HAL, HAL, 50, 65)
            self.assertEqual(len(groups), 1)
            self.assertIsNone(groups[0]["expanded"])
            self.assertEqual(groups[0]["where"], "in the requested lines")
        finally:
            if str(HERE) in sys.path:
                sys.path.remove(str(HERE))


if __name__ == "__main__":
    unittest.main()
