#!/usr/bin/env python3
"""The order and place of each action must match the source: softuart 2026-11-27, answers said the bit timer was stopped after the send loop."""
import os, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOOT = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_mspm0g3507_gcc")
SRC = "/home/andre/workspace_ccstheia/escape32_msp/boot/src/io.c"


@unittest.skipUnless((BOOT / "Debug" / "makefile").is_file(), "MSPM0 boot Debug build not present")
class SoftUart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = {**os.environ, "LEDGER_DIR": tempfile.mkdtemp()}
        r = subprocess.run([sys.executable, str(HERE / "func_actions.py"), str(BOOT), "--build", "Debug", SRC, "sendbuf", "recvbuf"], capture_output=True, text=True, timeout=600, env=env)
        assert r.returncode == 0, r.stderr
        send, recv = r.stdout.split("## recvbuf()")
        cls.send, cls.recv = send.splitlines(), recv.splitlines()
        cls.led = Path(env["LEDGER_DIR"])

    def row(self, rows, text):
        found = [l for l in rows if text in l]
        self.assertTrue(found, text)
        return found[0]

    def test_which_timer_is_stopped_before_and_after_the_send_loop(self):
        first = self.row(self.send, "stopCounter(SWUART_BIT_INST)"); last = self.row(self.send, "stopCounter(SWUART_TMO_INST)")
        self.assertIn("before the loop", first); self.assertIn("[on TIMG7]", first)
        self.assertIn("after the loop", last); self.assertIn("[on TIMA1]", last)
        self.assertEqual(sum("stopCounter" in l for l in self.send), 2)

    def test_the_timeout_counter_is_reset_inside_the_stop_bit_branch_of_the_loop(self):
        l = self.row(self.recv, "setTimerCount(SWUART_TMO_INST")
        for part in ("loop at line", "else of if (n < 10)", "[on TIMA1]"):
            self.assertIn(part, l)

    def test_crlf_and_non_ascii_text_do_not_shift_the_quoted_source(self):
        sys.path.insert(0, str(HERE))
        import func_actions, c_facts
        text = "// \u03bcs\r\nvoid f(void) {\r\n  g(1);\r\n}\r\n"
        raw = text.encode()
        a = raw.index(b"g(1)")
        node = lambda k, s, e, inner=(): {"kind": k, "range": {"begin": {"offset": s, "tokLen": 1}, "end": {"offset": e - 1, "tokLen": 1}}, "inner": list(inner)}
        call = node("CallExpr", a, a + 4, [node("DeclRefExpr", a, a + 1)])
        fn = {"kind": "FunctionDecl", "inner": [node("CompoundStmt", raw.index(b"{"), raw.index(b"}") + 1, [call])]}
        row = func_actions.actions(fn, text, c_facts._make_offset_to_line(text))[0]
        self.assertEqual((row["source"], row["line"]), ("g(1)", 3))

    def test_the_step_keeps_the_whole_call_for_the_written_list(self):
        steps = [__import__("json").loads(l) for l in (self.led / "facts.jsonl").read_text().splitlines()]
        restore = [f for f in steps if f.get("func") == "sendbuf" and "initDigitalInputFeatures" in f.get("action", "")]
        self.assertTrue(restore and "DL_GPIO_RESISTOR_PULL_UP" in restore[0]["action"] and "…" not in restore[0]["action"], restore)

    def test_the_bit_counter_of_the_loop_is_counted_without_being_asked(self):
        send = "\n".join(self.send)
        self.assertIn("sendbuf(): ", send); self.assertIn("n=1..8 (8 values)", send)

    def test_code_this_build_does_not_compile_is_absent_and_facts_are_recorded(self):
        self.assertFalse([l for l in self.send + self.recv if "USART" in l or "TIM3_" in l])
        self.assertIn('"kind": "call"', (self.led / "facts.jsonl").read_text())


if __name__ == "__main__":
    unittest.main()
