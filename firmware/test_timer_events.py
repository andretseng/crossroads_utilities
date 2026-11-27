"""Acceptance tests for timer_events.py (Claude 2026-11-24). softuart (escape32_boot Release_TIMER, initio): LOAD 832, CC_01[0] 417,
CTRCTL = 0x20002023 (CM 2 = up, CZC 1 = channel 1's ZCOND, i.e. the falling edge zeroes the counter), CLK 32 MHz."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE / "timer_events.py"
BOOT = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_lp-am13e230x")
INDEX = Path.home() / ".local/share/register_index/sprujf2a.jsonl"


@unittest.skipUnless((BOOT / "Release_TIMER/makefile").is_file() and INDEX.is_file(), "escape32_boot or the AM13 register index missing")
class Softuart(unittest.TestCase):
    def test_events_per_period(self):
        d = tempfile.mkdtemp()
        p = subprocess.run([sys.executable, str(TOOL), str(BOOT), "--build", "Release_TIMER", "--source", "src/io.c", "--function", "initio",
                            "--instance", "TIMG4", "--clock", "CLK", "--json"], capture_output=True, text=True, timeout=900,
                           env={**os.environ, "LEDGER_DIR": d})
        out = json.loads(p.stdout)
        self.assertEqual((out["mode"], out["cm"], out["czc"], out["period_ticks"], out["clock_hz"]), ("up", 2, 1, 833, 32000000))
        self.assertIn("ZCOND", out["czc_text"])
        ev = {e["event"]: (e["tick"], e["per_period"]) for e in out["events"]}
        self.assertEqual(ev, {"zero": (0, 1), "compare-up CC_01[0]": (417, 1), "load": (832, 1)})   # one compare per period
        sys.path.insert(0, str(HERE.parent / "ledger"))
        import ledger
        facts = ledger._read(Path(d), ledger.FACTS)            # facts are stored thin and given back full
        self.assertEqual(len(facts), 2 + 3)
        self.assertTrue(all(f["tool"] == "timer_events" and f["name"] == "initio()" for f in facts))


class EpwmModel(unittest.TestCase):
    def test_dab_f28003x_sdfm_clock_ticks(self):
        import timer_events
        # dab_hal.c:1586, 1588, 1590, 1592; dab_settings.h:55 and dab_user_settings.h:166-168.
        # 120 MHz / 20 MHz = 6; TBPRD=6-1=5, CMPA=6/2-1=2, CMPB=6/2=3.
        result = timer_events.epwm_events(5, 0, {"CMPA": 2, "CMPB": 3})
        self.assertEqual((result["mode"], result["period_ticks"]), ("up", 6))
        self.assertEqual([(e["event"], e["tick"]) for e in result["events"]],
                         [("zero", 0), ("CMPA up", 2), ("CMPB up", 3), ("period", 5)])


if __name__ == "__main__":
    unittest.main()
