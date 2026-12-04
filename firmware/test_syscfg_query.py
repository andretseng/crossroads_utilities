import json, subprocess, sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
A = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"
M = Path.home() / "workspace_ccstheia/drone/escape32_mspm0g3507_gcc"


def run(proj, *a):
    return subprocess.run([sys.executable, str(HERE / "syscfg_query.py"), str(proj), "--build", "Debug", "--json", *a], capture_output=True, text=True, timeout=300)


class Query(unittest.TestCase):
    def test_pwm_frequency_is_computed_by_syscfg_and_follows_a_whatif(self):
        # 2026-11-25: SysConfig is the calculator (use SysConfig more than our own tools)
        if not A.is_dir():
            self.skipTest("AM13 drv8300 project missing")
        v = {x["expr"]: x["value"] for x in json.loads(run(A, "get", "mcpwm1.timeBase.pwmFreq", "mcpwm1.timeBase.tbClkFreq", "mcpwm1.timeBase.periodValue").stdout)["values"]}
        self.assertEqual((v["mcpwm1.timeBase.pwmFreq"], v["mcpwm1.timeBase.tbClkFreq"], v["mcpwm1.timeBase.periodValue"]), ('"10.00 kHz"', "200000000", "10000"))   # up/down: 200 MHz / (2 x 10000)
        w = run(A, "--whatif", "mcpwm1.timeBase.periodValue = 5000", "get", "mcpwm1.timeBase.pwmFreq")
        self.assertEqual(json.loads(w.stdout)["values"][0]["value"], '"20.00 kHz"')

    def test_mspm0_timer_properties(self):
        if not M.is_dir():
            self.skipTest("MSPM0 app project missing")
        v = {x["expr"]: x["value"] for x in json.loads(run(M, "get", "TIMER1.timerClockFreq", "TIMER1.timerPeriodActualTicks", "TIMER1.timerPeriodRangeStr").stdout)["values"]}
        self.assertEqual(v["TIMER1.timerClockFreq"], "80000000"); self.assertEqual(v["TIMER1.timerPeriodActualTicks"], "1600")
        self.assertIn("819.20", v["TIMER1.timerPeriodRangeStr"])        # the longest period a 16-bit counter gives at this clock

    def test_wrong_name_says_so(self):
        if not A.is_dir():
            self.skipTest("AM13 drv8300 project missing")
        r = json.loads(run(A, "get", "nosuchinstance.x").stdout)["values"][0]["value"]
        self.assertIn("ERROR", r)



E63 = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"


@unittest.skipUnless((E63 / "Debug/syscfg/ti_sdk_dl_config.c").is_file(), "e63 Debug build missing")
class RuntimeWrites(unittest.TestCase):
    """2026-12-04 e63 trip-path run: `pwmFreq = 10.00 kHz` was taken as the running frequency (ISR 100 us, fault seen in 6 ms);
    HAL_setupPWMs() writes the period 1666 at run time (60.02 kHz). The SysConfig value must come with its run-time writes."""
    def query(self, *names):
        r = subprocess.run([sys.executable, str(HERE / "syscfg_query.py"), str(E63), "--build", "Debug", *names],
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_pwm_frequency_shows_the_run_time_period_and_its_frequency(self):
        out = self.query("get", "mcpwm1.timeBase.pwmFreq")
        self.assertIn("is the value of the generated init only", out)
        self.assertIn("HAL_setupPWMs() hal.c:173", out)
        self.assertIn("pwmPeriod = 1666 (halFOCConfig_M1.pwmCfg, system_config.c:125)", out)
        self.assertIn('mcpwm1.timeBase.pwmFreq = "60.02 kHz"', out)

    def test_unlisted_property_says_run_time_writes_were_not_checked(self):
        out = self.query("get", "mcpwm1.timeBase.phaseShiftValue")
        self.assertNotIn("run time:", out)
        self.assertIn("run-time writes checked only for:", out)


if __name__ == "__main__":
    unittest.main()
