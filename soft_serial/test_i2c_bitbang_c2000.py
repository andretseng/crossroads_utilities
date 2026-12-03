"""i2c_bitbang_c2000 on esc_eprom_programmer_for_f28p65x: TX bit 5 us high + 10 us low (66.7 kHz), RX 5 + 5 us (100 kHz) -- the TX/RX asymmetry the
design note found by hand; and check_i2c flags a too-short SCL low time."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import i2c_bitbang_c2000 as T
import spec

P = Path.home() / "workspace_ccstheia/industrial_comm/esc_eprom_programmer_for_f28p65x"


@unittest.skipUnless(P.exists(), "project not on this machine")
class F28p65x(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.a = T.analyse(P, "CPU1_LAUNCHXL_RAM", "i2c_bitbang.c")
        cls.m = T.measurements(cls.a)

    def test_pins_by_behaviour(self):
        self.assertEqual((self.a["sda"], self.a["scl"]), ("I2C_BB_SDA_PIN", "I2C_BB_SCL_PIN"))

    def test_tx_and_rx_bit_times_differ(self):
        self.assertEqual((self.m["tx_scl_high_us"], self.m["tx_scl_low_us"]), (5.0, 10.0))
        self.assertEqual((self.m["rx_scl_high_us"], self.m["rx_scl_low_us"]), (5.0, 5.0))

    def test_start_stop_and_samples(self):
        self.assertTrue(self.m["start_sda_fall_while_scl_high"] and self.m["stop_sda_rise_while_scl_high"])
        self.assertTrue(self.m["tx_ack_sampled_scl_high"] and self.m["rx_data_sampled_scl_high"])
        self.assertEqual((self.m["t_hd_sta_us"], self.m["t_su_sto_us"]), (5.0, 5.0))


class CheckI2c(unittest.TestCase):
    def test_short_low_time_differs(self):
        res = spec.check_i2c({"tx_scl_high_us": 10.0, "tx_scl_low_us": 4.0, "rx_scl_high_us": 5.0, "rx_scl_low_us": 5.0})
        tx = next(f for f in res["findings"] if f["item"] == "tx SCL")
        self.assertEqual(tx["status"], "differ")
        self.assertIn("t_LOW >= 4.7", tx["text"])


if __name__ == "__main__":
    unittest.main()
