#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""translate_zh_tw.py — Mechanical English-to-ZH-TW translator that preserves code, math, identifiers, and technical terminology.

Usage:
  python3 translate_zh_tw.py INPUT.md [--out OUTPUT.md] [--keep TERM1,TERM2] [--model MODEL] [--dry-run]
  python3 translate_zh_tw.py --check EN.md ZH.md     # deterministic: numbers, code, quotes, tags kept? exit 3 if not

The answer is sent in chunks (split at blank lines), so a long report does not hit the timeout or the output limit.
Quoted tool/datasheet excerpts ("...") stay in English: they are evidence, compared word for word.

Standard library only. Reads API key from /home/andre/.config/omlx/key (or OMLX_API_KEY env).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import tw_wording  # noqa: E402

DEFAULT_ENDPOINT = os.environ.get("OMLX_BASE_URL", "http://dreammaker.tail1f5a73.ts.net:8000/v1")
# the model already loaded for the run (dreammaker runs one model at a time; a second model would evict it)
DEFAULT_MODEL = os.environ.get("TRANSLATE_MODEL", "Qwen3.8-Flash-Next-oQ4e-mtp")
CHUNK_CHARS = 3000
DEFAULT_KEY_PATH = Path.home() / ".config/omlx/key"

# Acronyms, peripheral/protocol names, and inline tags kept verbatim in English.
# Acronyms masked for the translator. Engineering terms (duty, offset, clamp, dead time ...) stay English through the prompt rule 2 (user 2026-12-03).
KEEP_TERMS = (
    "ISR", "PWM", "ADC", "DMA", "FOC", "SVM", "SVGEN", "MCPWM", "ePWM",
    "SysConfig", "GPIO", "UART", "SPI", "I2C", "CAN", "MCAN", "LSB", "MSB",
    "IIR", "KCL", "RAM", "ROM", "DC-link", "DC-bus", "[inferenced]",
)

# Common Simplified-Chinese slips -> Traditional Chinese (Taiwan).
SIMP_TO_TW = [
    ("传感器", "感測器"), ("寄存器", "暫存器"), ("定时器", "計時器"),
    ("采样", "取樣"), ("捕获", "擷取"), ("超时", "逾時"),
    ("字节", "位元組"), ("比特", "位元"), ("线程", "執行緒"),
    ("队列", "佇列"), ("堆栈", "堆疊"), ("优化", "最佳化"),
    ("源代码", "原始碼"), ("代码", "程式碼"), ("软件", "軟體"),
    ("硬件", "硬體"), ("内存", "記憶體"), ("数据", "資料"),
    ("信号", "訊號"), ("默认", "預設"), ("调用", "呼叫"),
    ("运行", "執行"), ("指针", "指標"), ("变量", "變數"),
    ("模块", "模組"), ("接口", "介面"), ("端口", "連接埠"),
    ("服务器", "伺服器"), ("设置", "設定"), ("支持", "支援"),
    ("校准", "校準"), ("饱和", "飽和"), ("异步", "非同步"),
    ("中断", "中斷"), ("配置", "組態"), ("电平", "電位"),
    ("占空比", "佔空比"), ("字段", "欄位"), ("这里", "這裡"),
    ("那里", "那裡"), ("公式里", "公式裡"), ("程式里", "程式裡"),
    ("中斷里", "中斷裡"), ("路徑里", "路徑裡"), ("迴圈里", "迴圈裡"),
    ("函式里", "函式裡"), ("不变", "不變"),
    ("个", "個"), ("写", "寫"), ("读", "讀"), ("说", "說"),
    ("为", "為"), ("这", "這"), ("与", "與"), ("对", "對"),
    ("从", "從"), ("将", "將"), ("并", "並"), ("仅", "僅"),
    ("当", "當"), ("若", "若"), ("则", "則"), ("于", "於"),
]


def build_keep_pattern() -> re.Pattern[str]:
    """Compile a regex matching code blocks, inline code, math, fact IDs, file:line, and URLs."""
    parts = [
        r"```[\s\S]*?```",                                      # fenced code blocks
        r"`[^`\n]+`",                                           # inline code
        r"\$\$[\s\S]*?\$\$",                                    # display math
        r"\$[^$\n]+\$",                                         # inline math
        r"\[F\d+\]",                                            # fact IDs
        r"[\w./-]+\.(?:c|h|cc|cpp|hpp|syscfg|md|py):\d+(?:-\d+)?",  # file:line
        r"https?://\S+",                                        # URLs
        r'"[^"\n]{12,}"|\u201c[^\u201d\n]{12,}\u201d',            # quoted tool/datasheet excerpts, straight or curly quotes (evidence, kept verbatim)
        r"\b[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]*[A-Za-z0-9]\b",  # bare identifiers: snake_case, Idc_A, d_k
        r"\b[a-z]+[A-Z][A-Za-z0-9]*\b",                         # camelCase
        r"\b[A-Z][A-Z0-9]*[0-9][A-Z0-9]*\b",                    # ALLCAPS with digits: MCPWM4, ADCIN5
    ]
    return re.compile("|".join(parts))


def protect(text: str, extra_terms: list[str] | None = None) -> tuple[str, list[str]]:
    """Replace code, math, fact IDs, file:line, and URLs with [[KEEP_N]] placeholders."""
    pattern = build_keep_pattern()
    originals: list[str] = []

    def _sub(m: re.Match[str]) -> str:
        idx = len(originals)
        originals.append(m.group(0))
        return f"[[KEEP_{idx}]]"

    return pattern.sub(_sub, text), originals


def restore(text: str, originals: list[str]) -> str:
    """Restore [[KEEP_N]] placeholders back to their original strings."""
    def _sub(m: re.Match[str]) -> str:
        idx = int(m.group(1))
        return originals[idx] if 0 <= idx < len(originals) else m.group(0)

    return re.sub(r"\[\[KEEP_(\d+)\]\]", _sub, text)


def normalize_zh_tw(text: str) -> str:
    """Apply tw_wording and Simplified-to-Traditional fixes outside code blocks."""
    out = []
    for part in re.split(r"(```[\s\S]*?```|`[^`\n]+`)", text):
        if not part.startswith("`"):
            for src, dst in SIMP_TO_TW:
                part = part.replace(src, dst)
            part = tw_wording.convert(part)
        out.append(part)
    return "".join(out)


def chunks(masked: str, limit: int = CHUNK_CHARS) -> list[str]:
    """Split at blank lines into pieces of at most about `limit` characters (a longer paragraph stays whole)."""
    out, cur = [], ""
    for para in re.split(r"(?<=\n\n)", masked):
        if cur and len(cur) + len(para) > limit:
            out.append(cur); cur = ""
        cur += para
    if cur:
        out.append(cur)
    return out


def missing_placeholders(masked: str, translated: str) -> list[str]:
    """Return any [[KEEP_N]] tokens present in masked that are missing from translated."""
    expected = set(re.findall(r"\[\[KEEP_\d+\]\]", masked))
    actual = set(re.findall(r"\[\[KEEP_\d+\]\]", translated))
    return sorted(expected - actual)


def _load_api_key() -> str:
    if os.environ.get("OMLX_API_KEY"):
        return os.environ["OMLX_API_KEY"].strip()
    if DEFAULT_KEY_PATH.is_file():
        return DEFAULT_KEY_PATH.read_text(encoding="utf-8").strip()
    return ""


def call_translator(masked_text: str, endpoint: str, model: str, extra_terms: list[str] | None = None, timeout: int = 120) -> str:
    """Call OpenAI-compatible chat completions endpoint to translate masked English prose to ZH-TW."""
    api_key = _load_api_key()
    url = endpoint.rstrip("/") + "/chat/completions"
    keep_list = ", ".join(sorted(set(KEEP_TERMS) | set(extra_terms or [])))
    system_prompt = (
        "You are a technical English-to-Traditional-Chinese (Taiwan, zh-TW) translator for embedded firmware reports.\n"
        "Rules:\n"
        "1. Translate the English prose and Markdown headings (e.g. Abstract -> 摘要, Detailed Analysis -> 詳細分析, Cautions & Open Items -> 注意事項與待確認項目) into clear, natural Traditional Chinese (Taiwan).\n"
        "2. Keep engineering terminology in English inside the Chinese sentence (for example duty, offset, clamp, dead time, compare value, counter, trigger, shadow register, sample window, gain, scale factor, common mode, bus current, phase current, back-EMF, Plant, Phase Margin, firmware build); translate the connecting prose, explanations and headings into natural Taiwan Chinese.\n"
        "3. Keep EVERY [[KEEP_N]] placeholder EXACTLY as written (do not translate, drop, or renumber).\n"
        f"4. Keep ONLY these acronyms/tags and C/macro identifiers (ALL_CAPS, snake_case, camelCase) verbatim in English: {keep_list}.\n"
        "5. Do NOT add, omit, or alter any numbers, formulas, file paths, or technical claims.\n"
        "6. Use Traditional Chinese (Taiwan) only; never output Simplified Chinese.\n"
        "7. Output ONLY the translated markdown, with no extra commentary."
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": masked_text},
        ],
        "temperature": 0.1,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]


def _translate_piece(piece: str, endpoint: str, model: str, extra_terms) -> str | None:
    """The translation of one piece, or None when the model dropped a placeholder in both of two attempts."""
    for _ in (1, 2):
        out = call_translator(piece, endpoint=endpoint, model=model, extra_terms=extra_terms, timeout=600)
        if not missing_placeholders(piece, out):
            return out
    return None


def translate_text(
    text: str,
    extra_terms: list[str] | None = None,
    endpoint: str = DEFAULT_ENDPOINT,
    model: str = DEFAULT_MODEL,
    dry_run: bool = False,
) -> str:
    """Translate English markdown to ZH-TW while preserving code, math, identifiers, and technical terms."""
    masked, originals = protect(text, extra_terms=extra_terms)
    if dry_run:
        return normalize_zh_tw(restore(masked, originals))
    parts = []
    for i, piece in enumerate(chunks(masked)):
        if not re.sub(r"\[\[KEEP_\d+\]\]|\W", "", piece):      # nothing to translate (code, math, tables of identifiers)
            parts.append(piece); continue
        out = _translate_piece(piece, endpoint, model, extra_terms)
        if out is None:
            # the model dropped placeholders twice (soft UART answer 2026-12-03: it deleted the opening sentence "Below is the unified report ..."
            # as chat): translate the chunk one paragraph at a time; a paragraph that still loses a placeholder stays in English (evidence is never lost)
            paras = re.split(r"(\n\s*\n)", piece)
            out_paras = []
            for para in paras:
                if not para.strip() or not re.sub(r"\[\[KEEP_\d+\]\]|\W", "", para):
                    out_paras.append(para); continue
                tr = _translate_piece(para, endpoint, model, extra_terms)
                if tr is None:
                    print(f"translate_zh_tw: chunk {i + 1}: a paragraph kept in English (placeholders dropped twice): {para.strip()[:80]!r}", file=sys.stderr)
                    out_paras.append(para)
                else:
                    out_paras.append(tr.strip("\n"))
            out = "".join(out_paras)
        parts.append(out.rstrip("\n") + piece[len(piece.rstrip("\n")):])   # keep the blank lines between chunks
    return normalize_zh_tw(restore("".join(parts), originals))


def check(en: str, zh: str) -> list[str]:
    """What the translation changed that it must not: numbers, code blocks, inline code, quoted excerpts, [inferenced] tags,
    heading count. Deterministic; an empty list means nothing was lost or added."""
    from collections import Counter
    problems = []
    def bag(rx, t):
        return Counter(re.findall(rx, t))
    strip = lambda t: re.sub(r"```[\s\S]*?```|`[^`\n]+`", " ", t)
    # a quoted excerpt is compared by its words only: the quote marks may change (" -> \u201c\u201d), the words may not; quotes inside code are code
    quoted = r'"([^"\n]{12,})"|\u201c([^\u201d\n]{12,})\u201d'
    for label, rx, prep in (("code block", r"```[\s\S]*?```", None), ("inline code", r"`[^`\n]+`", None), ("quoted excerpt", quoted, strip),
                            ("[inferenced] tag", r"\[inferenced\]", None)):
        a, b = (bag(rx, prep(en)), bag(rx, prep(zh))) if prep else (bag(rx, en), bag(rx, zh))
        if label == "quoted excerpt":
            a, b = Counter("".join(x) for x in a.elements()), Counter("".join(x) for x in b.elements())
        for k, n in (a - b).items():
            problems.append(f"{label} lost ({n}x): {k[:80]}")
        for k, n in (b - a).items():
            problems.append(f"{label} added ({n}x): {k[:80]}")
    pages = lambda t: re.sub(r"\bpp?\.\s?(?=\d)", "p. ", t)     # "p.2325" and "\u7b2c 2325 \u9801" are the same page number
    num = r"(?<![\w.])[-−]?\d+(?:\.\d+)?(?!\w)(?!\.\d)"      # a sentence period after a number is not a decimal point
    a, b = bag(num, pages(strip(en))), bag(num, pages(strip(zh)))
    for k, n in (a - b).items():
        problems.append(f"number lost ({n}x): {k}")
    for k, n in (b - a).items():
        problems.append(f"number added ({n}x): {k}")
    ha, hb = len(re.findall(r"(?m)^#{1,6} ", en)), len(re.findall(r"(?m)^#{1,6} ", zh))
    if ha != hb:
        problems.append(f"headings: {ha} in English, {hb} in translation")
    return problems


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="translate_zh_tw.py")
    if argv is None:
        argv = sys.argv[1:]
    if argv[:1] == ["--check"]:
        if len(argv) != 3:
            print("usage: translate_zh_tw.py --check EN.md ZH.md", file=sys.stderr); return 2
        probs = check(Path(argv[1]).read_text(encoding="utf-8"), Path(argv[2]).read_text(encoding="utf-8"))
        print("\n".join(probs) if probs else "translation check: numbers, code, quoted excerpts, tags and headings all kept")
        return 3 if probs else 0
    p.add_argument("input_file", help="Path to English markdown file (e.g. /tmp/answer_en.md)")
    p.add_argument("--out", help="Optional output file path (defaults to stdout)")
    p.add_argument("--keep", default="", help="Comma-separated extra English terms to keep verbatim")
    p.add_argument("--model", default=DEFAULT_MODEL, help=f"Model ID (default: {DEFAULT_MODEL})")
    p.add_argument("--endpoint", default=DEFAULT_ENDPOINT, help=f"OpenAI-compatible base URL (default: {DEFAULT_ENDPOINT})")
    p.add_argument("--dry-run", action="store_true", help="Offline mode: verify protection and apply ZH-TW normalization only")
    args = p.parse_args(argv)

    src = Path(args.input_file)
    if not src.is_file():
        print(f"ERROR: file not found: {src}", file=sys.stderr)
        return 2
    extra = [t.strip() for t in args.keep.split(",") if t.strip()]
    try:
        result = translate_text(src.read_text(encoding="utf-8"), extra_terms=extra,
                                endpoint=args.endpoint, model=args.model, dry_run=args.dry_run)
    except (urllib.error.URLError, RuntimeError, KeyError, json.JSONDecodeError) as e:
        print(f"ERROR: translation failed: {e}", file=sys.stderr)
        return 1
    if args.out:
        Path(args.out).write_text(result, encoding="utf-8")
    else:
        sys.stdout.write(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
