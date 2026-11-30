import json, subprocess, sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
P = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"


def run(*a):
    return subprocess.run([sys.executable, str(HERE / "syscfg_graph.py"), str(P), "--build", "Debug", *a], capture_output=True, text=True, timeout=300)


class Graph(unittest.TestCase):
    def setUp(self):
        if not (P / "Debug/syscfg/internalConnections.dot").is_file():
            self.skipTest("drv8300 project with its SysConfig output missing")

    def test_trip_path_from_the_pin(self):
        # todo #8 2026-11-25: pin -> comparator -> filter -> PWM X-BAR (inverted) -> TZ3 -> MCPWM trip zone, all from SysConfig's own graph
        p = run("path", "PA30", "PWM4_TripZone", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        r = json.loads(p.stdout)["routes"]
        self.assertEqual(len(r), 1)
        steps = [(e["from"], e["to"], e["label"]) for e in r[0]]
        self.assertIn(("PA30", "CMPSS2_COMPH", "P"), steps)
        self.assertIn(("PWMXBAR3", "TZ3", "Invert"), steps)
        self.assertEqual(steps[-1][:2], ("TZ3", "PWM4_TripZone"))

    def test_second_trip_source_is_a_constant_low(self):
        p = run("to", "TZ1", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        e = {(x["from"], x["to"]) for x in json.loads(p.stdout)["edges"]}
        self.assertIn(("LOW", "INPUTXBAR1"), e)

    def test_settings_of_an_instance_and_unknown_node(self):
        p = run("settings", "PWMXBAR3")
        self.assertEqual(p.returncode, 0, p.stderr); self.assertIn("invertMode    = true", p.stdout)
        p2 = run("settings", "PWM4")
        self.assertEqual(p2.returncode, 0, p2.stderr); self.assertIn("ti_sdk_dl_config.c:", p2.stdout)
        q = run("path", "PA30", "NOSUCHNODE")
        self.assertEqual(q.returncode, 2); self.assertIn("no node", q.stderr)

    def test_clock_tree_values_and_path(self):
        # 2026-11-25: SysConfig's clock tree results are in the generated header; the device clock tree explains the path
        p = run("clocks", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        f = {x["name"]: x["hz"] for x in json.loads(p.stdout)["frequencies"]}
        self.assertEqual((f["MCLK_FREQ_HZ"], f["CPUCLK_FREQ_HZ"], f["HFCLK_FREQ_HZ"]), (200_000_000, 200_000_000, 25_000_000))
        q = run("clockpath", "CPU_CLK")
        self.assertEqual(q.returncode, 0, q.stderr)
        self.assertIn("PLL_QDIV", q.stdout); self.assertIn("HSCLKSEL", q.stdout)

    def test_power_interrupts_events_of_the_generated_code(self):
        # 2026-11-25: what SysConfig itself powers / interrupts / routes (AM13 drv8300 and MSPM0 app)
        for cmd, needle in (("power", "enablePower"), ("interrupts", "NVIC_SetPriority")):
            p = run(cmd)
            self.assertEqual(p.returncode, 0, p.stderr); self.assertIn(needle, p.stdout)
        m = Path.home() / "workspace_ccstheia/drone/escape32_mspm0g3507_gcc"
        if m.is_dir():
            q = subprocess.run([sys.executable, str(HERE / "syscfg_graph.py"), str(m), "--build", "Debug", "events"], capture_output=True, text=True, timeout=300)
            self.assertEqual(q.returncode, 0, q.stderr); self.assertIn("enableSubscriber", q.stdout)

    def test_reference_maps_a_driver_call_to_syscfg_properties(self):
        # 2026-11-25: for a setting the firmware makes at run time, SysConfig's own templates say which properties the call comes from
        p = run("reference", "DL_MCPWM_configureTripZone")
        self.assertEqual(p.returncode, 0, p.stderr)
        for prop in ("tripZone.oneShotSource", "tripZone.actionOnA", "tripZone.actionOnB", "enableTripZone"):
            self.assertIn(prop, p.stdout)
        self.assertNotIn("deadBand.delayRED", p.stdout)


if __name__ == "__main__":
    unittest.main()
