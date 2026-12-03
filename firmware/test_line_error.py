#!/usr/bin/env python3
"""line_error.py: the change an operand error makes to one source line, from the build's compiler (Idc_A runs 11-32)."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import line_error  # noqa: E402

AM13 = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"
IDC = "solutions/motor_control/common_files/app_lib/source/motor_common.c:986"


def run(*args):
    return subprocess.run([sys.executable, str(HERE / "line_error.py"), str(AM13), "--build", "Debug", IDC, *args],
                          capture_output=True, text=True, timeout=900, env={k: v for k, v in os.environ.items() if k != "LEDGER_DIR"})


class Substitute(unittest.TestCase):
    def test_operands_are_replaced_as_written_and_products_are_not_dereferences(self):
        e, found = line_error.substitute("(da * ia) + (db * ib)", {"da": "1", "ia": "2", "db": "3", "ib": "4"})
        self.assertEqual(found, {"da", "ia", "db", "ib"})
        self.assertNotIn("da", e)
        e, found = line_error.substitute("x * p + *p", {"*p": "5", "x": "1", "p": "7"})
        self.assertEqual(e.count("((float)(5))"), 1)              # only the dereference, not `* p` of the product
        self.assertIn("((float)(7))", e)

    def test_a_longer_operand_is_not_cut_by_a_shorter_name(self):
        e, found = line_error.substitute("a.value[0] + a2", {"a.value[0]": "1", "a2": "2"})
        self.assertEqual(e, "((float)(1)) + ((float)(2))")

    def test_assignment_split_ignores_comparisons(self):
        self.assertEqual(line_error.split_assignment("x = a == b"), ("x", "a == b"))
        with self.assertRaises(SystemExit):
            line_error.split_assignment("x += a")


@unittest.skipUnless((AM13 / "Debug" / "makefile").is_file(), "AM13 Debug build not present")
class OnTheIdcLine(unittest.TestCase):
    AT = ["--at", "da=0.3", "db=-0.1", "dc=-0.2", "ia=5", "ib=-2", "ic=-3"]

    def test_a_common_current_error_changes_the_result_by_sum_d_times_e_not_half_sum_i(self):
        # the duties sum to 0 here, so a common error 0.1 on all currents changes Idc_A by 0; the claimed 0.5*sum(i) is 0.15
        r = run(*self.AT, "--error", "ia=0.1", "ib=0.1", "ic=0.1", "--claim", "0.5*(ia+ib+ic)")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("change caused by the errors (with - at): 0\n", r.stdout)
        self.assertIn("NOT EQUAL", r.stdout)

    def test_the_partial_derivative_claim_is_equal(self):
        r = run(*self.AT, "--error", "ia=0.1", "ib=-0.05", "ic=0.2", "--claim", "0.3*0.1 + (-0.1)*(-0.05) + (-0.2)*0.2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("EQUAL (within float rounding)", r.stdout)
        self.assertNotIn("NOT EQUAL", r.stdout)

    def test_an_operand_without_a_value_fails_loudly(self):
        r = run("--at", "da=0.3", "db=-0.1", "dc=-0.2", "ia=5", "ib=-2", "--error", "ia=0.1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ic", r.stderr)

    def test_a_name_that_is_not_an_operand_is_refused(self):
        r = run(*self.AT, "Idc=1", "--error", "ia=0.1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not an operand", r.stderr)

    def test_the_relation_block_of_the_line_hands_over_the_command(self):
        # a model that reads the sum-of-products relation gets the ready command with the line's own operands
        import relations
        path = AM13 / IDC.split(":")[0]
        rows = [s for _, s in relations.block(AM13, "Debug", path, 986, 986)]
        check = [s for s in rows if s.startswith("CHECK ")]
        self.assertEqual(len(check), 1, rows)
        self.assertIn("line_error.py", check[0])
        self.assertIn(f"{IDC} --at da=<value> ia=<value>", check[0])
        # the numbers are already in the output: one measured sum, three different changes (a model that never runs the command still sees them)
        battery = [s for s in rows if s.startswith("LINE ERROR ")]
        self.assertEqual(len(battery), 1, rows)
        self.assertIn("sum 0.3", battery[0]); self.assertNotIn("measured sum", battery[0])
        self.assertIn("ia, ib, ic + 0.1: change 0;", battery[0])
        self.assertIn("ia, ib, ic + 0.1: change 0.03;", battery[0])
        self.assertIn("only ic + 0.3: change -0.03.", battery[0])
        self.assertNotIn("0.5*", battery[0])


if __name__ == "__main__":
    unittest.main()
