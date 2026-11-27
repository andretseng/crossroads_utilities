"""Review 2 (Claude, 2026-11-24): --at FILE:LINE evaluates with the macros of that line, and a failure names the
compiler's reason. A model given only `--include config.h` could not evaluate CLK_CNT(IO_TIMER_BAUD) (CLK_CNT is in
common.h, IO_TIMER_BAUD in io.c) and computed 832 by hand instead."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE / "c_eval.py"
BOOT = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_lp-am13e230x")
DAB = Path("/home/andre/workspace_ccstheia/power/dab_F28003x")


def run(*args):
    p = subprocess.run([sys.executable, str(TOOL), *map(str, args)], capture_output=True, text=True, timeout=600)
    return p.returncode, p.stdout, p.stderr


@unittest.skipUnless((BOOT / "Release_TIMER/makefile").is_file(), "escape32_boot missing")
class At(unittest.TestCase):
    def test_macros_of_the_line(self):
        # io.c:36 `LOAD = CLK_CNT(IO_TIMER_BAUD) - 1` sits inside an #ifdef chain that is still open at that line
        code, out, err = run(BOOT, "--build", "Release_TIMER", "--at", "src/io.c:36",
                             "CLK_CNT(IO_TIMER_BAUD) - 1", "CLK_CNT(IO_TIMER_BAUD * 2)", "IO_CC ^ 1", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual([r["value"] for r in json.loads(out)["results"]], [832, 417, 1])

    def test_failure_names_the_reason(self):
        code, out, err = run(BOOT, "--build", "Release_TIMER", "--source", "src/io.c", "--include", "config.h", "CLK_CNT(IO_TIMER_BAUD)")
        self.assertEqual(code, 2)
        self.assertIn("undeclared identifier 'IO_TIMER_BAUD'", err)
        self.assertIn("--at FILE:LINE", err)


@unittest.skipUnless((DAB / "RELEASE/makefile").is_file(), "dab_F28003x missing")
class AtTiLegacy(unittest.TestCase):
    def test_header_chain_value(self):
        # dab_hal.c:351 `#if DAB_BOARD_PROTECTION_VPRIM_OVERVOLTAGE == 1`: cl2000 compiles 352-353, so the value is 1
        code, out, err = run(DAB, "--build", "RELEASE", "--at", "dab_hal.c:352", "DAB_BOARD_PROTECTION_VPRIM_OVERVOLTAGE", "sizeof(int)", "--json")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual([r["value"] for r in data["results"]], [1, 1])      # C28: int is one 16-bit word
        self.assertEqual(data["unit"], "word16")


if __name__ == "__main__":
    unittest.main()
