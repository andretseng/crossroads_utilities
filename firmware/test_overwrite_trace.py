import json, re, subprocess, sys, tempfile, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
P = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"

SRC = ("static const Cfg g = { .periodValue = 10000, .other = 1 };\n"
       "void setup(Handle *h) { h->pwmPeriod = 1666; DL_setTimeBasePeriodActive(base, h->pwmPeriod); }\n")


def off(s):
    return SRC.index(s)


def ast(file):
    def rng(s, n):
        return {"begin": {"offset": off(s), "tokLen": 1, "line": SRC[:off(s)].count("\n") + 1}, "end": {"offset": off(s) + len(n) - 1, "tokLen": 1}}
    return [{"kind": "TranslationUnitDecl", "inner": [
        {"kind": "RecordDecl", "id": "R1", "completeDefinition": True, "inner": [{"kind": "FieldDecl", "name": "periodValue"}, {"kind": "FieldDecl", "name": "other"}]},
        {"kind": "TypedefDecl", "id": "T1", "inner": [{"kind": "ElaboratedType", "ownedTagDecl": {"id": "R1"}}]},
        {"kind": "VarDecl", "loc": {"file": file, "line": 1}, "inner": [
            {"kind": "InitListExpr", "type": {"typeAliasDeclId": "T1"}, "inner": [
                {"kind": "IntegerLiteral", "range": rng("10000", "10000")},
                {"kind": "IntegerLiteral", "range": rng("1 }", "1")}]}]},
        {"kind": "FunctionDecl", "name": "setup", "loc": {"line": 2}, "inner": [{"kind": "CompoundStmt", "inner": [
            {"kind": "BinaryOperator", "opcode": "=", "range": {"begin": {"offset": off("h->pwmPeriod = 1666"), "line": 2}}, "inner": [
                {"kind": "MemberExpr", "name": "pwmPeriod"},
                {"kind": "IntegerLiteral", "range": rng("1666", "1666")}]},
            {"kind": "CallExpr", "range": {"begin": {"offset": off("DL_setTimeBase"), "line": 2}, "end": {"offset": off(");"), "tokLen": 1}}, "inner": [
                {"kind": "ImplicitCastExpr", "inner": [{"kind": "DeclRefExpr", "referencedDecl": {"name": "DL_setTimeBasePeriodActive"}}]},
                {"kind": "DeclRefExpr", "range": rng("base", "base")},
                {"kind": "MemberExpr", "name": "pwmPeriod", "range": {"begin": {"offset": off("h->pwmPeriod)"), "tokLen": 1}, "end": {"offset": off("h->pwmPeriod)") + 11, "tokLen": 1}}}]}]}]}]}]


class Writers(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.f = Path(self.d.name) / "x.c"
        self.f.write_text(SRC)
        from overwrite_trace import writers_in
        self.rows = writers_in(ast(str(self.f)), r"^(periodValue|pwmPeriod)$|TimeBasePeriod", str(self.f))

    def tearDown(self):
        self.d.cleanup()

    def test_init_assign_and_call_are_all_found(self):
        got = {(r["kind"], r["name"], r["line"]) for r in self.rows}
        self.assertIn(("init", "periodValue", 1), got)
        self.assertIn(("assign", "pwmPeriod", 2), got)
        self.assertIn(("call", "DL_setTimeBasePeriodActive", 2), got)

    def test_init_value_text_and_unmatched_field_skipped(self):
        init = [r for r in self.rows if r["kind"] == "init"]
        self.assertEqual([r["text"] for r in init], ["10000"])

    def test_call_arguments_text(self):
        call = [r for r in self.rows if r["kind"] == "call"][0]
        self.assertEqual(call["text"], "base, h->pwmPeriod")

    def test_byte_offsets_survive_non_ascii_comments(self):
        from overwrite_trace import _text
        src = "// 中文註解\nint x = 1666;\n".encode()
        b = src.index(b"1666")
        node = {"range": {"begin": {"offset": b, "tokLen": 4}, "end": {"offset": b, "tokLen": 4}}}
        self.assertEqual(_text(node, src), "1666")

    def test_different_constants_are_flagged(self):
        from overwrite_trace import flag_values
        self.assertTrue(flag_values([{"value": 10000}, {"value": 1666}, {"value": None}]))
        self.assertFalse(flag_values([{"value": 1666}, {"value": 1666}]))


class Coverage(unittest.TestCase):
    def test_status_names_partial_and_no_match(self):
        from overwrite_trace import status_of
        self.assertEqual(status_of([1], 3, 3), "ok")
        self.assertEqual(status_of([], 3, 3), "no-match")
        self.assertEqual(status_of([1], 2, 3), "partial")
        self.assertEqual(status_of([], 0, 3), "partial")

    def test_store_through_a_pointer_member_is_a_target(self):
        from overwrite_trace import _pointer_member
        node = {"kind": "UnaryOperator", "opcode": "*", "inner": [{"kind": "ImplicitCastExpr", "inner": [{"kind": "MemberExpr", "name": "trig"}]}]}
        self.assertEqual(_pointer_member(node), "trig")
        self.assertIsNone(_pointer_member({"kind": "UnaryOperator", "opcode": "-", "inner": [{"kind": "MemberExpr", "name": "trig"}]}))
        self.assertIsNone(_pointer_member({"kind": "UnaryOperator", "opcode": "*", "inner": [{"kind": "DeclRefExpr"}]}))


SRC2 = ("static const SeqCfg gSeq = { .trigger = TRIG_PWM4_SOCA };\n"
        "static const IntCfg gInt = { .trigger = SOC_NUMBER0 };\n"
        "static const Outer gOut = { .sub = { .trigger = 7 }, .arr = { { .trigger = 1 }, { .trigger = 2 } } };\n")


def ast2(file):
    def at(token, after=""):
        o = SRC2.index(token, SRC2.index(after) if after else 0)
        return {"kind": "IntegerLiteral", "range": {"begin": {"offset": o, "tokLen": len(token), "line": SRC2[:o].count("\n") + 1}, "end": {"offset": o, "tokLen": len(token)}}}
    def rec(rid, names):
        return {"kind": "RecordDecl", "id": rid, "completeDefinition": True, "inner": [{"kind": "FieldDecl", "name": n} for n in names]}
    def td(tid, rid):
        return {"kind": "TypedefDecl", "id": tid, "inner": [{"kind": "ElaboratedType", "ownedTagDecl": {"id": rid}}]}
    def il(qual, tid, inner):
        return {"kind": "InitListExpr", "type": {"qualType": qual, "typeAliasDeclId": tid}, "inner": inner}
    def var(name, qual, tid, inner):
        return {"kind": "VarDecl", "name": name, "type": {"qualType": "const " + qual}, "loc": {"file": file, "line": 1}, "inner": [il(qual, tid, inner)]}
    return [{"kind": "TranslationUnitDecl", "inner": [
        rec("RS", ["trigger"]), td("TS", "RS"), rec("RI", ["trigger"]), td("TI", "RI"),
        rec("RSub", ["trigger"]), td("TSub", "RSub"), rec("RO", ["sub", "arr"]), td("TO", "RO"),
        var("gSeq", "SeqCfg", "TS", [at("TRIG_PWM4_SOCA")]),
        var("gInt", "IntCfg", "TI", [at("SOC_NUMBER0")]),
        var("gOut", "Outer", "TO", [il("Sub", "TSub", [at("7")]),
                                    {"kind": "InitListExpr", "type": {"qualType": "Sub [2]"},
                                     "inner": [il("Sub", "TSub", [at("1", "arr")]), il("Sub", "TSub", [at("2", "arr")])]}]),
    ]}]


class Container(unittest.TestCase):
    """2026-12-02: `.trigger` in an ADC sequencer struct and in an ADC interrupt struct looked identical, and a model cited the wrong line."""
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.f = Path(self.d.name) / "g.c"
        self.f.write_text(SRC2)
        from overwrite_trace import writers_in
        self.rows = writers_in(ast2(str(self.f)), r"trigger", str(self.f))

    def tearDown(self):
        self.d.cleanup()

    def test_same_field_name_in_two_struct_types_is_told_apart(self):
        by_line = {r["line"]: r for r in self.rows if r["line"] in (1, 2)}
        self.assertEqual((by_line[1]["container"], by_line[1]["container_type"]), ("gSeq", "SeqCfg"))
        self.assertEqual((by_line[2]["container"], by_line[2]["container_type"]), ("gInt", "IntCfg"))
        self.assertEqual(by_line[1]["text"], "TRIG_PWM4_SOCA")
        self.assertEqual(by_line[2]["text"], "SOC_NUMBER0")

    def test_core_names_object_and_type_not_file_scope(self):
        from overwrite_trace import _core
        r = [x for x in self.rows if x["line"] == 2][0]
        self.assertEqual(_core(r), "gInt (IntCfg)")
        self.assertNotIn("file scope", _core(r))

    def test_row_without_declaration_context_keeps_the_old_wording(self):
        from overwrite_trace import _core
        self.assertEqual(_core({"function": "", "container": None}), "file scope()")
        self.assertEqual(_core({"function": "setup", "container": None}), "setup()")
        self.assertEqual(_core({"function": "f", "container": "loc", "container_type": "T"}), "f() loc (T)")

    def test_nested_struct_and_array_elements_get_a_path(self):
        paths = sorted(r["container"] for r in self.rows if r["line"] == 3)
        self.assertEqual(paths, ["gOut.arr[0]", "gOut.arr[1]", "gOut.sub"])

    def test_anonymous_struct_type_loses_its_file_path(self):
        from overwrite_trace import _ctype
        self.assertEqual(_ctype("struct (unnamed struct at /a/b.c:10:14)"), "struct <anon>")
        self.assertEqual(_ctype("DL_ADC_IntNConfig"), "DL_ADC_IntNConfig")
        self.assertIsNone(_ctype(None))


@unittest.skipUnless((P / "Debug/makefile").is_file(), "escape32_drv8300 project missing")
class Real(unittest.TestCase):
    def test_period_init_and_runtime_overwrite_both_listed(self):
        p = subprocess.run([sys.executable, str(HERE / "overwrite_trace.py"), str(P), "--build", "Debug", r"^(periodValue|pwmPeriod)$|TimeBasePeriod", "--json"],
                           capture_output=True, text=True, timeout=1500)
        self.assertEqual(p.returncode, 0, p.stderr)
        d = json.loads(p.stdout)
        by = {(Path(r["file"]).name, r["name"]): r for r in d["setters"]}
        self.assertEqual(by[("ti_sdk_dl_config.c", "periodValue")]["value"], 10000)
        self.assertEqual(by[("system_config.c", "pwmPeriod")]["value"], 1666)
        self.assertTrue(any(r["name"] == "DL_MCPWM_setTimeBasePeriodActive" and r["function"] == "HAL_setupPWMs" for r in d["setters"]))
        self.assertTrue(d["overwrite_suspected"])
        self.assertEqual(d["status"], "ok")

    def test_pointer_member_store_found_in_the_real_build(self):
        p = subprocess.run([sys.executable, str(HERE / "overwrite_trace.py"), str(P), "--build", "Debug", "DownCountTriggerSource$", "--json", "--no-eval"],
                           capture_output=True, text=True, timeout=1500)
        d = json.loads(p.stdout)
        self.assertTrue(any(r["name"] == "*pwmDownCountTriggerSource" and r["function"] == "HAL_SetupThreeShuntPWMConfig" for r in d["setters"]), d["setters"])

    def test_pointer_member_store_names_its_register_and_value(self):
        # 2026-12-07 runs 46 and 51: the store and the pointer's `&...->CMPCS` initializer were printed apart and the model
        # wrote "no runtime write to CMPC". The store row must carry the register and the evaluated right-hand value.
        p = subprocess.run([sys.executable, str(HERE / "overwrite_trace.py"), str(P), "--build", "Debug", "DownCountTriggerSource$", "--json"],
                           capture_output=True, text=True, timeout=1500)
        d = json.loads(p.stdout)
        row = next(r for r in d["setters"] if r["name"] == "*pwmDownCountTriggerSource" and r["function"] == "HAL_SetupThreeShuntPWMConfig")
        self.assertIn("-> register CMPCS", row["through"])
        self.assertIn("system_config.c:98", row["through"])
        self.assertRegex(row["through"], r"gateDriverDelay: .*system_config\.c:102 = .* => 50(\.0)?\b")

    def test_adc_trigger_rows_name_their_struct_type(self):
        p = subprocess.run([sys.executable, str(HERE / "overwrite_trace.py"), str(P), "--build", "Debug", "^trigger$", "--json", "--no-eval"],
                           capture_output=True, text=True, timeout=1500)
        d = json.loads(p.stdout)
        rows = [r for r in d["setters"] if Path(r["file"]).name == "ti_sdk_dl_config.c" and "ADC" in (r["container_type"] or "")]
        # The generated file moves when SysConfig regenerates it (2026-12-04: 277 -> 294), so no fixed line numbers: the
        # struct each row belongs to is read from the file itself (last `static const DL_x name = {` above the row).
        gen = Path(rows[0]["file"]).read_text().splitlines() if rows else []
        def owner(line):
            for text in reversed(gen[:line]):
                m = re.match(r"\s*static const (DL_\w+) \w+ = \{", text)
                if m:
                    return m.group(1)
        self.assertEqual({r["line"]: r["container_type"] for r in rows}, {r["line"]: owner(r["line"]) for r in rows})
        kinds = [r["container_type"] for r in rows]
        self.assertGreaterEqual(kinds.count("DL_ADC_IntNConfig"), 1, kinds)
        self.assertGreaterEqual(kinds.count("DL_ADC_SeqNConfig"), 3, kinds)


if __name__ == "__main__":
    unittest.main()
