import json, subprocess, sys, tempfile, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
P = Path.home() / "workspace_ccstheia/drone/escape32_boot_lp-am13e230x"


class SymbolUses(unittest.TestCase):
    def test_header_location_is_kept_when_clang_omits_file(self):
        from symbol_uses import uses_in
        with tempfile.TemporaryDirectory() as d:
            header = Path(d) / "application.h"
            source = Path(d) / "main.c"
            header.write_text("void tick(void) { updateGlobalVariables(); }\n")
            source.write_text('#include "application.h"\n')
            ast = [{"kind": "TranslationUnitDecl", "inner": [
                    {"kind": "VarDecl", "loc": {"file": str(header)}},
                    {"kind": "FunctionDecl", "name": "tick", "loc": {"line": 1},
                     "inner": [{"kind": "CompoundStmt", "inner": [
                        {"kind": "DeclRefExpr", "referencedDecl": {"name": "updateGlobalVariables"},
                         "range": {"begin": {"offset": header.read_text().index("updateGlobalVariables")}}}
                    ]}]}]}]
            self.assertEqual(uses_in(ast, {"updateGlobalVariables"}, str(source)),
                             [("updateGlobalVariables", "tick", str(header), 1)])

    def test_struct_member_expr_is_found(self):
        from symbol_uses import uses_in
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "main.c"
            source.write_text("void f(void) { obj->pwmVabc_pu = 0; }\n")
            ast = [{"kind": "TranslationUnitDecl", "inner": [
                    {"kind": "FunctionDecl", "name": "f", "loc": {"file": str(source), "line": 1},
                     "inner": [{"kind": "CompoundStmt", "inner": [
                        {"kind": "MemberExpr", "name": "pwmVabc_pu",
                         "range": {"begin": {"file": str(source), "line": 1}}}
                    ]}]}]}]
            self.assertEqual(uses_in(ast, {"pwmVabc_pu"}, str(source)),
                             [("pwmVabc_pu", "f", str(source), 1)])

    def test_struct_initializer_field_is_a_use(self):
        # 2026-12-04 task 8: `.gdVolSF = DRV8300_VOLTAGE_SF` (file-scope designated initializer) was not found, so the scale
        # factor's origin looked unwritten. clang's semantic InitListExpr is positional: fields come from the RecordDecl via the typedef.
        from symbol_uses import uses_in
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "gd.c"
            source.write_text("x\n")
            rec = {"kind": "RecordDecl", "id": "0xR", "name": "_GD_", "tagUsed": "struct", "completeDefinition": True,
                   "inner": [{"kind": "FieldDecl", "name": "gdCurrentSF"}, {"kind": "FieldDecl", "name": "gdVolSF"}, {"kind": "FieldDecl", "name": "gdSpare"}]}
            td = {"kind": "TypedefDecl", "id": "0xT", "name": "GD_Obj", "inner": [{"kind": "ElaboratedType", "inner": [{"kind": "RecordType", "decl": {"id": "0xR"}}]}]}
            var = {"kind": "VarDecl", "name": "gd", "loc": {"file": str(source), "line": 1}, "inner": [
                {"kind": "InitListExpr", "type": {"qualType": "GD_Obj", "desugaredQualType": "struct _GD_", "typeAliasDeclId": "0xT"}, "inner": [
                    {"kind": "FloatingLiteral", "range": {"begin": {"file": str(source), "line": 4}}},
                    {"kind": "ParenExpr", "range": {"begin": {"spellingLoc": {"line": 70}, "expansionLoc": {"file": str(source), "line": 5}}}},
                    {"kind": "ImplicitValueInitExpr"}]}]}
            ast = [{"kind": "TranslationUnitDecl", "inner": [rec, td, var]}]
            self.assertEqual(uses_in(ast, {"gdVolSF"}, str(source)), [("gdVolSF", None, str(source), 5)])
            self.assertEqual(uses_in(ast, {"gdSpare"}, str(source)), [])     # omitted field: not written by the initializer

    def test_linker_symbols_of_the_boot_project(self):
        # boot memory map 2026-11-25: where does the code use the linker symbols (found by the compiler, not by text search)
        if not (P / "Release_TIMER").is_dir():
            self.skipTest("boot project missing")
        p = subprocess.run([sys.executable, str(HERE / "symbol_uses.py"), str(P), "--build", "Release_TIMER", "_rom_end", "_ram_end", "__StackTop", "NO_SUCH_SYMBOL", "--json"], capture_output=True, text=True, timeout=600)
        self.assertEqual(p.returncode, 0, p.stderr)
        o = json.loads(p.stdout)
        lines = {(u["symbol"], Path(u["file"]).name, u["line"]) for u in o["uses"]}
        self.assertIn(("_ram_end", "main.c", 92), lines)              # char *buf = _ram_end;
        self.assertIn(("_rom_end", "main.c", 141), lines)             # const uint32_t *vec = (const uint32_t *)_rom_end;
        self.assertIn(("__StackTop", "startup_boot.c", 28), lines)    # the initial stack pointer in the vector table (a use the object files do not show as code)
        self.assertEqual(o["no_compiled_c_use"], ["NO_SUCH_SYMBOL"])



E63 = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"


@unittest.skipUnless((E63 / "Debug").is_dir(), "e63 Debug build missing")
class ZeroHitScope(unittest.TestCase):
    """2026-12-04 e63 pinmux run: 0 C references to the EN/FLT pad's macro was read as 'pad unused'; the pad feeds the trip zone through X-BAR."""
    def test_zero_hits_point_to_the_hardware_route(self):
        r = subprocess.run([sys.executable, str(HERE / "symbol_uses.py"), str(E63), "--build", "Debug", "MTR1_FOC_CTRL_PWR_STAGE_FAULT_PIN"],
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no compiled C code of this build", r.stdout)
        self.assertIn("hardware routing that no C code names", r.stdout)
        self.assertIn("pin_facts.py PROJECT --build B", r.stdout)

if __name__ == "__main__":
    unittest.main()
