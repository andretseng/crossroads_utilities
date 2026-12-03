"""soft_serial/spec.py: the UART 8N1 comparison must call a real divergence a divergence (AM13 boot: PA26 without pull-up) and not invent numbers."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import spec

GOOD = {"nominal_baud": 38400, "clock_hz": 80000000, "rx_bit_ticks": 2083, "rx_sample_ticks": 1041, "tx_bit_ticks": 2083, "start_level": 0, "data_bits": 8,
        "parity_bits": 0, "stop_level": 1, "stop_bits": 1, "rx_bit_order": "LSB first", "tx_bit_order": "LSB first", "idle_pull": "up", "frame_error_action": "abort", "timeout_s": 0.5,
        "tx_last_stop_hold_ticks": 2083, "rx_retime": "software restart only when `!DL_GPIO_readPins(...) && n == 10`"}


def status(res, item):
    return next(f for f in res["findings"] if f["item"] == item)["status"]


class Uart(unittest.TestCase):
    def test_mspm0_boot_numbers_all_match(self):
        res = spec.check_uart(dict(GOOD))
        self.assertNotIn("differ", res["counts"]); self.assertNotIn("missing", res["counts"])
        self.assertAlmostEqual(spec.baud_error_pct(80000000, 2083, 38400), 0.0159, places=3)

    def test_half_clock_doubles_the_bit_time_and_is_a_difference(self):
        res = spec.check_uart({**GOOD, "clock_hz": 40000000})       # the MCLK vs SemiMCLK question: same ticks, half the clock
        self.assertEqual(status(res, "rx bit rate"), "differ")

    def test_no_pull_up_is_a_difference_not_a_match(self):
        res = spec.check_uart({**GOOD, "idle_pull": "none"})
        self.assertEqual(status(res, "idle level"), "differ")
        self.assertIn("external pull-up", next(f["text"] for f in res["findings"] if f["item"] == "idle level"))

    def test_msb_first_and_sample_at_quarter_bit_differ(self):
        res = spec.check_uart({**GOOD, "rx_bit_order": "MSB first", "rx_sample_ticks": 520})
        self.assertEqual(status(res, "rx bit order"), "differ"); self.assertEqual(status(res, "rx sample point"), "differ")

    def test_absent_measurements_are_missing_not_matched(self):
        res = spec.check_uart({"nominal_baud": 38400})
        self.assertEqual(status(res, "rx bit rate"), "missing"); self.assertEqual(status(res, "idle level"), "missing")
        self.assertEqual(status(res, "data_bits"), "missing")


    def test_last_stop_bit_released_after_one_tick_without_pull_up_differs(self):
        """soft UART 2026-12-03: AM13 drives the last stop bit 1 tick (LACT on load, break at the next zero), PA26 has no pull-up."""
        res = spec.check_uart({**GOOD, "tx_bit_ticks": 833, "tx_last_stop_hold_ticks": 1, "idle_pull": "none", "tx_release": "CCPD = 0"})
        self.assertEqual(status(res, "last stop bit"), "differ")
        self.assertIn("only 1 of 833 ticks", next(f["text"] for f in res["findings"] if f["item"] == "last stop bit"))
        self.assertEqual(status(spec.check_uart({**GOOD, "tx_last_stop_hold_ticks": 2083}), "last stop bit"), "match")
        self.assertEqual(status(spec.check_uart({**GOOD, "tx_last_stop_hold_ticks": 1}), "last stop bit"), "match")      # internal pull-up holds it

if __name__ == "__main__":
    unittest.main()
