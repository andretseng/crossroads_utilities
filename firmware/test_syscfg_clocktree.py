import json, subprocess, sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import syscfg_clocktree as t


@unittest.skipUnless(t.data_file("AM275x"), "SysConfig AM275x data missing")
class AM275(unittest.TestCase):
    def rows(self, src):
        p = subprocess.run([sys.executable, str(HERE / "syscfg_clocktree.py"), "AM275x", "consumers", src, "--json"], capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_hfosc1_feeds_audio_and_adc_only_behind_selectors(self):
        # customer question 2026-11-26: can the 24.576 MHz crystal be removed
        r = self.rows("HFOSC1_CLKOUT")
        got = {x["consumer"] for x in r}
        for c in ("MCASP0.aux_clk", "MCASP4.aux_clk", "ADC0.adc_clk"):
            self.assertIn(c, got)
        self.assertEqual([x["consumer"] for x in r if x["at_reset"]], [])
        self.assertIn("MAIN_PLL4_CLKSEL", next(x for x in r if x["consumer"] == "MCASP0.aux_clk")["needs"])

    def test_every_path_to_one_consumer_is_its_own_subject(self):
        # smoke run 2026-11-26: two paths to WKUP_CLKOUT0 shared one fact subject and became a FACT CONFLICT
        r = self.rows("LFOSC0_CLKOUT")
        keys = [(x["source"], x["consumer"], x["via"]) for x in r]
        self.assertEqual(len(keys), len(set(keys)))

    def test_lfosc0_reaches_rtc_and_wkup_clkout_only_behind_selectors(self):
        r = self.rows("LFOSC0_CLKOUT")
        got = {x["consumer"] for x in r}
        self.assertTrue({"WKUP_rtcss0.ana_osc32k_clk", "PINFUNCTION_WKUP_CLKOUT0out.WKUP_CLKOUT0"} <= got, got)
        self.assertEqual([x["consumer"] for x in r if x["at_reset"]], [])


if __name__ == "__main__":
    unittest.main()
