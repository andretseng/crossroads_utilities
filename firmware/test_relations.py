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
    def test_the_source_reader_delivers_both(self):
        svgen = AM13 / "source/realtimelib/transforms/svgen/include/svgen.h"
        for cite, part in ((f"{svgen}:108-170", "(-3)*vcom_pu"), ("main.c:160-172", ">= 61, not 60")):
            r = subprocess.run([sys.executable, str(HERE / "firmware_facts.py"), str(AM13), "--build", "Debug", cite],
                               capture_output=True, text=True, timeout=600)
            self.assertIn(part, r.stdout, r.stdout[:2000] + r.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
