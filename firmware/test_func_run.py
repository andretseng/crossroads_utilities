#!/usr/bin/env python3
"""Tests for c_exec.py and func_run.py using real E63 firmware patterns and C semantics."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import c_exec  # noqa: E402
import func_run  # noqa: E402

CC = shutil.which("clang") or str(
    Path.home() / "ti/ccs2101/ccs/tools/compiler/ti-cgt-armllvm_5.1.1.LTS/bin/tiarmclang"
)
E63 = Path("/home/andre/workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x")


def compile_ast(source: str, name: str):
    p = Path(tempfile.mkdtemp(prefix="test_func_run_")) / "x.c"
    p.write_text(source, encoding="utf-8")
    r = subprocess.run(
        [CC, "-fsyntax-only", "-Xclang", "-ast-dump=json", "-Xclang", f"-ast-dump-filter={name}", str(p)],
        capture_output=True,
        text=True,
        check=True,
    )
    dec = json.JSONDecoder()
    text = r.stdout.strip()
    i = 0
    while i < len(text):
        node, j = dec.raw_decode(text, i)
        if node.get("name") == name and any(c.get("kind") == "CompoundStmt" for c in node.get("inner", [])):
            return node, source.encode("utf-8")
        i = j
        while i < len(text) and text[i].isspace():
            i += 1
    raise LookupError(name)


# E63 hal.h:316-328 single-channel compare calculation (using __fsat, int16_t truncation, minCMPValue clamp)
CMP_VALUE_C = """
typedef short int16_t;
typedef unsigned short uint16_t;
typedef float float32_t;
float32_t __fsat(float32_t x, float32_t hi, float32_t lo);

int16_t cmp_value(float32_t d, uint16_t pwmPeriod, uint16_t minCMPValue) {
    float32_t V_pu = -d;
    float32_t V_sat_pu = __fsat(V_pu, 0.5f, -0.5f);
    float32_t V_sat_dc_pu = V_sat_pu + 0.5f;
    int16_t cmp = (int16_t)(V_sat_dc_pu * pwmPeriod);
    if (cmp < minCMPValue) {
        cmp = minCMPValue;
    }
    if (cmp > (pwmPeriod - minCMPValue)) {
        cmp = pwmPeriod - minCMPValue;
    }
    return cmp;
}
"""

# E63 hal_3sh_foc_interface.h:106 + motor_common.c:372 OV threshold calculation
OV_CHECK_C = """
typedef unsigned short uint16_t;
typedef float float32_t;

uint16_t ov_trip(uint16_t code, float32_t sf, float32_t ov_fault_v) {
    float32_t vdc = (float32_t)code * sf;
    if (vdc > ov_fault_v) {
        return 1;
    }
    return 0;
}
"""

FLOAT32_VS_DOUBLE_C = """
void add_one(float *out_f, double *out_d) {
    float a = 16777216.0f;
    double b = 16777216.0;
    *out_f = a + 1.0f;
    *out_d = b + 1.0;
}
"""

INT16_WRAP_C = """
typedef short int16_t;
typedef unsigned short uint16_t;
void wrap_test(int a, int b, int16_t *s16, uint16_t *u16, int *nat) {
    *s16 = (int16_t)(a + b);
    *u16 = (uint16_t)(a + b);
    *nat = a + b;
}
"""

UNSUPPORTED_CALL_C = """
float external_fn(float x);
float caller(float x) {
    return external_fn(x);
}
"""


class TestCExecAndFuncRun(unittest.TestCase):
    def test_cmp_value_e63_style_fsat_clamp_and_truncation(self):
        fn, src = compile_ast(CMP_VALUE_C, "cmp_value")
        # d = 0.6 -> V_pu = -0.6 -> __fsat = -0.5 -> V_sat_dc_pu = 0 -> clamped to minCMP = 300
        r1 = func_run.run_once(fn, src, {"d": 0.6, "pwmPeriod": 3332, "minCMPValue": 300}, c_exec.DEFAULT_BYTE_SIZES)
        self.assertEqual(r1["outputs"]["return"]["value"], 300)
        self.assertEqual(r1["outputs"]["return"]["type"], "int16")

        # d = -0.6 -> V_pu = 0.6 -> __fsat = 0.5 -> V_sat_dc_pu = 1.0 -> 3332 -> clamped to 3032
        r2 = func_run.run_once(fn, src, {"d": -0.6, "pwmPeriod": 3332, "minCMPValue": 300}, c_exec.DEFAULT_BYTE_SIZES)
        self.assertEqual(r2["outputs"]["return"]["value"], 3032)

        # d = 0.32 -> V_pu = -0.32 -> V_sat_dc_pu = 0.18f -> 0.18f * 3332 = 599.76 -> (int16_t) truncates to 599
        r3 = func_run.run_once(fn, src, {"d": 0.32, "pwmPeriod": 3332, "minCMPValue": 300}, c_exec.DEFAULT_BYTE_SIZES)
        self.assertEqual(r3["outputs"]["return"]["value"], 599)

    def test_ov_threshold_code_sf_110_30332259_over_4096(self):
        fn, src = compile_ast(OV_CHECK_C, "ov_trip")
        sf = 110.30332259 / 4096.0
        prev_row = None
        match_row = None
        for code in range(3895, 3905):
            row = func_run.run_once(
                fn, src, {"code": code, "sf": sf, "ov_fault_v": 105.0}, c_exec.DEFAULT_BYTE_SIZES
            )
            if row["outputs"]["return"]["value"] == 1:
                match_row = row
                break
            prev_row = row
        self.assertIsNotNone(match_row)
        self.assertEqual(prev_row["inputs"]["code"], 3899)
        self.assertEqual(prev_row["outputs"]["return"]["value"], 0)
        self.assertEqual(match_row["inputs"]["code"], 3900)
        self.assertEqual(match_row["outputs"]["return"]["value"], 1)

    def test_float32_vs_double_rounding_difference(self):
        fn, src = compile_ast(FLOAT32_VS_DOUBLE_C, "add_one")
        row = func_run.run_once(fn, src, {}, c_exec.DEFAULT_BYTE_SIZES)
        self.assertEqual(row["outputs"]["*out_f"]["value"], 16777216.0)
        self.assertEqual(row["outputs"]["*out_f"]["type"], "float32")
        self.assertEqual(row["outputs"]["*out_d"]["value"], 16777217.0)
        self.assertEqual(row["outputs"]["*out_d"]["type"], "double")

    def test_16bit_wrap_and_c28x_int_width(self):
        fn, src = compile_ast(INT16_WRAP_C, "wrap_test")
        # 32-bit int target (ARM / host)
        r32 = func_run.run_once(fn, src, {"a": 30000, "b": 10000}, c_exec.DEFAULT_BYTE_SIZES)
        self.assertEqual(r32["outputs"]["*s16"]["value"], -25536)
        self.assertEqual(r32["outputs"]["*u16"]["value"], 40000)
        self.assertEqual(r32["outputs"]["*nat"]["value"], 40000)

        # 16-bit int target (C28x)
        r16 = func_run.run_once(fn, src, {"a": 30000, "b": 10000}, c_exec.DEFAULT_WORD16_SIZES)
        self.assertEqual(r16["outputs"]["*nat"]["value"], -25536)
        self.assertEqual(r16["outputs"]["*nat"]["type"], "int16")

    def test_unsupported_call_raises_not_guessed(self):
        fn, src = compile_ast(UNSUPPORTED_CALL_C, "caller")
        with self.assertRaises(c_exec.Unsupported) as ctx:
            func_run.run_once(fn, src, {"x": 1.0}, c_exec.DEFAULT_BYTE_SIZES)
        self.assertIn("return value of external_fn", str(ctx.exception))

    def test_loops_inc_dec_compound_and_loop_limit(self):
        loop_c = """
        void loop_test(int n, int *pre, int *post, int *wsum, int *dsum) {
            int x = 10;
            *pre = ++x;
            *post = x--;
            int s = 0;
            for (int i = 0; i < n; i++) {
                s += i;
            }
            int j = n;
            int w = 0;
            while (j > 0) {
                w += j;
                --j;
            }
            int k = 0;
            int d = 0;
            do {
                d += 1;
                k++;
            } while (k < n);
            *wsum = s + w;
            *dsum = d;
        }
        """
        fn, src = compile_ast(loop_c, "loop_test")
        row = func_run.run_once(fn, src, {"n": 4}, c_exec.DEFAULT_BYTE_SIZES)
        self.assertEqual(row["outputs"]["*pre"]["value"], 11)
        self.assertEqual(row["outputs"]["*post"]["value"], 11)
        self.assertEqual(row["outputs"]["*wsum"]["value"], 6 + 10)
        self.assertEqual(row["outputs"]["*dsum"]["value"], 4)

        # c_semantics=False (transform_response mode) must still refuse loops and ++/--
        with self.assertRaises(c_exec.Unsupported):
            c_exec.execute(fn, src, {"n": 4}, c_semantics=False)

        # Loop exceeding 10000 iterations must raise Unsupported("loop limit")
        with self.assertRaises(c_exec.Unsupported) as ctx:
            func_run.run_once(fn, src, {"n": 10001}, c_exec.DEFAULT_BYTE_SIZES)
        self.assertEqual(str(ctx.exception), "loop limit")

    def test_recorded_void_calls_in_loop(self):
        call_loop_c = """
        void ext_log(int idx, int val);
        void run_log(int *arr) {
            for (int i = 0; i < 3; i++) {
                ext_log(i, arr[i]);
            }
        }
        """
        fn, src = compile_ast(call_loop_c, "run_log")
        row = func_run.run_once(fn, src, {"arr[0]": 10, "arr[1]": 20, "arr[2]": 30}, c_exec.DEFAULT_BYTE_SIZES)
        self.assertEqual(
            row["calls"],
            ["call ext_log(0, 10)", "call ext_log(1, 20)", "call ext_log(2, 30)"],
        )

    def test_missing_inputs_lists_all_missing_never_defaults(self):
        fn, src = compile_ast(CMP_VALUE_C, "cmp_value")
        with self.assertRaises(c_exec.MissingInputs) as ctx:
            func_run.run_once(fn, src, {}, c_exec.DEFAULT_BYTE_SIZES)
        self.assertEqual(set(ctx.exception.missing), {"d", "pwmPeriod", "minCMPValue"})

    @unittest.skipUnless((E63 / "Debug/makefile").is_file(), "E63 Debug build missing")
    def test_e63_update_global_variables_refuses_return_value(self):
        proc = subprocess.run(
            [
                sys.executable,
                str(HERE / "func_run.py"),
                str(E63),
                "--build",
                "Debug",
                "solutions/motor_control/common_files/app_lib/source/motor_common.c",
                "updateGlobalVariables",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 3)
        self.assertIn("unsupported: return value of EST_getState", proc.stderr)

    @unittest.skipUnless((E63 / "Debug/makefile").is_file(), "E63 Debug build missing")
    def test_e63_hal_write_pwm_data_missing_and_recorded_calls(self):
        hal_h = "solutions/motor_control/common_files/hal/controller_interface/include/hal.h"
        # 1. Missing inputs lists indexed array elements
        proc_miss = subprocess.run(
            [sys.executable, str(HERE / "func_run.py"), str(E63), "--build", "Debug", hal_h, "HAL_writePWMData"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc_miss.returncode, 2)
        for expected in (
            "pPWMData->Vabc_pu.value[0]",
            "pPWMData->Vabc_pu.value[1]",
            "pPWMData->Vabc_pu.value[2]",
            "handle->pwmPeriod",
            "pPWMData->minCMPValue",
            "handle->pwmHandle",
        ):
            self.assertIn(expected, proc_miss.stderr)

        # 2. Read pwmPeriod and minCMPValue from c_eval.py on the build
        ceval_tbprd = subprocess.run(
            [
                sys.executable,
                str(HERE / "c_eval.py"),
                str(E63),
                "--build",
                "Debug",
                "--include",
                "system_config/user_motor.h",
                "USER_M1_PWM_TBPRD_NUM",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        )
        pwm_period = json.loads(ceval_tbprd.stdout)["results"][0]["value"]

        min_cmp_expr = (
            "(unsigned short)(SYS_M1_PWM_DEADTIME_uS * USER_SYSTEM_FREQ_MHz) + "
            "(unsigned short)(SYS_M1_ADC_NOISE_WIN_uS * USER_SYSTEM_FREQ_MHz) + "
            "(unsigned short)(SYS_M1_ADC_SAMPTIME_uS * USER_SYSTEM_FREQ_MHz)"
        )
        ceval_mincmp = subprocess.run(
            [
                sys.executable,
                str(HERE / "c_eval.py"),
                str(E63),
                "--build",
                "Debug",
                "--source",
                "system_config/mtr1_init.c",
                "--include",
                "system_config/mtr1_init.h",
                "--include",
                "system_config/user_motor.h",
                "--include",
                "system_config/system_config.h",
                min_cmp_expr,
                "--json",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        )
        min_cmp = json.loads(ceval_mincmp.stdout)["results"][0]["value"]

        # 3. Run HAL_writePWMData with Vabc_pu.value = 0.6, -0.6, 0.32
        proc_run = subprocess.run(
            [
                sys.executable,
                str(HERE / "func_run.py"),
                str(E63),
                "--build",
                "Debug",
                hal_h,
                "HAL_writePWMData",
                "--set",
                "pPWMData->Vabc_pu.value[0]=0.6",
                "--set",
                "pPWMData->Vabc_pu.value[1]=-0.6",
                "--set",
                "pPWMData->Vabc_pu.value[2]=0.32",
                "--set",
                f"handle->pwmPeriod={pwm_period}",
                "--set",
                f"pPWMData->minCMPValue={min_cmp}",
                "--set",
                "handle->pwmHandle=0",
                "--json",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc_run.returncode, 0, proc_run.stderr)
        row = json.loads(proc_run.stdout)["rows"][0]
        # 0.6 -> -0.5 -> 0 -> clamped to min_cmp (300)
        # -0.6 -> 0.5 -> 1666 -> clamped to 1666 - 300 = 1366
        # 0.32 -> -0.32 + 0.5 = 0.18f -> (int16_t)(0.18f * 1666) = 299 -> clamped to min_cmp (300)
        self.assertEqual(
            row["calls"],
            [
                f"call DL_MCPWM_setCounterCompareShadowValue(0, 0, {min_cmp})",
                f"call DL_MCPWM_setCounterCompareShadowValue(0, 1, {min_cmp})",
                f"call DL_MCPWM_setCounterCompareShadowValue(0, 2, {pwm_period - min_cmp})",
                f"call DL_MCPWM_setCounterCompareShadowValue(0, 3, {pwm_period - min_cmp})",
                f"call DL_MCPWM_setCounterCompareShadowValue(0, 4, {min_cmp})",
                f"call DL_MCPWM_setCounterCompareShadowValue(0, 5, {min_cmp})",
            ],
        )

    @unittest.skipUnless((E63 / "Debug/makefile").is_file(), "E63 Debug build missing")
    def test_e63_monitor_over_voltage_sweep_find_and_missing(self):
        # Missing inputs -> exit 2 listing missing inputs
        proc_miss = subprocess.run(
            [
                sys.executable,
                str(HERE / "func_run.py"),
                str(E63),
                "--build",
                "Debug",
                "solutions/motor_control/common_files/app_lib/source/motor_common.c",
                "monitorOverVoltage",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc_miss.returncode, 2)
        self.assertIn("missing inputs", proc_miss.stderr)

        # Sweep VdcBus_V across 105 V fault threshold
        proc_find = subprocess.run(
            [
                sys.executable,
                str(HERE / "func_run.py"),
                str(E63),
                "--build",
                "Debug",
                "solutions/motor_control/common_files/app_lib/source/motor_common.c",
                "monitorOverVoltage",
                "--set",
                "objSets->overVoltageFault_V=105.0",
                "--set",
                "objSets->overVoltageNorm_V=100.0",
                "--set",
                "obj->statusVars.overVoltageTimeCnt=10",
                "--set",
                "objSets->voltageFaultTimeSet=5",
                "--sweep",
                "obj->halInterface->halFOCDataHandle->adcData.VdcBus_V=104.5:105.5:0.5",
                "--find",
                "obj->outVars.faultMtrNow.bit.overVoltage == 1",
                "--json",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc_find.returncode, 0, proc_find.stderr)
        data = json.loads(proc_find.stdout)
        self.assertEqual(data["match"]["inputs"]["obj->halInterface->halFOCDataHandle->adcData.VdcBus_V"], 105.5)
        self.assertEqual(data["match"]["outputs"]["obj->outVars.faultMtrNow.bit.overVoltage"]["value"], 1)


if __name__ == "__main__":
    unittest.main()
