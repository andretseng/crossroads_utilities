"""Idc_A runs 23, 27, 29-32: (0.5 + d)*Vdc called midpoint-referred; the upper diode said to draw nothing from the bus."""
import unittest
import half_bridge_average as H


class Rule(unittest.TestCase):
    def test_rail_and_midpoint_reference(self):
        self.assertIn("D*Vdc measured from the NEGATIVE rail", H.SENTENCE)
        self.assertIn("d*Vdc from the midpoint", H.SENTENCE)

    def test_upper_diode_returns_bus_current(self):
        self.assertIn("upper diode (i_k < 0, current returned to the bus)", H.SENTENCE)
        self.assertIn("average is D*i_k", H.SENTENCE)


if __name__ == "__main__":
    unittest.main()
