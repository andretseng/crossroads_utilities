#!/usr/bin/env python3
"""How often a value is computed must come from the callers: Idc_A 2026-11-28, "every control loop" for a function main() calls when a counter passes 60."""
import os, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import when_runs
AM13 = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"


class Snapshot(unittest.TestCase):
    def note(self, callers, calls=()):
        rows = [{"caller": c, "file": "x.c"} for c in callers]
        action = [{"what": "call", "full": f, "line": 3} for f in calls]
        with patch("when_runs.compiled_files", return_value=[]), patch("func_actions.definition", return_value=({}, "x.c", "")), \
                patch("func_actions.actions", return_value=action):
            return when_runs.snapshot_note(Path("."), "Debug", "reader", rows)

    def test_only_a_function_main_reaches_and_no_handler_calls_gets_the_note(self):
        self.assertIn("not shown to be one snapshot", self.note(["step", "main"]))
        self.assertEqual(self.note(["step", "X_IRQHandler"]), "")
        self.assertEqual(self.note(["step", "main", "X_IRQHandler"]), "")
        self.assertEqual(self.note(["step"]), "")

    def test_a_mask_call_is_reported_without_claiming_it_covers_the_reads(self):
        text = self.note(["main"], ["__disable_irq()"])
        self.assertIn("calls __disable_irq at line 3; whether that covers a given read is not established", text)

    def test_nothing_found_is_not_stated_as_the_path_never_masking(self):
        # Pi turned "no mask call found in A, B" into "no interrupt masking on the path" while a callee masks (Idc_A 2026-12-01).
        text = self.note(["step", "main"])
        self.assertIn("searched only the own bodies of reader(), step(), main()", text)
        self.assertIn("functions they call were not searched, so this does not show that the path never masks interrupts", text)


class Steps(unittest.TestCase):
    def steps(self, source):
        path = Path(tempfile.mkdtemp()) / "x.c"
        path.write_text(source)
        return when_runs.counted_in([path], ["if (s.ticks > LIMIT)"], "main")

    def test_a_counter_stepped_elsewhere_does_not_count_passes_of_the_caller(self):
        text = self.steps("void Tick_IRQHandler(void)\n{\n    s.ticks++;\n}\nint main(void)\n{\n    s.ticks = 0;\n}\n")
        self.assertEqual(len(text), 1)
        self.assertIn("ticks is stepped in Tick_IRQHandler() x.c:3, not in main(): the limit counts these steps, not passes through main()", text[0])

    def test_a_counter_the_caller_also_steps_gets_no_such_statement(self):
        text = self.steps("void Tick_IRQHandler(void)\n{\n    s.ticks++;\n}\nint main(void)\n{\n    s.ticks++;\n}\n")
        self.assertNotIn("not passes through", " ".join(text))

    def test_comments_and_if0_steps_are_ignored(self):
        src = "void Never(void)\n{\n/* s.ticks++; */\n#if 0\n    s.ticks++;\n#endif\n}\n"
        self.assertEqual(self.steps(src), [])


@unittest.skipUnless((AM13 / "Debug" / "makefile").is_file(), "AM13 Debug build not present")
class Callers(unittest.TestCase):
    def test_the_chain_reaches_main_with_the_condition_its_value_and_who_counts(self):
        env = {**os.environ, "LEDGER_DIR": tempfile.mkdtemp()}
        r = subprocess.run([sys.executable, str(HERE / "when_runs.py"), str(AM13), "--build", "Debug", "updateGlobalVariables"], capture_output=True, text=True, timeout=600, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        row, last = r.stdout.strip().splitlines()[-2:]          # the main() row, then the note
        for part in ("main() calls FOC_runLowPriorityStateMachine()", "timerCntFOCCtrlISR > LOW_PRIORITY_WAIT_TIME_1ms", "LOW_PRIORITY_WAIT_TIME_1ms = 60", "stepped in ADC0_INT1_IRQHandler()"):
            self.assertIn(part, row)
        self.assertIn("not shown to be one snapshot of one interrupt", last)
        self.assertIn("no interrupt-mask call of a known name found", last)


if __name__ == "__main__":
    unittest.main()
