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


if __name__ == "__main__":
    unittest.main()
