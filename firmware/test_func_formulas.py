#!/usr/bin/env python3
"""An output's formula must say what the code computes: Pi 2026-11-27 called SVGEN's output a duty from its name. A value that depends on a
branch, a loop or memory changed in between must keep its name: a wrong substitution is worse than none."""
import os, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bit_notes, c_facts, func_formulas  # noqa: E402

CC = Path.home() / "ti/ti_cgt_arm_llvm_4.0.4.LTS/bin/tiarmclang"
AM13 = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"

FIXTURE = """#define TWICE(x, y) ((x) + (y))
extern void touch(void);
void f(int *out, int in, int c, int *p) {
    int a = in + 1;
    int b = a * 2;
    out[0] = b;
    int s = a;
    a = 7;
    out[1] = s + a;
    int br = 1;
    if (c) { br = 2; }
    out[2] = br;
    int acc = 0;
    for (int i = 0; i < c; i++) { acc = acc + i; }
    out[3] = acc;
    int m = *p;
    touch();
    out[4] = m;
    int k = in;
    int mac = TWICE(k, 3);
    out[5] = mac;
    static int st = 5;
    out[6] = st;
    int sw = 0;
    switch (c) { case 1: sw = 1; case 2: out[7] = sw; }
}
"""


@unittest.skipUnless(CC.is_file(), "tiarmclang not present")
class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = Path(tempfile.mkdtemp()); src = d / "f.c"; src.write_text(FIXTURE)
        ast = c_facts._parse_concatenated_json(c_facts.run_ast_dump(str(CC), [], str(src), "f", d))
        fn = next(n for n in ast if n.get("name") == "f")
        outputs, cls.kept, _ = func_formulas.formulas(fn, FIXTURE, c_facts._make_offset_to_line(FIXTURE))
        cls.out = {o["text"].split(" = ")[0]: o["text"].split(" = ", 1)[1] for o in outputs}

    def test_a_chain_of_locals_is_replaced(self):
        self.assertEqual(self.out["out[0]"], "(in + 1) * 2")

    def test_an_earlier_value_is_not_changed_by_a_later_assignment(self):
        self.assertEqual(self.out["out[1]"], "(in + 1) + 7")

    def test_branch_loop_switch_static_and_memory_after_a_call_keep_their_names(self):
        for i, name in ((2, "br"), (3, "acc"), (4, "m"), (6, "st"), (7, "sw")):
            self.assertEqual(self.out[f"out[{i}]"], name)
        self.assertEqual([s["text"] for s in self.kept["br"]], ["1", "2"])
        self.assertIn("if (c)", self.kept["br"][1]["cond"])

    def test_macro_statements_and_aliased_locals_are_read_as_compiled(self):
        out = self.formulas("""#define SET(r, v) do { (r) = (v); } while (0)
struct S { int a; };
void g(int *o, int in) { int x = in; int *p = &x; *p = 2; o[0] = x;
 struct S s = { in }; s.a = 2; o[1] = s.a; int y = in * 2; SET(o[2], y); }""")
        self.assertIn("x = 2", out); self.assertIn("o[0] = x", out); self.assertIn("o[1] = s.a", out); self.assertIn("(o[2]) = (in * 2)", out)

    def test_constant_mask_writes_say_their_bits_and_an_unmasked_value_is_warned(self):
        out = "\n".join(self.formulas("""#define MASK 0x380U
#define W(a) (*(volatile unsigned short *)(a))
void g(volatile unsigned *c, unsigned d) { *c |= 9U; *c &= ~MASK; *c = (*c & ~MASK) | (d << 7);
 unsigned t = *c; t &= ~0x30U; t |= (d & 3U) << 4; *c = t; W(64) = (W(64) & ~0xF0U) | 0x50U; *c = d & 0xFFU; }""", bits=True))
        self.assertIn("sets bits 3, 0 (mask 0x9)", out); self.assertIn("clears bits 9:7 (mask 0x380)", out)
        self.assertIn("ORs in (d << 0x7); other bits keep their old value EXCEPT", out)
        self.assertIn("clears bits 5:4 (mask 0x30), then ORs in ((d & 0x3) << 0x4); other bits keep their old value\n", out + "\n")
        self.assertIn("clears bits 7:4 (mask 0xF0), then ORs in 0x50", out)
        self.assertIn("only bits 7:0 (mask 0xFF) can be 1", out.splitlines()[-1])

    def test_register_access_through_functions_is_recognised_as_the_same_register(self):
        out = "\n".join(self.formulas("""#include <stdint.h>
extern uint16_t HW_RD_REG16_RAW(uint32_t a);
void g(uint32_t base, uint16_t mask) { *(volatile uint16_t *)((uintptr_t)(base + 4U)) = (uint16_t)(HW_RD_REG16_RAW((uint32_t)(base + 4U)) | mask);
 *(volatile uint16_t *)((uintptr_t)(base + 4U)) = (uint16_t)(HW_RD_REG16_RAW(base + 4U) & ~mask);
 *(volatile uint16_t *)((uintptr_t)(base + 4U)) = (HW_RD_REG16_RAW(base + 6U) | mask); }""", bits=True))
        first, clear, other = out.splitlines()
        self.assertIn("sets the bits that are 1 in mask", first); self.assertIn("clears the bits that are 1 in mask", clear)
        self.assertNotIn("=>", other)                          # another register's value: no claim about the old bits

    def test_two_hardware_reads_and_conditional_assignments_are_not_merged(self):
        out = self.formulas("""void g(volatile int *hw, int *o, int c) { int a = *hw; int b = *hw; o[0] = a - b; int x = 1; c && (x = 2); o[1] = x; }""")
        self.assertIn("o[0] = a - *hw", out); self.assertIn("o[1] = x", out)

    def test_widths_come_from_the_compiler_not_from_type_names(self):
        self.assertEqual(bit_notes.sizes(str(CC), [], Path(tempfile.gettempdir()))["INT"], 32)
        node = {"type": {"qualType": "Uint16", "desugaredQualType": "unsigned int"}}
        self.assertEqual(bit_notes.width(node, {"INT": 16}), 16)          # a 16-bit int target: same name, other width
        self.assertIsNone(bit_notes.width(node, {}))
        self.assertEqual(bit_notes.note("&=", "r", ("const", 0xFFF0), None), "")
        self.assertIn("clears bits 3:0", bit_notes.note("&=", "r", ("const", 0xFFF0), 16))

    def formulas(self, code, bits=False):
        d = Path(tempfile.mkdtemp()); src = d / "g.c"; src.write_text(code)
        fn = next(n for n in c_facts._parse_concatenated_json(c_facts.run_ast_dump(str(CC), [], str(src), "g", d)) if n.get("name") == "g")
        outputs = func_formulas.formulas(fn, code, c_facts._make_offset_to_line(code), ks=bit_notes.sizes(str(CC), [], d))[0]
        return [o["text"] + (f"  => {o['bits']}" if bits and o["bits"] else "") for o in outputs]

    def test_a_macro_keeps_its_arguments_and_they_are_replaced(self):
        self.assertEqual(self.out["out[5]"], "((in) + (3))")


@unittest.skipUnless((AM13 / "Debug" / "makefile").is_file(), "AM13 Debug build not present")
class IdcQuestion(unittest.TestCase):
    def run_tool(self, file, *names, tool="func_actions.py"):
        env = {**os.environ, "LEDGER_DIR": tempfile.mkdtemp()}
        r = subprocess.run([sys.executable, str(HERE / tool), str(AM13), "--build", "Debug", file, *names], capture_output=True, text=True, timeout=600, env=env)
        return r, Path(env["LEDGER_DIR"])

    def test_header_function_gives_its_own_lines_and_the_centred_modulation(self):
        r, led = self.run_tool("source/realtimelib/transforms/svgen/include/svgen.h", "SVGEN_runCom")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("line 165  *pVa = ((inValpha * oneOverDcBus_invV) - (0.5f * (vmax_pu + vmin_pu)))", r.stdout)
        self.assertNotIn("======", r.stdout)
        self.assertIn('"func_formulas"', (led / "runs.jsonl").read_text())

    def test_header_function_asked_through_a_c_file_that_includes_it(self):
        r, _ = self.run_tool("solutions/motor_control/common_files/app_lib/source/sensorless_foc_app.c", "HAL_writePWMData")
        self.assertEqual(r.returncode, 0, r.stderr)
        line = next(l for l in r.stdout.splitlines() if "line 319  [" in l)
        self.assertIn("(-pPWMData->Vabc_pu.value[pwmCnt]) > (0.5)", line)      # __fsat expanded, V_pu replaced
        self.assertIn("+ 0.5) * handle->pwmPeriod", line)

    def test_an_unknown_function_is_an_error(self):
        r, _ = self.run_tool("solutions/motor_control/common_files/app_lib/source/sensorless_foc_app.c", "NoSuchFunction", tool="func_formulas.py")
        self.assertEqual(r.returncode, 3)
        self.assertIn("not defined", r.stderr)


if __name__ == "__main__":
    unittest.main()
