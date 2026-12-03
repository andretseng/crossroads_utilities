"""Idc_A runs 13, 14, 22: 1.5*|Vdq|*|Idq| was called an output / real power. The program states that a product of vector lengths has no angle."""
import unittest
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "firmware"))
import c_facts
import apparent_power_check
from test_relations import function

SRC = """float sqrtf(float);
void powercalc(float vd, float vq, float id, float iq, float *vs, float *is, float *p, float *q) {
  *vs = sqrtf(vd * vd + vq * vq);
  *is = sqrtf(id * id + iq * iq);
  *p = *vs * *is * 1.5f;
  *q = 1.5f * (vd * id + vq * iq);
}"""


class Magnitude(unittest.TestCase):
    def test_a_product_of_two_lengths_is_reported_and_a_dot_product_is_not(self):
        fn, line_of = function(SRC, "powercalc")
        rows = apparent_power_check.magnitude_products(fn, SRC, line_of)
        self.assertEqual(len(rows), 1)
        self.assertIn("`*p` multiplies vector lengths", rows[0][2])
        self.assertIn("|a|*|b| = 44.72, a.b = 20", rows[0][2])
        self.assertIn("not the dot product", rows[0][2])


if __name__ == "__main__":
    unittest.main()
