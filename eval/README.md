# eval — Deterministic Answer Scorer

Scores a firmware code-analysis answer against a session's recorded evidence (`facts.jsonl` and/or Pi session `.jsonl`) and an optional question JSON from `/home/andre/exploring_lab/foc_eval/bank/`.

## Usage
```bash
python3 /home/andre/utilities/eval/score_answer.py ANSWER.md \
  --ledger /path/to/ledger_dir \
  --session /path/to/session.jsonl \
  --question /home/andre/exploring_lab/foc_eval/bank/I1.json \
  [--json]
```

## What it checks (deterministic, stdlib-only, no LLM)
- **(a) UNSUPPORTED**: files, function calls, C identifiers, and numbers in the answer that do not appear in any non-error tool output of the session.
  - Numbers are normalized across float/int formatting, rounding (`0.25%` relative tolerance for decimals), SI unit scaling (`1e±3`, `1e±6`, `1e±9`), frequency↔period reciprocals, and explicit on-line arithmetic (`A op B = C`) over supported operands.
- **(b) REQUIRED FACTS**: coverage of `required_facts` in the question JSON.
- **(c) FORBIDDEN HITS**: regex hits against known-wrong `forbidden` statements in the question JSON.

## Tests
```bash
cd /home/andre/utilities/eval && python3 -m unittest
```

## loop_run.py — challenge-question runs in ~/exploring_lab (2026-12-08)

```bash
uv run ~/utilities/eval/loop_run.py start QID medium     # empty /tmp/loop_<RUN_ID>/, manifest, prints the prompt (send /new in Pi first)
uv run ~/utilities/eval/loop_run.py collect RUN_ID       # session + harness logs + answer, leak/git/level checks, audit -> scorecards/RUN_ID.json
```
Exit 1 from collect = a problem was found (no answer, wrong level, project changed, reads of the lab / earlier sessions / other /tmp files).
Verdict stays "pending" until the grader fills `verdict`, `wrong`, `violations` in the scorecard. Tests: `python -m unittest test_loop_run`.
