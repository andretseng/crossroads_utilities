import json, tempfile, unittest
from pathlib import Path
import session_audit as sa


def session(calls):
    """calls: [(name, args, result)] -> a Pi session file."""
    lines = []
    for i, (name, args, result) in enumerate(calls):
        lines.append({"message": {"role": "assistant", "content": [{"type": "toolCall", "id": f"c{i}", "name": name, "arguments": args}]}})
        lines.append({"message": {"role": "toolResult", "toolCallId": f"c{i}", "content": [{"type": "text", "text": result}]}})
    f = Path(tempfile.mkdtemp()) / "s.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in lines))
    return f


class SessionAudit(unittest.TestCase):
    """2026-12-04: the user wants used / should-use x 100% and the missing items, from the session log alone."""

    def run_audit(self, calls, answer):
        calls = sa.load(session(calls + [("write", {"path": "/tmp/orca-ops/answer-1.md", "content": answer}, "ok")]))
        return sa.audit(calls, sa.answer_of(calls, None), Path(tempfile.mkdtemp()))["checks"]

    def test_number_typed_by_the_model_is_missing(self):
        c = self.run_audit([("bash", {"command": "python3 c_eval.py X"}, "value: 0.026929521")],
                           "Scale is 0.026929521 V/count; the trip is 72.6 V.")
        self.assertEqual((c["numbers"]["used"], c["numbers"]["should"]), (1, 2))
        self.assertIn("72.6", c["numbers"]["missing"][0])

    def test_rounded_tool_number_counts_as_used(self):
        c = self.run_audit([("bash", {"command": "python3 x.py"}, "real = 72.5842")], "OV trips at 72.58 V.")
        self.assertEqual(c["numbers"]["missing"], [])

    def test_identifier_never_read_is_missing(self):
        c = self.run_audit([("bash", {"command": "find_name.py . VdcBus_V"}, "hal.h:106 VdcBus_V = value * voltage_sf")],
                           "`VdcBus_V` uses `voltage_sf` and `madeUp_field`.")
        self.assertEqual(c["identifiers"]["should"], 3)
        self.assertIn("madeUp_field", c["identifiers"]["missing"][0])

    def test_part_not_from_a_schematic_tool_is_missing(self):
        c = self.run_audit([("bash", {"command": "schematic_parts.py E63.pdf R53"}, "R53  p.3  value: 4.75K_1%_4")],
                           "R53 is 4.75K and R51 is 105K.")
        self.assertEqual((c["parts"]["used"], c["parts"]["should"]), (1, 2))

    def test_refusal_then_named_tool_counts_as_used(self):
        c = self.run_audit([("bash", {"command": "grep x a.c"}, "bash refused: use firmware/firmware_facts.py instead"),
                            ("bash", {"command": "python3 firmware/firmware_facts.py . a.c:1-9"}, "ok")], "done")
        self.assertEqual((c["refusals"]["used"], c["refusals"]["should"]), (1, 1))

    def test_refusal_worked_around_is_missing(self):
        c = self.run_audit([("bash", {"command": "grep x a.c"}, "bash refused: use firmware/firmware_facts.py instead"),
                            ("bash", {"command": "cat a.c"}, "...")], "done")
        self.assertEqual(c["refusals"]["used"], 0)

    def test_number_only_from_a_typed_script_is_not_backed(self):
        # 2026-12-04 tool_gaps: 23 python -c computations whose constants the model typed
        c = self.run_audit([("bash", {"command": "python3 -c 'print(105/0.026929521)'"}, "3899.09")], "That is 3899.09 counts.")
        self.assertEqual(c["numbers"]["used"], 0)
        self.assertIn("only in a script the model typed", c["numbers"]["missing"][0])

    def test_open_item_never_tried_is_missing(self):
        # 2026-12-04 bus-voltage run: the divider was "not established" (98% confidence, key question unanswered)
        c = self.run_audit([("bash", {"command": "pdf_facts.py E63.pdf find PVD"}, "p.3")],
                           "The PVD divider is not established. R53 value is not established.")
        self.assertEqual((c["open items"]["used"], c["open items"]["should"]), (1, 2))
        self.assertIn("R53", c["open items"]["missing"][0])

    def test_open_item_of_a_part_without_document_is_listed_not_counted(self):
        c = self.run_audit([("bash", {"command": "ls"}, "")], "The ZZQ9999 delay is not established; the ZZQ9999 delay is not established.")
        self.assertEqual(c["open items"]["should"], 0)
        self.assertEqual(len(c["open items"]["listed"]), 1)            # once, not twice
        self.assertIn("no document of ZZQ9999", c["open items"]["listed"][0])


if __name__ == "__main__":
    unittest.main()
