"""facts_log.py -- every fact a tool shows a model is also written to a log, so a program (value_check.py),
not the model, can later count which values of an answer came from a tool. No model.

Log folder: $FACTS_LOG_DIR, else /tmp/facts_log/current. A runner clears or sets it per run. One JSON file
per tool run: {"tool", "argv", "data"} where data is the tool's own structured result.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

DEFAULT = "/tmp/facts_log/current"


def folder() -> Path:
    return Path(os.environ.get("FACTS_LOG_DIR") or DEFAULT)


def record(tool: str, argv: list[str], data) -> None:
    try:
        d = folder()
        d.mkdir(parents=True, exist_ok=True)
        name = f"{time.strftime('%Y%m%dT%H%M%S')}_{os.getpid()}_{tool}.json"
        (d / name).write_text(json.dumps({"tool": tool, "argv": list(argv), "data": data}, indent=1))
    except OSError:
        pass                                    # a log that cannot be written never stops the tool


def split_comments(lines: list[str]) -> list[tuple[str, str]]:
    """[(code, comment)] per line of C source: // and /* */ comments are moved out of the code, string and
    character literals are kept. A block comment that spans lines is carried over."""
    out, in_block = [], False
    for line in lines:
        code, comment, i, n = [], [], 0, len(line)
        while i < n:
            if in_block:
                j = line.find("*/", i)
                if j < 0:
                    comment.append(line[i:]); i = n
                else:
                    comment.append(line[i:j]); i = j + 2; in_block = False
            elif line.startswith("//", i):
                comment.append(line[i + 2:]); i = n
            elif line.startswith("/*", i):
                in_block = True; i += 2
            elif line[i] in "\"'":
                q, j = line[i], i + 1
                while j < n and line[j] != q:
                    j += 2 if line[j] == "\\" else 1
                code.append(line[i:j + 1]); i = j + 1
            else:
                code.append(line[i]); i += 1
        out.append(("".join(code).rstrip(), " ".join(c.strip() for c in comment if c.strip())))
    return out
