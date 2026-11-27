import subprocess, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import syscfg_edit

TEXT = 'const A = scripting.addModule("/x");\nA.pin.$assign = "PB13";\nA.mode = 1;\n\n/**\n * Pinmux solution for unlocked pins\n */\nB.pin.$suggestSolution = "PA7";\n'


class Edit(unittest.TestCase):
    def test_replace_one_existing_line(self):
        t, n = syscfg_edit.edit_text(TEXT, ['A.pin.$assign = "PB14"'])
        self.assertIn('A.pin.$assign = "PB14";', t); self.assertNotIn("PB13", t); self.assertIn("replaced line 2", n[0])

    def test_new_assignment_goes_before_the_pinmux_solution_block(self):
        t, n = syscfg_edit.edit_text(TEXT, ["A.extra = 5"])
        self.assertLess(t.index("A.extra = 5;"), t.index("Pinmux solution")); self.assertIn("inserted before", n[0])

    def test_two_lines_with_the_same_left_side_are_refused(self):
        with self.assertRaises(ValueError):
            syscfg_edit.edit_text(TEXT + 'A.mode = 2;\n', ["A.mode = 3"])

    def test_not_an_assignment_is_refused(self):
        with self.assertRaises(ValueError):
            syscfg_edit.edit_text(TEXT, ["nonsense"])

    def test_ccs_running_stops_the_tool(self):
        orig = syscfg_edit.ccs_running
        syscfg_edit.ccs_running = lambda: ["123 /x/ccs/theia/ccstudio"]
        try:
            self.assertEqual(syscfg_edit.main(["/nonexistent", "--build", "Debug", "A.x = 1"]), 4)
        finally:
            syscfg_edit.ccs_running = orig


if __name__ == "__main__":
    unittest.main()
