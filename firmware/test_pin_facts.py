import os, re, subprocess, sys, tempfile, unittest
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


class SyscfgNamed(unittest.TestCase):
    """2026-12-02: after the linked-file resolver stopped taking the first same-name link, this fallback must not either."""
    def setUp(self):
        sys.path.insert(0, str(HERE))
        from pin_facts import _syscfg_named
        self.named = _syscfg_named

    def test_one_file_with_that_bare_name(self):
        a = Path("/w/escape32_msp/mcu/MSPM0G3507/ESCape32.syscfg")
        self.assertEqual(self.named("ESCape32.syscfg", [a, Path("/w/other/other.syscfg")]), a)

    def test_the_same_file_linked_twice_is_one_file(self):
        a = Path("/w/mcu/ESCape32.syscfg")
        self.assertEqual(self.named("ESCape32.syscfg", [a, a]), a)

    def test_two_different_files_with_that_name_give_none(self):
        self.assertIsNone(self.named("ESCape32.syscfg", [Path("/w/a/ESCape32.syscfg"), Path("/w/b/ESCape32.syscfg")]))

    def test_no_file_with_that_name_gives_none(self):
        self.assertIsNone(self.named("ESCape32.syscfg", [Path("/w/a/other.syscfg")]))
        self.assertIsNone(self.named("ESCape32.syscfg", []))

    def test_a_name_with_a_directory_is_not_rescued_by_its_base_name(self):
        self.assertIsNone(self.named("boot/ESCape32.syscfg", [Path("/w/a/ESCape32.syscfg")]))


if __name__ == "__main__":
    unittest.main()


E63 = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"


@unittest.skipUnless((E63 / "Debug/syscfg/internalConnections.dot").is_file(), "e63 Debug build missing")
class PinRoutes(unittest.TestCase):
    """2026-12-04 e63 pinmux run: PB13's second SysConfig line (inputxbar2) was dropped and no route was printed, so the model searched
    C code only and called the EN/FLT pad unused although SysConfig routes it to the MCPWM trip zone."""
    def run_tool(self, *args):
        r = subprocess.run([sys.executable, str(HERE / "pin_facts.py"), str(E63), *args], capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr)
        return {l.split()[0]: l for l in r.stdout.splitlines() if re.match(r"^P[A-D]\d", l)}, r.stdout

    def test_fault_pad_shows_its_second_assignment_and_trip_route(self):
        pads, _ = self.run_tool("--build", "Debug")
        self.assertIn('inputxbar2.inputxbarGpio', pads["PB13"])
        self.assertIn("route: PB13 -> INPUTXBAR2 -> PWMXBAR2 -> TZ2 -> PWM4_TripZone", pads["PB13"])

    def test_current_pad_route_keeps_the_invert_label(self):
        pads, _ = self.run_tool("--build", "Debug")
        self.assertIn("CMPSS3_CTRIPH -> PWMXBAR3 -> TZ3 (Invert) -> PWM4_TripZone", pads["PA16"])

    def test_output_pad_shows_what_drives_it(self):
        pads, _ = self.run_tool("--build", "Debug")
        self.assertIn("driven by: PA16 -> CMPSS3_COMPH (P) -> CMPSS3_CTRIPOUTH -> OUTPUTXBAR5 -> PA22", pads["PA22"])

    def test_without_build_it_says_routes_are_not_shown(self):
        _, out = self.run_tool()
        self.assertIn("routes not shown: add --build B", out)
