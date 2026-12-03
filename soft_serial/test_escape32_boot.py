"""soft_serial/escape32_boot.py on the two ESCape32 bootloaders (numbers read by hand from the sources 2026-12-03; slow: the compiler runs)."""
import json, subprocess, sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
WS = Path.home() / "workspace_ccstheia" / "drone"


def run(project, build):
    p = subprocess.run([sys.executable, str(HERE / "escape32_boot.py"), str(project), "--build", build, "--json"], capture_output=True, text=True, timeout=900)
    return json.loads(p.stdout)


class Am13Boot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        proj = WS / "escape32_boot_lp-am13e230x"
        if not proj.is_dir(): raise unittest.SkipTest("AM13 boot project missing")
        cls.r = run(proj, "Release_TIMER")

    def test_timer_numbers(self):
        m = self.r["measurements"]
        self.assertEqual((m["rx_bit_ticks"], m["rx_sample_ticks"], m["tx_bit_ticks"], m["clock_hz"]), (833, 417, 833, 32000000))
        self.assertEqual(m["timeout_s"], 0.5)

    def test_frame_resyncs_on_framing_error(self):
        m = self.r["measurements"]
        self.assertEqual((m["start_level"], m["data_bits"], m["stop_level"]), (0, 8, 1)); self.assertTrue(m["frame_error_action"].startswith("resync"))

    def test_pad_pa26_has_no_pull_up_in_release_timer(self):
        texts = " ".join(f["text"] for f in self.r["facts"])
        self.assertIn("pad PA26", texts); self.assertEqual(self.r["measurements"]["idle_pull"], "none")

    def test_waveform_last_stop_one_tick_and_every_falling_edge_retimes(self):
        """the two compositions the model got wrong on 2026-12-03 (session 2026-12-03T14-04-15)."""
        m = self.r["measurements"]
        self.assertEqual(m["tx_last_stop_hold_ticks"], 1); self.assertIn("CCPD = 0", m["tx_release"])
        self.assertTrue(m["rx_retime"].startswith("every falling edge"))
        f = {x["item"]: x for x in self.r["spec"]["findings"]}
        self.assertEqual(f["last stop bit"]["status"], "differ")

    def test_busclk_alternative_is_stated_not_decided(self):
        t = next(f["text"] for f in self.r["facts"] if "if the timer ran at the SDK BUSCLK" in f["text"])
        self.assertIn("19207.7", t); self.assertIn("not decided by the code", t)


class Mspm0Boot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        proj = WS / "escape32_boot_mspm0g3507_gcc"
        if not proj.is_dir(): raise unittest.SkipTest("MSPM0 boot project missing")
        cls.r = run(proj, "Debug")

    def test_two_timers(self):
        m = self.r["measurements"]
        self.assertEqual((m["rx_bit_ticks"], m["rx_sample_ticks"], m["tx_bit_ticks"], m["clock_hz"], m["timeout_s"]), (2083, 1041, 2083, 80000000, 0.5))

    def test_pull_up_cleared_by_output_init_and_restored(self):
        pulls = [(f["line"], f["text"].split(" (")[0]) for f in self.r["facts"] if "PA28 pull" in f["text"]]
        self.assertIn((259, "PA28 pull none"), pulls); self.assertIn((288, "PA28 pull up"), pulls)
        self.assertEqual(self.r["measurements"]["idle_pull"], "up")

    def test_waveform_gpio_write_holds_stop_a_full_bit_and_restart_is_software(self):
        m = self.r["measurements"]
        self.assertEqual(m["tx_last_stop_hold_ticks"], 2083)
        self.assertTrue(m["rx_retime"].startswith("software restart only when"))
        self.assertIn("n == 10", m["rx_retime"])

    def test_framing_error_aborts(self):
        self.assertTrue(self.r["measurements"]["frame_error_action"].startswith("abort"))


if __name__ == "__main__":
    unittest.main()
