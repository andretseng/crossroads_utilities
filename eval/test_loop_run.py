import contextlib, io, json, subprocess, tempfile, unittest
from pathlib import Path
import loop_run as lr


class LoopRun(unittest.TestCase):
    """2026-12-08: a challenge-question run must be comparable later and must not have seen the answer."""

    def setUp(self):
        root = Path(tempfile.mkdtemp())
        lr.LAB, lr.SESS, lr.WORK_ROOT = root / "lab", root / "sessions", root / "tmp"
        self.proj = root / "proj"; self.proj.mkdir()
        subprocess.run(["git", "init", "-q", str(self.proj)], check=True)
        (self.proj / "a.c").write_text("int a;\n")
        subprocess.run(["git", "-C", str(self.proj), "-c", "user.email=t@t", "-c", "user.name=t", "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.proj), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"], check=True)
        q = lr.LAB / "questions" / "q1"; (q / "input").mkdir(parents=True)
        (q / "question.md").write_text("Which pin?\n"); (q / "input" / "board.md").write_text("pins\n")
        (q / "meta.json").write_text(json.dumps({"qid": "q1", "project": str(self.proj)}))
        (lr.LAB / "harness_logs").mkdir(parents=True)
        lr.run_json = lambda tool, *a: {"confidence": 90.0, "checks": {"numbers": {"missing": ["42"]}}} if tool == "session_audit.py" else {}

    def start(self, level="medium"):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(lr.start("q1", level), 0)
        run_id = buf.getvalue().split()[1]
        return run_id, json.loads((lr.LAB / "sessions" / run_id / "manifest.json").read_text())

    def session(self, run_id, calls, level="medium"):
        lines = [{"type": "model_change", "timestamp": "2026-12-08T03:00:00Z", "provider": "dm", "modelId": "M"},
                 {"type": "thinking_level_change", "timestamp": "2026-12-08T03:00:00Z", "thinkingLevel": level},
                 {"type": "message", "timestamp": "2026-12-08T03:00:01Z", "message": {"role": "user", "content": [{"type": "text", "text": f"Run {run_id}."}]}}]
        for i, (name, args) in enumerate(calls):
            lines.append({"type": "message", "timestamp": "2026-12-08T03:05:00Z", "message": {"role": "assistant", "content": [{"type": "toolCall", "id": f"c{i}", "name": name, "arguments": args}]}})
        f = lr.SESS / "--proj--" / "s.jsonl"; f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("\n".join(json.dumps(x) for x in lines))

    def collect(self, run_id):
        with contextlib.redirect_stdout(io.StringIO()):
            rc = lr.collect(run_id, None)
        return rc, json.loads((lr.LAB / "scorecards" / f"{run_id}.json").read_text())

    def test_start_gives_an_isolated_work_folder_and_a_comparable_manifest(self):
        run_id, man = self.start()
        work = Path(man["work"])
        self.assertTrue((work / "input" / "board.md").is_file())
        self.assertEqual(set(man["question_sha256"]), {"question.md", "input/board.md"})
        self.assertFalse(man["project_git_before"]["dirty"])
        self.assertIn("session_audit.py", man["auditor_sha256"])
        self.assertIn(str(work / "answer.md"), (lr.LAB / "sessions" / run_id / "prompt.md").read_text())

    def test_a_clean_run_is_collected_with_answer_audit_and_pending_verdict(self):
        run_id, man = self.start()
        Path(man["answer"]).write_text("PA26\n")
        self.session(run_id, [("bash", {"command": f"ls {man['work']}/input"})])
        rc, card = self.collect(run_id)
        self.assertEqual((rc, card["problems"]), (0, []))
        self.assertEqual((card["verdict"], card["utilization_pct"], card["model"]), ("pending", 90.0, "dm/M"))
        self.assertTrue((lr.LAB / "answers" / "q1" / "runs" / f"{run_id}.md").is_file())

    def test_reads_of_the_lab_or_old_tmp_files_are_reported(self):
        run_id, man = self.start()
        Path(man["answer"]).write_text("x\n")
        self.session(run_id, [("read", {"path": "/home/andre/exploring_lab/answers/q1/reference/reference.md"}),
                              ("bash", {"command": "cat /tmp/e63_review/net1.json"})])
        rc, card = self.collect(run_id)
        self.assertEqual(rc, 1)
        self.assertEqual(len(card["leaks"]), 2)
        self.assertIn("/tmp/e63_review/net1.json", card["leaks"][1]["why"])

    def test_project_change_missing_answer_and_wrong_level_fail_loudly(self):
        run_id, man = self.start()
        (self.proj / "a.c").write_text("int b;\n")
        self.session(run_id, [], level="high")
        rc, card = self.collect(run_id)
        self.assertEqual(rc, 1)
        text = " ".join(card["problems"])
        for want in ("no answer file", "thinking level high", "project git state changed"):
            self.assertIn(want, text)

    def test_a_non_empty_work_folder_is_refused(self):
        run_id, man = self.start()
        lr.datetime = type("D", (), {"now": staticmethod(lambda tz: __import__("datetime").datetime.fromisoformat(man["started"])),
                                     "fromisoformat": staticmethod(__import__("datetime").datetime.fromisoformat)})
        try:
            Path(man["work"], "old.json").write_text("{}")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(lr.start("q1", "medium"), 2)
        finally:
            lr.datetime = __import__("datetime").datetime

class TestForbidden(unittest.TestCase):
    def test_model_output_is_not_a_leak(self):
        # 2026-12-08 AES runs 4-5: a project path quoted in a ledger entry and "--source" in the answer were reported as reads
        F = ["drone/crypto_aes_ccm", "--source"]
        calls = [{"name": "ledger_add", "arguments": {"kind": "confirmed", "text": "comp_dir /home/andre/workspace_ccstheia/drone/crypto_aes_ccm_x"}},
                 {"name": "write", "arguments": {"path": "/tmp/loop_x/answer.md", "content": "not built with --source"}},
                 {"name": "bash", "arguments": {"command": "cat /tmp/recon-sweep-ab12/level_-Og.log"}}]
        self.assertEqual(lr.leaks(calls, "/tmp/loop_x", F), [])
        bad = [{"name": "read", "arguments": {"path": "/home/andre/workspace_ccstheia/drone/crypto_aes_ccm_x/main.c"}},
               {"name": "write", "arguments": {"path": "/tmp/other/x.c", "content": ""}},
               {"name": "bash", "arguments": {"command": "objdump --source app.out"}}]
        self.assertEqual(len(lr.leaks(bad, "/tmp/loop_x", F)), 3)   # real reads, a write outside the work folder, a forbidden flag

    def test_question_forbidden_path_is_a_leak(self):
        calls = [{"name": "bash", "arguments": {"command": "cat /home/andre/ws/crypto_aes_ccm_x/main.c"}}]
        self.assertEqual(lr.leaks(calls, "/tmp/loop_x"), [])
        got = lr.leaks(calls, "/tmp/loop_x", ["crypto_aes_ccm"])
        self.assertEqual(len(got), 1)
        self.assertIn("forbidden by the question", got[0]["why"])



if __name__ == "__main__":
    unittest.main()
