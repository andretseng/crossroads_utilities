import sys, tempfile, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import detect

AM13 = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"


def project(text):
    d = Path(tempfile.mkdtemp())
    (d / "x.syscfg").write_text(text)
    return d


class Detect(unittest.TestCase):
    def test_am13_modules_map_to_the_two_adapters(self):
        p = project('/**\n * @cliArgs --device "AM13E230x" --part "AM13E230x"\n */\nconst a = scripting.addModule("/drivers/mcpwm", {}, false);\n'
                    'const b = scripting.addModule("/drivers/adc", {}, false);\nconst c = scripting.addModule("/drivers/cmpsslite", {}, false);\n')
        found = detect.ips(p)
        self.assertEqual((found["pwm"], found["adc"], found["comparator"]), ("pwm_mcpwm", "adc_adc12", "cmpss_lite"))
        self.assertTrue(hasattr(detect.adapter(p, "pwm"), "block"))
        self.assertTrue(hasattr(detect.adapter(p, "adc"), "describe"))

    def test_an_ip_without_adapter_fails_loudly_naming_ip_and_device(self):
        p = project('// @cliArgs --device "F28P65x" --part "F28P65x_169NMR"\nscripting.addModule("/driverlib/epwm.js");\nscripting.addModule("/driverlib/adc.js");\n')
        with self.assertRaises(detect.Unsupported) as e:
            detect.adapter(p, "pwm")
        self.assertIn('unsupported pwm IP "pwm_epwm" for device "F28P65x"', str(e.exception))
        self.assertIn("Supported pwm adapters: pwm_mcpwm", str(e.exception))
        with self.assertRaises(detect.Unsupported):
            detect.adapter(p, "adc")

    def test_the_same_adc_module_path_on_another_device_is_not_taken_for_adc12(self):
        p = project('// @cliArgs --device "AM263x"\nscripting.addModule("/drivers/adc");\n')
        with self.assertRaises(detect.Unsupported):
            detect.adapter(p, "adc")

    def test_no_syscfg_or_no_ip_of_the_role_claims_nothing(self):
        self.assertIsNone(detect.adapter(Path(tempfile.mkdtemp()), "pwm"))
        self.assertIsNone(detect.adapter(project('// @cliArgs --device "AM13E230x"\n'), "pwm"))

    @unittest.skipUnless(AM13.is_dir(), "AM13 project missing")
    def test_the_real_am13_project_gets_mcpwm_and_adc12(self):
        found = detect.ips(AM13)
        self.assertEqual((found["device"], found["pwm"], found["adc"]), ("AM13E230x", "pwm_mcpwm", "adc_adc12"))


MSPM0 = Path.home() / "workspace_ccstheia/drone/escape32_mspm0g3507_gcc"
AM13_BOOT = Path.home() / "workspace_ccstheia/drone/escape32_boot_lp-am13e230x"


class TimerRole(unittest.TestCase):
    def test_timer_modules_of_both_sdks_get_the_gptimer_adapter(self):
        am13 = project('// @cliArgs --device "AM13E230x"\nscripting.addModule("/drivers/timerCapture", {}, false);\n')
        mspm0 = project('// @cliArgs --device "MSPM0G350X"\nscripting.addModule("/ti/driverlib/TIMER", {}, false);\n')
        self.assertEqual(detect.ips(am13)["timer"], "timer_gptimer")
        self.assertEqual(detect.ips(mspm0)["timer"], "timer_gptimer")
        self.assertTrue(hasattr(detect.adapter(am13, "timer"), "timer_stage"))

    def test_a_timer_ip_without_adapter_fails_loudly_with_the_exact_text(self):
        p = project('// @cliArgs --device "MSPM0L222X"\nscripting.addModule("/ti/driverlib/TIMERB", {}, false);\n')
        with self.assertRaises(detect.Unsupported) as e:
            detect.adapter(p, "timer")
        self.assertEqual(str(e.exception),
                         'periph: unsupported timer IP "timer_btimer" for device "MSPM0L222X" (detected from x.syscfg (@cliArgs --device, addModule)). '
                         'No adapter exists for "timer_btimer". Supported timer adapters: timer_gptimer. '
                         'Nothing is claimed; add utilities/periph/timer_btimer/ to support this peripheral.')

    def test_ecap_does_not_stand_in_for_the_timer(self):
        p = project('// @cliArgs --device "AM13E230x"\nscripting.addModule("/drivers/ecap", {}, false);\n')
        found = detect.ips(p)
        self.assertEqual(found["ecap"], "ecap")
        self.assertNotIn("timer", found)
        self.assertIsNone(detect.adapter(p, "timer"))

    def test_timer_named_only_by_its_interrupt_and_dma_event_is_found(self):
        # AM13 DShot projects configure TIMG4 in C: the .syscfg holds no timer module, only TIMG4_0_INT and the DMA trigger
        p = project('// @cliArgs --device "AM13E230x"\nscripting.addModule("/drivers/gpio", {}, false);\nx.peripheralTrigger = "DL_DMA_TRIGGER_SOURCE_TIMG4_0_GEN_EVENT1";\n')
        found = detect.ips(p)
        self.assertEqual(found["timer"], "timer_gptimer")
        self.assertIn("no timer module", found["timer_source"])

    def test_gpio_role_follows_the_device(self):
        am13 = project('// @cliArgs --device "AM13E230x"\nscripting.addModule("/drivers/gpio", {}, false);\n')
        am26 = project('// @cliArgs --device "AM263x"\nscripting.addModule("/drivers/gpio", {}, false);\n')
        self.assertEqual(detect.ips(am13)["gpio"], "gpio_ti-cortex-m")
        with self.assertRaises(detect.Unsupported) as e:
            detect.adapter(am26, "gpio")
        self.assertIn('unsupported gpio IP "gpio_unknown(AM263x)"', str(e.exception))

    @unittest.skipUnless(MSPM0.is_dir(), "MSPM0 project missing")
    def test_the_linked_syscfg_of_the_mspm0_project_is_read(self):
        # escape32_mspm0g3507_gcc holds no .syscfg of its own: ESCape32.syscfg is a linked resource of its .project
        found = detect.ips(MSPM0)
        self.assertEqual((found["device"], found["timer"], found["gpio"]), ("MSPM0G350X", "timer_gptimer", "gpio_ti-cortex-m"))

    @unittest.skipUnless(AM13.is_dir(), "AM13 project missing")
    def test_the_am13_app_keeps_ecap_and_gets_the_timer_from_its_event_references(self):
        found = detect.ips(AM13)
        self.assertEqual((found["ecap"], found["timer"]), ("ecap", "timer_gptimer"))

    @unittest.skipUnless(AM13_BOOT.is_dir(), "AM13 boot project missing")
    def test_the_am13_boot_project_timer_module_is_found(self):
        self.assertEqual(detect.ips(AM13_BOOT)["timer"], "timer_gptimer")


if __name__ == "__main__":
    unittest.main()
