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


class PullWrites(unittest.TestCase):
    """soft_serial: a single-wire UART must idle HIGH; whether the pin keeps its pull-up after each IOMUX init call is an SDK fact, not a comment."""
    def test_output_init_clears_the_pull_up_and_features_init_restores_it(self):
        r = G.pull_writes(rows("DL_GPIO_initDigitalInputFeatures(SWUART_PINCM, DL_GPIO_INVERSION_DISABLE, DL_GPIO_RESISTOR_PULL_UP, DL_GPIO_HYSTERESIS_ENABLE, DL_GPIO_WAKEUP_DISABLE);",
                               "DL_GPIO_initDigitalOutput(SWUART_PINCM);"))
        self.assertEqual([(x["line"], x["pull"]) for x in r], [(1, "up"), (2, "none")])
        self.assertIn("cleared", r[1]["meaning"])

    def test_generated_timer_pin_input_has_no_pull(self):
        r = G.pull_writes(rows("DL_GPIO_initPeripheralInputFunction(GPIO_SIG_TIMER_C0_IOMUX,GPIO_SIG_TIMER_C0_IOMUX_FUNC);"))
        self.assertEqual(r[0]["pull"], "none")

    def test_features_variant_is_not_taken_for_the_plain_call(self):
        r = G.pull_writes(rows("DL_GPIO_initPeripheralInputFunctionFeatures(X, F, DL_GPIO_INVERSION_DISABLE, DL_GPIO_RESISTOR_PULL_UP, DL_GPIO_WAKEUP_DISABLE);"))
        self.assertEqual(r[0]["pull"], "up")


class Pads(unittest.TestCase):
    def test_mspm0_mask_and_am13_shift_give_the_pad(self):
        self.assertEqual(G.pad_of_read("GPIOA", "(0x10000000)", "mspm0"), "PA28")
        self.assertEqual(G.pad_of_read("GPIO0", "(((uint32_t)1U) << 26)", "am13", {"gpio": {26: "PA26"}}), "PA26")
        self.assertIsNone(G.pad_of_read("GPIO1", "(1U << 2)", "am13", {"gpio": {}}))          # GPIO1 base not in the header: not guessed
        self.assertIsNone(G.pad_of_read("GPIOA", "(0x30000000)", "mspm0"))                   # two pins: no single pad
