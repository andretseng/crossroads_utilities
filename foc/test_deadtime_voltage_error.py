"""Idc_A run 17 (2026-12-03): a dead band was written as always reducing on-time and bus current; the tools that report dead-band settings now
print that the sign of the dead-time error follows the phase current."""
import unittest
import deadtime_voltage_error


class DeadTime(unittest.TestCase):
    def test_pwm_dead_band_settings_are_recognised(self):
        for t in ("mcpwm1.deadBand.delayRED", "DL_MCPWM_configureDeadBand(MTR1, &cfg)", "EPwm1Regs.DBRED.bit.DBRED", "deadTime_ns"):
            self.assertTrue(deadtime_voltage_error.applies(t), t)

    def test_a_throttle_deadband_is_not_a_pwm_dead_band(self):
        self.assertFalse(deadtime_voltage_error.applies("throttle_deadband", "flashLoadParams() assign throttle_deadband"))

    def test_the_sentence_gives_both_current_directions_and_the_sign_rule(self):
        s = deadtime_voltage_error.SENTENCE
        self.assertIn("i > 0", s); self.assertIn("i < 0", s)
        self.assertIn("commanded - T_on_upper", s); self.assertIn("commanded + T_on_lower", s)
        self.assertIn("-T_on_upper / Tpwm", s); self.assertIn("+T_on_lower / Tpwm", s)   # run 19: RED != FED was written as one symmetric delay
        self.assertIn("board connection", s)



class ProductSign(unittest.TestCase):
    """Idc_A run 29 (29.01): delta_d * i said to flip sign with i."""
    def test_sentence_says_the_product_is_negative_both_ways(self):
        import deadtime_voltage_error
        self.assertIn("negative for BOTH directions", deadtime_voltage_error.SENTENCE)

if __name__ == "__main__":
    unittest.main()
