import json, subprocess, sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gpio_pads as g
W = Path.home() / "workspace_ccstheia/drone"


def defs(**kv):
    return {k: (v, "/p/config.h", i + 1) for i, (k, v) in enumerate(kv.items())}


class Names(unittest.TestCase):
    def test_mspm0_pin_mask_and_mux_give_one_pad_with_its_timer_channel(self):
        # DShot v2r10/v2r12 and softuart 2026-11-26: no fact held the name PA28, so the answer lost the pad
        d = defs(IOTIM_PORT="GPIOA", IOTIM_PIN="DL_GPIO_PIN_28", IOTIM_CM="(IOMUX_PINCM3)", IOTIM_FN="IOMUX_PINCM3_PF_TIMG7_CCP0")
        d["IOMUX_PINCM3_PF_GPIOA_DIO28"] = ("((uint32_t)0x1)", "/sdk/source/ti/x.h", 1)
        (e,) = g.pads(d)
        self.assertEqual((e["pad"], e["pincm"], e["functions"], e["problems"]), ("PA28", 3, ["TIMG7_CCP0"], []))

    def test_a_mux_that_belongs_to_another_pad_is_reported(self):
        d = defs(X_PORT="GPIOA", X_PIN="DL_GPIO_PIN_28", X_CM="IOMUX_PINCM4")
        d["IOMUX_PINCM4_PF_GPIOA_DIO31"] = ("1", "/sdk/source/ti/x.h", 1)
        self.assertEqual([x["pad"] for x in g.pads(d)], ["PA28", "PA31"])          # two different pads, never silently merged

    def test_am13_vendor_names(self):
        (e,) = g.pads(defs(RX_CM="(IOMUX_PINCM_PA26)", RX_FN="(IOMUX_PA26_TIMG4_0_CCP0)", PULL="IOMUX_PINCM_PIPU_ENABLE"))
        self.assertEqual((e["pad"], e["functions"]), ("PA26", ["TIMG4_0_CCP0"]))

    def test_am13_indexed_pinmux_write(self):
        pinmap = "  IOMUX_PINCM_PA26       = 26,\n  IOMUX_PINCM_PA27 = 27,\n"
        d = {"IOMUX_PA27_TIMG4_0_CCP1": ("3U", "h", 1), "IOMUX_PA27_UC0_TX": ("9U", "h", 2), "IOMUX_PA26_TIMG4_0_CCP0": ("3U", "h", 3)}
        w = [{"target": "IOMUX->SECCFG.PINCM", "index": "IO_PAD", "index_value": 27, "value": "IO_PINCM(3)", "value_int": 0x20083, "line": 9, "file": "/p/io.c"},
             {"target": "TIMG4->CTR", "index_value": None, "value_int": 0, "line": 1, "file": "/p/io.c"}]
        (e,) = g.pinmux_writes(w, pinmap, d)
        self.assertEqual((e["pad"], e["writes"][0]["selects"]), ("PA27", ["TIMG4_0_CCP1"]))
        self.assertIn("PINCM index 27", g.sentence(e))


class Projects(unittest.TestCase):
    def run_tool(self, name, build="Debug"):
        if not (W / name).is_dir():
            self.skipTest(name + " missing")
        p = subprocess.run([sys.executable, str(HERE / "gpio_pads.py"), str(W / name), "--build", build, "--json"], capture_output=True, text=True, timeout=600)
        self.assertEqual(p.returncode, 0, p.stderr)
        return {e["pad"]: e for e in json.loads(p.stdout)}

    def test_mspm0_boot_soft_uart_pin(self):
        self.assertEqual(self.run_tool("escape32_boot_mspm0g3507_gcc")["PA28"]["functions"], ["TIMG7_CCP0"])

    def test_am13_receiver_pins(self):
        r = self.run_tool("dshot_am13e230x_ticlang")
        self.assertEqual((r["PA26"]["functions"], r["PA3"]["functions"]), (["TIMG4_0_CCP0"], ["TIMG12_0_CCP0"]))


if __name__ == "__main__":
    unittest.main()
