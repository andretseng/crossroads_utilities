#!/usr/bin/env python3
"""The table must say what the code does on each counter value, on two different implementations (neither named in the tool)."""
import os, re, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


class Pure(unittest.TestCase):
    def test_a_certain_continue_cuts_what_follows_in_its_block_only(self):
        import frame_table
        def row(line, what, guards): return {"line": line, "what": what, "guards": guards, "path": ["loop at line 1"], "source": what}
        rows = [row(3, "continue", [(2, True), (3, True)]), row(5, "set", [(2, True)]), row(9, "set", [(8, True)])]
        got = [r["line"] for r in frame_table.reached(rows, {3: True}, {3})]
        self.assertEqual(got, [3, 9])                          # line 5 is behind the jump; line 9 is under another event
        got = [r["line"] for r in frame_table.reached(rows, {3: False}, {3})]
        self.assertEqual(got, [5, 9])

    def test_a_jump_with_another_condition_cuts_nothing(self):
        import frame_table
        def row(line, what, guards): return {"line": line, "what": what, "guards": guards, "path": ["loop at line 1"], "source": what}
        rows = [row(4, "return", [(2, True), (3, True), (4, True)]), row(5, "set", [(2, True)])]
        self.assertEqual([r["line"] for r in frame_table.reached(rows, {3: True}, {3})], [4, 5])


def run(project, build, source, function):
    env = {**os.environ, "LEDGER_DIR": tempfile.mkdtemp()}
    r = subprocess.run([sys.executable, str(HERE / "frame_table.py"), project, "--build", build, source, function], capture_output=True, text=True, timeout=900, env=env)
    groups, head = {}, None
    for line in r.stdout.splitlines():
        m = re.match(r"\[F\d+\] (\S+=[\d.]+) \(", line)
        if m: head = m.group(1); groups[head] = ""
        elif line.startswith("["): head = "every"; groups[head] = ""
        elif head: groups[head] += line + "\n"
    return r, groups


AM13 = "/home/andre/workspace_ccstheia/drone/escape32_boot_lp-am13e230x"
MSP = "/home/andre/workspace_ccstheia/drone/escape32_boot_mspm0g3507_gcc"


@unittest.skipUnless((Path(AM13) / "Release_TIMER" / "makefile").is_file(), "AM13 boot not built")
class Am13Receive(unittest.TestCase):
    def test_start_data_and_stop_passes_of_a_loop_with_early_continues(self):
        r, g = run(AM13, "Release_TIMER", "src/io.c", "recvbuf")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("n=1..8", g); self.assertIn("b >>= 1", g["n=1..8"]); self.assertNotIn("*buf++", g["n=1..8"])
        self.assertIn("b = 0", g["n=0"]); self.assertNotIn("*buf++", g["n=0"])
        self.assertIn("*buf++ = b", g["n=9"]); self.assertIn("SysTick->VAL = 0", g["n=9"]); self.assertNotIn("b >>= 1", g["n=9"])


class Picks(unittest.TestCase):
    def test_the_value_a_pass_writes_through_a_conditional_expression(self):
        import frame_table
        def row(line, what, source, path=()): return {"line": line, "what": what, "source": source, "full": source, "path": ["loop at line 1", *path]}
        rows = [row(2, "set", "p = -1"), row(5, "set", "p = 0", ["else of if (!n++)", "if (n < 10)", "if (b & 1)"]), row(9, "write", "R->ACT[0] = p ? LOW : HIGH")]
        self.assertEqual(frame_table.resolved_writes(rows, "n"), ["R->ACT[0] = HIGH   [if (b & 1): p = 0]", "R->ACT[0] = LOW   [otherwise: p = -1]"])
        self.assertEqual(frame_table.resolved_writes([rows[0], rows[2]], "n"), ["R->ACT[0] = LOW   [on this pass: p = -1]"])
        self.assertEqual(frame_table.resolved_writes([row(2, "set", "p = f()"), rows[2]], "n"), [])      # not a constant: stays as code


@unittest.skipUnless((Path(AM13) / "Release_TIMER" / "makefile").is_file(), "AM13 boot not built")
class Am13Send(unittest.TestCase):
    def test_start_is_low_a_one_bit_and_the_stop_bit_are_high(self):
        r, g = run(AM13, "Release_TIMER", "src/io.c", "sendbuf")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = lambda k: [l for l in g[k].splitlines() if "writes:" in l]
        self.assertTrue(any("CCP_LOW" in l and "p = -1" in l for l in lines("n=0")), g["n=0"])
        data = lines("n=1..8")
        self.assertTrue(any("CCP_HIGH" in l and "b & 1" in l for l in data) and any("CCP_LOW" in l and "otherwise" in l for l in data), data)
        stop = lines("n=9..10")
        self.assertTrue(stop and all("CCP_HIGH" in l for l in stop), stop)


@unittest.skipUnless((Path(MSP) / "Debug" / "makefile").is_file(), "MSPM0 boot not built")
class Msp0Send(unittest.TestCase):
    def test_each_group_has_its_own_pin_actions_and_the_instance(self):
        r, g = run(MSP, "Debug", "/home/andre/workspace_ccstheia/escape32_msp/boot/src/io.c", "sendbuf")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("clearPins", g["n=0"]); self.assertIn("on GPIOA", g["n=0"])
        self.assertIn("b >>= 1", g["n=1..8"]); self.assertIn("n = 0", g["n=9..10"])
        self.assertIn("TIMA1", g["every"])


@unittest.skipUnless((Path(MSP) / "Debug" / "makefile").is_file(), "MSPM0 boot not built")
class Unsupported(unittest.TestCase):
    def test_a_function_without_a_counted_loop_says_so(self):
        r, _ = run(MSP, "Debug", "/home/andre/workspace_ccstheia/escape32_msp/boot/src/io.c", "initio")
        self.assertEqual(r.returncode, 3); self.assertIn("not supported", r.stderr)


if __name__ == "__main__":
    unittest.main()
