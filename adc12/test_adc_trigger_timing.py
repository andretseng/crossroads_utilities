"""Idc_A runs 30-32: sampling instant and rate written from memory. The tool states event times from the counter mode and the window
the driver programs; these check the rules it applies."""
import unittest
import adc_trigger_timing as T

GEN = """static const DL_ADC_SeqNConfig gADC_0_SEQ1_SeqNConfig = {
    .enableSequencer = true,
    .sampleWindow = 15,
    .trigger = DL_ADC_TRIGGER_PWM4_SOCA,
    .socStartNumber = DL_ADC_SOC_NUMBER0,
};
"""


class Rules(unittest.TestCase):
    def test_sample_window_rounding_matches_driver(self):      # DL_ADC_setupSequencer: >448 to 16, >192 to 4, >64 to 2
        self.assertEqual([T.sample_window(w) for w in (15, 65, 193, 449, 448)], [15, 66, 196, 464, 448])

    def test_up_count_compare_time(self):
        self.assertIn("t = CMPC TBCLK after counter zero", T.event_time("DL_MCPWM_SOC_TBCTR_U_CMPC", "DL_MCPWM_COUNTER_MODE_UP_DOWN"))
        self.assertIn("t = 2P - CMPD", T.event_time("DL_MCPWM_SOC_TBCTR_D_CMPD", "DL_MCPWM_COUNTER_MODE_UP_DOWN"))
        self.assertIn("t = P", T.event_time("DL_MCPWM_SOC_TBCTR_PERIOD", "DL_MCPWM_COUNTER_MODE_UP_DOWN"))

    def test_generated_struct_fields(self):
        s = T.structs(GEN)["gADC_0_SEQ1_SeqNConfig"]
        self.assertEqual((s["sampleWindow"], s["trigger"]), ("15", "DL_ADC_TRIGGER_PWM4_SOCA"))


if __name__ == "__main__":
    unittest.main()
