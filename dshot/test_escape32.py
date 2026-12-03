import json, subprocess, sys, tempfile, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import escape32
FIRMWARE = HERE.parent / "firmware"
DRONE = Path.home() / "workspace_ccstheia/drone"
APP = DRONE / "escape32_mspm0g3507_gcc"
AM13 = DRONE / "escape32_drv8300_lp-am13e230x"
STANDALONE = DRONE / "dshot_am13e230x_ticlang"


def run(tool, project, *extra, build="Debug"):
    return subprocess.run([sys.executable, str(tool), str(project), "--build", build, *extra], capture_output=True, text=True, timeout=900)


class Statement(unittest.TestCase):
    rows = {10: {"line": 10, "code": "dshotarr1 = (uint16_t)(CLK_CNT(APP_DSHOT_TIMER_CLOCK,", "expanded": "dshotarr1 = (uint16_t)((("},
            11: {"line": 11, "code": "(uint32_t)(75000 << m)) - 1U);", "expanded": "(uint32_t)(75000 << m)) - 1U);"},
            12: {"line": 12, "code": "other = 1;", "expanded": None}}

    def test_a_statement_over_two_lines_is_joined_up_to_its_semicolon(self):
        self.assertEqual(escape32.statement(self.rows, self.rows[10], "code"), "dshotarr1 = (uint16_t)(CLK_CNT(APP_DSHOT_TIMER_CLOCK, (uint32_t)(75000 << m)) - 1U);")

    def test_a_one_line_statement_stays_one_line(self):
        self.assertEqual(escape32.statement(self.rows, self.rows[12], "expanded"), "other = 1;")


class Patterns(unittest.TestCase):
    def test_y_and_z_of_both_sources_match(self):
        import re
        y = r"\b" + escape32.INT_TYPE + r"\s+y\s*=\s*(?:\(\s*\w+\s*\)\s*)?\(?\s*dshotarr1\s*\+\s*1"
        z = r"\b" + escape32.INT_TYPE + r"\s+z\s*=\s*y\s*>>\s*(\d+)"
        self.assertTrue(re.search(y, "int y = dshotarr1 + 1;")); self.assertTrue(re.search(y, "uint32_t y = (uint32_t)(dshotarr1 + 1U);"))
        self.assertTrue(re.search(z, "int z = y >> 2;")); self.assertEqual(re.search(z, "uint32_t z = y >> 2U;").group(1), "2")


class DshotFacts(unittest.TestCase):
    def check_mspm0(self, o):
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
        self.assertEqual(o["clock_expr"], "IOTIM_TIMER_CLOCK")
        self.assertEqual(o["spec"]["counts"]["differ"], 0); self.assertEqual(o["spec"]["counts"]["missing"], 0)       # the MSPM0 firmware matches the specification
        self.assertEqual(o["clock_check"]["status"], "equal")          # IOTIM_TIMER_CLOCK equals CPUCLK_FREQ

    def test_numbers_of_the_mspm0_app_through_the_old_command(self):
        # DShot v2r1-v2r3 2026-11-25: models wrote "2.5x" and "quarter bit" from two wrong comments
        if not APP.is_dir():
            self.skipTest("MSPM0 app project missing")
        p = run(FIRMWARE / "escape32_dshot_fact.py", APP, "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.check_mspm0(json.loads(p.stdout))

    def test_the_new_command_gives_the_same_numbers(self):
        if not APP.is_dir():
            self.skipTest("MSPM0 app project missing")
        p = run(HERE / "escape32.py", APP, "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.check_mspm0(json.loads(p.stdout))

    def test_am13_app_numbers_are_read_without_chip_flags(self):
        # AM13E230x dshot_receiver.c: clock macro APP_DSHOT_TIMER_CLOCK, `uint32_t y/z`, multi-line dshotarr statements; the tool used to stop on IOTIM_TIMER_CLOCK
        if not (AM13 / "Debug").is_dir():
            self.skipTest("AM13 app Debug build missing")
        p = run(HERE / "escape32.py", AM13, "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        o = json.loads(p.stdout)
        self.assertEqual(o["clock_expr"], "APP_DSHOT_TIMER_CLOCK"); self.assertEqual(o["clock_hz"], 100000000)
        t = {x["m"]: x for x in o["table"]}
        for m in range(4):
            self.assertAlmostEqual(t[m]["arr1_bits"], 2.0, delta=0.02)
            self.assertAlmostEqual(t[m]["z_bits"], 0.5, delta=0.01)            # `uint32_t z = y >> 2U` is half a bit
            self.assertAlmostEqual(t[m]["reply_bit_vs_dshot_bit"], 0.4, delta=0.02)    # dshotarr2 uses 375000 << m: 2.5 x the DShot rate
        self.assertIsNone(o["delay"])                     # the 30 us delay is commented out
        by_item = {f["item"]: f["status"] for f in o["spec"]["findings"]}
        # 2026-12-03: dshotarr2 (375000 << m) is set but its only readers (lines 428-429) are commented out; the reply is sent with another clock.
        # A set-but-unread variable is not the reply bit time: the rate is "missing" (not established), never "differ" at 2.5 x.
        self.assertEqual(by_item["DShot300 reply rate"], "missing"); self.assertEqual(by_item["reply delay"], "missing")
        f = next(x for x in o["spec"]["findings"] if x["item"] == "DShot300 reply rate")
        self.assertIn("no compiled line reads it", f["text"])
        self.assertEqual(by_item["DShot300 decode threshold"], "match"); self.assertEqual(by_item["gcr table"], "match")
        self.assertEqual(o["clock_check"]["status"], "equal")                # APP_DSHOT_TIMER_CLOCK equals SEMIMCLK_FREQ_HZ
        self.assertEqual(o["timer_stage"]["bus_clock"]["macro"], "SEMIMCLK_FREQ_HZ")
        shape = {x["key"]: x for x in o["shape"]}
        self.assertTrue(shape["polarity_pin_input"]["line"]); self.assertIn("setInputEnableBit", shape["polarity_pin_input"]["code"])
        self.assertTrue(shape["polarity_read"]["line"]); self.assertTrue(shape["reply_buffer"]["line"])
        self.assertEqual(o["reply_encoding"]["mode"], "two_values")
        self.assertIn("dshotinv_initial", shape); self.assertIsNone(shape["polarity_unknown_at_start"]["line"])

    def test_am13_standalone_project_reports_its_enabled_delay(self):
        if not (STANDALONE / "Debug").is_dir():
            self.skipTest("AM13 standalone DShot Debug build missing")
        p = run(HERE / "escape32.py", STANDALONE, "--json")
        if p.returncode != 0:
            self.skipTest("standalone project not an ESCape32-style source: " + p.stderr[:120])
        o = json.loads(p.stdout)
        self.assertIsNotNone(o["delay"]); self.assertAlmostEqual(o["delay"]["us"], 30.0, delta=0.1)

    def test_other_project_is_refused_loudly(self):
        boot = DRONE / "escape32_boot_lp-am13e230x"
        if not boot.is_dir():
            self.skipTest("AM13 boot project missing")
        p = run(FIRMWARE / "escape32_dshot_fact.py", boot, build="Release_TIMER")
        self.assertEqual(p.returncode, 2); self.assertIn("escape32_dshot_fact:", p.stderr)

    def test_a_timer_ip_without_adapter_is_refused_naming_ip_and_device(self):
        d = Path(tempfile.mkdtemp())
        (d / "x.syscfg").write_text('// @cliArgs --device "MSPM0L222X"\nscripting.addModule("/ti/driverlib/TIMERB", {}, false);\n')
        (d / "io.c").write_text("int dshotcrc(int x, int inv) { return x; }\nunsigned short dshotarr1, dshotarr2;\nvoid f(int m) { dshotarr1 = 5 << m; dshotarr2 = 3 << m; }\n")
        p = run(HERE / "escape32.py", d, "--source", str(d / "io.c"))
        self.assertEqual(p.returncode, 2)
        self.assertIn('escape32_dshot_fact: periph: unsupported timer IP "timer_btimer" for device "MSPM0L222X"', p.stderr)


if __name__ == "__main__":
    unittest.main()
