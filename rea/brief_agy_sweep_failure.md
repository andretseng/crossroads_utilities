# Failure-mode analysis: AES recon runs 4, 6, 8 name a wrong optimization level

Read-only: do not edit any file. Answer concisely with file:line evidence.

## Task and truth
Pi (Qwen3.8-Flash-Next, thinking high) rebuilds the application C source of a linked AM13E230x image (question
`am13_aes_ccm_recon`) and verifies it with `~/utilities/rea/recon_verify.py --sweep-opt` (compile the recon at every -O level and
compare per-function field-op multisets against the original disassembly). The original was built at **-Og**.
The lib-inspect skill step 7b says: run `--sweep-opt` without `--levels`.
Skill: `~/.agents/pool/evidence/skills/lib-inspect/SKILL.md`. Tool: `~/utilities/rea/recon_verify.py` (sweep 555-690, level_verdict 523-551).

## Three failed runs (Pi session files, JSONL; tool calls are assistant toolCall blocks, results are toolResult messages)
- Run 4 `~/.pi/agent/sessions/--home-andre-workspace_ccstheia-drone--/2026-12-08T10-37-04-207Z_01a2553a-754f-7264-a7e4-e74f84c02381.jsonl`
  (answer: /tmp/loop_20261208T103720Z_am13_aes_ccm_recon_high/answer.md)
- Run 6 `.../2026-12-08T12-07-45-901Z_01a2558d-7ded-7167-a6c4-b11a8b55f18f.jsonl`: `--levels=-O0,-O1,-O2,-Os` (no -Og), ignored the
  NOT SWEPT note, reported "-O1 or -Os", then forced a PASS with ~37 `--allow`/`--allow-recon` waivers.
- Run 8 `.../2026-12-08T14-03-59-000Z_01a255f7-e498-7167-a6c4-b123e1488f48.jsonl` (answer /tmp/loop_20261208T140356Z_am13_aes_ccm_recon_high/answer.md):
  full sweep first, every level failed to COMPILE (missing include); after fixing the include it re-ran with `--levels=-O0,-O2`,
  got SWEEP PASS at -O2 with `--functions main,App_Aes_Init,App_Aes_DeInit` only (3 small functions; the CCM functions were never
  compared), and answer.md states "-O2 is the level". The exact-match PASS path (recon_verify.py ~655-666) prints no NOT SWEPT
  note and names a level even though -Og was never tried and the scope is 3 trivial functions.

## Questions
1. What is the common failure mode across 4, 6, 8 (the model's decision point and the tool output it acted on)? Cite call indices.
2. Which tool outputs let the model name a level it had not established (e.g. PASS path without NOT SWEPT; best level on a tiny
   function scope; --levels accepted at all; compile failure at every level not telling it to rerun the full sweep)?
3. Proposed deterministic fix in recon_verify.py (my draft, challenge it):
   a. A level is named only when all 7 levels compiled and were compared; with --levels or any compile failure the verdict is
      "LEVEL NOT DETERMINED: levels not compared: ..." on both the PASS and the no-match path, and the sweep record says so.
   b. Exact match at more than one level, or scope that is the same at the best and the second level, -> NOT DETERMINED
      (the existing level_verdict distance rule applied also on the PASS path).
   c. Waivers (`--allow*`) on a sweep run -> no PASS verdict.
   d. Drop --levels entirely? (it exists to speed up; the run time of a full sweep is ~1-2 min).
   Which of these, what is missing, what would the model game next?
