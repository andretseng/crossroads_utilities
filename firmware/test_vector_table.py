import json, subprocess, sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
P = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"


class VectorTable(unittest.TestCase):
    def test_table_location_and_handlers_of_the_drv8300_app(self):
        # 2026-11-25: the app's table is linked at 0 (VTOR reset value), not at 0x2000 as a comment in main.c says; which handler sits in which slot
        if not (P / "Debug").is_dir():
            self.skipTest("drv8300 project missing")
        p = subprocess.run([sys.executable, str(HERE / "vector_table.py"), str(P), "--build", "Debug", "--json"], capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stderr)
        o = json.loads(p.stdout)
        self.assertEqual((o["section"], o["address"], o["size"]), (".intvecs", 0, 0x100))
        by = {s["slot"]: s for s in o["slots"]}
        self.assertEqual(by[1]["name"], "Reset_Handler")
        self.assertEqual(by[60]["name"], "TIMG4_0_IRQHandler"); self.assertIn("TIMG4_0", by[60]["label"])
        self.assertEqual(o["default_handler"], "Default_Handler")

    def test_gcc_build_is_refused_loudly(self):
        g = Path.home() / "workspace_ccstheia/drone/escape32_mspm0g3507_gcc"
        if not g.is_dir():
            self.skipTest("gcc project missing")
        p = subprocess.run([sys.executable, str(HERE / "vector_table.py"), str(g), "--build", "Debug"], capture_output=True, text=True, timeout=300)
        self.assertIn(p.returncode, (0, 2))                  # either it works (tools found) or it says why not; never a traceback
        self.assertNotIn("Traceback", p.stderr)


if __name__ == "__main__":
    unittest.main()
