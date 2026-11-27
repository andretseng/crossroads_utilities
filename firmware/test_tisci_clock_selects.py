import json, subprocess, sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
GEN = Path.home() / "ti/awe_sdk_am275x_12_00_22_12/audio_app/am275/c75_1/ti-c7000/generated"


@unittest.skipUnless(GEN.is_dir(), "AM275x audio demo missing")
class Demo(unittest.TestCase):
    def test_mcasp_auxclk_comes_from_pll4_whose_reference_is_hfosc0_and_hfosc1_is_not_selected(self):
        # AM275x v2r3 2026-11-26: the model concluded the demo uses the 24.576 MHz oscillator
        p = subprocess.run([sys.executable, str(HERE / "tisci_clock_selects.py"), str(GEN), "--source", "HFOSC1", "--source", "LFOSC0", "--json"], capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stderr)
        r = json.loads(p.stdout)
        aux = [u for u in r["selections"] if u["device"] == "MCASP0_LOCAL_AUXCLK_SEL_DEV_VD_CLK"]
        self.assertEqual((aux[0]["parent"], aux[0]["freq"]), ("HSDIV3_16FFT_MAIN_4_HSDIVOUT0_CLK", 49152000))
        self.assertIn("MAIN_PLL4_HFOSC_SEL: at reset HFOSC0", aux[0]["text"])
        self.assertEqual([v["selected_by"] for v in r["sources"]], [[], []])


if __name__ == "__main__":
    unittest.main()
