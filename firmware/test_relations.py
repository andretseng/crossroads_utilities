#!/usr/bin/env python3
"""A model derived "outputs sum to zero" and "every 60" from lines that say otherwise (Idc_A 2026-12-01): the program states both."""
import shutil, subprocess, sys, tempfile, unittest, json
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import c_facts
import relations

CC = shutil.which("clang") or str(Path.home() / "ti/ccs2101/ccs/tools/compiler/ti-cgt-armllvm_5.1.1.LTS/bin/tiarmclang")
AM13 = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"


def function(source, name="f"):
    p = Path(tempfile.mkdtemp()) / "x.c"
    p.write_text(source)
    r = subprocess.run([CC, "-fsyntax-only", "-Xclang", "-ast-dump=json", "-Xclang", "-ast-dump-filter=" + name, str(p)],
                       capture_output=True, text=True, check=True)
    return json.loads(r.stdout), c_facts._make_offset_to_line(source)


@unittest.skipUnless(Path(CC).is_file(), "no clang")
class Relations(unittest.TestCase):
    def test_a_shared_term_stays_in_the_sum_of_the_outputs(self):
        fn, line = function("void f(float a,float b,float k,float *x,float *y){\n *x = a - k;\n *y = b - k;\n}\n")
        self.assertIn("*x + *y = (1)*a + (-2)*k + (1)*b", relations.written_sum(fn, line)[2])

    def test_no_sum_when_an_output_is_conditional_rewritten_or_not_plain_arithmetic(self):
        for body in ("*x=a; if(a>0.0f) *y=b;", "*x=a; *y=b; *x=b;", "*x=a*b; *y=b;", "*x=a; a=b; *y=a;", "*x=(int)a; *y=b;"):
            fn, line = function("void f(float a,float b,float *x,float *y){" + body + "}")
            self.assertIsNone(relations.written_sum(fn, line), body)

    def test_locals_assigned_once_are_replaced_so_inputs_that_cancel_leave_the_sum(self):
        src = ("void f(float a,float m,float *x,float *y,float *z){ float k = 0; float h = -0.5f * a; float s = m * 2.0f;\n"
               " float b = h + s; float c; c = h - s; if(a > b) k = a; else k = b;\n *x = a - k;\n *y = b - k;\n *z = c - k;\n}\n")
        fn, line = function(src)
        text = relations.written_sum(fn, line)[2]
        self.assertIn("*x + *y + *z = (-3)*k  [unreduced sum: (-3)*k; whether this vanishes under the program's constraints is not established", text)
        self.assertIn("replaced by their expressions: b, c, h", text)

    def test_a_sum_of_products_states_the_partial_derivative_of_each_operand(self):
        # Idc_A 2026-12-02: the offset error was written as -0.5*sum(eps) in four of four runs; the program's own expression gives d_k*eps_k
        fn, line = function("void f(float da,float db,float dc,float ia,float ib,float ic,float *o){\n *o = (da * ia) + (db * ib) + (dc * ic);\n}\n")
        at, last, text = relations.sensitivity(fn, "void f(float da,float db,float dc,float ia,float ib,float ic,float *o){\n *o = (da * ia) + (db * ib) + (dc * ic);\n}\n", line)
        self.assertEqual(at, 2)
        for part in ("d/dia = da", "d/dda = ia", "d/dib = db", "d/dic = dc"):
            self.assertIn(part, text)
        self.assertIn("not established here", text)

    def test_no_sensitivity_for_a_single_product_a_repeated_operand_or_non_products(self):
        for body in ("*o = a * b;", "*o = a * a + b * b;", "*o = a * b + c;", "*o = a * b + a * c;", "*o = a + b;"):
            src = "void f(float a,float b,float c,float *o){" + body + "}"
            fn, line = function(src)
            self.assertIsNone(relations.sensitivity(fn, src, line), body)

    def test_a_difference_only_form_is_stated_as_blind_to_the_zero_point(self):
        # Idc_A 2026-12-02: "2*da-db-dc" was used in runs 2, 3, 10, 12, 13 to show da is measured from the bus midpoint; any common offset cancels in it
        src = "void f(float da,float db,float dc,float v,float *o){\n *o = (v * 0.3333f) * (((da * 2.0f) - db) - dc);\n}\n"
        fn, line = function(src)
        text = relations.shift_invariance(fn, src, line)[2]
        self.assertIn("(2)*da + (-1)*db + (-1)*dc", text)
        self.assertIn("cannot show, the zero point", text)
        src = "void f(float da,float db,float dc,float Vdc_third,float *o){ float Va = Vdc_third * (da * 2.0f - db - dc); *o = Va; }"   # "dc" is also inside the factor's name
        fn, line = function(src)
        self.assertIn("(2)*da + (-1)*db + (-1)*dc", relations.shift_invariance(fn, src, line)[2])
        src = "void f(float a,float b,float *o){ *o = a - b; }"
        fn, line = function(src)
        self.assertIn("(1)*a + (-1)*b", relations.shift_invariance(fn, src, line)[2])

    def test_no_shift_invariance_when_the_coefficients_do_not_cancel_or_a_constant_or_the_factor_uses_the_operands(self):
        for body in ("*o = a + b;", "*o = a - b + 1.0f;", "*o = a * (a - b);", "*o = a;", "*o = 2.0f * a - b;", "*o = a * b;"):
            src = "void f(float a,float b,float *o){" + body + "}"
            fn, line = function(src)
            self.assertIsNone(relations.shift_invariance(fn, src, line), body)

    def test_branch_forced_equality_does_not_claim_nonzero(self):
        fn, line = function("void f(float a,float *x,float *y){ float k=0; if(a>0.0f) k=a; else k=a; *x=k; *y=-a; }")
        text = relations.written_sum(fn, line)[2]
        self.assertIn("unreduced sum:", text)
        self.assertNotIn("NOT identically 0", text)

    def test_a_local_that_may_hold_something_else_is_not_replaced(self):
        for body in ("float h=a; if(a>0.0f) h=b;", "float h=a; h+=b;", "float h=a; g(&h);", "static float h=1.0f;",
                     "float h=a; a=b;", "float h=G;"):
            fn, line = function("float G; void g(float*); void f(float a,float b,float *x,float *y){" + body + "\n *x=h;\n *y=-a;\n}")
            self.assertIn("*x + *y = (1)*h + (-1)*a", relations.written_sum(fn, line)[2], body)

    def test_strict_limit_gives_the_next_integer(self):
        src = "#define L (unsigned short)(60)\nvoid g(void);\nvoid f(unsigned short n){\n if(n > L) g();\n}\n"
        fn, line = function(src)
        self.assertIn(">= 61, not 60", relations.strict_minimums(fn, src, line)[0][2])

    def test_non_strict_and_floating_tests_say_nothing(self):
        for test in ("n >= 60", "x > 60", "n > m"):
            src = "void g(void);\nvoid f(unsigned n,unsigned m,float x){ if(" + test + ") g(); }"
            fn, line = function(src)
            self.assertEqual(relations.strict_minimums(fn, src, line), [], test)

    @unittest.skipUnless((AM13 / "Debug" / "makefile").is_file(), "AM13 Debug build not present")
    def test_clarke_scale_is_read_from_the_program_not_remembered(self):
        """2026-12-02: a model wrote the alpha-beta form of a power as power-invariant and dropped the 1.5; the library is amplitude-invariant."""
        three = "void f(float a,float b,float c,float *al,float *be){\n *al = ((2.0f*a) - (b + c)) * 0.33333334f;\n *be = (b - c) * 0.57735026f;\n}\n"
        fn, line = function(three)
        s = relations.transform_scale(fn, line)[2]
        self.assertIn("*al^2 + *be^2 = (2/3)*(a^2 + b^2 + c^2)", s)
        self.assertIn("(3/2)*(p_al*q_al + p_be*q_be)", s)
        self.assertIn("amplitude-invariant", s)
        two = "void f(float a,float b,float *al,float *be){\n *al = a;\n *be = (a + (2.0f*b)) * 0.57735026f;\n}\n"
        fn, line = function(two)
        s = relations.transform_scale(fn, line)[2]
        self.assertIn("(2/3)", s); self.assertIn("amplitude-invariant", s); self.assertIn("third phase is taken as", s)
        orth = "void f(float a,float b,float c,float *al,float *be){\n *al = ((2.0f*a) - (b + c)) * 0.40824829f;\n *be = (b - c) * 0.70710677f;\n}\n"
        fn, line = function(orth)
        s = relations.transform_scale(fn, line)[2]
        self.assertIn("= (1)*(", s); self.assertIn("power-invariant", s)

    def test_no_scale_relation_for_things_that_are_not_a_transform_of_that_kind(self):
        for body in ("*al = a; *be = a;", "*al = a + 1.0f; *be = b;", "*al = a*b; *be = b;", "*al = a; if (b > 0.0f) *be = b;"):
            fn, line = function("void f(float a,float b,float c,float *al,float *be){" + body + "}")
            self.assertIsNone(relations.transform_scale(fn, line), body)
        fn, line = function("void f(float a,float b,float c,float *al,float *be){ *al = a + b; *be = a - c; }")
        self.assertIsNone(relations.transform_scale(fn, line))        # ratio not constant over zero-sum inputs

    def test_the_source_reader_delivers_both(self):
        svgen = AM13 / "source/realtimelib/transforms/svgen/include/svgen.h"
        for cite, part in ((f"{svgen}:108-170", "(-3)*vcom_pu"), ("main.c:160-172", ">= 61, not 60")):
            r = subprocess.run([sys.executable, str(HERE / "firmware_facts.py"), str(AM13), "--build", "Debug", cite],
                               capture_output=True, text=True, timeout=600)
            self.assertIn(part, r.stdout, r.stdout[:2000] + r.stderr[-2000:])


class CrossReferenceAndRange(unittest.TestCase):
    # Idc_A run 17 (2026-12-03): the voltage-reconstruction lines were seen only as cross-reference equations, and their difference-only form was
    # read as a mid-bus reference; a range that stopped before `else` was quoted as the whole beep logic.
    def test_a_difference_only_equation_text_cannot_show_the_zero_point_of_its_operands(self):
        rhs = "(Vdcbus * MATH_ONE_OVER_THREE) * (((pVin->value[0] * 2.0f) - pVin->value[1]) - pVin->value[2])"
        self.assertEqual(relations.shift_families(rhs), ["pVin->value[#]"])

    def test_a_sum_of_products_or_a_plain_sum_is_not_reported(self):
        self.assertEqual(relations.shift_families("(d.v[0] * i.v[0]) + (d.v[1] * i.v[1]) + (d.v[2] * i.v[2])"), [])
        self.assertEqual(relations.shift_families("a.v[0] + a.v[1]"), [])

    def test_text_that_is_not_plain_arithmetic_gives_nothing(self):
        self.assertEqual(relations.shift_families("fabsf(x.v[0]) - x.v[1]"), [])
        self.assertEqual(relations.shift_families("(float32_t)x.v[0] - x.v[1]"), [])

    def test_a_range_that_stops_before_the_else_names_the_line_where_the_code_ends(self):
        src = "void f(void)\n{\n    if (a)\n    {\n        x = 1;\n    }\n    else\n    {\n        x = 2;\n    }\n}\n"
        cut = relations.open_block(src, 3, 6)
        self.assertIsNotNone(cut)
        self.assertIn("continues to line 10", cut[2])
        self.assertIsNone(relations.open_block(src, 3, 10))
        self.assertIn("continues to line 10", relations.open_block(src, 3, 5)[2])   # the if closes at 6, the else runs to 10


class CommonShift(unittest.TestCase):
    # Idc_A runs 12-17: a common current offset was written as 0.5*sum(eps) and double counted; the program now states the change for a common shift.
    def test_a_common_value_added_to_one_operand_set_changes_a_sum_of_products_by_c_times_the_other_set(self):
        fn, line_of = function("void f(float da, float db, float dc, float ia, float ib, float ic, float *o) { *o = da*ia + db*ib + dc*ic; }")
        src = "void f(float da, float db, float dc, float ia, float ib, float ic, float *o) { *o = da*ia + db*ib + dc*ic; }"
        s = relations.sensitivity(fn, src, line_of)[2]
        self.assertIn("and to every one of ia, ib, ic by c*(da + db + dc)", s)
        self.assertIn("the change is 0 only when that sum is 0", s)
        self.assertIn("unlimited 0.15, limited 0.54 (smaller than limited)", s)     # Idc_A run 18: 'over-reports at high modulation' had no sign condition
        self.assertIn("unlimited 3.375, limited 2.725 (larger than limited)", s)



class ZeroPointNote(unittest.TestCase):
    """Idc_A run 24 (24.01): a difference-only expression was used as proof of a midpoint reference although the note fired 5 times."""
    def test_note_says_the_expression_is_not_evidence_of_a_reference(self):
        import sys
        sys.path.insert(0, str(Path.home() / "utilities" / "ledger"))
        import formula_view
        note = formula_view.zero_point("y = pVin->value[0] - pVin->value[1]")
        self.assertIn("not evidence of their zero point", note)
        self.assertEqual(formula_view.zero_point("y = d.v[0] * i.v[0] + d.v[1] * i.v[1]"), "")


class CommonShiftExample(unittest.TestCase):
    """Idc_A run 26 (26.01): 'invariant in both operands' although each shift changes the result by c * (sum of the other set)."""
    def test_sentence_shows_the_two_shifts_differ(self):
        src = "void f(float da,float db,float dc,float ia,float ib,float ic,float *o){\n *o = (da * ia) + (db * ib) + (dc * ic);\n}\n"
        fn, line_of = function(src)
        row = relations.sensitivity(fn, src, line_of)
        self.assertIn("changes the result by 0.03", row[2])
        self.assertIn("invariant in both only when both sums are 0", row[2])
        self.assertNotIn("0.5", row[2].split("; if ")[0])    # agy 2026-12-03: a negated "not 0.5*..." example primed the 0.5*sum error it meant to stop

if __name__ == "__main__":
    unittest.main()
