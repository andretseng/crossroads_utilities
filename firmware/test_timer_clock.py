#!/usr/bin/env python3
"""A guessed source clock must not become a fact."""
import os, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOOT = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_mspm0g3507_gcc")
SRC = "/home/andre/workspace_ccstheia/escape32_msp/boot/src/io.c"


class Rule(unittest.TestCase):
    def test_allowed_source_clocks(self):
        sys.path.insert(0, str(HERE))
        from timer_events import clock_refusal as r
        bus = "DL_TIMER_CLOCK_BUSCLK"
        self.assertEqual(r(80000000, bus, 80000000), ""); self.assertEqual(r(40000000, bus, 80000000), "")
        self.assertIn("cannot be", r(10000000, bus, 80000000)); self.assertEqual(r(10000000, bus, None), "")
        self.assertEqual(r(4000000, "DL_TIMER_CLOCK_MFCLK", 80000000), ""); self.assertIn("cannot be", r(80000000, "DL_TIMER_CLOCK_LFCLK", 80000000))


@unittest.skipUnless((BOOT / "Debug" / "makefile").is_file(), "MSPM0 boot Debug build not present")
class Real(unittest.TestCase):
    def run_tool(self, clock):
        d = tempfile.mkdtemp()
        r = subprocess.run([sys.executable, str(HERE / "timer_events.py"), str(BOOT), "--build", "Debug", "--source", SRC, "--function", "tima1_arm", "--instance", "TIMA1", "--clock", clock],
                           capture_output=True, text=True, timeout=600, env={**os.environ, "LEDGER_DIR": d})
        facts = Path(d) / "facts.jsonl"
        return r, facts.read_text() if facts.is_file() else ""

    def test_the_divided_clock_is_refused_and_records_no_time(self):
        r, facts = self.run_tool("10000000")
        self.assertEqual(r.returncode, 3, r.stdout); self.assertIn("SOURCE clock", r.stderr); self.assertNotIn("timer_events", facts); self.assertNotIn("10000000 Hz", facts)

    def test_the_bus_clock_is_accepted(self):
        r, _ = self.run_tool("80000000")
        self.assertEqual(r.returncode, 0, r.stderr); self.assertIn("0.5 s", r.stdout)


if __name__ == "__main__":
    unittest.main()
