import subprocess, sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import compare_context as C

P = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"
CODE = ("DL_MCPWM_setCounterCompareShadowValue(b, DL_MCPWM_COUNTER_COMPARE_1A,\n  d->cmp[0]); // x\n"
        "DL_MCPWM_setCounterCompareShadowValue(b, DL_MCPWM_COUNTER_COMPARE_1B, d->cmp[0]);\n")
ROWS = ['m1.$name = "PWM";', 'm1.timeBase.counterMode = "X_UP_DOWN";', 'm1.peripheral.$assign = "MCPWM4";']


def nodes(zero, period, up, down):
    return {"PWM4_AQ_1A": f"PWM4_AQ_1A / (Zero:{zero} / Period:{period} / CountUpCmpA:{up} / CountDownCmpB:{down})"}


class Block(unittest.TestCase):
    def text(self, n, writes=None):
        return "\n".join(C.lines_for(writes or C.compare_writes(CODE), C.candidates(ROWS, n, []), "g.dot"))

    def test_equal_compares_give_one_relation_and_reversed_actions_reverse_it(self):
        self.assertIn("C = `d->cmp[0]` in the requested lines, so high fraction = 1 - 1*C/P (it falls", self.text(nodes("LOW", "HIGH", "HIGH", "LOW")))
        self.assertIn("high fraction = 0 + 1*C/P (it rises", self.text(nodes("HIGH", "LOW", "LOW", "HIGH")))

    def test_nothing_is_claimed_without_actions_or_equal_writes(self):
        self.assertIn("not established", self.text({}))
        unequal = {("1", "A"): ["x"], ("1", "B"): ["y"]}
        self.assertNotIn("so high fraction", self.text(nodes("LOW", "HIGH", "HIGH", "LOW"), unequal))
        self.assertEqual(C.compare_writes("OtherDriver_setCompare(b, 1, x);"), {})


@unittest.skipUnless((P / "Debug/makefile").is_file(), "project missing")
class Real(unittest.TestCase):
    def test_context_comes_first_for_the_recorded_request(self):
        hal = "solutions/motor_control/common_files/hal/controller_interface/include/hal.h:295-345"
        for extra in ([], ["--json"]):
            p = subprocess.run([sys.executable, str(HERE / "firmware_facts.py"), str(P), "--build", "Debug", hal, *extra],
                               capture_output=True, text=True, timeout=600, env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home())})
            head = p.stdout if extra else "\n".join(p.stdout.splitlines()[:20])
            self.assertIn("so high fraction = 1 - 1*C/P", head, p.stdout[:1500] + p.stderr[-800:])


if __name__ == "__main__":
    unittest.main()
