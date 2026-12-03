"""forms_equiv: the beta forms the model called different sign conventions (voltage reconstruction, 2026-12-03)."""
import unittest
import forms_equiv as F

V3 = "(o->Vdc * MATH_ONE_OVER_THREE) * (((o->d[{0}] * 2.0f) - o->d[{1}]) - o->d[{2}])"
M = {"MATH_ONE_OVER_THREE": 1 / 3, "MATH_ONE_OVER_SQRT_THREE": 3 ** -0.5}


class Forms(unittest.TestCase):
    def rows(self):
        return [
            {"label": "VOLREC Vin[0]", "expr": V3.format(0, 1, 2), "scope": "volrec"},
            {"label": "VOLREC Vin[1]", "expr": V3.format(1, 0, 2), "scope": "volrec"},
            {"label": "VOLREC Vin[2]", "expr": V3.format(2, 1, 0), "scope": "volrec"},
            {"label": "Va", "local": "Va", "expr": V3.format(0, 1, 2), "scope": "flux"},
            {"label": "Vb", "local": "Vb", "expr": V3.format(1, 0, 2), "scope": "flux"},
            {"label": "flux Vab[1]", "expr": "(Va + (Vb * 2.0f)) * MATH_ONE_OVER_SQRT_THREE", "scope": "flux"},
        ]

    def test_beta_two_forms_are_one_value(self):
        out = F.analyse(self.rows(), M)
        self.assertIn("ZERO-SUM for every input value: VOLREC Vin[0] + VOLREC Vin[1] + VOLREC Vin[2] = 0", out)
        eq = next(s for s in out if s.startswith("EQUIVALENT FORM") and "flux Vab[1]" in s)
        self.assertIn("+0.57735*VOLREC Vin[1] -0.57735*VOLREC Vin[2]", eq)          # (Vb - Vc)/sqrt(3)

    def test_no_zero_sum_no_forms(self):
        rows = [r for r in self.rows() if "Vin[2]" not in r["label"]]
        out = F.analyse(rows, M)
        self.assertFalse([s for s in out if s.startswith(("ZERO-SUM", "EQUIVALENT"))], out)

    def test_calls_and_casts_are_left_out(self):
        rows = [{"label": "x", "expr": "sqrtf(o->a) * 2.0f", "scope": "s"}, {"label": "y", "expr": "(uint32_t)o->a", "scope": "s"}]
        self.assertEqual(F.analyse(rows, M), [])


if __name__ == "__main__":
    unittest.main()
