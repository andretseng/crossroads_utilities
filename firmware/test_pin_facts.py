import os, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "ledger"))
BOOT = Path.home() / "workspace_ccstheia/drone/escape32_boot_lp-am13e230x"


@unittest.skipUnless((BOOT / "example.syscfg").is_file(), "escape32 boot project missing")
class PinFacts(unittest.TestCase):
    def test_escape32_pins_match_the_sealed_reference_numbers(self):
        # package pin numbers read off the SysConfig device data (Claude's sealed reference 2026-11-17: PA26 pkg 30, PA0 12, PA1 13, PA25 62, debug 49/50/51/56)
        d = tempfile.mkdtemp()
        r = subprocess.run([sys.executable, str(HERE / "pin_facts.py"), str(BOOT)], capture_output=True, text=True, env={**os.environ, "LEDGER_DIR": d})
        self.assertEqual(r.returncode, 0, r.stderr)
        import ledger
        by = {f["subject"]: f for f in ledger._read(Path(d), ledger.FACTS)}
        for pad, pin in {"PA26": 30, "PA0": 12, "PA1": 13, "PA25": 62, "PA13": 49, "PA14": 50, "PA15": 51, "PA19": 56}.items():
            self.assertIn(f"pin {pin};", by[pad]["value"], pad)
        self.assertIn("TIMG4_0", by["PA26"]["value"])
        self.assertTrue(by["PA26"]["cite"]["file"].endswith("example.syscfg"))
        self.assertNotIn("PA27", by)

    def test_not_a_project_fails_loudly(self):
        r = subprocess.run([sys.executable, str(HERE / "pin_facts.py"), tempfile.mkdtemp()], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
