"""Idc_A runs 23, 27, 29-32: (0.5 + d)*Vdc called midpoint-referred; the upper diode said to draw nothing from the bus."""
import unittest
import half_bridge_average as H


class Rule(unittest.TestCase):
    def test_rail_and_midpoint_reference(self):
        self.assertIn("D*Vdc measured from the NEGATIVE rail", H.SENTENCE)
        self.assertIn("d*Vdc from the midpoint", H.SENTENCE)

    def test_upper_diode_returns_bus_current(self):
        self.assertIn("upper diode (i_k < 0, current returned to the bus)", H.SENTENCE)
        self.assertIn("average is D*i_true,k", H.SENTENCE)


class MeasuredSum(unittest.TestCase):
    """Idc_A runs 35, 37, 38: a measured current sum (residual) was said to bound the dropped 0.5*sum(i) term."""
    def test_same_measured_sum_two_differences(self):
        note = H.measured_sum_note()
        self.assertIn("sum(i_meas) = 0.3, 0.5*sum(i_true) = 0.0, error = -0.03", note)
        self.assertIn("same sum(i_meas) = 0.3, 0.5*sum(i_true) = 0.15, error = 0.15", note)
        # run 40: the model wrote its own headline from the note's first words; the conclusion comes first, without "dropped" or "residual"
        head = note[:note.index(". With")]
        self.assertIn("does NOT mean the 0.5*sum(i_true,k) term is nonzero", head)
        self.assertNotIn("dropped", note); self.assertNotIn("residual", note)

    def test_difference_formula_matches_direct_computation(self):
        d = (0.2, -0.3, 0.05); true = (2.0, -1.5, -0.2); err = (0.1, -0.2, 0.3)
        bus = sum((0.5 + a) * b for a, b in zip(d, true))
        est = sum(a * (b + c) for a, b, c in zip(d, true, err))
        self.assertAlmostEqual(bus - est, 0.5 * sum(true) - sum(a * c for a, c in zip(d, err)))


if __name__ == "__main__":
    unittest.main()
