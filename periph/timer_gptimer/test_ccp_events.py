"""ccp_events: the two compositions the model got wrong (soft UART 2026-12-03)."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ccp_events as E


class Hold(unittest.TestCase):
    def test_am13_load_action_after_zero_poll_holds_last_level_one_tick(self):
        poll = E.poll_event("if (!(TIMG4->CPU_INT.RIS & GPTIMER_CPU_INT_RIS_Z_MASK)) continue;")
        act = E.action_event("TIMG4->COUNTERREGS.CCACT_01[IO_CC] = p ? GPTIMER_CCACT_01_LACT_CCP_LOW : GPTIMER_CCACT_01_LACT_CCP_HIGH;")
        self.assertEqual((poll, act), ("zero", "load"))
        self.assertEqual(E.level_hold_ticks(poll, act, 832), {"delay": 832, "last_hold": 1, "period": 833})

    def test_mspm0_gpio_write_on_load_event_holds_a_full_period(self):
        poll = E.poll_event("if (!DL_Timer_getRawInterruptStatus(SWUART_TMO_INST, DL_TIMER_INTERRUPT_LOAD_EVENT)) continue;")
        act = E.action_event("DL_GPIO_setPins(SWUART_GPIO_PORT, SWUART_GPIO_PIN);")
        self.assertEqual(E.level_hold_ticks(poll, act, 2082)["last_hold"], 2083)


class ZeroCondition(unittest.TestCase):
    def test_tx_entry_clears_and_rx_restore_sets_falling(self):
        self.assertEqual(E.zero_condition("TIMG4->COUNTERREGS.CCCTL_01[IO_CC ^ 1] = GPTIMER_CCCTL_01_COC_CAPTURE;"), "none")
        self.assertEqual(E.zero_condition("TIMG4->COUNTERREGS.CCCTL_01[IO_CC ^ 1] = GPTIMER_CCCTL_01_COC_CAPTURE | GPTIMER_CCCTL_01_ZCOND_CC_TRIG_FALL;"), "falling")
        self.assertIsNone(E.zero_condition("TIMG4->COUNTERREGS.CCCTL_01[IO_CC ^ 1] |= GPTIMER_CCCTL_01_CCOND_CC_TRIG_FALL;"))


if __name__ == "__main__":
    unittest.main()
