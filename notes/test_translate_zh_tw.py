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

    def test_bare_identifiers_and_quoted_excerpts_are_kept(self):
        src = 'Idc_A sums d_k times the current; MCPWM4 and offsetCalib run. The tool says "a product of lengths is >= 0".'
        masked, originals = translate_zh_tw.protect(src)
        for token in ("Idc_A", "d_k", "MCPWM4", "offsetCalib", '"a product of lengths is >= 0"'):
            self.assertIn(token, originals)
        self.assertIn("sums", masked)          # ordinary English still goes to the translator

    def test_chunks_split_at_blank_lines_and_keep_everything(self):
        text = "\n\n".join(f"para {i} " + "x" * 900 for i in range(8))
        parts = translate_zh_tw.chunks(text, 3000)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= 3000 for p in parts))
        self.assertEqual("".join(parts), text)

    def test_long_answer_is_sent_in_chunks_with_global_placeholders(self):
        sent = []
        def fake(piece, **kw):
            sent.append(piece); return piece.replace("word", "字")
        orig = translate_zh_tw.call_translator
        translate_zh_tw.call_translator = fake
        try:
            src = "\n\n".join(f"word `code_{i}` word " + "y" * 1500 for i in range(4))
            out = translate_zh_tw.translate_text(src)
        finally:
            translate_zh_tw.call_translator = orig
        self.assertGreater(len(sent), 1)
        for i in range(4):
            self.assertIn(f"`code_{i}`", out)
        self.assertEqual(translate_zh_tw.check(src, out), [])

    def test_check_reports_a_lost_number_a_changed_code_span_and_a_lost_tag(self):
        en = "## Stage\nP = 1666 counts, `minCMPValue = 300`, [inferenced] from the rule.\n"
        zh = "## 階段\nP = 1667 計數，`minCMPValue = 301`，由規則推得。\n"
        probs = translate_zh_tw.check(en, zh)
        self.assertTrue(any("number lost (1x): 1666" in p for p in probs))
        self.assertTrue(any("inline code lost" in p for p in probs))
        self.assertTrue(any("[inferenced] tag lost" in p for p in probs))
        self.assertEqual(translate_zh_tw.check(en, en.replace("Stage", "階段").replace("counts", "計數")), [])
        # run 44 A/B: "0…4095." vs "0…4095。" is the same number; a tag translated away is counted per occurrence
        self.assertEqual(translate_zh_tw.check("Raw 0…4095. Next.", "Raw 值 0…4095。下一個。"), [])
        probs = translate_zh_tw.check("[inferenced] a. [inferenced] b.", "[推論] a。[推論] b。")
        self.assertIn("[inferenced] tag lost (2x): [inferenced]", probs)


    def test_dropped_opening_sentence_falls_back_to_paragraphs(self):
        """soft UART answer 2026-12-03: the model deleted "Below is the unified report ..." with its placeholders; paragraphs are then sent one by one."""
        en = "Below is the report from `Release_TIMER` and `io.c`.\n\n# Stage 1\n\nThe pin is `PA26`.\n"
        def fake(text, endpoint, model, extra_terms=None, timeout=120):
            if text.lstrip().startswith("Below") and "Stage" in text:
                return text[text.index("# Stage"):]            # whole chunk: the opening sentence dropped
            if text.lstrip().startswith("Below"):
                return "以下是報告：" + " ".join(re.findall(r"\[\[KEEP_\d+\]\]", text))
            return text.replace("The pin is", "接腳是")
        import re
        real = translate_zh_tw.call_translator
        translate_zh_tw.call_translator = fake
        try:
            zh = translate_zh_tw.translate_text(en)
        finally:
            translate_zh_tw.call_translator = real
        self.assertIn("`Release_TIMER`", zh); self.assertIn("`io.c`", zh); self.assertIn("接腳是 `PA26`", zh)
        self.assertEqual(translate_zh_tw.check(en, zh), [])

    def test_check_curly_quoted_excerpt_translated_is_reported(self):
        """soft UART 2026-12-03: a TRM excerpt in curly quotes was translated and --check said nothing."""
        en = 'CCACTUPD=0: \u201c0h = Value written to the CCACT register has immediate effect\u201d (p.2321).'
        zh = 'CCACTUPD=0\uff1a\u201c0h = \u5beb\u5165 CCACT \u66ab\u5b58\u5668\u7684\u503c\u7acb\u5373\u751f\u6548\u201d\uff08\u7b2c 2321 \u9801\uff09\u3002'
        probs = translate_zh_tw.check(en, zh)
        self.assertTrue(any(p.startswith("quoted excerpt lost") and "immediate effect" in p for p in probs), probs)
        self.assertFalse(any("2321" in p for p in probs), probs)          # p.N -> 第 N 頁 is the same page number

    def test_check_ignores_quotes_inside_inline_code(self):
        en = 'mode `2` = `MCPWM4_2A` (`ioDir: "O"`), mode `3` = `TIMG4_0_CCP0` (`ioDir` empty), and "a long verbatim datasheet excerpt" here.'
        zh = '\u6a21\u5f0f `2` = `MCPWM4_2A`\uff08`ioDir: "O"`\uff09\uff0c\u6a21\u5f0f `3` = `TIMG4_0_CCP0`\uff08`ioDir` \u70ba\u7a7a\uff09\uff0c"a long verbatim datasheet excerpt"\u3002'
        self.assertEqual(translate_zh_tw.check(en, zh), [])

    def test_curly_quoted_excerpt_is_masked(self):
        masked, originals = translate_zh_tw.protect('TRM: \u201cCCP Output Action on Load sets the pin\u201d.')
        self.assertIn("\u201cCCP Output Action on Load sets the pin\u201d", originals)

if __name__ == "__main__":
    unittest.main()
