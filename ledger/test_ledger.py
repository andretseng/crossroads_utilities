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


    def test_check_answer_line_citations_are_places(self):
        import ledger
        src = self.d / "main.c"; src.write_text("\n".join(f"int v{i};" for i in range(1, 140)) + "\n")
        ledger.record_fact("firmware_facts", ["p"], "line", str(src), 125, 125, "v125", 125, text="int v125;", name="main()")
        ans = self.d / "reply.md"
        ans.write_text("The label at `main.c:125`/`126` and main.c:130-132; the period is 9999 ticks.\n")
        code, out = run(self.d, TOOL, "check-answer", str(ans))
        self.assertNotIn("126 is in no fact", out); self.assertNotIn("132 is in no fact", out)
        self.assertIn("9999 is in no fact", out)                       # a number outside the file is still a value


    def test_check_answer_facts_only_without_claims(self):
        ans = self.d / "facts_only.md"; ans.write_text("a is 16 [F1]; HALF is 417 [F2].\n")
        code, out = run(self.d, TOOL, "check-answer", ans)
        self.assertEqual(code, 0, out)
        self.assertIn("findings=0", out)

    def test_cite_is_stable(self):
        self.assertEqual(run(self.d, TOOL, "cite", self.f1)[1].strip(), "x.c: init()")
        self.assertEqual(run(self.d, TOOL, "cite", self.f2)[1].strip(), "x.c: HALF")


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




class ContradictionAndRate(unittest.TestCase):

    def test_the_answer_may_name_a_tick_but_not_a_half_bit_rate(self):
        import wording
        for t in ("fires CC1_UP_EVENT every half-bit", "one sample per half-bit"):
            self.assertTrue(wording.HALF_BIT_ANSWER.search(t), t)
        for t in ("sample at half-bit tick 1041", "the half-bit tick is 1041", "once per period at tick 1041 (half-bit)"):
            self.assertFalse(wording.HALF_BIT_ANSWER.search(t), t)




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


    def test_the_card_shows_each_equation_once(self):
        import formula_view
        d = Path(tempfile.mkdtemp())
        shown = "## Equations\n\n### read()  (h.h)\n- line 74  I[0] = (raw - off[0]) * sf"
        with unittest.mock.patch.object(formula_view, "view", return_value=shown):
            self.assertIn("I[0] = (raw - off[0]) * sf", formula_view.card(d, {"F1"}))
            self.assertEqual(formula_view.card(d, {"F1"}), "")


class ReadLinesCoverage(unittest.TestCase):
    def run_read(self, text, cite_range):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "w.json"; p.write_text(text)
            r = subprocess.run([sys.executable, str(READ), f"{p}:{cite_range}"], capture_output=True, text=True)
            return r.returncode, r.stdout

    def test_range_past_the_end_reads_to_the_end_and_says_so(self):
        rc, out = self.run_read('[{"e":"x"}]', "1-40")
        self.assertEqual(rc, 0)
        self.assertIn('w.json:1: [{"e":"x"}]', out)
        self.assertIn("read lines 1-1 of 1 (end of file; the range asked for ran past it)", out)

    def test_partial_read_names_what_was_not_read(self):
        rc, out = self.run_read("a\nb\nc\n", "1-2")
        self.assertEqual(rc, 0)
        self.assertIn("read lines 1-2 of 3; lines 3-3 not read", out)

    def test_start_past_the_end_is_still_an_error(self):
        rc, out = self.run_read("a\nb\n", "5-6")
        self.assertEqual(rc, 2)
        self.assertIn("range outside the file (2 lines)", out)


    def run_c(self, text, cite_range, *flags):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.h"; p.write_text(text)
            r = subprocess.run([sys.executable, str(READ), *flags, f"{p}:{cite_range}"], capture_output=True, text=True)
            return r.returncode, r.stdout

    def test_c_without_no_build_is_refused_and_names_both_ways(self):
        rc, out = self.run_c("int a;\n", "1-1")
        self.assertEqual(rc, 2)
        self.assertIn("firmware_facts.py PROJECT --build B", out)
        self.assertIn("read_lines.py --no-build", out)

    def test_no_build_removes_comments_and_marks_conditional_lines(self):
        # PA27 lesson: an inactive #ifdef branch read as plain text was taken as compiled; every conditional line is marked
        src = ("#ifndef X_H\n#define X_H\n"
               "#define A 1 /* gain */\n"
               "#ifdef IO_PIN_PA27\n"
               "#define PIN 27 // old board\n"
               "#else\n"
               "#define PIN 5\n"
               "#endif\n"
               "const char *s = \"// not a comment\";\n"
               "/* block\n"
               "   comment */ int b;\n")
        rc, out = self.run_c(src + "#endif\n", "3-11", "--no-build")
        self.assertEqual(rc, 0)
        self.assertIn("NO BUILD", out)
        self.assertIn("x.h:3: #define A 1\n", out)
        self.assertNotIn("gain", out); self.assertNotIn("old board", out); self.assertNotIn("block", out)
        self.assertIn("x.h:5: [#ifdef IO_PIN_PA27] #define PIN 27", out)
        self.assertIn("x.h:7: [#else of #ifdef IO_PIN_PA27] #define PIN 5", out)
        self.assertIn("x.h:8: #endif", out)                     # the closing directive is at the outer level
        self.assertNotIn("X_H]", out)                           # an include guard is not marked as a branch
        self.assertIn('x.h:9: const char *s = "// not a comment";', out)
        self.assertRegex(out, r"x.h:11: +int b;")


if __name__ == "__main__":
    unittest.main()
