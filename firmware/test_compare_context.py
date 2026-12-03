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


def row(line, what, full, guards=()):
    return {"line": line, "what": what, "full": full, "guards": list(guards)}


class Limits(unittest.TestCase):
    def test_the_chain_keeps_casts_and_limits_and_leaves_out_what_is_unrelated_or_later(self):
        """`output = f(input)` was stated from one line while limits followed it (Idc_A 2026-12-01)."""
        rows = [row(1, "set", "u = -d->in[i]"), row(2, "set", "s = sat(u, 0.5)"), row(3, "set", "other = 7"),
                row(4, "write", "d->cmp[i] = (int)(s * p)"), row(5, "write", "d->cmp[i] = d->low", [(5, True)]),
                row(6, "write", "d->gain = 2"),
                row(7, "call", "DL_MCPWM_setCounterCompareShadowValue(b, DL_MCPWM_COUNTER_COMPARE_1A, d->cmp[0])"),
                row(8, "write", "d->cmp[0] = 0")]
        self.assertEqual([r["line"] for r in C.chain_rows(rows, ["d->cmp[0]"])], [1, 2, 4, 5])

    def test_a_chained_assignment_is_listed_once_and_an_unassigned_value_gives_nothing(self):
        rows = [row(1, "write", "a->x[0] = b->y[0] = d->v"), row(1, "write", "b->y[0] = d->v")]
        self.assertEqual(len(C.chain_rows(rows, ["a->x[0]", "b->y[0]"])), 1)
        self.assertEqual(C.chain_rows(rows, ["z"]), [])

    def test_a_call_that_gets_the_value_by_address_is_listed_as_a_possible_change(self):
        """A local copy was passed by address to a compensation function before the compare write (single shunt)."""
        rows = [row(1, "write", "a.value[0] = d->cmp[0]"), row(2, "call", "fix(h, d->gain, &a, &b)"), row(3, "call", "log(d->cmp[1])"),
                row(4, "call", "DL_MCPWM_setCounterCompareShadowValue(x, DL_MCPWM_COUNTER_COMPARE_1A, a.value[0])")]
        found = C.chain_rows(rows, ["a.value[0]"])
        self.assertEqual([r["line"] for r in found], [1, 2])
        self.assertIn("may change it", found[1]["full"])

    @unittest.skipUnless((P / "Debug" / "makefile").is_file(), "AM13 Debug build not present")
    def test_the_source_reader_lists_the_clamps_before_the_compare_write(self):
        hal = "solutions/motor_control/common_files/hal/controller_interface/include/hal.h:300-330"
        out = subprocess.run([sys.executable, str(HERE / "firmware_facts.py"), str(P), "--build", "Debug", hal], capture_output=True, text=True, timeout=600).stdout
        chain = out.split("compare write in HAL_writePWMData()", 1)[-1].split("The value written", 1)[0]
        for part in ("__fsat", "pPWMData->minCMPValue   under: if", "handle->pwmPeriod - pPWMData->minCMPValue"):
            self.assertIn(part, chain, out[:3000])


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



class HalfBridgeRule(unittest.TestCase):
    """Idc_A runs 23 and 27: (0.5 + d)*Vdc called midpoint-referred; the upper diode said to draw nothing from the bus. The rule text
    lives in foc/half_bridge_average.py; this checks that the compare block prints it."""
    def test_block_prints_half_bridge_rule(self):
        import half_bridge_average
        cand = {"instance": "pwm0", "name": "PWM", "block": "MCPWM0", "mode": "up-down", "outputs": {}}
        self.assertIn(half_bridge_average.SENTENCE, C.lines_for({}, [cand], "x.dot"))

if __name__ == "__main__":
    unittest.main()
