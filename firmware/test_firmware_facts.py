"""Acceptance tests for firmware_facts.py (spec_firmware_facts.md). Written by Claude 2026-11-24.

Facts are read from the real files: escape32_boot src/io.c in build Release_TIMER (the softuart case,
tiarmclang) and dab_F28003x in build RELEASE (cl2000, TI legacy)."""
import json
import re
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE / "firmware_facts.py"
BOOT = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_lp-am13e230x")
DAB = Path("/home/andre/workspace_ccstheia/power/dab_F28003x")


def run(*args):
    return subprocess.run([sys.executable, str(TOOL), *map(str, args)], capture_output=True, text=True, timeout=600)


def facts(project, build, *cites):
    proc = run(project, "--build", build, *cites, "--json")
    return proc, (json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else None)


def cite_of(data, cite):
    return next(c for c in data["cites"] if c["cite"] == cite)


DRONE = Path("/home/andre/workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x")


@unittest.skipUnless((DRONE / "Debug/makefile").is_file(), "drone escape32_drv8300 missing")
class HeaderFunction(unittest.TestCase):
    def test_header_range_names_enclosing_inline_function(self):
        # 2026-12-07 run 48: foc.h:380-434 starts inside FOC_runCurrentControllers() (foc.h:369) and printed no function
        # name, so the model invented FOC_runCurrentPI. A header range must name the functions it overlaps, and a
        # macro-only header range must name none.
        cite = "solutions/motor_control/common_files/app_lib/include/foc.h:380-434"
        proc, data = facts(DRONE, "Debug", cite)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        names = [f["name"] for f in cite_of(data, cite)["functions"]]
        self.assertEqual(names, ["FOC_runCurrentControllers", "FOC_runPWMGeneration"])
        cite2 = "solutions/motor_control/common_files/hal/gate_driver_interface/drv8300drge/drv8300drge_interface.h:150-160"
        proc, data = facts(DRONE, "Debug", cite2)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(cite_of(data, cite2)["functions"], [])


@unittest.skipUnless((BOOT / "Release_TIMER/makefile").is_file(), "escape32_boot missing")
class Clang(unittest.TestCase):
    def test_constant_fold_on_reset_command(self):
        # src/main.c:36 assigns the two RESETCMD macros with bitwise OR; preprocessed source confirms 0xE4000000 | 1.
        proc,data=facts(BOOT,"Release_TIMER","src/main.c:36-37")
        self.assertEqual(proc.returncode,0,proc.stderr)
        row=next(r for r in cite_of(data,"src/main.c:36-37")["lines"] if r["line"]==36)
        self.assertEqual([x["value_int"] for x in row["constant_values"]],[0xE4000001])
        text=run(BOOT,"--build","Release_TIMER","src/main.c:36").stdout
        self.assertIn("0xE4000001 (3825205249)",text)
        code_row=next(l for l in text.splitlines() if re.match(r"(\[F\d+\] )?36  yes  ",l))
        self.assertNotIn("=>",code_row)                      # the source row stays source text (run 32: => copied into C blocks)
        self.assertNotIn("0xE4000001",code_row)

    def test_no_fold_for_literal_or_runtime_expression(self):
        # io.c:139 is `if (p) b |= 0x80;`; this literal is already atomic. io.c:128 depends on runtime sr.
        proc,data=facts(BOOT,"Release_TIMER","src/io.c:139","src/io.c:128")
        self.assertEqual(proc.returncode,0,proc.stderr)
        lit=cite_of(data,"src/io.c:139")["lines"][0]
        runtime=cite_of(data,"src/io.c:128")["lines"][0]
        self.assertFalse(lit.get("constant_values"))
        self.assertFalse(runtime.get("constant_values"))
        text=run(BOOT,"--build","Release_TIMER","src/io.c:139").stdout
        self.assertNotIn("value: ",text)

    def test_fold_is_a_numeric_ledger_fact(self):
        with tempfile.TemporaryDirectory(prefix="firmware_facts_fold_") as d:
            proc=subprocess.run([sys.executable,str(TOOL),str(BOOT),"--build","Release_TIMER","src/main.c:36","--json"],
                                capture_output=True,text=True,timeout=600,env=dict(os.environ,LEDGER_DIR=d))
            self.assertEqual(proc.returncode,0,proc.stderr)
            facts=[json.loads(line) for line in (Path(d)/"facts.jsonl").read_text().splitlines()]
            self.assertTrue(any(f["kind"]=="value" and f["value"]==0xE4000001 for f in facts))

    def test_sendbuf_facts(self):
        proc, data = facts(BOOT, "Release_TIMER", "src/io.c:169-178")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(data["build"]["name"], "Release_TIMER")
        self.assertEqual(data["build"]["family"], "clang")
        c = cite_of(data, "src/io.c:169-178")
        self.assertEqual([(f["name"], f["first_line"], f["last_line"]) for f in c["functions"]], [("sendbuf", 158, 185)])
        f = c["functions"][0]
        cond = [x for x in f["conditionals"] if x["line"] == 178]
        self.assertEqual((cond[0]["then_value"], cond[0]["else_value"]), (16, 8))
        if169 = [x for x in f["ifs"] if x["line"] == 169][0]
        self.assertEqual((if169["condition"], if169["else_if_line"]), ("!n++", 170))
        p0 = [a for a in f["assignments"] if a["line"] == 171 and a["var"] == "p"][0]
        self.assertEqual([(s["if_line"], s["arm"]) for s in p0["path"]][:2], [(169, "else"), (170, "then")])
        # items outside the cite are left out
        self.assertFalse([a for a in f["assignments"] if not 169 <= a["line"] <= 178])
        self.assertEqual([r["line"] for r in c["lines"]], list(range(169, 179)))
        # the text form shows the same facts
        text = run(BOOT, "--build", "Release_TIMER", "src/io.c:169-178").stdout
        self.assertIn("sendbuf", text)
        self.assertIn("16", text)
        self.assertIn("!n++", text)

    def test_comments_are_claims_not_code(self):
        # io.c:128 `if (sr & IO_CCU) { // Half-bit time`: a model took the comment as the timer's rate (2026-11-24)
        proc, data = facts(BOOT, "Release_TIMER", "src/io.c:128-133")
        rows = {r["line"]: r for r in cite_of(data, "src/io.c:128-133")["lines"]}
        self.assertEqual(rows[128]["code"], "if (sr & IO_CCU) {")
        self.assertEqual(rows[128]["comment"], "Half-bit time")
        text = run(BOOT, "--build", "Release_TIMER", "src/io.c:128-133").stdout
        self.assertNotIn("Half-bit", text)                    # comments are not shown by default: a model cannot lean on what it never sees
        self.assertNotIn("Claims (comments", text)
        shown = run(BOOT, "--build", "Release_TIMER", "src/io.c:128-133", "--show-comments").stdout
        code_part, claims = shown.split("Claims (comments", 1)
        self.assertNotIn("Half-bit", code_part)
        self.assertIn("128: Half-bit time", claims)

    def test_function_ranges(self):
        proc, data = facts(BOOT, "Release_TIMER", "src/io.c:22-58", "src/io.c:120-160")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual([(f["name"], f["first_line"], f["last_line"]) for f in cite_of(data, "src/io.c:22-58")["functions"]],
                         [("initio", 22, 58)])
        self.assertEqual([f["name"] for f in cite_of(data, "src/io.c:120-160")["functions"]], ["recvbuf", "sendbuf"])

    def test_not_compiled_lines(self):
        # the lines the build does not compile, taken from preprocess.py itself (not hard-coded twice)
        pre = subprocess.run([sys.executable, str(HERE / "preprocess.py"), str(BOOT), "--build", "Release_TIMER", "src/io.c",
                              "--lines", "22-40", "--json"], capture_output=True, text=True, timeout=600)
        off = [r["line"] for r in json.loads(pre.stdout)["lines"] if r["compiled"] is False]
        self.assertTrue(off)
        proc, data = facts(BOOT, "Release_TIMER", "src/io.c:22-40")
        rows = {r["line"]: r for r in cite_of(data, "src/io.c:22-40")["lines"]}
        self.assertEqual(sorted(n for n, r in rows.items() if r["compiled"] is False), off)
        self.assertIn(f"{off[0]}  NO", run(BOOT, "--build", "Release_TIMER", "src/io.c:22-40").stdout)

    def test_header_cite(self):
        # config.h is read through a source of the build that includes it (from the build's .d files):
        # 33 `#define IO_UC4` is in a branch this build drops; 50-51 are the PA27 branch (not taken); 53-54 taken.
        proc, data = facts(BOOT, "Release_TIMER", "mcu/AM13E230X/config.h:32-54")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        c = cite_of(data, "mcu/AM13E230X/config.h:32-54")
        self.assertEqual(c["kind"], "header")
        self.assertTrue(c["via"].endswith(".c"))
        rows = {r["line"]: r for r in c["lines"]}
        self.assertEqual([rows[n]["compiled"] for n in (33, 50, 51, 53, 54)], [False, False, False, True, True])
        self.assertEqual("".join(rows[54]["expanded"].split()), "#defineIO_CC0")
        self.assertIsNone(rows[32]["compiled"])                  # a directive: the output cannot say

    def test_build_selection(self):
        # Release_TIMER is the only build of this project (user 2026-11-27); a stale Debug folder is checked only when one exists
        proc = run(BOOT, "src/io.c:170", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["build"], {**json.loads(proc.stdout)["build"], "name": "Release_TIMER",
                                                             "why": "the only up-to-date build"})
        # a stale build is used when asked for (user 2026-11-24: only an empty build stops); the view says it is stale
        if (BOOT / "Debug/makefile").is_file():
            proc = run(BOOT, "--build", "Debug", "src/io.c:170")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("stale:", proc.stdout.splitlines()[0])
        proc = run(BOOT, "--build", "Release", "src/io.c:170")       # never built
        self.assertEqual(proc.returncode, 3)
        self.assertIn("ASK USER: build Release", proc.stdout + proc.stderr)
        proc = run(BOOT, "--build", "Nope", "src/io.c:170")
        self.assertEqual(proc.returncode, 3)
        self.assertIn("Release_TIMER", proc.stdout + proc.stderr)

    def test_bad_cite_does_not_stop_others(self):
        proc, data = facts(BOOT, "Release_TIMER", "src/io.c:99999", "src/io.c:178")
        self.assertEqual(proc.returncode, 2)
        self.assertTrue(cite_of(data, "src/io.c:99999")["error"])
        self.assertEqual(cite_of(data, "src/io.c:178")["functions"][0]["name"], "sendbuf")


@unittest.skipUnless((DAB / "RELEASE/makefile").is_file(), "dab_F28003x missing")
class TiLegacy(unittest.TestCase):
    def test_asm(self):
        proc, data = facts(DAB, "RELEASE", "device/f28003x_codestartbranch.asm:80-84")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(data["build"]["family"], "ti_legacy")
        c = cite_of(data, "device/f28003x_codestartbranch.asm:80-84")
        rows = {r["line"]: r for r in c["lines"]}
        self.assertTrue(rows[81]["assembled"])
        self.assertEqual(rows[81]["section"], "codestart")
        self.assertFalse(rows[83]["assembled"])
        self.assertIn({"name": "WD_DISABLE", "value": 1, "line": 65}, c["symbols"])

    def test_c_without_ast(self):
        proc, data = facts(DAB, "RELEASE", "dab_hal.c:48-60")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        c = cite_of(data, "dab_hal.c:48-60")
        self.assertEqual([r["line"] for r in c["lines"]], list(range(48, 61)))
        self.assertEqual(c["functions"], [])
        self.assertIn("AST facts not available", c["note"])


class MissingCite(unittest.TestCase):
    """2026-12-02: a guessed path printed `no such file None`; the message must show the path given and the same-name files."""
    def test_error_names_the_given_path_and_lists_same_name_files(self):
        from firmware_facts import cite_facts
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td); (proj / "hal" / "include").mkdir(parents=True); (proj / "hal" / "include" / "hal.h").write_text("x\n")
            out = cite_facts(proj, None, None, None, None, "app_lib/include/hal.h:290-345")
            self.assertIn("no such file app_lib/include/hal.h", out["error"])
            self.assertNotIn("None", out["error"])
            self.assertIn("hal/include/hal.h", out["error"])
            self.assertIn("candidates only", out["error"])
            self.assertEqual(out["lines"], [])
            out = cite_facts(proj, None, None, None, None, "nowhere/missing.h:1-2")
            self.assertEqual(out["error"], "no such file nowhere/missing.h")


class ArraySizes(unittest.TestCase):
    def test_names_declared_with_brackets_are_found_not_the_ones_used(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import firmware_facts as f
        self.assertEqual(f.declared_arrays("static uint16_t a, buf[32], t[3] = {x[0], 1};"), ["buf", "t"])
        for code in ("buf[3] = 1;", "x = table[i];", "int f(int a[]) {", "uint32_t n = 3;"):
            self.assertEqual(f.declared_arrays(code), [], code)


if __name__ == "__main__":
    unittest.main()
