#!/usr/bin/env python3
"""Unit tests for translate_zh_tw.py (offline protection, restoration, placeholder check, and ZH-TW normalization)."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import translate_zh_tw


class TranslateZhTwTest(unittest.TestCase):
    def test_protect_and_restore_preserves_code_math_fact_ids_and_paths(self):
        src = (
            "This sensorless 3-shunt ESC uses MACRO_NAME and `pwmVabc_pu` in motor_common.c:986 [F18].\n"
            "Formula: $Idc_A = da \\cdot ia$, and ISR updates `offset_I_ad`.\n"
        )
        masked, originals = translate_zh_tw.protect(src, extra_terms=["ESC"])
        for token in ("`pwmVabc_pu`", "motor_common.c:986", "[F18]", "$Idc_A = da \\cdot ia$", "`offset_I_ad`"):
            self.assertNotIn(token, masked)
        self.assertIn("sensorless", masked)
        self.assertEqual(translate_zh_tw.restore(masked, originals), src)

    def test_missing_placeholders_detects_dropped_token(self):
        masked = "The [[KEEP_0]] runs in [[KEEP_1]]."
        self.assertEqual(translate_zh_tw.missing_placeholders(masked, "[[KEEP_0]] 在 [[KEEP_1]] 執行。"), [])
        self.assertEqual(translate_zh_tw.missing_placeholders(masked, "[[KEEP_0]] 在執行。"), ["[[KEEP_1]]"])

    def test_normalize_zh_tw_fixes_simplified_slips_outside_code(self):
        text = "这软件在定时器中断里运行，`软件` 和 ```代码\n软件\n``` 保持不变。"
        out = translate_zh_tw.normalize_zh_tw(text)
        self.assertIn("這軟體在計時器中斷裡執行", out)
        self.assertIn("`软件`", out)
        self.assertIn("```代码\n软件\n```", out)
        self.assertIn("保持不變", out)


if __name__ == "__main__":
    unittest.main()
