"""Idc_A run 26 (26.02): VdcBus_V = 0 was said to saturate into the duty clamps; 1.0f / 0 is Inf and NaN passes every comparison."""
import unittest
import divzero_fact
from test_relations import function

SRC = """void divs(float v, float g, float n, float *o, float *p, float *q) {
  *o = 1.0f / v;
  if (g > 0.001f) { *p = n / g; }
  *q = n / 4.0f;
}"""


class DivZero(unittest.TestCase):
    def test_only_the_untested_variable_divisor_is_reported(self):
        fn, line_of = function(SRC, "divs")
        rows = divzero_fact.divisions(fn, SRC, line_of)
        self.assertEqual(len(rows), 1)
        self.assertIn("divides by `v`", rows[0][2])
        self.assertIn("nan > 1 is False, nan < 1 is False", rows[0][2])
        self.assertIn("lets a NaN through", rows[0][2])


if __name__ == "__main__":
    unittest.main()
