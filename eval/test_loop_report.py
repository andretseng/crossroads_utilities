import contextlib, io, json, tempfile, unittest
from pathlib import Path
import loop_report as rp


class LoopReport(unittest.TestCase):
    """2026-12-08: reruns of one question are compared row by row; an auditor change and three wrong runs are flagged."""

    def setUp(self):
        rp.LAB = Path(tempfile.mkdtemp())
        (rp.LAB / "scorecards").mkdir()

    def add(self, run_id, qid, auditor, verdict):
        (rp.LAB / "sessions" / run_id).mkdir(parents=True)
        (rp.LAB / "sessions" / run_id / "manifest.json").write_text(json.dumps(
            {"tools": {"utilities": {"head": "abcdef123", "dirty": True}}, "auditor_sha256": {"session_audit.py": auditor}}))
        (rp.LAB / "scorecards" / f"{run_id}.json").write_text(json.dumps(
            {"run_id": run_id, "qid": qid, "level": "medium", "tool_calls": 10, "duration_s": 600, "utilization_pct": 95.0,
             "harness_blocks": {"raw-read": 2}, "problems": [], "verdict": verdict}))

    def out(self, qid):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = rp.compare(qid)
        return rc, buf.getvalue()

    def test_rows_in_order_with_versions_and_flags(self):
        self.add("20261208T010000Z_q1_medium", "q1", "aaaa1111", "wrong")
        self.add("20261208T020000Z_q1_medium", "q1", "aaaa1111", "wrong")
        self.add("20261208T030000Z_q1_medium", "q1", "bbbb2222", "wrong")
        self.add("20261208T040000Z_q1x_medium", "q1x", "aaaa1111", "right")   # another question whose id starts the same
        rc, out = self.out("q1")
        self.assertEqual(rc, 0)
        self.assertIn("3 run(s)", out)
        self.assertNotIn("q1x", out)
        self.assertIn("utilities:abcdef1*", out)
        self.assertEqual(out.count("auditor changed"), 1)
        self.assertIn("FLAG 3 wrong runs", out)

    def test_no_runs_fails_loudly(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(rp.compare("none"), 2)


if __name__ == "__main__":
    unittest.main()
