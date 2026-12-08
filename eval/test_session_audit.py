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

    def test_zero_padded_hex_of_objdump_counts_as_used(self):
        """2026-12-08 run am13_app_vtor: `tiarmobjdump -h` prints 00000120 / 00010c40 (hex, no 0x); the answer's 0x120 was right
        but counted as model arithmetic. A plain decimal tool number (2512) must not back 0x2512."""
        c = self.run_audit([("bash", {"command": "tiarmobjdump -h app.out"},
                             "  3 .text               00010c40 00000120 00000120 TEXT\n  size 2512 bytes")],
                           "Text is 0x10c40 bytes at 0x00000120 (0x120); the table holds 0x2512 entries.")
        self.assertEqual(c["numbers"]["should"], 4)
        self.assertEqual(len(c["numbers"]["missing"]), 1)
        self.assertIn("0x2512", c["numbers"]["missing"][0])

    def test_rounded_tool_number_counts_as_used(self):
        c = self.run_audit([("bash", {"command": "python3 x.py"}, "real = 72.5842")], "OV trips at 72.58 V.")
        self.assertEqual(c["numbers"]["missing"], [])

    def test_number_inside_a_printed_value_string_counts(self):
        # 2026-12-05 task 12: "2512 case" came from the printed value 0.0003_1%_2512 but was flagged as model arithmetic
        c = self.run_audit([("bash", {"command": "schematic_parts.py E63.pdf R13"}, "R13  p.1  value: 0.0003_1%_2512")],
                           "R13 is a 2512-size shunt, 2512 case, and 0.0004 is not printed.")
        self.assertEqual([m.split(":")[0] for m in c["numbers"]["missing"]], ["0.0004"])

    def test_placeholder_name_is_not_an_identifier(self):
        c = self.run_audit([("bash", {"command": "orcad_pdf_nets.py E63.pdf --page 3"}, "IS_RC_A | p.3 | R57.?")],
                           "`IS_RC_x` carries each phase; `IS_RC_A` is phase A; `madeUp_net` is not printed.")
        self.assertEqual(c["identifiers"]["should"], 2)
        self.assertIn("madeUp_net", c["identifiers"]["missing"][0])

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
        self.assertIn("from a script the model typed", c["numbers"]["missing"][0])

    def test_reading_back_its_own_answer_backs_nothing(self):
        # 2026-12-04 task 11: the model read its answer file back and its own numbers counted as tool output
        calls = sa.load(session([("write", {"path": "/tmp/orca-ops/answer-1.md", "content": "Trips at 13.96 A."}, "ok"),
                                 ("read", {"path": "/tmp/orca-ops/answer-1.md"}, "Trips at 13.96 A.")]))
        c = sa.audit(calls, sa.answer_of(calls, None), Path(tempfile.mkdtemp()))["checks"]
        self.assertEqual(c["numbers"]["used"], 0)

    def test_script_whose_constants_all_come_from_tools_is_backed(self):
        # 2026-12-04 task 11: 42 answer numbers came from scripts; their constants (0.0003 ohm, gain 50, 3.3 V) were read from the transcription
        c = self.run_audit([("read", {"path": "/tmp/schematic.md"}, "shunt 0.0003 Ohm, INA181A2 gain 50, VDDA 3.3 V, 12-bit: 4096 codes"),
                            ("bash", {"command": "python3 -c 'print(0.0003*50*4096/3.3)'"}, "18.618181818")],
                           "That is 18.618 counts/A.")
        self.assertEqual(c["numbers"]["missing"], [])

    def test_chained_script_is_traced_through_the_first(self):
        c = self.run_audit([("read", {"path": "/tmp/schematic.md"}, "shunt 0.0003 Ohm, gain 50, 3.3 V, 4096 codes; DACH = offset + 260"),
                            ("bash", {"command": "python3 -c 'print(0.0003*50*4096/3.3)'"}, "18.618181818"),
                            ("bash", {"command": "python3 -c 'print(260/18.618181818)'"}, "13.96484375")],
                           "It trips at 13.96 A.")
        self.assertEqual(c["numbers"]["missing"], [])     # 18.618181818 is backed only through the first script

    def test_script_with_a_constant_from_nowhere_names_that_constant(self):
        c = self.run_audit([("read", {"path": "/tmp/schematic.md"}, "shunt 0.0003 Ohm, gain 50"),
                            ("bash", {"command": "python3 -c 'print(0.0003*50*4096/3.6)'"}, "17.066666667")], "That is 17.07 counts/A.")
        self.assertIn("3.6", c["numbers"]["missing"][0])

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
