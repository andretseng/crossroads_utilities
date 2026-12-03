import sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "firmware"))
import compare_adapter as A
import compare_context as C

CODE = ("DL_MCPWM_setCounterCompareShadowValue(b, DL_MCPWM_COUNTER_COMPARE_1A,\n  d->cmp[0]); // x\n"
        "DL_MCPWM_setCounterCompareShadowValue(b, DL_MCPWM_COUNTER_COMPARE_1B, d->cmp[0]);\n")
ROWS = ['m1.$name = "PWM";', 'm1.timeBase.counterMode = "X_UP_DOWN";', 'm1.peripheral.$assign = "MCPWM4";']


def nodes(zero, period, up, down):
    return {"PWM4_AQ_1A": f"PWM4_AQ_1A / (Zero:{zero} / Period:{period} / CountUpCmpA:{up} / CountDownCmpB:{down})"}


class Block(unittest.TestCase):
    def text(self, n, writes=None):
        return "\n".join(C.lines_for(writes or A.compare_writes(CODE), A.candidates(ROWS, n, []), "g.dot"))

    def test_equal_compares_give_one_relation_and_reversed_actions_reverse_it(self):
        self.assertIn("C = `d->cmp[0]` in the requested lines, so high fraction = 1 - 1*C/P (it falls", self.text(nodes("LOW", "HIGH", "HIGH", "LOW")))
        self.assertIn("high fraction = 0 + 1*C/P (it rises", self.text(nodes("HIGH", "LOW", "LOW", "HIGH")))

    def test_nothing_is_claimed_without_actions_or_equal_writes(self):
        self.assertIn("not established", self.text({}))
        unequal = {("1", "A"): ["x"], ("1", "B"): ["y"]}
        self.assertNotIn("so high fraction", self.text(nodes("LOW", "HIGH", "HIGH", "LOW"), unequal))
        self.assertEqual(A.compare_writes("OtherDriver_setCompare(b, 1, x);"), {})



class Names(unittest.TestCase):
    def test_only_mcpwm_compare_writes_are_this_adapters(self):
        self.assertTrue(A.is_compare_call("DL_MCPWM_setCounterCompareShadowValue"))
        self.assertFalse(A.is_compare_call("EPWM_setCounterCompareValue"))
        self.assertTrue(A.is_write("DL_MCPWM_setCounterCompareValue(b, DL_MCPWM_COUNTER_COMPARE_2B, x);"))


if __name__ == "__main__":
    unittest.main()
