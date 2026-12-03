import sys, tempfile, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import timer_context as T
import detect

MSPM0 = Path.home() / "workspace_ccstheia/drone/escape32_mspm0g3507_gcc"
AM13 = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"


class EventRoutes(unittest.TestCase):
    def test_route_names_of_both_sdks_give_the_physical_register(self):
        # MSPM0 EVENT_ROUTE_1 is GEN_EVENT0 and EVENT_ROUTE_2 is GEN_EVENT1: the route number is one above the register number
        self.assertEqual(T.event_register("DL_TIMER_EVENT_ROUTE_1"), "GEN_EVENT0")
        self.assertEqual(T.event_register("DL_TIMER_EVENT_ROUTE_2"), "GEN_EVENT1")
        self.assertEqual(T.event_register("DL_TIMERG_GEN_EVENT1"), "GEN_EVENT1")
        self.assertEqual(T.event_register("DL_TIMER_GEN_EVENT0"), "GEN_EVENT0")
        self.assertEqual(T.event_register("SOMETHING_ELSE"), "")

    def test_enable_event_calls_and_dma_triggers_are_listed_without_commented_code(self):
        text = ("DL_TimerG_enableEvent(APP_TIMER_INST, DL_TIMERG_GEN_EVENT1, (DL_TIMER_EVENT_LOAD_EVENT));\n"
                "// DL_TimerG_enableEvent(OLD_INST, DL_TIMERG_GEN_EVENT0, 1);\n"
                "DL_Timer_enableEvent(IOTIM_INST, DL_TIMER_EVENT_ROUTE_1, (DL_TIMER_EVENT_CC0_UP_EVENT));\n"
                "x.peripheralTrigger = DL_DMA_TRIGGER_SOURCE_TIMG4_0_GEN_EVENT1;\n")
        routes = T.event_routes(text)
        self.assertEqual([(r["instance"], r["register"], r["line"]) for r in routes], [("APP_TIMER_INST", "GEN_EVENT1", 1), ("IOTIM_INST", "GEN_EVENT0", 3)])
        self.assertEqual(T.dma_triggers(text), [{"instance": "TIMG4", "register": "GEN_EVENT1", "line": 4}])


class ClockCompare(unittest.TestCase):
    stage = {"sdk_variant": "am13", "bus_clock": {"macro": "SEMIMCLK_FREQ_HZ", "hz": 100000000}}

    def test_a_firmware_clock_that_differs_from_the_bus_clock_is_reported_first(self):
        r = T.compare_clock(self.stage, "APP_DSHOT_TIMER_CLOCK", 32000000)
        self.assertEqual(r["status"], "differ")
        self.assertTrue(r["text"].startswith("firmware clock APP_DSHOT_TIMER_CLOCK = 32000000 Hz is differ"))

    def test_equal_clocks_and_a_missing_bus_clock(self):
        self.assertEqual(T.compare_clock(self.stage, "X", 100000000)["status"], "equal")
        r = T.compare_clock({"sdk_variant": "am13", "bus_clock": {"macro": "SEMIMCLK_FREQ_HZ", "hz": None}}, "X", 1)
        self.assertEqual(r["status"], "not established"); self.assertIn("SEMIMCLK_FREQ_HZ", r["text"])


class Stage(unittest.TestCase):
    @unittest.skipUnless((AM13 / "Debug").is_dir(), "AM13 app Debug build missing")
    def test_am13_app_bus_clock_is_semimclk(self):
        src = detect_source(AM13)
        s = T.timer_stage(AM13, "Debug", src)
        self.assertEqual((s["sdk_variant"], s["bus_clock"]["macro"]), ("am13", "SEMIMCLK_FREQ_HZ"))
        self.assertEqual(s["bus_clock"]["hz"], 100000000)
        self.assertTrue(any(t["instance"] == "TIMG4" and t["register"] == "GEN_EVENT1" for t in s["dma_triggers"]) or s["event_routes"])

    @unittest.skipUnless((MSPM0 / "Debug").is_dir(), "MSPM0 app Debug build missing")
    def test_mspm0_app_bus_clock_is_cpuclk(self):
        s = T.timer_stage(MSPM0, "Debug", detect_source(MSPM0))
        self.assertEqual((s["sdk_variant"], s["bus_clock"]["macro"], s["bus_clock"]["hz"]), ("mspm0", "CPUCLK_FREQ", 80000000))
        self.assertTrue(any(r["register"] in ("GEN_EVENT0", "GEN_EVENT1") for r in s["event_routes"]))

    def test_other_devices_are_refused_by_name(self):
        d = Path(tempfile.mkdtemp()); (d / "x.syscfg").write_text('// @cliArgs --device "AM263x"\n')
        (d / "a.c").write_text("")
        s = T.timer_stage(d, "Debug", d / "a.c")
        self.assertEqual(s["sdk_variant"], ""); self.assertIn("AM263x", s["unsupported"])


def detect_source(project):
    sys.path.insert(0, str(HERE.parent.parent / "dshot"))
    import escape32
    return escape32.find_source(Path(project))


if __name__ == "__main__":
    unittest.main()
