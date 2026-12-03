#!/usr/bin/env python3
"""Idc_A runs 1-17 (2026-12-02/03): SVPWM range, VCOM, Clarke/Park scale and the 3/2 power factor were written from memory and wrong
(0.5, 0.75, 74 %, "air-gap power"). transform_response executes the function's own code; these tests use small C functions so the numbers are
checked against hand-derived values, not against this project."""
import json, math, shutil, subprocess, tempfile, unittest
from pathlib import Path

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "firmware"))
import transform_response as tp

CC = shutil.which("clang") or str(Path.home() / "ti/ccs2101/ccs/tools/compiler/ti-cgt-armllvm_5.1.1.LTS/bin/tiarmclang")


def compiled(source, name):
    p = Path(tempfile.mkdtemp()) / "x.c"
    p.write_text(source)
    r = subprocess.run([CC, "-fsyntax-only", "-Xclang", "-ast-dump=json", "-Xclang", "-ast-dump-filter=" + name, str(p)],
                       capture_output=True, text=True, check=True)
    dec = json.JSONDecoder(); text = r.stdout.strip(); i = 0
    while i < len(text):
        node, j = dec.raw_decode(text, i)
        if node.get("name") == name and any(c.get("kind") == "CompoundStmt" for c in node.get("inner", [])):
            return node, source.encode()
        i = j
        while i < len(text) and text[i].isspace():
            i += 1
    raise LookupError(name)


SVGEN = """
void svgen(float al, float be, float k, float *pa, float *pb, float *pc) {
  float va = al * k, vb = -0.5f * al * k + 0.8660254f * be * k, vc = -0.5f * al * k - 0.8660254f * be * k;
  float mx = va, mn = va;
  if (vb > mx) mx = vb; if (vc > mx) mx = vc; if (vb < mn) mn = vb; if (vc < mn) mn = vc;
  float com = 0.5f * (mx + mn);
  *pa = va - com; *pb = vb - com; *pc = vc - com;
}"""
SVGEN_OFFSET = """
void svgenmax(float al, float be, float *pa, float *pb, float *pc) {
  float va = al, vb = -0.5f * al + 0.8660254f * be, vc = -0.5f * al - 0.8660254f * be;
  float mx = va; if (vb > mx) mx = vb; if (vc > mx) mx = vc;
  *pa = (va - mx) + 0.5f; *pb = (vb - mx) + 0.5f; *pc = (vc - mx) + 0.5f;
}"""
CLARKE = """
void clarke(float ia, float ib, float ic, float *al, float *be) {
  *al = (2.0f * ia - (ib + ic)) * (1.0f / 3.0f);
  *be = (ib - ic) * 0.57735027f;
}"""
CLARKE_POWER = """
void clarkep(float ia, float ib, float ic, float *al, float *be) {
  *al = 0.81649658f * (ia - 0.5f * ib - 0.5f * ic);
  *be = 0.81649658f * 0.8660254f * (ib - ic);
}"""
PARK = """
typedef struct { float cosTh, sinTh; } P;
void park(P *obj, float *in, float *out) {
  out[0] = in[0] * obj->cosTh + in[1] * obj->sinTh;
  out[1] = in[1] * obj->cosTh - in[0] * obj->sinTh;
}"""
CLAMP = """
void clampv(float hi, float lo, float *pa, float *pb, float *pc) {
  *pa = (*pa > hi) ? hi : (*pa < lo) ? lo : *pa;
  *pb = (*pb > hi) ? hi : (*pb < lo) ? lo : *pb;
  *pc = (*pc > hi) ? hi : (*pc < lo) ? lo : *pc;
}"""


def text(source, name, **kw):
    fn, src = compiled(source, name)
    return "\n".join(tp.probe(fn, src, name=name, **kw))


class Probe(unittest.TestCase):
    def test_min_max_svpwm_peaks_at_sqrt3_over_2_at_30_deg_steps_with_vcom_a_quarter(self):
        t = text(SVGEN, "svgen", roles={"ab": ["al", "be"]})   # names that say nothing: the roles are given
        self.assertIn("largest |output| over all three and all theta: 0.866025 x A x k (at theta 30, 90, 150, 210, 270, 330 deg)", t)
        self.assertIn("common mode (VCOM) of the three outputs, (sum)/3: from -0.25 x A x k to 0.25 x A x k", t)
        self.assertIn("linear in amplitude", t)

    def test_amplitude_invariant_clarke_keeps_length_rejects_common_mode_and_has_power_factor_three_halves(self):
        t = text(CLARKE, "clarke")
        self.assertIn("abc = ia/ib/ic", t)
        self.assertIn("output vector length / A over theta: 1 to 1", t)
        self.assertIn("the common mode of the inputs does not reach the outputs", t)
        self.assertIn("= 1.5 (the factor", t)
        self.assertIn("not air-gap or shaft power", t)
        self.assertIn("= 1.5*X*Y*cos(phi) at every theta", t)   # run 20: 1.5*A*I was written without cos(phi)

    def test_power_invariant_clarke_is_told_apart_by_its_numbers(self):
        t = text(CLARKE_POWER, "clarkep")
        self.assertIn("output vector length / A over theta: 1.22474 to 1.22474", t)
        self.assertIn("= 1 (the factor", t)

    def test_park_keeps_length_and_rotates_by_minus_the_angle(self):
        t = text(PARK, "park")
        self.assertIn("angle = obj->cosTh/obj->sinTh", t)
        self.assertIn("output vector length / A over theta: 1 to 1", t)
        self.assertIn("output angle minus input angle (input angle theta, angle input 30 deg): -30 to -30 deg", t)

    def test_a_clamp_shows_its_limit_and_is_not_linear_and_unset_limits_are_flagged(self):
        t = text(CLAMP, "clampv", roles={"abc": ["*pa", "*pb", "*pc"]}, fixed={"hi": 0.5, "lo": -0.5})
        self.assertIn("largest |output| over all three and all theta: 0.5 (at A = 1, hi = 0.5, lo = -0.5 only)", t)
        self.assertIn("NOT linear in amplitude", t)
        self.assertIn("not linear plus a constant offset either", t)
        t = text(CLAMP, "clampv", roles={"abc": ["*pa", "*pb", "*pc"]})
        self.assertIn("the outputs do not change with the driven inputs", t)

    def test_an_offset_is_reported_as_affine_not_as_a_clamp(self):
        """Idc_A run 25 (25.03): SVGEN_runMax, (v - vmax) + 0.5, was called clamping after the probe said 'a limit, clamp or offset acts'."""
        t = text(SVGEN_OFFSET, "svgenmax", roles={"ab": ["al", "be"]})
        self.assertIn("NOT linear but AFFINE in amplitude", t)
        self.assertIn("*pa = 0.5, *pb = 0.5, *pc = 0.5 at A = 0", t)
        self.assertIn("an offset is not a clamp", t)

    def test_common_mode_puts_no_ripple_into_the_product_with_balanced_currents(self):
        """Idc_A run 28 (28.02): '6 x f ripple in sum u_k*i_k' from the common-mode injection."""
        t = text(SVGEN, "svgen", roles={"ab": ["al", "be"]})
        self.assertIn("sum_k output_k*i_k over theta from 1.29904 x A x k to 1.29904 x A x k", t)
        self.assertIn("puts no ripple into this sum", t)

    def test_code_the_probe_cannot_execute_is_refused_not_guessed(self):
        fn, src = compiled("float g(float); void h(float a, float *o) { *o = g(a); }", "h")
        with self.assertRaises(tp.Unsupported):
            tp.probe(fn, src, roles={"ab": ["a", "a"]}, name="h")


if __name__ == "__main__":
    unittest.main()
