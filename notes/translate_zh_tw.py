#!/usr/bin/env python3
"""translate_zh_tw.py — Mechanical English-to-ZH-TW translator that preserves code, math, identifiers, and technical terminology.

Usage:
  python3 translate_zh_tw.py INPUT.md [--out OUTPUT.md] [--keep TERM1,TERM2] [--model MODEL] [--dry-run]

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
DEFAULT_MODEL = os.environ.get("TRANSLATE_MODEL", "Inkling-2-Mini-oQ4e-mtp")
DEFAULT_KEY_PATH = Path.home() / ".config/omlx/key"

# Technical terms kept verbatim in English (case-insensitive word match, original casing preserved).
KEEP_TERMS = (
    "sensorless", "3-shunt", "1-shunt", "shunt", "macro", "macros",
    "ISR", "PWM", "duty", "compare", "period", "dead-band", "deadband",
    "shadow", "clamp", "clamped", "clamping", "offset", "snapshot", "tearing",
    "up-down", "common-mode", "per-unit", "pu", "ADC", "DMA", "FOC", "SVM",
    "SVGEN", "MCPWM", "ePWM", "SysConfig", "build", "struct", "pointer",
    "pinmux", "GPIO", "UART", "SPI", "I2C", "CAN", "MCAN", "LSB", "MSB",
    "IIR", "KCL", "DC-link", "high-side", "low-side", "telemetry", "driver",
    "handle", "firmware", "hardware", "register", "bit-field", "endianness",
    "bootloader", "not established", "overflow", "underflow", "saturation",
    "latch", "trip", "fault", "sync", "trigger", "prescaler", "counter",
    "action", "debug", "release", "flash", "RAM", "ROM", "stack", "heap",
    "cache", "volatile", "const", "static", "inline", "typedef", "enum", "union",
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
        "1. Translate the English sentences into clear, natural Traditional Chinese (Taiwan).\n"
        "2. Keep EVERY [[KEEP_N]] placeholder EXACTLY as written (do not translate, drop, or renumber).\n"
        f"3. Keep technical terms and C/macro identifiers in English verbatim (do NOT translate them into Chinese): {keep_list}, and any ALL_CAPS or snake_case/camelCase identifiers.\n"
        "4. Do NOT add, omit, or alter any numbers, formulas, file paths, or technical claims.\n"
        "5. Use Traditional Chinese (Taiwan) only; never output Simplified Chinese.\n"
        "6. Output ONLY the translated markdown, with no extra commentary."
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
    translated = call_translator(masked, endpoint=endpoint, model=model, extra_terms=extra_terms)
    missing = missing_placeholders(masked, translated)
    if missing:
        raise RuntimeError(f"translator dropped placeholders: {', '.join(missing[:10])}")
    return normalize_zh_tw(restore(translated, originals))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="translate_zh_tw.py")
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
