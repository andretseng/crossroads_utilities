"""Acceptance tests for the ledger (spec_ledger.md §10). Claude 2026-11-24."""
import json
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE / "ledger.py"
FF = HERE.parent / "firmware" / "firmware_facts.py"
CEVAL = HERE.parent / "firmware" / "c_eval.py"
READ = HERE / "read_lines.py"
DOC = HERE.parent / "notes" / "doc_lookup.py"
BOOT = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_lp-am13e230x")


def run(d, script, *args):
    env = {**os.environ, "LEDGER_DIR": str(d)}
    p = subprocess.run([sys.executable, str(script), *map(str, args)], capture_output=True, text=True, timeout=900, env=env)
    return p.returncode, p.stdout + p.stderr


def facts(d):
    sys.path.insert(0, str(HERE))
    import ledger
    return ledger._read(Path(d), ledger.FACTS)          # facts are stored thin and given back full


class Claims(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.src = self.d / "x.c"
        self.src.write_text("int a = 0x10;\n#define HALF 417\nload = 832;\n")
        sys.path.insert(0, str(HERE))
        os.environ["LEDGER_DIR"] = str(self.d)
        import ledger
        self.f1 = ledger.record_fact("firmware_facts", ["p", "x.c:1"], "value", str(self.src), 1, 1, "a", 16, text="int a = 0x10;", name="init()")
        self.f2 = ledger.record_fact("firmware_facts", ["p", "x.c:2"], "line", str(self.src), 2, 2, "#define HALF 417", 417, name="HALF")

    def tearDown(self):
        os.environ.pop("LEDGER_DIR", None)

    def claim(self, *args):
        return run(self.d, TOOL, "claim", *args)

    def test_ok_and_number_by_value(self):
        code, out = self.claim("--text", "a is 0x10, that is 16; HALF is 417", "--basis", f"{self.f1},{self.f2}")
        self.assertEqual(code, 0, out)

    def test_verify_no_false_conflict(self):
        import ledger
        # a `for (rec = X; ...; rec += 4)` line gives two branch facts on one variable: both true, not a conflict
        ledger.record_fact("firmware_facts", ["p", "x.c:3"], "branch", str(self.src), 3, 3, "rec", "= ADDR under for", name="main()")
        ledger.record_fact("firmware_facts", ["p", "x.c:3"], "branch", str(self.src), 3, 3, "rec", "+= 4 under for", name="main()")
        # one claim describing a change of a variable does not conflict with itself
        f3 = ledger.record_fact("firmware_facts", ["p", "x.c:1"], "value", str(self.src), 1, 1, "n0", 0, text="n = 0", name="init()")
        f4 = ledger.record_fact("firmware_facts", ["p", "x.c:1"], "value", str(self.src), 1, 1, "n10", 10, text="n = 10", name="init()")
        code, out = self.claim("--text", "n = 0 at the start and n = 10 at the end", "--basis", f"{f3},{f4}")
        self.assertEqual(code, 0, out)
        code, out = run(self.d, TOOL, "verify")
        self.assertNotIn("CONFLICT", out)

    def test_reminder_after_many_facts_and_reset_by_a_claim(self):
        import ledger
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            for i in range(ledger.REMIND_EVERY):
                ledger.record_fact("firmware_facts", ["p", f"x.c:{i}"], "value", str(self.src), 1, 1, f"v{i}", i, text="int a = 0x10;", name="f()")
        self.assertIn("facts since your last claim", buf.getvalue())
        code, out = self.claim("--text", "a is 0x10, that is 16", "--basis", self.f1)
        self.assertEqual(code, 0, out)
        self.assertEqual((self.d / ".since_claim").read_text(), "0")

    def test_pad_must_be_named_by_a_basis_fact(self):
        import ledger
        f3 = ledger.record_fact("syscfg_run", ["p"], "config", str(self.src), 1, 1, "PA26", "PA26 -> TIMG4_0_CCP0", text="PA26 -> TIMG4_0_CCP0")
        f4 = ledger.record_fact("firmware_facts", ["p", "x.c:1"], "value", str(self.src), 1, 1, "rst", 27, text="rst == 0x1B", name="main()")
        code, out = self.claim("--text", "the single wire is on PA27", "--basis", f"{f3},{f4}")
        self.assertEqual(code, 1); self.assertIn("pad PA27", out); self.assertIn("PA26", out)
        code, out = self.claim("--text", "the single wire is on PA26", "--basis", f3)
        self.assertEqual(code, 0, out)
        code, out = self.claim("--text", "the single wire is on PA27", "--inference")
        self.assertEqual(code, 1)                                    # an inference does not waive it

    def test_array_register_doc_facts_are_not_conflicts(self):
        import ledger
        for i, off in enumerate(("0x1810", "0x1814")):
            ledger.record_fact("doc_lookup", ["p"], "doc", str(self.src), 1, 1, "CC_01_y", f"CC_01_y (TIMG4 [{i}], offset {off}): the register", text="x")
        code, out = run(self.d, TOOL, "verify")
        self.assertNotIn("FACT CONFLICT", out)

    def test_claim_by_reference(self):
        import ledger
        f3 = ledger.record_fact("syscfg_run", ["p"], "config", str(self.src), 1, 1, "PA26", "TIMG4_0_CCP0", text="PA26 -> TIMG4_0_CCP0")
        code, out = self.claim("--text", "the single wire is on {%s.subject} (%s)" % (f3, "{%s.value}" % f3))
        self.assertEqual(code, 0, out)
        self.assertIn("the single wire is on PA26 (TIMG4_0_CCP0)", out)          # the resolved sentence is echoed for the human
        c = ledger._read(self.d, ledger.CLAIMS)[-1]
        self.assertEqual(c["text"], "the single wire is on PA26 (TIMG4_0_CCP0)")
        self.assertIn("{", c["template"]); self.assertIn(f3, c["basis"])
        code, out = self.claim("--text", "the wire is on {F999.subject}")
        self.assertEqual(code, 1); self.assertIn("{F999} is not a fact", out)
        code, out = self.claim("--text", "the wire is on PA27", "--basis", f3)
        self.assertEqual(code, 1); self.assertIn("{%s.subject}" % f3, out)

    def test_coverage_of_the_question(self):
        import coverage
        q = "哪個 timer、哪支腳、逾時多久、停止位元怎麼檢查"
        miss = coverage.missing(q, ["TIMG4 channel 0 counts up"])
        self.assertEqual(sorted(m.split(":")[0] for m in miss), ["COVERAGE pin", "COVERAGE stop bit", "COVERAGE timeout"])
        self.assertTrue(coverage.missing("逾時多久", ["a SysTick COUNTFLAG timeout returns 0"]))
        self.assertTrue(coverage.missing("逾時多久", ["one half bit is 417 ticks (~13 us). A SysTick COUNTFLAG timeout returns 0"]))   # a time elsewhere is not the timeout        # a timeout needs a duration, not the word
        self.assertEqual(coverage.missing("逾時多久", ["the SysTick timeout is 0.5 s"]), [])
        self.assertTrue(coverage.missing("計數器歸零", ["the counter counts up"]))
        self.assertEqual(coverage.missing("計數器歸零", ["a falling edge on the capture channel (ZCOND) zeroes the counter"]), [])
        self.assertEqual(coverage.missing(q, ["TIMG4 on pad PA26, timeout 500 ms, the stop bit must be high"]), [])
        self.assertEqual(coverage.missing("explain the clock tree", ["x"]), ["COVERAGE clock: the question asks for it and no live claim says it: state the clock and its value. Run: syscfg_run.py PROJECT --build BUILD"])
        self.assertIn("systick_facts.py /p --build Rel", coverage.missing("逾時多久", ["x"], "/p", "Rel")[0])           # a command to copy, not a hint

    def test_half_bit_as_a_rate_is_refused_when_timer_events_has_the_rate(self):
        import ledger
        ledger.record_fact("timer_events", ["p"], "value", "", 0, 0, "compare-up CC_01[0]", "once per period, at tick 417", text="compare once per period", name="compare")
        code, out = self.claim("--text", "the pin compare fires every half bit", "--basis", self.f2)
        self.assertEqual(code, 1); self.assertIn("once per bit, at its middle", out)
        code, out = self.claim("--text", "CC is 417 ticks, the middle of the bit", "--basis", self.f2)
        self.assertEqual(code, 0, out)

    def test_msb_first_is_refused_when_bit_order_says_lsb_first(self):
        # v2r27 2026-11-25: "MSB first" for `b >>= 1; b |= 0x80` in recvbuf
        import ledger
        ledger.record_fact("bit_order", ["p"], "derived", "", 1, 1, "recvbuf b bit order", "LSB first", text="LSB first: receive: shifted right", name="recvbuf()")
        code, out = self.claim("--text", "recvbuf shifts the data MSB first", "--basis", self.f2)
        self.assertEqual(code, 1); self.assertIn("LSB first", out)
        code, out = self.claim("--text", "recvbuf shifts the data LSB first", "--basis", self.f2)
        self.assertEqual(code, 0, out)

    def test_linker_symbols_need_a_place_when_the_question_asks_where_they_are_used(self):
        # boot memory map 2026-11-25: the linker half was answered, "where does the code use the symbols" was not
        import coverage, tempfile
        with tempfile.TemporaryDirectory() as t:
            Path(t, "l.cmd").write_text("/* _fake = 1; */\nMEMORY { A : ORIGIN = 0, LENGTH = 4 }\n_rom_end = 0x1000;\nSECTIONS { .data : load = A, LOAD_START(__data_load__) }\n")
            q = "程式碼裡哪裡用到這些符號"
            gaps = coverage.unclaimed_symbols(q, t, "B", [])
            self.assertEqual(len(gaps), 2); self.assertTrue(all("symbol_uses.py" in g for g in gaps)); self.assertFalse(any("_fake" in g for g in gaps))
            self.assertEqual(len(coverage.unclaimed_symbols(q, t, "B", ["_rom_end is read at main.c:141 as the app entry"])), 1)
            self.assertEqual(coverage.unclaimed_symbols("which pin does it use", t, "B", []), [])

    def test_linker_sections_need_a_region_when_the_question_asks_where_each_is_placed(self):
        # v2r5 2026-11-25: 18 claims about symbols, none about .data/.bss/.vectors placement; link_facts section was never run
        import coverage, tempfile
        with tempfile.TemporaryDirectory() as t:
            Path(t, "l.cmd").write_text("MEMORY { A : ORIGIN = 0, LENGTH = 4 }\nSECTIONS\n{\n    .vectors : > 0x0\n    .data : load = A, run = B\n    /* .fake : > A */\n}\n")
            q = "每個 section 放在哪個區段"
            gaps = coverage.unclaimed_sections(q, t, "B", [])
            self.assertEqual(len(gaps), 2); self.assertFalse(any(".fake" in g for g in gaps)); self.assertTrue(all("link_facts.py" in g for g in gaps))
            self.assertEqual(len(coverage.unclaimed_sections(q, t, "B", [".data loads from FLASH_X and runs in RAM_X"])), 1)
            self.assertEqual(coverage.unclaimed_sections("which pin", t, "B", []), [])

    def test_claim_prints_what_the_question_still_needs(self):
        (self.d / "question.txt").write_text("整理這段程式：哪個 timer、逾時多久")
        code, out = self.claim("--text", "init() sets a to 16", "--basis", self.f1)
        self.assertEqual(code, 0, out)
        self.assertIn("STILL MISSING", out); self.assertIn("part A2", out); self.assertIn("names no part", out)

    def test_check_answer_line_citations_are_places(self):
        import ledger
        src = self.d / "main.c"; src.write_text("\n".join(f"int v{i};" for i in range(1, 140)) + "\n")
        ledger.record_fact("firmware_facts", ["p"], "line", str(src), 125, 125, "v125", 125, text="int v125;", name="main()")
        ans = self.d / "reply.md"
        ans.write_text("The label at `main.c:125`/`126` and main.c:130-132; the period is 9999 ticks.\n")
        code, out = run(self.d, TOOL, "check-answer", str(ans))
        self.assertNotIn("126 is in no fact", out); self.assertNotIn("132 is in no fact", out)
        self.assertIn("9999 is in no fact", out)                       # a number outside the file is still a value

    def test_unclaimed_pads_are_listed_when_the_question_asks_for_pins(self):
        import coverage
        facts = [{"id": "F1", "tool": "pin_facts", "subject": "PA25", "value": "pin 62; uart2 rxPin"},
                 {"id": "F2", "tool": "syscfg_run", "subject": "gSIG_UART_PA26_Config.mode", "value": "x"}]
        out = coverage.unclaimed_pads("整理 pinmux：每一支腳", facts, ["the signal is on PA26"])
        self.assertEqual(len(out), 1); self.assertIn("PA25", out[0])
        self.assertEqual(coverage.unclaimed_pads("整理 pinmux：每一支腳", facts, ["PA25 is RX, PA26 is the timer"]), [])
        self.assertEqual(coverage.unclaimed_pads("how does the loop work", facts, ["x"]), [])

    def test_refusals_say_the_fix(self):
        code, out = self.claim("--text", "a is 16", "--basis", "F99")
        self.assertEqual(code, 1); self.assertIn("F99 is not a fact", out)
        code, out = self.claim("--text", "a is 16")
        self.assertEqual(code, 1); self.assertIn("--inference", out)
        code, out = self.claim("--text", "the period is 832 ticks", "--basis", self.f1)
        self.assertEqual(code, 1); self.assertIn("the number 832 is in none of", out); self.assertIn("c_eval", out)
        code, out = self.claim("--text", "IO_CC_MASK selects it", "--basis", self.f1)
        self.assertEqual(code, 1); self.assertIn("IO_CC_MASK", out)

    def test_inference_is_checked_for_numbers_and_not_compiled_lines(self):
        import ledger
        code, out = self.claim("--text", "probably the bit takes 999 ticks", "--inference", "--basis", self.f1)
        self.assertEqual(code, 1); self.assertIn("999", out)                # --inference does not let an unknown number through
        self.assertEqual(self.claim("--text", "probably the 3 legs add up, with 1 per unit", "--inference", "--basis", self.f1)[0], 0)
        nc = ledger.record_fact("firmware_facts", ["p", "x.c:3"], "line", str(self.src), 3, 3, "load = 832;", "load = 832;",
                                text="NOT compiled: load = 832;", name="f()")
        code, out = self.claim("--text", "load is 832 in this build", "--basis", nc)
        self.assertEqual(code, 1); self.assertIn("does not compile", out)
        self.assertEqual(self.claim("--text", "load = 832 is not compiled in this build", "--basis", nc)[0], 0)

    def test_retry_command_and_instances(self):
        code, out = self.claim("--text", "HALF is 417", "--basis", self.f1)
        self.assertEqual(code, 1)
        self.assertIn(f"--basis {self.f1},{self.f2}", out)                 # the command to send again, ready to copy
        import ledger
        names = {"fields": ["GPTIMER_CTRCTL_REPEAT"], "registers": ["GPTIMER_CTRCTL"], "short": ["CTRCTL"]}
        self.assertEqual(ledger.hardware_names("TIMG4 runs its CTRCTL in up mode", names), ["CTRCTL"])   # TIMG4 is an instance, not a register

    def test_units(self):
        import ledger
        f = ledger.record_fact("syscfg_run", ["p"], "config", str(self.src), 1, 1, "MCLK_FREQ_HZ", "32000000", name="MCLK_FREQ_HZ")
        self.assertEqual(self.claim("--text", "MCLK_FREQ_HZ is 32 MHz", "--basis", f)[0], 0)
        self.assertEqual(self.claim("--text", "MCLK_FREQ_HZ is 32 kHz", "--basis", f)[0], 1)     # 32 kHz is 32000, not in the fact

    def test_refusal_names_the_fact_to_add(self):
        code, out = self.claim("--text", "HALF is 417", "--basis", self.f1)
        self.assertEqual(code, 1)
        self.assertIn(f"add {self.f2} to --basis", out)          # guide before refusing: the fact that holds 417

    def test_inference_must_name_its_starting_facts(self):
        code, out = self.claim("--text", "HALF probably sets the half-bit time", "--inference")
        self.assertEqual(code, 1)
        self.assertIn(f"HALF: {self.f2}", out)
        self.assertEqual(self.claim("--text", "HALF probably sets the half-bit time", "--inference", "--basis", self.f2)[0], 0)

    def test_inference_and_replaces(self):
        self.assertEqual(self.claim("--text", "probably the init code sets a", "--inference")[0], 0)   # no number, no name held by a fact
        code, out = self.claim("--text", "HALF is 417", "--basis", self.f2, "--replaces", "C1")
        self.assertEqual(code, 0, out)
        shown = run(self.d, TOOL, "show")[1]
        self.assertNotIn("probably the init code", shown)
        self.assertIn("C2", shown)
        self.assertIn(self.f1, shown)                     # a fact no claim uses is still listed, grouped

    def test_check_answer(self):
        self.claim("--text", "a is 0x10, that is 16", "--basis", self.f1)
        good = self.d / "good.md"; good.write_text("## A1\nAnswer: a is 16 [C1][F1]; HALF is 417 [F2].\n")
        code, out = run(self.d, TOOL, "check-answer", good)
        self.assertEqual(code, 0, out)
        bad = self.d / "bad.md"; bad.write_text("## A1\nAnswer: a is 16 [C1][F99]; the bit takes 999 ticks [C1].\n")
        code, out = run(self.d, TOOL, "check-answer", bad)
        self.assertEqual(code, 1)
        self.assertIn("UNKNOWN ID F99", out)
        self.assertIn("999 is in no fact or claim", out)
        empty = self.d / "empty.md"; empty.write_text("   \n")
        code, out = run(self.d, TOOL, "check-answer", empty)
        self.assertEqual(code, 1)
        self.assertIn("EMPTY answer file", out)

    def test_check_answer_facts_only_without_claims(self):
        ans = self.d / "facts_only.md"; ans.write_text("a is 16 [F1]; HALF is 417 [F2].\n")
        code, out = run(self.d, TOOL, "check-answer", ans)
        self.assertEqual(code, 0, out)
        self.assertIn("findings=0", out)

    def test_cite_is_stable(self):
        self.assertEqual(run(self.d, TOOL, "cite", self.f1)[1].strip(), "x.c: init()")
        self.assertEqual(run(self.d, TOOL, "cite", self.f2)[1].strip(), "x.c: HALF")

    def test_verify_changed_file_and_conflicts(self):
        import ledger
        ledger.record_fact("firmware_facts", ["p", "x.c:1"], "value", str(self.src), 1, 1, "a", 17, name="init()")
        self.claim("--text", "HALF is 417", "--basis", self.f2)
        f416 = ledger.record_fact("c_eval", ["p"], "value", str(self.src), 2, 2, "HALF - 1", 416, name="HALF - 1")
        self.claim("--text", "HALF is 416", "--inference", "--basis", f"{self.f2},{f416}")
        self.src.write_text("changed\n")
        code, out = run(self.d, TOOL, "verify", "--replay", "0")
        self.assertEqual(code, 1)
        self.assertIn("CHANGED FILE", out)
        self.assertIn("FACT CONFLICT", out)
        self.assertIn("CLAIM CONFLICT", out)


class ReadLines(unittest.TestCase):
    def test_lines_and_replay(self):
        d = Path(tempfile.mkdtemp()); f = d / "boot.cmd"; f.write_text("MEMORY\n{\n FLASH : origin = 0x0\n}\n")
        (d / "L").mkdir()                                        # the session opens the ledger; a tool does not create it
        code, out = run(d / "L", READ, f"{f}:2-3")
        self.assertEqual(code, 0, out)
        self.assertIn("[F2] boot.cmd:3:  FLASH : origin = 0x0", out)
        h = d / "config.h"; h.write_text("#ifdef X\n#define A 1\n#endif\n")
        code, out = run(d / "L2", READ, f"{h}:1-3")
        self.assertEqual(code, 2); self.assertIn("firmware_facts.py", out); self.assertEqual(facts(d / "L2"), [])
        fs = facts(d / "L")
        self.assertEqual([x["kind"] for x in fs], ["line", "line"])
        self.assertEqual(len(fs[0]["cite"]["sha256"]), 64)
        code, out = run(d / "L", TOOL, "verify", "--replay", "2")
        self.assertEqual(code, 0, out)                     # the same tool on the same file gives the same facts


@unittest.skipUnless((BOOT / "Release_TIMER/makefile").is_file(), "escape32_boot missing")
class RealTools(unittest.TestCase):
    def test_firmware_facts_and_c_eval_write_facts(self):
        d = Path(tempfile.mkdtemp())
        code, out = run(d, FF, BOOT, "--build", "Release_TIMER", "src/io.c:178")
        self.assertEqual(code, 0, out)
        fs = facts(d)
        cond = next(f for f in fs if f["kind"] == "value" and "CCACT_01" in f["subject"])
        self.assertIn(f"[{cond['id']}] ?: 178", out)
        self.assertEqual(Path(cond["cite"]["file"]).name, "io.c")
        self.assertEqual(cond["name"], "sendbuf()")
        code, out = run(d, CEVAL, BOOT, "--build", "Release_TIMER", "--at", "src/io.c:36", "CLK_CNT(IO_TIMER_BAUD) - 1", "--json")
        self.assertEqual(code, 0, out)
        load = facts(d)[-1]
        self.assertEqual((load["kind"], load["value"], load["cite"]["first"]), ("value", 832, 36))
        # rule 5: the claim names registers (LOAD) and fields (LACT): without a document fact it is refused, with the fix
        text = "p picks LACT low (16) or high (8); LOAD is 832"
        code, out = run(d, TOOL, "claim", "--text", text, "--basis", f"{cond['id']},{load['id']}")
        self.assertEqual(code, 1, out)
        self.assertIn("doc_lookup.py", out)
        # doc_lookup writes document facts; with them the same claim passes
        code, out = run(d, DOC, BOOT, "--build", "Release_TIMER", "--source", "src/io.c", "GPTIMER_CCACT_01_LACT_CCP_LOW", "LOAD")
        docs = [f for f in facts(d) if f["kind"] == "doc"]
        self.assertTrue(any(f["subject"].startswith("CCACT_01") and f["source"] == "sdk-header" and f["bits"] == "[4:3]" for f in docs), docs)
        self.assertTrue(any(f["subject"] == "LOAD" for f in docs), docs)
        basis = ",".join([cond["id"], load["id"]] + [f["id"] for f in docs])
        code, out = run(d, TOOL, "claim", "--text", text, "--basis", basis)
        self.assertEqual(code, 0, out)
        # the same claim as --inference needs no document
        self.assertEqual(run(d, TOOL, "claim", "--text", "LOAD is the full bit", "--inference", "--basis", load["id"])[0], 0)
        self.assertEqual(run(d, TOOL, "cite", cond["id"])[1].strip(), "io.c: sendbuf()")
        code, out = run(d, TOOL, "verify", "--replay", "3")
        self.assertEqual(code, 0, out)


@unittest.skipUnless((BOOT / "Release_TIMER/makefile").is_file(), "escape32_boot missing")
class DocLookup(unittest.TestCase):
    def test_sdk_macro_struct_path_and_absent(self):
        d = Path(tempfile.mkdtemp())
        code, out = run(d, DOC, BOOT, "--build", "Release_TIMER", "--source", "src/io.c",
                        "GPTIMER_CTRCTL_REPEAT_REPEAT_1", "TIMG4->COMMONREGS.CCPD", "NO_SUCH_REGISTER_XYZ")
        self.assertIn("register CTRCTL, field REPEAT [3:1]", out)          # split by the build's own macro dump
        self.assertIn("Timers模組分析 (SPRUJF2A).md:125", out)             # vault line naming TIMx.CTRCTL.REPEAT
        self.assertIn("whether the counter continues to advance following a zero event", out)   # the whole SDK comment
        self.assertIn("CCPD", out)
        self.assertIn("absent: no document line names NO_SUCH_REGISTER_XYZ", out)
        self.assertIn("vault (knowledge, not evidence):", out)
        self.assertEqual(code, 1)
        kinds = {(f["kind"], f.get("source", "")) for f in facts(d)}
        self.assertIn(("doc", "sdk-header"), kinds)
        self.assertNotIn(("doc", "vault"), kinds)
        self.assertNotIn(("absent", ""), kinds)


@unittest.skipUnless((BOOT / "Release_TIMER/makefile").is_file() and (Path.home() / ".local/share/register_index/sprujf2a.jsonl").is_file(),
                     "escape32_boot or the AM13 register index missing")
class DocLookupAm13Trm(unittest.TestCase):
    def test_address_from_the_compiler(self):
        d = Path(tempfile.mkdtemp())
        code, out = run(d, DOC, BOOT, "--build", "Release_TIMER", "--source", "src/io.c",
                        "@&TIMG4->COMMONREGS.CCPD", "@&TIMG4->COUNTERREGS.CCACT_01[0]")
        self.assertIn("address 0x40181100", out)
        self.assertIn("SPRUJF2A p.2308: CCPD (TIMG4, offset 0x1100", out)
        self.assertIn("CCACT_01_y.LACT [4:3]", out)
        self.assertNotIn(".RESERVED", out)                                   # reserved fields are not facts
        self.assertTrue(all(f["match"] == "address" for f in facts(d) if f.get("source") == "SPRUJF2A"))


@unittest.skipUnless((BOOT / "Release_TIMER/makefile").is_file(), "escape32_boot missing")
class EveryToolWritesFacts(unittest.TestCase):
    def test_tools_and_full_replay(self):
        d = Path(tempfile.mkdtemp()); fw = HERE.parent / "firmware"
        runs = {"config_calls": [BOOT, "--build", "Release_TIMER", "src/io.c", "--json"],
                "link_facts": [BOOT, "--build", "Release_TIMER", "symbol", "sendbuf", "--json"],
                "struct_layout": [BOOT, "--build", "Release_TIMER", "--type", "GPTIMER_COUNTERREGS_Regs", "--include", "hw_gptimer.h", "--json"],
                "reg_decode": [BOOT, "--build", "Release_TIMER", "--source", "src/io.c", "--include", "hw_gptimer.h",
                               "--register", "GPTIMER_CTRCTL", "--value", "0x20002023", "--json"],
                "syscfg_run": [BOOT, "--build", "Release_TIMER", "facts", "--json"]}
        for tool, args in runs.items():
            code, out = run(d, fw / f"{tool}.py", *args)
            self.assertIn('"fact": "F', out, f"{tool}: {out[-300:]}")
        by_tool = {}
        for f in facts(d):
            by_tool.setdefault(f["tool"], []).append(f)
        self.assertEqual(set(by_tool), set(runs))
        load = next(f for f in by_tool["config_calls"] if f["subject"] == "TIMG4->COUNTERREGS.LOAD")
        self.assertEqual((load["value"], load["cite"]["first"], load["name"]), (832, 36, "initio()"))
        self.assertEqual(next(f for f in by_tool["struct_layout"] if f["subject"].endswith(".CTRCTL"))["value"], 4)
        sym = by_tool["link_facts"][0]
        self.assertEqual((sym["kind"], sym["subject"]), ("link", "sendbuf"))
        self.assertTrue(sym["cite"]["file"].endswith(".map"))
        clk = next(f for f in by_tool["syscfg_run"] if f["subject"] == "MCLK_FREQ_HZ")
        self.assertEqual(clk["value"], "32000000")
        self.assertIn("/Release_TIMER/syscfg/", clk["cite"]["file"])            # the build's own generated file
        code, out = run(d, TOOL, "verify", "--replay", "all")
        self.assertEqual(code, 0, out)                                           # every fact comes back the same


AM261 = Path("/home/andre/workspace_ccstheia/motor/servo_drive_am261x-lp_r5fss0-0")


@unittest.skipUnless((AM261 / "Debug/makefile").is_file() and (Path.home() / ".local/share/register_index/spruj94b.jsonl").is_file(),
                     "AM261 project or its register index missing")
class DocLookupAddendum(unittest.TestCase):
    def test_name_and_address(self):
        d = Path(tempfile.mkdtemp())
        code, out = run(d, DOC, AM261, "--build", "Debug", "--source", "servo_drive_main.c",
                        "CSL_EPWM_TBCTL_CTRMODE_MASK", "@CMPSS_IA_BASE_ADDR")
        self.assertIn("SPRUJ94B p.1648: EPWM_TBCTL.CTRMODE [1:0] R/W reset 3h", out)      # by name
        self.assertIn("address 0x50205000", out)                                          # by the compiler
        self.assertIn("SPRUJ94B p.1539: CMPSSA_COMPCTL", out)                             # by address
        self.assertNotIn("Motor_Control", out)                                            # chip from the SDK paths only
        fs = [f for f in facts(d) if f["kind"] == "doc" and f.get("source") == "SPRUJ94B"]
        self.assertEqual({f["match"] for f in fs}, {"name", "address"})
        self.assertTrue(all(len(f["cite"]["sha256"]) == 64 and f["cite"]["first"] > 0 for f in fs))


class RelativeProject(unittest.TestCase):
    def test_a_relative_project_is_found_from_the_folder_the_tool_ran_in_and_a_missing_one_is_loud(self):
        # 2026-11-25: relative project + another cwd = "no gaps"
        import ledger
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); (root / "ws/proj").mkdir(parents=True); (root / "led").mkdir()
            (root / "ws/proj/boot.cmd").write_text("_rom_end = 0x1000;\n")
            (root / "led/question.txt").write_text("where does the code use the linker symbols?")
            fact = {"tool": "firmware_facts", "argv": ["proj", "--build", "B"], "cwd": str(root / "ws")}
            gaps = ledger.coverage_gaps(root / "led", [fact], [])
            self.assertTrue(any("_rom_end" in g for g in gaps), gaps)
            gaps = ledger.coverage_gaps(root / "led", [dict(fact, cwd=str(root))], [])
            self.assertTrue(any("not a folder" in g for g in gaps), gaps)


class ToolNumbers(unittest.TestCase):
    def setUp(self):
        import os, unittest.mock
        p = unittest.mock.patch.dict(os.environ, {"EVIDENCE_CASE_RULES": "1"}); p.start(); self.addCleanup(p.stop)

    def test_the_numbers_as_the_dshot_tool_prints_them_close_their_gaps(self):
        # v2r16 2026-11-26: the tool prints 30.0 us, 0.801 bit and 1.248x; the rules wanted 30 us, 0.8 and 1.25, so correct claims never closed the gap
        import coverage
        gaps = lambda claim: [g.split(":", 1)[0] for g in coverage.missing("DShot reply", [claim])]
        for claim in ("the delay is 30.0 us = 2400 ticks", "the delay is 30 us"):
            self.assertNotIn("COVERAGE dshot reply delay", gaps(claim), claim)
        for claim in ("reply bit time = 0.801 DShot bit", "reply rate 1.248x the DShot rate", "rate is 5/4"):
            self.assertNotIn("COVERAGE dshot numbers", gaps(claim), claim)
        self.assertIn("COVERAGE dshot numbers", gaps("the reply rate is 2.5x"))
        self.assertIn("COVERAGE dshot reply delay", gaps("the delay is 3.0 us"))


class ReviewGaps(unittest.TestCase):
    def setUp(self):
        import os, unittest.mock
        p = unittest.mock.patch.dict(os.environ, {"EVIDENCE_CASE_RULES": "1"}); p.start(); self.addCleanup(p.stop)

    def test_an_address_does_not_answer_the_clock_and_the_timeout_restart_is_asked_for(self):
        import coverage
        gaps = lambda q, c: [g.split(":", 1)[0] for g in coverage.missing(q, [c])]
        self.assertIn("COVERAGE clock", gaps("時脈多少", "IOTIM_GPIO_PIN = 268435456, CLK_CNT(IOTIM_TIMER_CLOCK, 187500 << m)"))
        for c in ("the timer clock is 80000000", "BUSCLK 80 MHz", "at 80000000 Hz"):
            self.assertNotIn("COVERAGE clock", gaps("時脈多少", c), c)
        q = "software UART 逾時怎麼處理"                                 # asked only for a byte protocol
        self.assertIn("COVERAGE timeout restart", gaps(q, "TIMA1 is re-armed for the send path; the loop returns 0 on timeout"))
        for c in ("after each byte stored, TIMA1 count is reset to 0", "the TIMA1 counter is cleared after every byte", "the timeout is not restarted inside a frame"):
            self.assertNotIn("COVERAGE timeout restart", gaps(q, c), c)


class TimeoutRestartScope(unittest.TestCase):
    def setUp(self):
        import os, unittest.mock
        p = unittest.mock.patch.dict(os.environ, {"EVIDENCE_CASE_RULES": "1"}); p.start(); self.addCleanup(p.stop)

    def test_asked_only_when_a_byte_protocol_asks_how_the_timeout_is_handled_and_every_true_answer_closes_it(self):
        import coverage
        gaps = lambda q, c: [g.split(":", 1)[0] for g in coverage.missing(q, [c])]
        self.assertNotIn("COVERAGE timeout restart", gaps("UART：逾時多久、停止位元怎麼檢查", "x"))      # punctuation: not "how is the timeout handled"
        self.assertNotIn("COVERAGE timeout restart", gaps("bootloader 的逾時怎麼處理", "x"))                # no byte protocol in the question
        q = "software UART：逾時怎麼處理"
        self.assertIn("COVERAGE timeout restart", gaps(q, "a load event returns 0"))
        for c in ("the TIMA1 timeout is armed only once at the start", "the timeout timer is never restarted", "after each byte stored the count is reset"):
            self.assertNotIn("COVERAGE timeout restart", gaps(q, c), c)


class LedgerCounts(unittest.TestCase):
    def test_the_number_of_claims_is_not_an_unfounded_value_but_other_numbers_still_are(self):
        import ledger, tempfile, io, contextlib, pathlib
        d = pathlib.Path(tempfile.mkdtemp())
        (d / ledger.CLAIMS).write_text('{"id": "C1", "text": "the pin is PA28", "basis": [], "inference": true}\n')
        a = d / "a.md"
        def run(t):
            a.write_text(t); out = io.StringIO()
            with contextlib.redirect_stdout(out): ledger.cmd_check_answer(d, str(a))
            return out.getvalue()
        self.assertIn("findings=0", run("all 1 claims are used [C1]\n"))
        self.assertIn("findings=1", run("the timeout is 18 ms [C1]\n"))


class ContradictionAndRate(unittest.TestCase):
    def test_a_claim_that_denies_and_states_the_same_action_is_refused(self):
        import ledger
        facts = {"F1": {"id": "F1", "subject": "s", "value": "1", "kind": "derived", "cite": {"file": "io.c", "first": 1}, "text": "x", "tool": "x"}}
        bad = lambda t: any("contradicts itself" in p for p in ledger.check_claim(t, ["F1"], False, facts, {}, None))
        self.assertTrue(bad("the timeout is started once and is NOT restarted per byte; the timer is reset and cleared after each received byte"))
        for t in ("the timeout is not restarted per byte; it is armed once at entry", "after each received byte the timeout counter is reset", "the timer is not restarted per byte in send. In receive it is armed once"):
            self.assertFalse(bad(t), t)

    def test_the_answer_may_name_a_tick_but_not_a_half_bit_rate(self):
        import wording
        for t in ("fires CC1_UP_EVENT every half-bit", "one sample per half-bit"):
            self.assertTrue(wording.HALF_BIT_ANSWER.search(t), t)
        for t in ("sample at half-bit tick 1041", "the half-bit tick is 1041", "once per period at tick 1041 (half-bit)"):
            self.assertFalse(wording.HALF_BIT_ANSWER.search(t), t)


class GeneralRules(unittest.TestCase):
    def gaps(self, question, claims=("x",)):
        import coverage, os
        old = os.environ.pop("EVIDENCE_CASE_RULES", None)
        try: return [g.split(":", 1)[0][9:] for g in coverage.missing(question, list(claims))]
        finally:
            if old is not None: os.environ["EVIDENCE_CASE_RULES"] = old

    def test_a_checklist_of_one_case_is_off_outside_tests(self):
        got = self.gaps("DShot：reply delay、boot dependency、跳轉、位元順序、哪支腳")
        self.assertFalse([g for g in got if g.startswith("dshot") or g in ("boot dependency", "jump")], got)
        self.assertIn("bit order", got); self.assertIn("pin", got)

    def test_an_order_question_asks_for_step_claims_only_where_the_tool_can_read_the_build(self):
        import coverage
        facts = [{"id": "F1", "tool": "firmware_facts", "build": "Debug (/x/arm-none-eabi-gcc-9.2.1)"}]
        for q in ("ADC 中斷的處理流程", "how is the PWM output switched off on a trip", "啟動時時脈怎麼切換"):
            self.assertEqual(len(coverage.order_gap(q, facts, [{"id": "C1", "text": "x"}])), 1, q)
        self.assertEqual(coverage.order_gap("ADC 中斷的處理流程", facts, [{"id": "C1", "text": "[steps] f()", "steps": True}]), [])
        self.assertEqual(coverage.order_gap("ADC 中斷的處理流程", [{"id": "F1", "tool": "firmware_facts", "build": "Debug (cl2000)"}], []), [])
        self.assertEqual(coverage.order_gap("PWM 頻率是多少", facts, []), [])

    def test_action_sentences_are_recognised_on_other_peripherals_and_removed_from_the_answer(self):
        import ledger
        text = "## ADC\nAnswer: The sample time is 8 cycles [C2]. Then ADC0 is disabled and DMA channel 1 restarted [C3].\n- the result register holds 12 bits\nThe PWM output is disabled on a trip.\n"
        out, n = ledger.strip_actions(text)
        self.assertEqual(n, 2, out)
        self.assertIn("The sample time is 8 cycles [C2].", out); self.assertNotIn("disabled", out); self.assertIn("result register holds 12 bits", out)
        self.assertIn("See the program's list of actions below.", out)


class AnswerView(unittest.TestCase):
    def view(self, facts, claims):
        import ledger, pathlib
        return ledger.answer_view(pathlib.Path("/x"), facts, claims)

    def fact(self, i, subject, value, line=1):
        return {"id": i, "kind": "line", "subject": subject, "value": value, "cite": {"file": "io.c", "first": line, "last": line}, "tool": "t"}

    def test_every_cited_id_stays_and_each_fact_is_written_once(self):
        facts = {"F1": self.fact("F1", "compiled: a();", "a();"), "F2": self.fact("F2", "CLK", "80"), "F3": self.fact("F3", "CLK", "80")}
        claims = [{"id": "C1", "text": "one", "inference": False, "basis": ["F1", "F2", "F1"]}, {"id": "C2", "text": "two", "inference": True, "basis": ["F2", "F3"], "part": "A"}]
        out = self.view(facts, claims)
        self.assertIn("C1: one\n    rests on F1, F2\n", out)
        self.assertIn("C2 [inference] (A): two\n    rests on F2, F3\n", out)
        self.assertIn("F1 [line] io.c:1 a();", out); self.assertEqual(out.count("a();"), 1)
        self.assertIn("F2, F3 [line] io.c:1 CLK = 80", out); self.assertEqual(out.count("CLK = 80"), 1)

    def test_different_places_are_not_merged_and_a_long_fact_is_cut(self):
        facts = {"F1": self.fact("F1", "CLK", "80", 1), "F2": self.fact("F2", "CLK", "80", 2), "F3": self.fact("F3", "trace", "x" * 5000)}
        out = self.view(facts, [{"id": "C1", "text": "t", "inference": False, "basis": ["F1", "F2", "F3"]}])
        self.assertIn("F1 [line] io.c:1", out); self.assertIn("F2 [line] io.c:2", out)
        self.assertIn("(cut, ", out); self.assertLess(len(out), 800)


class UnknownReference(unittest.TestCase):
    def test_a_reference_form_the_ledger_cannot_fill_is_refused_and_the_text_is_not_recorded(self):
        import ledger, tempfile, os, io, contextlib, pathlib
        d = pathlib.Path(tempfile.mkdtemp()); old = os.environ.get("LEDGER_DIR"); os.environ["LEDGER_DIR"] = str(d)
        try:
            f = ledger.record_fact("t", [], "value", "", 0, 0, "CLK", "80", text="CLK = 80")
            for text, code in (("muxed to {%s.value2}" % f, 1), ("clock {%s.value} Hz" % f, 0), ("a C struct { .x = CLK } {FOO}", 0)):
                out = io.StringIO()
                with contextlib.redirect_stdout(out): got = ledger.main(["claim", "--text", text, "--basis", f])
                self.assertEqual(got, code, (text, out.getvalue()))
            self.assertNotIn("value2", (d / ledger.CLAIMS).read_text())
        finally:
            os.environ.pop("LEDGER_DIR", None) if old is None else os.environ.__setitem__("LEDGER_DIR", old)


class ProgramWrittenSteps(unittest.TestCase):
    def setUp(self):
        import ledger, tempfile, os, pathlib
        self.l = ledger; self.d = pathlib.Path(tempfile.mkdtemp()); self.old = os.environ.get("LEDGER_DIR"); os.environ["LEDGER_DIR"] = str(self.d)
        def step(i, func, place, action, on):
            return ledger.record_fact("func_actions", [], "call", "", i, i, f"{func}() step {i}", action, text=action, name=f"{func}()",
                                      extra={"step": i, "func": func, "place": place, "action": action, "on": on})
        self.a = step(1, "sendbuf", ["before the loop"], "DL_Timer_stopCounter(SWUART_BIT_INST)", ["TIMG7"])
        self.b = step(2, "sendbuf", ["before the loop"], "DL_GPIO_enableOutput(PORT, PIN)", ["GPIOA"])
        self.c = step(9, "sendbuf", ["after the loop"], "DL_Timer_stopCounter(SWUART_TMO_INST)", ["TIMA1"])
        self.v = ledger.record_fact("c_eval", [], "value", "", 0, 0, "CLK", "80", text="CLK = 80")

    def tearDown(self):
        import os
        os.environ.pop("LEDGER_DIR", None) if self.old is None else os.environ.__setitem__("LEDGER_DIR", self.old)

    def claim(self, *a):
        import io, contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out): code = self.l.main(["claim", *a])
        return code, out.getvalue()

    def test_the_sentence_comes_from_the_facts_in_source_order_with_place_and_instance(self):
        code, out = self.claim("--steps", f"{self.c},{self.b},{self.a}")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.l.live_claims(self.d)[0]["text"], "[steps] sendbuf(), after the loop: DL_Timer_stopCounter(SWUART_TMO_INST) on TIMA1.".replace(
            "sendbuf(), after the loop: DL_Timer_stopCounter(SWUART_TMO_INST) on TIMA1.", "sendbuf(), before the loop: DL_Timer_stopCounter(SWUART_BIT_INST) on TIMG7; then DL_GPIO_enableOutput(PORT, PIN) on GPIOA. "
            "sendbuf(), after the loop: DL_Timer_stopCounter(SWUART_TMO_INST) on TIMA1."))

    def test_a_sentence_about_one_function_is_offered_only_that_functions_steps(self):
        other = self.l.record_fact("func_actions", [], "call", "", 3, 3, "recvbuf() step 1", "DL_Timer_stopCounter(SWUART_TMO_INST)", text="x", name="recvbuf()",
                                   extra={"step": 1, "func": "recvbuf", "place": [], "action": "DL_Timer_stopCounter(SWUART_TMO_INST)", "on": ["TIMA1"]})
        code, out = self.claim("--text", "when sending, TIMA1 is stopped, clock {%s.value}" % self.v)
        self.assertEqual(code, 0, out)
        self.assertNotIn(other + ",", out); self.assertNotIn("[%s]" % other, out); self.assertIn("[%s]" % self.c, out)

    def test_the_appended_list_shows_each_step_once_under_its_loop_and_branch(self):
        self.claim("--steps", f"{self.a},{self.c}"); self.claim("--steps", f"{self.a},{self.b}")
        facts = {f["id"]: f for f in self.l._read(self.d, self.l.FACTS)}
        for f in facts.values(): f["cite"]["first"] = f.get("step", 0)
        tree = self.l.step_tree(facts, self.l.live_claims(self.d))
        self.assertEqual(tree.count("stopCounter(SWUART_BIT_INST)"), 1)
        self.assertIn("### sendbuf()\n- before the loop\n  - `DL_Timer_stopCounter(SWUART_BIT_INST)` — on TIMG7 (line 1; C1, C2)\n  - `DL_GPIO_enableOutput(PORT, PIN)`", tree)
        self.assertLess(tree.index("before the loop"), tree.index("after the loop"))

    def test_the_counted_branches_of_the_function_come_with_its_steps(self):
        n = self.l.record_fact("state_trace", [], "trace", "", 1, 1, "sendbuf:n summary", "n=1..8 (8 values): n < 10 TRUE", text="x", name="sendbuf()")
        self.l.record_fact("state_trace", [], "trace", "", 1, 1, "recvbuf:n summary", "other function", text="x", name="recvbuf()")
        code, out = self.claim("--steps", self.a)
        self.assertEqual(code, 0, out)
        c = self.l.live_claims(self.d)[0]
        self.assertIn("sendbuf() n=1..8 (8 values)", c["text"]); self.assertNotIn("other function", c["text"]); self.assertIn(n, c["basis"])
        facts = {f["id"]: f for f in self.l._read(self.d, self.l.FACTS)}
        for f in facts.values(): f["cite"]["first"] = 1
        self.assertIn("n=1..8 (8 values)", self.l.step_tree(facts, self.l.live_claims(self.d)))

    def test_each_part_answered_by_steps_gets_its_own_program_section(self):
        (self.d / "question.txt").write_text("整理：送出流程、接收流程。")
        self.assertEqual(self.claim("--steps", self.a, "--part", "A2")[0], 0)
        for f in [self.l.FACTS]:
            pass
        import unittest.mock
        facts = {f["id"]: f for f in self.l._read(self.d, self.l.FACTS)}
        for f in facts.values(): f["cite"]["first"] = 1
        with unittest.mock.patch.object(self.l, "_read", lambda d, n, real=self.l._read: list(facts.values()) if n == self.l.FACTS else real(d, n)):
            out = self.l.step_sections(self.d)
        self.assertIn("## A2 接收流程: what the code does", out); self.assertIn("stopCounter(SWUART_BIT_INST)", out); self.assertNotIn("## A1", out)

    def test_one_section_per_part_and_a_repeated_list_is_pointed_to(self):
        (self.d / "question.txt").write_text("整理：送出流程、接收流程。")
        for part in ("A1", "A1 ", "a2"):
            self.claim("--steps", self.a, "--part", part)
        facts = {f["id"]: f for f in self.l._read(self.d, self.l.FACTS)}
        for f in facts.values(): f["cite"]["first"] = 1
        import unittest.mock
        with unittest.mock.patch.object(self.l, "_read", lambda d, n, real=self.l._read: list(facts.values()) if n == self.l.FACTS else real(d, n)):
            out = self.l.step_sections(self.d)
        self.assertEqual(out.count("## A1 "), 1, out); self.assertIn("Same list as under A1.", out); self.assertEqual(out.count("stopCounter(SWUART_BIT_INST)"), 1)

    def test_other_facts_and_own_words_are_not_accepted_with_steps(self):
        self.assertEqual(self.claim("--steps", self.v)[0], 1)
        self.assertEqual(self.claim("--steps", self.a, "--text", "x")[0], 1)
        self.assertEqual(self.l.live_claims(self.d), [])

    def test_a_free_sentence_about_a_peripheral_is_recorded_with_the_ready_command_last(self):
        import shlex
        code, out = self.claim("--text", "after the byte TIMG7 is stopped and the clock is {%s.value}" % self.v)
        self.assertEqual(code, 0, out)
        line = [x for x in out.splitlines() if x.startswith("BETTER: ")][-1]
        argv = shlex.split(line.split("BETTER: ")[1])
        self.assertTrue(set(argv[argv.index("--steps") + 1].split(",")) <= {self.a, self.b, self.c}, line)

    def test_an_action_claim_without_any_step_fact_is_told_which_tool_where_it_can_run(self):
        facts = lambda build: {"F1": {"id": "F1", "tool": "firmware_facts", "argv": ["/p", "--build", "Debug"], "build": build}}
        self.assertIn("func_actions.py /p --build Debug", self.l.action_tip("the handler stops TIM1", False, facts("Debug (/x/arm-none-eabi-gcc)")))
        self.assertEqual(self.l.action_tip("the handler stops TIM1", False, facts("Debug (cl2000)")), "")
        self.assertEqual(self.l.action_tip("the period is 80", False, facts("Debug (gcc)")), "")

    def test_value_claims_and_start_or_stop_bit_wording_pass(self):
        for t in ("the start bit is sampled by the TIMG7 compare, clock {%s.value}", "stop bit: the timer clock is {%s.value}", "TIMA1 period clock {%s.value}"):
            code, out = self.claim("--text", t % self.v)
            self.assertEqual(code, 0, out)

    def test_the_answer_may_not_restate_actions_when_step_claims_exist(self):
        import io, contextlib
        self.claim("--steps", self.a)
        a = self.d / "a.md"
        def run(t):
            a.write_text(t); out = io.StringIO()
            with contextlib.redirect_stdout(out): self.l.cmd_check_answer(self.d, str(a))
            return out.getvalue()
        self.assertIn("ACTION line 1", run("Then the bit timer TIMG7 is restarted.\n"))
        self.assertIn("findings=0", run("Sending is shown in [C1].\n"))


class QuestionParts(unittest.TestCase):
    ZH = "請整理 /p 這個控制器：用哪一個 ADC、取樣怎麼觸發、時序數值怎麼算（取樣時間、轉換時間）、中斷裡做什麼。我們只用 Debug。"

    def test_the_parts_are_what_the_question_lists_whatever_the_topic(self):
        import coverage
        self.assertEqual(coverage.question_parts(self.ZH), ["用哪一個 ADC", "取樣怎麼觸發", "時序數值怎麼算: 取樣時間", "時序數值怎麼算: 轉換時間", "中斷裡做什麼"])
        en = "From: customer.\n1. Clock tree: which modules can the source feed?\n2. Does the software select it? Trace it back.\n"
        self.assertEqual(len(coverage.question_parts(en)), 3)
        self.assertEqual(coverage.question_parts("What sets the PWM frequency?"), ["What sets the PWM frequency?"])
        self.assertEqual(coverage.question_parts("請整理這個專案"), [])

    def test_a_part_stays_open_until_a_claim_carries_its_id(self):
        import coverage
        gaps = coverage.part_gaps(self.ZH, [{"part": "A1", "text": "x"}, {"part": "a3", "text": "y"}])
        self.assertEqual([g.split(":")[0][-2:] for g in gaps], ["A2", "A4", "A5"])
        self.assertIn("--part A2", gaps[0])

    def test_a_claim_without_a_valid_part_is_recorded_and_shown_the_list(self):
        import ledger, tempfile, os, io, contextlib, pathlib
        d = pathlib.Path(tempfile.mkdtemp()); (d / "question.txt").write_text(self.ZH); old = os.environ.get("LEDGER_DIR"); os.environ["LEDGER_DIR"] = str(d)
        try:
            f = ledger.record_fact("t", [], "value", "", 0, 0, "ADC", "1", text="ADC = 1")
            def claim(text, *a):
                out = io.StringIO()
                with contextlib.redirect_stdout(out): code = ledger.main(["claim", "--text", text + " {%s.subject}" % f, *a])
                return code, out.getvalue()
            code, out = claim("the converter is")
            self.assertEqual(code, 0, out); self.assertIn("A2: 取樣怎麼觸發", out)
            code, out = claim("the unit is", "--part", "A1"); self.assertEqual(code, 0); self.assertNotIn("names no part", out)
            code, out = claim("the unit is", "--part", "A1"); self.assertIn("already recorded", out); self.assertEqual(len(ledger.live_claims(d)), 2)
        finally:
            os.environ.pop("LEDGER_DIR", None) if old is None else os.environ.__setitem__("LEDGER_DIR", old)

    def test_a_ledger_that_was_not_opened_is_not_created(self):
        import ledger, tempfile, os, io, contextlib, pathlib
        d = pathlib.Path(tempfile.mkdtemp()) / "typo" / "ledger"; old = os.environ.get("LEDGER_DIR"); os.environ["LEDGER_DIR"] = str(d)
        try:
            with self.assertRaises(SystemExit): ledger.record_fact("t", [], "value", "", 0, 0, "x", "1")
            err = io.StringIO()
            with contextlib.redirect_stderr(err): self.assertEqual(ledger.main(["claim", "--text", "x", "--inference"]), 2)
            self.assertIn("without setting LEDGER_DIR", err.getvalue()); self.assertFalse(d.exists())
        finally:
            os.environ.pop("LEDGER_DIR", None) if old is None else os.environ.__setitem__("LEDGER_DIR", old)

    def test_without_a_listed_question_no_part_is_demanded(self):
        import ledger, tempfile, pathlib
        self.assertEqual(ledger.part_tip(pathlib.Path(tempfile.mkdtemp()), None), "")


class RequiredToolUse(unittest.TestCase):
    Q = "請整理這個控制器：用哪一個 ADC、中斷的處理流程。"

    def setUp(self):
        import ledger, tempfile, os, pathlib
        self.l = ledger; self.d = pathlib.Path(tempfile.mkdtemp()); (self.d / "question.txt").write_text(self.Q)
        self.old = os.environ.get("LEDGER_DIR"); os.environ["LEDGER_DIR"] = str(self.d)

    def tearDown(self):
        import os
        os.environ.pop("LEDGER_DIR", None) if self.old is None else os.environ.__setitem__("LEDGER_DIR", self.old)

    def ask(self, args, tail=" | tail -3"):
        return self.l.required_tool(self.d, f"cd /p && python3 /x/ledger.py claim {args}{tail}")

    def test_a_claim_names_a_part_and_an_order_part_gets_its_steps_first(self):
        self.l.record_fact("firmware_facts", ["/p", "--build", "Debug"], "line", "", 0, 0, "x", "y", build="Debug (arm-none-eabi-gcc)")
        self.assertIn("A2: 中斷的處理流程", self.ask("--text 'x' --basis F1"))
        self.assertEqual(self.ask("--text 'the converter is ADC0' --part A1 --basis F1"), "")
        why = self.ask("--text 'whatever words' --part A2 --basis F1")
        self.assertIn("func_actions.py /p --build Debug", why); self.assertIn("--steps", why)
        for fine in ("--steps F2,F3 --part A2", "--text 'x' --part A2 --inference"):
            self.assertEqual(self.ask(fine), "", fine)
        self.assertEqual(self.ask("--steps F2 --part A2", " ; python3 /x/ledger.py claim --text 'x' --part A2 --basis F1"), "")
        self.assertEqual(self.l.required_tool(self.d, "grep claim notes.txt"), "")

    def test_bit_order_is_not_a_question_about_the_order_of_the_code(self):
        import coverage, re
        self.assertFalse(re.search(coverage.ORDER_Q, "位元順序", re.I)); self.assertTrue(re.search(coverage.ORDER_Q, "啟動順序", re.I))

    def test_nothing_is_forced_where_the_tool_cannot_run_or_no_parts_are_listed(self):
        self.l.record_fact("firmware_facts", ["/p", "--build", "Debug"], "line", "", 0, 0, "x", "y", build="Debug (cl2000)")
        self.assertEqual(self.ask("--text 'x' --part A2 --basis F1"), "")
        (self.d / "question.txt").write_text("請整理這個專案")
        self.assertEqual(self.ask("--text 'x' --basis F1"), "")


class CountedRanges(unittest.TestCase):
    def facts(self):
        return [{"id": f"F{i}", "tool": "frame_table", "subject": f"recvbuf:n n={g}", "value": "x"} for i, g in enumerate(("0 (1 value)", "1..8 (8 values)", "9 (1 value)", "10 (1 value)"))]

    def test_a_range_that_is_no_group_of_the_cited_table_is_named_with_the_groups(self):
        import ledger
        for t in ("n counts 0..10 (0 = start, 1..9 = data-bit passes, 9 = stop)", "data passes are n = 1..9", "資料 1..7 次"):
            got = ledger.range_problems(t, self.facts())
            self.assertTrue(got and "n=1..8" in got[0], (t, got))

    def test_the_tables_own_groups_the_whole_span_and_other_ranges_pass(self):
        import ledger
        for t in ("n counts 0..10; n 1..8 = data", "data passes n=1..8, then n=9", "data bits 0..7 are assembled in b", "n counts 0..10 (0 = start)"):
            self.assertEqual(ledger.range_problems(t, self.facts()), [], t)
        self.assertEqual(ledger.range_problems("n 1..9 data", [{"id": "F1", "tool": "c_eval", "subject": "x", "value": "1"}]), [])


class FrameClaims(unittest.TestCase):
    def setUp(self):
        import ledger, tempfile, os, pathlib
        self.l = ledger; self.d = pathlib.Path(tempfile.mkdtemp()); self.old = os.environ.get("LEDGER_DIR"); os.environ["LEDGER_DIR"] = str(self.d)
        def group(first, head, does):
            return ledger.record_fact("frame_table", [], "trace", "", 1, 1, f"recvbuf:n {head}", f"{head}; does: x", text="x", name="recvbuf()",
                                      extra={"func": "recvbuf", "var": "n", "step": first, "head": head, "does": does})
        self.data = group(1, "n=1..8 (8 values)", ["b >>= 1", "b |= 0x80 (if (p))"]); self.stop = group(9, "n=9 (1 value)", ["return 0 (if (!p))"])

    def tearDown(self):
        import os
        os.environ.pop("LEDGER_DIR", None) if self.old is None else os.environ.__setitem__("LEDGER_DIR", self.old)

    def test_the_program_writes_the_groups_into_the_claim_and_the_appendix(self):
        import io, contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out): code = self.l.main(["claim", "--steps", f"{self.stop},{self.data}"])
        self.assertEqual(code, 0, out.getvalue())
        text = self.l.live_claims(self.d)[0]["text"]
        self.assertIn("pass with n=1..8 (8 values) at its start: b >>= 1; b |= 0x80 (if (p))", text)
        self.assertLess(text.index("n=1..8"), text.index("n=9 (1 value)"))
        tree = self.l.step_tree({f["id"]: f for f in self.l._read(self.d, self.l.FACTS)}, self.l.live_claims(self.d))
        self.assertIn("- **n=1..8 (8 values)** (C1)", tree); self.assertIn("  - `return 0 (if (!p))`", tree)

    def test_an_answer_calling_another_range_the_data_is_found(self):
        import io, contextlib
        a = self.d / "a.md"
        def run(t):
            a.write_text(t); out = io.StringIO()
            with contextlib.redirect_stdout(out): self.l.cmd_check_answer(self.d, str(a))
            return out.getvalue()
        self.assertIn("COUNT line 1", run("the data passes are n=1..9\n"))
        self.assertNotIn("COUNT", run("the data passes are n=1..8\n"))


class ByteSizes(unittest.TestCase):
    F = [{"id": "F1", "subject": "x", "value": "uint16_t a, dshotbuf2[23] = {-1};", "text": "compiled"}]

    def test_an_element_count_called_bytes_is_refused(self):
        import ledger
        sized = [{"id": "F2", "subject": "dshotbuf2 size", "value": "dshotbuf2: 23 elements of 2 bytes = 46 bytes"}]
        for facts in (self.F, sized):
            for t in ("a 23-byte buffer (dshotbuf2)", "緩衝區 23 位元組", "it sends 23 bytes"):
                self.assertTrue(ledger.size_problems(t, facts), (t, facts))

    def test_real_byte_counts_pass(self):
        import ledger
        facts = self.F + [{"id": "F2", "subject": "dshotbuf2 size", "value": "dshotbuf2: 23 elements of 2 bytes = 46 bytes"}, {"id": "F3", "subject": "c", "value": "char buf[2];"}]
        for t in ("46 bytes in all", "recvval reads 2 bytes", "a 4-byte CRC", "23 elements", "one byte at a time"):
            self.assertEqual(ledger.size_problems(t, facts), [], t)
        self.assertEqual(ledger.size_problems("23 bytes", [{"id": "F1", "subject": "x", "value": "char msg[23];"}]), [])


class PlaceAsNumber(unittest.TestCase):
    def test_a_file_and_line_where_a_number_belongs_is_refused(self):
        import ledger
        facts = {"F1": {"id": "F1", "subject": "s", "value": "1041", "kind": "derived", "cite": {"file": "io.c", "first": 34}, "text": "compare at tick 1041 io.c:34", "tool": "x"}}
        bad = lambda t: any("is a place in a file" in p for p in ledger.check_claim(t, ["F1"], False, facts, {}, None))
        for t in ("the compare fires once per period at tick io.c:34", "period io.c:34", "LOAD = src/io.c:34"):
            self.assertTrue(bad(t), t)
        for t in ("the compare fires once per period at tick 1041", "the compare is set up at io.c:34", "the period is written in io.c:34"):
            self.assertFalse(bad(t), t)


class Am275Gaps(unittest.TestCase):
    def setUp(self):
        import os, unittest.mock
        p = unittest.mock.patch.dict(os.environ, {"EVIDENCE_CASE_RULES": "1"}); p.start(); self.addCleanup(p.stop)

    def test_selection_and_boot_questions_need_their_claims(self):
        import coverage
        q = "Does the software select either source? is there any boot-time dependency?"
        gaps = lambda c: [g.split(":", 1)[0] for g in coverage.missing(q, c)]
        self.assertTrue({"COVERAGE software clock selection", "COVERAGE boot dependency"} <= set(gaps(["the demo expects 24576000 Hz"])))
        ok = ["MCASP0 selects clock parent HSDIV3_16FFT_MAIN_4", "the bootloader selects neither source"]
        self.assertFalse({"COVERAGE software clock selection", "COVERAGE boot dependency"} & set(gaps(ok)))


class GapScope(unittest.TestCase):
    def setUp(self):
        import os, unittest.mock
        p = unittest.mock.patch.dict(os.environ, {"EVIDENCE_CASE_RULES": "1"}); p.start(); self.addCleanup(p.stop)

    def test_one_pin_questions_do_not_demand_every_pad_and_pinmux_questions_do(self):
        import coverage
        facts = [{"id": "F1", "tool": "pin_facts", "subject": "PA4", "value": "x"}]
        self.assertEqual(coverage.unclaimed_pads("DShot 的輸入腳與用到的 timer", facts, []), [])
        for q in ("pinmux of the project", "專案實際用到的每一支腳", "list all pins"):
            self.assertTrue(coverage.unclaimed_pads(q, facts, []), q)

    def test_dshot_pad_timer_and_event_rate(self):
        import coverage
        gaps = lambda q, c: [g.split(":", 1)[0] for g in coverage.missing(q, c)]
        pad = "pad PA28 (GPIOA bit 28, IOMUX_PINCM3), muxed to TIMG7 CCP0: named by IOTIM_GPIO_PIN = DL_GPIO_PIN_28"
        self.assertNotIn("COVERAGE dshot pad and timer", gaps("DShot input pin", [pad]))
        self.assertIn("COVERAGE dshot pad and timer", gaps("DShot input pin", ["PA3 is TIMA0 motor PWM", "the pad PA28"]))
        self.assertNotIn("COVERAGE timer event rate", gaps("DShot bit rate 位元", ["x"]))
        self.assertIn("COVERAGE timer event rate", gaps("software UART 取樣點", ["x"]))

    def test_both_edges_answers_the_edge_gap(self):
        import coverage
        gaps = lambda c: [g.split(":", 1)[0] for g in coverage.missing("用 DMA 抓邊緣", [c])]
        for claim in ("capture on CCOND_TRIG_EDGE", "both edges are captured", "the falling edge starts it"):
            self.assertNotIn("COVERAGE edge", gaps(claim), claim)
        self.assertIn("COVERAGE edge", gaps("32 edges per frame"))

    def test_a_claim_with_the_same_words_on_both_sides_is_refused(self):
        import ledger
        facts = {"F1": {"id": "F1", "subject": "reply delay", "value": "30.0 us", "kind": "derived", "cite": {"file": "", "first": 0}, "text": "reply delay 30.0 us", "tool": "x"}}
        self.assertTrue(any("says nothing" in p for p in ledger.check_claim("reply delay = reply delay", ["F1"], False, facts, {}, None)))
        self.assertFalse(any("says nothing" in p for p in ledger.check_claim("reply delay = 30.0 us", ["F1"], False, facts, {}, None)))



sys.path.insert(0, str(Path(__file__).resolve().parent))
import ledger  # noqa: E402


class FormulaView(unittest.TestCase):
    def test_the_function_above_a_line_also_when_its_header_is_split_or_decorated(self):
        import formula_view
        src = Path(tempfile.mkdtemp()) / "h.h"
        src.write_text("static inline void\nEPWM_set(uint32_t base)\n{\n    x = 1;\n}\n__attribute__((always_inline)) static inline void HAL_read(\n    int *p)\n{\n    *p = 2;\n}\n")
        self.assertEqual((formula_view.enclosing(str(src), 4), formula_view.enclosing(str(src), 9)), ("EPWM_set", "HAL_read"))

    def test_reader_equation_follows_member_address_alias_and_points_to_configuration(self):
        import c_facts
        import formula_view
        import doc_lookup
        import func_actions
        compiler = Path.home() / "ti/ti_cgt_arm_llvm_4.0.4.LTS/bin/tiarmclang"
        if not compiler.is_file():
            self.skipTest("tiarmclang missing")
        root = Path(tempfile.mkdtemp())
        project = root / "genericx_demo"
        project.mkdir()
        src = project / "sample.c"
        code = """typedef struct { int sample; } Value;
typedef struct { Value channel; Value other; } Output;
typedef struct { Value *alias; Output output; int estimate; int compare; } Object;
extern void DL_TIMER_setCompare(int base, int value);
void connect(Object *o) { o->alias = &o->output.channel; }
void estimate(Object *o) { o->estimate = o->alias->sample + 1; }
void consume(Output *p, Object *o) { o->compare = p->channel.sample * 2; DL_TIMER_setCompare(0, o->compare); }
void unrelated(Output *p, Object *o) { o->compare = p->other.sample * 3; }
"""
        src.write_text(code)
        (project / "board.syscfg").write_text("const timer1 = timer.addInstance();\ntimer1.period = 100;\n")
        vault = root / "vault"
        note_dir = vault / "專業領域" / "GENERICx"
        note_dir.mkdir(parents=True)
        note = note_dir / "TIMER module.md"
        note.write_text("unverified module note\n")
        functions = {}
        for name in ("estimate", "consume", "unrelated"):
            ast = c_facts._parse_concatenated_json(c_facts.run_ast_dump(str(compiler), [], str(src), name, project))
            functions[name] = next(n for n in ast if n.get("kind") == "FunctionDecl" and n.get("name") == name)
        fact = {"id": "F1", "tool": "firmware_facts", "argv": [str(project), "--build", "Debug", "sample.c:6"],
                "cwd": str(project), "cite": {"file": str(src), "first": 6},
                "value": "o->estimate = o->alias->sample + 1"}
        def definition(_project, _build, _path, name):
            return functions[name], str(src), code
        with (unittest.mock.patch.object(formula_view, "compiled_files", return_value=[src]),
              unittest.mock.patch.object(formula_view, "writers", return_value={}),
              unittest.mock.patch.object(func_actions, "definition", side_effect=definition),
              unittest.mock.patch.object(func_actions, "type_sizes", return_value={"INT": 32}),
              unittest.mock.patch.object(formula_view.ledger, "_read", return_value=[fact]),
              unittest.mock.patch.object(formula_view.ledger, "address_calls", return_value={}),
              unittest.mock.patch.object(doc_lookup, "VAULT", vault)):
            self.assertEqual(formula_view.address_aliases([src])["alias"], "channel")
            shown = formula_view.view(root, {"F1"})
            self.assertIn("consume()", shown)
            self.assertNotIn("unrelated()", shown)
            self.assertIn("reads a value used above", shown)
            self.assertIn("p->channel.sample", shown)
            self.assertIn("knowledge, not evidence: read it: TIMER", shown)
            self.assertIn("board.syscfg:1-2", shown)
            self.assertIn(str(note), shown)
            card = formula_view.card(root, {"F1"})
            self.assertIn("consume()", card)
            self.assertIn("knowledge, not evidence: read it: TIMER", card)


class ThinHarness(unittest.TestCase):
    """2026-11-28: holds and number matching on small numbers cost claims and led the model to cite unrelated facts (Idc_A v2r55, v2r57)."""

    def test_an_imperative_english_question_has_one_part_per_request(self):
        import coverage
        parts = coverage.question_parts("check how Idc_A works, detail the scheme and explain its theory and math formula")
        self.assertEqual(parts[1:], ["detail the scheme", "explain its theory and math formula"])
        self.assertEqual(coverage.question_parts("Check the code and the datasheet."), [])

    def test_the_card_shows_each_equation_once(self):
        import formula_view
        d = Path(tempfile.mkdtemp())
        shown = "## Equations\n\n### read()  (h.h)\n- line 74  I[0] = (raw - off[0]) * sf"
        with unittest.mock.patch.object(formula_view, "view", return_value=shown):
            self.assertIn("I[0] = (raw - off[0]) * sf", formula_view.card(d, {"F1"}))
            self.assertEqual(formula_view.card(d, {"F1"}), "")


if __name__ == "__main__":
    unittest.main()
