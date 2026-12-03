import sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import gpio_input as G
import detect


def rows(*codes):
    return [{"line": i + 1, "code": c} for i, c in enumerate(codes)]


class PinInput(unittest.TestCase):
    def test_mspm0_pin_made_a_digital_input(self):
        r = G.pin_input(rows("x = 1;", "DL_GPIO_initDigitalInput(IOTIM_GPIO_PINCM);"))
        self.assertEqual(r["line"], 2); self.assertIn("plain digital input", r["meaning"])

    def test_am13_input_buffer_enable_is_found_and_the_disable_is_not(self):
        r = G.pin_input(rows("DL_GPIO_setInputEnableBit(APP_RECEIVER_GPIO_PINCM, DL_GPIO_INPUT_DISABLE);", "DL_GPIO_setInputEnableBit(APP_RECEIVER_GPIO_PINCM, DL_GPIO_INPUT_ENABLE);"))
        self.assertEqual(r["line"], 2); self.assertIn("input buffer of the pin is enabled", r["meaning"])

    def test_a_features_call_with_a_port_mask_is_not_the_pin_input_switch(self):
        self.assertIsNone(G.pin_input(rows("DL_GPIO_initDigitalInputFeatures(GPIOA, (1u << 2), DL_GPIO_INVERSION_DISABLE);")))

    def test_the_gpio_adapter_is_the_one_detect_returns_for_both_sdks(self):
        import tempfile
        d = Path(tempfile.mkdtemp()); (d / "x.syscfg").write_text('// @cliArgs --device "MSPM0G350X"\nscripting.addModule("/ti/driverlib/GPIO", {}, false);\n')
        self.assertIs(detect.adapter(d, "gpio").pin_input, G.pin_input)


if __name__ == "__main__":
    unittest.main()
