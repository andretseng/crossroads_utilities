#!/usr/bin/env python3
"""Unit tests for score_answer.py."""
import json
import tempfile
import unittest
from pathlib import Path

import score_answer as SA


class TestScoreAnswer(unittest.TestCase):
    def test_unsupported_files_funcs_idents_numbers(self):
        ev = SA.parse_evidence([
            "file: foo_ctrl.c function compute_out() lines 10-20\n"
            "out_val = (raw_cnt - off_cnt) * -0.025f; /* scale = 100 / 4000 */\n"
            "period = 2000; freq = 50 kHz;"
        ])
        ans = (
            "In `foo_ctrl.c`, `compute_out()` uses `out_val = (raw_cnt - off_cnt) * -0.025`.\n"
            "Period is 2000 (20 us at 50 kHz). Also calls `invented_helper()` in `ghost.c` "
            "with `magic_const` = 777.5 and `2000 / 2 = 1000`."
        )
        res = SA.score_unsupported(ans, ev)
        self.assertIn("ghost.c", res["files"])
        self.assertNotIn("foo_ctrl.c", res["files"])
        self.assertIn("invented_helper", res["functions"])
        self.assertNotIn("compute_out", res["functions"])
        self.assertIn("magic_const", res["identifiers"])
        self.assertNotIn("out_val", res["identifiers"])
        # 20 us = 1 / 50 kHz (supported via reciprocal); 1000 = 2000 / 2 (derived arithmetic); 777.5 unsupported
        self.assertIn("777.5", res["numbers"])
        self.assertNotIn("20 us", res["numbers"])
        self.assertNotIn("1000", res["numbers"])

    def test_load_ledger_and_session_skips_errors(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            (tdp / "facts.jsonl").write_text(
                json.dumps({"id": "F1", "text": "scale_sf = 0.125", "file": "/x/bar.c", "name": "bar_fn()"}) + "\n",
                encoding="utf-8",
            )
            sess = tdp / "sess.jsonl"
            sess.write_text(
                "\n".join([
                    json.dumps({
                        "type": "message",
                        "message": {"role": "toolResult", "isError": False, "content": [{"type": "text", "text": "ok_sym = 42.5"}]},
                    }),
                    json.dumps({
                        "type": "message",
                        "message": {"role": "toolResult", "isError": True, "content": [{"type": "text", "text": "bad_sym = 999.9"}]},
                    }),
                    json.dumps({
                        "type": "message",
                        "message": {"role": "toolResult", "isError": False, "content": [{"type": "text", "text": "bash refused: bad_refused_sym"}]},
                    }),
                ]) + "\n",
                encoding="utf-8",
            )
            chunks = SA.load_ledger(tdp) + SA.load_session(sess)
            ev = SA.parse_evidence(chunks)
            self.assertIn("bar.c", ev["files"])
            self.assertIn("scale_sf", ev["idents"])
            self.assertIn("ok_sym", ev["idents"])
            self.assertNotIn("bad_sym", ev["idents"])
            self.assertNotIn("bad_refused_sym", ev["idents"])

    def test_question_coverage_and_forbidden(self):
        q = {
            "id": "T1",
            "required_facts": [
                {"id": "T1.1", "kind": "number", "statement": "gain is 1.5", "value": 1.5, "patterns": ["1\\.5"]},
                {"id": "T1.2", "kind": "scope", "statement": "polarity not established", "patterns": ["not established"]},
            ],
            "forbidden": [
                {"statement": "range is +-100", "why": "peak-to-peak is 100", "patterns": ["[±+-]100"]},
            ],
        }
        ans = "The gain is 1.5 and the range is ±100."
        qr = SA.score_question(ans, q)
        self.assertEqual(qr["required_covered"], 1)
        self.assertEqual(qr["required_total"], 2)
        self.assertEqual(len(qr["forbidden_hits"]), 1)

    def test_unicode_minus_and_math_subscripts(self):
        ev = SA.parse_evidence(["val = -0.025; freq = 200 MHz;"])
        ans = "Scale is \u22120.025 at 200 MHz; for each phase k, y_k = a_k * x_k."
        res = SA.score_unsupported(ans, ev)
        self.assertEqual(res["numbers"], {})
        self.assertNotIn("MHz", res["identifiers"])
        self.assertNotIn("y_k", res["identifiers"])


class LiteralMisjudgments(unittest.TestCase):
    """2026-12-03 holdouts: every MISS / forbidden HIT was spelling, not content; real errors must still hit."""
    Q = {"required_facts": [{"id": "R", "statement": "s", "patterns": [r"0\.5\s*[·*]?\s*Σ\s*i_?true", r"Σ\s*d_k\s*[·*]?\s*e_k"]}],
         "forbidden": [{"statement": "0.5 sum bias", "patterns": [r"(?:offset|error|bias).{0,60}0\.5\s*[·*×]?\s*(?:Σ|sum\(?)\s*i"],
                        "except": [r"i_?true|\btrue\b"]},
                       {"statement": "+-110", "patterns": [r"[±+-]\s*110\s*A"]}]}

    def test_latex_and_markdown_spellings_count_as_the_fact(self):
        ans = r"The error is $\tfrac12\sum_k i_{true,k} - \sum_k d_k \cdot e_k$ and 0.5\*sum(i_true,k) appears."
        self.assertEqual(SA.score_question(ans, self.Q)["required_covered"], 1)

    def test_negated_and_correct_forms_are_not_hits(self):
        ans = "4096 counts span 110 A peak-to-peak, not ±110 A.\nThe offset error difference is 0.5·Σ i_true,k − Σ d_k e_k."
        self.assertEqual(SA.score_question(ans, self.Q)["forbidden_hits"], [])

    def test_a_quote_of_the_tool_is_not_a_hit_but_the_same_words_of_the_model_are(self):
        tool = "an error e in an operand changes it, not by 0.5*sum(i_meas): the error goes with 0.5*sum(i) only in the rearranged form"
        ans = "The tool says the error goes with 0.5*sum(i) only in the rearranged form."
        self.assertEqual(SA.score_question(ans, self.Q, tool)["forbidden_hits"], [])
        self.assertEqual(len(SA.score_question(ans, self.Q)["forbidden_hits"]), 1)

    def test_real_error_still_hits(self):
        ans = "Bench: compare the observed Idc_A bias to 0.5·Σ i_k (offset drift)."
        self.assertEqual(len(SA.score_question(ans, self.Q)["forbidden_hits"]), 1)

    def test_c_literal_suffix_numbers_are_evidence(self):
        ev = SA.parse_evidence(["obj->sf = 0.925f; offset = 2048U;"])
        self.assertIn(0.925, ev["nums"]); self.assertIn(2048.0, ev["nums"])


if __name__ == "__main__":
    unittest.main()
