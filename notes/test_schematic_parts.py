import subprocess, sys, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PDF = Path.home() / "llm-wiki/RAW/E63_Gan_ESC_2026_1203.pdf"


def run(*args):
    return subprocess.run([sys.executable, str(HERE / "schematic_parts.py"), str(PDF), *args], capture_output=True, text=True, timeout=300)


@unittest.skipUnless(PDF.is_file(), "E63 schematic pdf missing")
class PartValues(unittest.TestCase):
    """2026-12-04 task 8: Pi found R53 on sheet 3 but could not pair it with its printed value, so the PVD divider
    (R51 105K / R53 4.75K) and the real bus volts behind the firmware thresholds were left open."""
    def test_divider_values_are_paired(self):
        out = run("R51", "R53", "C48").stdout
        self.assertIn("R51  p.3  value: 105K_1%_4", out)
        self.assertIn("R53  p.3  value: 4.75K_1%_4", out)
        self.assertIn("C48  p.3  value: 0.1u/16V_4", out)

    def test_net_label_and_pin_number_are_not_values(self):
        out = run("R57", "U12").stdout
        self.assertIn("R57  p.3  value: 1K_1%_4", out)        # not the IS_B net label
        self.assertIn("U12  p.3  value: AM13E23019RGZ", out)  # not pin number 1

    def test_value_to_the_right(self):
        self.assertIn("R3  p.1  value: 4.02K_1%_4", run("R3").stdout)

    def test_unknown_designator_is_said(self):
        r = run("R999")
        self.assertIn("R999  not found", r.stdout)
        self.assertEqual(r.returncode, 3)


if __name__ == "__main__":
    unittest.main()
