#!/usr/bin/env python3
"""A guessed source clock must not become a fact (MSPM0 and AM13E230x GPTIMER)."""
import os, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIRMWARE = HERE.parent.parent / "firmware"
sys.path.insert(0, str(HERE))
import gptimer
BOOT = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_mspm0g3507_gcc")
SRC = "/home/andre/workspace_ccstheia/escape32_msp/boot/src/io.c"


class Rule(unittest.TestCase):
    def test_allowed_source_clocks_mspm0(self):
        r = gptimer.clock_refusal
        bus = "DL_TIMER_CLOCK_BUSCLK"
        self.assertEqual(r(80000000, bus, 80000000), ""); self.assertEqual(r(40000000, bus, 80000000), "")
        self.assertIn("cannot be", r(10000000, bus, 80000000)); self.assertEqual(r(10000000, bus, None), "")
        self.assertEqual(r(4000000, "DL_TIMER_CLOCK_MFCLK", 80000000), ""); self.assertIn("cannot be", r(80000000, "DL_TIMER_CLOCK_LFCLK", 80000000))

    def test_the_old_import_path_still_gives_the_same_rule(self):
        sys.path.insert(0, str(FIRMWARE))
        from timer_events import clock_refusal as old
        self.assertIs(old, gptimer.clock_refusal)

    def test_am13_bus_clock_is_semimclk_not_cpuclk(self):
        # AM13 timers run from SEMIMCLK_FREQ_HZ (MCLK / 2); CPUCLK_FREQ is a MSPM0 macro and there is no half-rate power-domain-0 case
        r = lambda hz, src, bus: gptimer.clock_refusal(hz, src, bus, "am13")
        bus = "DL_TIMER_CLOCK_BUSCLK"
        self.assertEqual(r(100000000, bus, 100000000), "")
        self.assertIn("SEMIMCLK_FREQ_HZ 100000000 Hz", r(50000000, bus, 100000000))
        self.assertIn("cannot be", r(200000000, bus, 100000000))

    def test_am13_low_frequency_clock_is_32000_hz(self):
        r = lambda hz, src: gptimer.clock_refusal(hz, src, 100000000, "am13")
        self.assertEqual(r(32000, "DL_TIMER_CLOCK_LFCLK"), "")
        self.assertIn("LFCLK is 32000 Hz", r(32768, "DL_TIMER_CLOCK_LFCLK"))

    def test_am13_has_no_mfclk_or_2x_busclk_source(self):
        r = lambda hz, src: gptimer.clock_refusal(hz, src, 100000000, "am13")
        self.assertIn("no MFCLK source", r(4000000, "DL_TIMER_CLOCK_MFCLK"))
        self.assertIn("no 2X_BUSCLK source", r(200000000, "DL_TIMER_CLOCK_2X_BUSCLK"))

    def test_sdk_variant_comes_from_the_device_and_unknown_devices_give_none(self):
        self.assertEqual([gptimer.sdk_variant(d) for d in ("AM13E230x", "MSPM0G350X", "MSPM33C321X", "F28P65x")], ["am13", "mspm0", "mspm33", ""])


@unittest.skipUnless((BOOT / "Debug" / "makefile").is_file(), "MSPM0 boot Debug build not present")
class Real(unittest.TestCase):
    def run_tool(self, clock):
        d = tempfile.mkdtemp()
        r = subprocess.run([sys.executable, str(FIRMWARE / "timer_events.py"), str(BOOT), "--build", "Debug", "--source", SRC, "--function", "tima1_arm", "--instance", "TIMA1", "--clock", clock],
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
