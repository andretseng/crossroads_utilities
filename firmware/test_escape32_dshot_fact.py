import json, subprocess, sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
APP = Path.home() / "workspace_ccstheia/drone/escape32_mspm0g3507_gcc"


class DshotFacts(unittest.TestCase):
    def test_numbers_of_the_mspm0_app(self):
        # DShot v2r1-v2r3 2026-11-25: models wrote "2.5x" and "quarter bit" from two wrong comments
        if not APP.is_dir():
            self.skipTest("MSPM0 app project missing")
        p = subprocess.run([sys.executable, str(HERE / "escape32_dshot_fact.py"), str(APP), "--build", "Debug", "--json"], capture_output=True, text=True, timeout=600)
        self.assertEqual(p.returncode, 0, p.stderr)
        o = json.loads(p.stdout)
        t = {x["m"]: x for x in o["table"]}
        self.assertEqual((t[1]["arr1"], t[1]["arr2"]), (532, 212))
        for m in range(4):
            self.assertAlmostEqual(t[m]["arr1_bits"], 2.0, delta=0.02)          # dshotarr1+1 is TWO bit periods
            self.assertAlmostEqual(t[m]["reply_bit_vs_dshot_bit"], 0.8, delta=0.02)   # reply bit time 4/5 -> rate 5/4
            self.assertAlmostEqual(t[m]["z_bits"], 0.5, delta=0.01)              # threshold z is HALF a bit, not a quarter
        self.assertAlmostEqual(o["delay"]["us"], 30.0, delta=0.1)
        self.assertTrue(o["gcr"]["equals_specification"])
        self.assertTrue(all([o["crc"]["xor_of_nibbles"], o["crc"]["inverted_when_inv"], o["crc"]["low_4_bits"]]))
        self.assertEqual((o["crc_run"]["inputs"], o["crc_run"]["mismatches"]), (8192, 0))      # the real function, compiled and run on every 12-bit value, both polarities
        self.assertTrue(o["erpm_max"]["equal"])
        missing = [x["key"] for x in o["shape"] if not x["line"]]
        self.assertEqual(missing, [], "frame / reply shapes not recognised")
        pol = {x["key"]: x["line"] for x in o["shape"] if x["key"].startswith("polarity")}
        self.assertEqual(len(pol), 6)                        # polarity: starts at 2, first call only, read from the pin, pin made input, CRC inverted, bidirectional branch
        self.assertEqual((pol["polarity_first_call_only"], pol["polarity_read"]), (547, 550))

    def test_other_project_is_refused_loudly(self):
        boot = Path.home() / "workspace_ccstheia/drone/escape32_boot_lp-am13e230x"
        if not boot.is_dir():
            self.skipTest("AM13 boot project missing")
        p = subprocess.run([sys.executable, str(HERE / "escape32_dshot_fact.py"), str(boot), "--build", "Release_TIMER"], capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 2); self.assertIn("escape32_dshot_fact:", p.stderr)


if __name__ == "__main__":
    unittest.main()
