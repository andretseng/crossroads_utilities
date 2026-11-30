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


class InstanceNames(unittest.TestCase):
    ROWS = ['const m = scripting.addModule("x");', 'mcpwm1.$name = "MTR1_PWM_BASE";', 'mcpwm1.peripheral.$assign = "MCPWM4";',
            'adc1.$name = "ADC_0";', 'adc2.$name = "ADC_1";']

    def test_variable_name_block_and_unique_part_resolve(self):
        import syscfg_graph as g
        known = g.instances(self.ROWS)
        for text in ("mcpwm1", "MTR1_PWM_BASE", "mcpwm4", "MTR1_PWM"):
            self.assertEqual(g.find_instance(text, known), "mcpwm1", text)

    def test_ambiguous_or_unknown_is_not_guessed(self):
        import syscfg_graph as g
        known = g.instances(self.ROWS)
        self.assertIsNone(g.find_instance("adc", known))
        self.assertIsNone(g.find_instance("MCPWM0", known))

class HighFraction(unittest.TestCase):
    L = "N / (Zero:{} / Period:{} / CountUpCmpA:{} / CountDownCmpB:{})"

    def brute(self, z, a, p, b, cu, cd, P=1000):
        high, state = 0, None
        for _ in range(2):                                      # second period is the steady one
            high = 0
            for t in range(P):
                if t == 0: state = z
                if t == cu: state = a
                high += state == "HIGH"
            for t in range(P, 0, -1):
                if t == P: state = p
                if t == cd: state = b
                high += state == "HIGH"
        return high / (2 * P)

    def test_formula_equals_counting_for_every_action_choice(self):
        import itertools
        from syscfg_graph import high_fraction
        for z, a, p, b in itertools.product(("HIGH", "LOW"), repeat=4):
            text = high_fraction(self.L.format(z, p, a, b), "X_MODE_UP_DOWN")
            expr = text.split("= ")[1].split("  (")[0].replace("CmpA/P", "0.3").replace("CmpB/P", "0.8")
            self.assertAlmostEqual(eval(expr), self.brute(z, a, p, b, 300, 800), places=2, msg=(z, a, p, b, text))

    def test_other_modes_and_events_are_not_computed(self):
        from syscfg_graph import high_fraction
        self.assertIn("not computed", high_fraction(self.L.format("LOW", "HIGH", "HIGH", "LOW"), "X_MODE_UP"))
        self.assertIn("not computed", high_fraction(self.L.format("LOW", "HIGH", "TOGGLE", "LOW"), "X_UP_DOWN"))
        self.assertIn("not computed", high_fraction("N / (Zero:LOW / Sync:HIGH)", "X_UP_DOWN"))

if __name__ == "__main__":
    unittest.main()
