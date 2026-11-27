# spec: the ledger (facts + claims) — draft 1

Written by Claude 2026-11-24 for the redesign in the vault note
[[系統重設計提案 — 工具定事實、skill 引導、harness 約束行為]] (§6 decisions, §6.1 the user's ideas).
Code-free. To be challenged by Codex (adviser only) before anything is built.

## 1. Purpose

The ledger is the base of the system: an answer is only as accurate as its ledger (user 2026-11-24).
It holds two lists:

- **facts**: what a tool established. Written only by tools, never by the model.
- **claims**: what the model concludes. Written by the model, each with its basis.

The answer may use only claims and facts, by id. The goal of the whole design: with proper tools,
skills and harness, the **facts are almost the same whatever the model**; models differ only in
claims and the answer (user 2026-11-24).

Out of scope here: the skills (how the model decides what to look up), the answer stage prompt,
pinmux tools (later), and questions without code / PDF and document analysis (later; user 2026-11-24:
"focus on issue/question that has code").

## 2. Where it lives

- One folder per run: `$LEDGER_DIR` (development: the run folder under `~/exploring_lab`; daily work:
  `/tmp/ledger/<time>-<slug>/`, not kept). Tools and the `ledger` command find it through the variable.
- Files:
  - `facts.jsonl` — append-only, one fact per line.
  - `claims.jsonl` — append-only, one claim per line (a change is a new claim that names the one it replaces).
  - `snapshot.json` — `{path: sha256}` of every source or document file a fact cites, taken when the fact is written.
  - `events.log` — every write and every refusal, with the reason (for later analysis; plain text).
- Because a daily ledger is deleted, the answer and the note must carry their own citations (§7).

## 3. Facts

### 3.1 Who writes them
Only tools write facts, through one shared library function (`record_fact`). A tool run that the
model starts prints, next to each item it shows, the id of the fact it wrote (`F12`), so the model
can cite it. The `ledger` command has **no** subcommand to add a fact. The harness denies any other
write to `$LEDGER_DIR` (§8).

Replaces `facts_log.py` (2026-11-24), which logs whole tool results; the ledger stores items.

### 3.2 Record
```
id        F<n>, in write order
tool      tool name and version (the tool's own sha256[:8])
argv      the exact arguments (so the fact can be reproduced)
time      ISO time
kind      one of: line (a source line as compiled), value (a computed or expanded value),
          branch (if/else, ?: arms, an assignment's branch path), function (name + line range),
          link (linked or not, address), config (a SysConfig/generated value), doc (a line of a
          vault note, TRM or datasheet), absent (a search that found nothing, with the search)
cite      {file, first, last, sha256}   — file:line range in the snapshot the tool read
name      the stable name of the cited place (§7), computed by the tool when it writes the fact
subject   what the value is about, as named in the code/doc (e.g. `TIMG4->COUNTERREGS.LOAD`, `IO_CC`, `CTRCTL.REPEAT`)
value     the value: number (as an integer or float, plus the text the tool printed), or text for code
build     the build the fact holds for (build name + compiler), when a build applies
```
`absent` facts carry the search (`pattern`, `roots`) instead of a value: "nothing in X defines Y" is a fact
only when a tool searched.

### 3.3 Rules
- A fact is never edited or deleted. A tool run that gives a different value for the same
  (`kind`, `subject`, `cite`, `build`) writes a new fact; the ledger then reports a **conflict** (§6).
- Every fact is reproducible: running `tool argv` again on the same snapshot gives the same value.

## 4. Claims

### 4.1 Who writes them
The model, through one command:
```
ledger claim --text "..." --basis F4,F9,F20 [--inference] [--part A2] [--replaces C3]
```
- `--text`: one statement, simple English; at least room for 40 words (user 2026-11-24: "40 or more"; the exact cap is set after the first runs).
- `--basis`: the fact ids it rests on. Required unless `--inference`.
- `--inference`: the claim is the model's own reasoning beyond the facts; it must still name the facts it
  starts from when there are any.
- `--part`: which part of the question it answers (the question's parts are whatever the intake skill
  wrote down; optional).
- `--replaces`: this claim supersedes an earlier one; the earlier one stays in the file but is not used.

### 4.2 Checks when a claim is written (deterministic, each refusal says the fix)
1. Every basis id exists and is not superseded.
2. A claim without `--inference` has at least one basis fact.
3. **Numbers**: every number in the text equals (by value; 0x10 = 16) a value of a basis fact, or a
   number written in the cited line of a basis fact. Otherwise refused: "the number N is in none of
   F…: run the tool that computes it (c_eval) and cite that fact, or mark --inference".
4. **Names**: every code identifier in the text (UPPER_CASE names, `name()` calls, `a->b` members)
   appears in a basis fact's subject, value or cited code. Otherwise refused with the list.
5. **Hardware behaviour** (user 2026-11-24): what hardware does (a timer event, a register field's meaning)
   rests on a `doc` fact from a vault note or from a PDF in the vault's RAW folder; when neither has it, the
   claim is `--inference`. Trigger (Q3, decided): the claim text contains an exact register or field
   identifier known from the build's SDK headers (e.g. `CTRCTL`, `CCPD`, `GPTIMER_CTRCTL_REPEAT`); then a
   `doc` fact for that register/field is required, else `--inference`. **Coverage limit**: this catches only
   claims that name a register or field; a hardware statement without one (e.g. "the compare fires once per
   bit") is not caught here — the skill must lead the model to the doc lookup for it.
   **Built 2026-11-24** (`ledger.py` + `~/utilities/notes/doc_lookup.py`): register/field names = the build's
   macro dump (field macros `*_MASK`/`*_M`, register = the field macro's parent, short names = its suffixes),
   taken from the build of the ledger's first firmware_facts fact and cached per run. Doc sources: vault chip
   notes (match by name) and the SDK header's field comment (`source: sdk-header`, bit range from the mask; ranked
   below the vault, user 2026-11-24). Measured on softuart sentences: fires on LOAD, CTR, CCPD, RIS, CTRCTL.REPEAT,
   SDK field macros, TIMG4, MCLK; not on IO_CC, PA26, LSB, UART. Not caught: struct-path forms (`CPU_INT.ICLR`) and
   CMSIS names (`SysTick COUNTFLAG`). Address matching against TRM / Register Addendum tables (AM261x: RAW/spruj94b.pdf,
   per-instance absolute addresses + field tables) comes with the PDF converter.
   **Built 2026-11-24 for AM261x**: `~/utilities/notes/register_index.py` (program, not a model) indexes the Register
   Addendum; `doc_lookup.py @EXPR` evaluates an address with the build's compiler and matches it exactly
   (`match: address`); SDK macros match the index by register/field name (`match: name`). AM13 / MSPM0 / C2000
   register documents are not indexed yet (each layout needs its parser).

Nothing else is checked at entry: no wording, no format beyond the fields.

## 5. What the model sees

- `ledger show [--part A2]` (Q2, decided): claims with their basis facts printed inline; then every fact no
  claim uses, grouped by function or subject, each group with its fact ids and a count — nothing is hidden, so
  the explorer can still find a fact while it forms a claim. The answer stage reads the same view (it
  replaces the lean file). Storage stays one fact per tool item (§3).
- Tool outputs print fact ids inline, so the model never types a line number from memory.

## 6. Integrity checks (program, before the answer)

`ledger verify` prints a report and exits non-zero on any finding:
1. **Snapshot**: recompute the sha256 of every cited file; a changed file lists the facts that cite it
   (they describe a version that no longer exists). No silent re-numbering.
2. **Conflicts**: two live facts with the same (`kind`, `subject`, `cite`, `build`) and different values.
3. **Claim conflicts**: two live claims that give different values for the same subject (narrow on
   purpose: same subject name, different number).
4. **Replay sample**: re-run N random facts' `tool argv` and compare values (default N = 5).
5. **Unused**: parts of the question with no claim; claims never cited by the answer (after the answer).

## 7. Citations in the answer and the note

- Inside a run: `file:line` (exact, from the snapshot).
- In the answer and the note: the **stable name**, made by the program from the fact (`name`), never
  rewritten by the model (user 2026-11-24):
  - a line inside a function → `io.c: sendbuf()`, optionally with a short code quote;
  - a definition → its name: macro `config.h: IO_CC`, struct/variable, SysConfig key
    `example.syscfg: timerCapture1.peripheral.ccp0Pin`, document field `Timers模組分析: CTRCTL.REPEAT`;
  - no stable name (e.g. a file-level comment) → not cited, or marked "position may change".
- `ledger cite F12` prints the stable form; the note writer uses it.

## 8. Harness rules this needs (the only ones)

- Deny writes to `$LEDGER_DIR` except by the `ledger` command and the tools (by command name).
- Deny reading `facts.jsonl` / `claims.jsonl` raw is **not** needed: reading is harmless; `ledger show` is the guided way.
These replace the ledger-entry refusals of `ledger_add.py` (120 `fail()` calls) for the new system.

## 9. Open questions (user answers 2026-11-24 in brackets)

1. [Decided, Codex review 2026-11-24 agreed] **Tool coverage**: every fact must come from a tool. Which things does the model still need to read
   that no tool returns as a fact today (e.g. plain code lines outside C — Python, shell, linker
   scripts; vault notes)? Proposal: a generic `read_lines FILE:A-B` tool that writes `line` facts for
   any text file, so reading itself produces facts with sha256. **Decision**: yes; `read_lines` writes the
   exact text lines (kind `line`, file:line, sha256) and nothing else: it never infers values or hardware
   meaning and never writes `doc` facts (those come only from the doc lookup on vault notes / RAW PDFs).
2. [Decided by Claude + Codex 2026-11-24: one fact per item; show as in §5] **Granularity**: one fact per tool item (each line, each value) can mean hundreds of facts per run.
   Is `ledger show` still readable? Proposal: `show` groups by function/subject and hides lines no claim
   uses.
3. [Decided: exact register/field identifier trigger, no event-word list, coverage limit recorded in §4.2] **Hardware-behaviour
   test** (§4.2 rule 5): which deterministic signal says a claim is about hardware behaviour? Candidate: the
   claim names a register field that a `doc` lookup tool knows; then a `doc` fact for that field is required.
4. [Decided: 40 words or more] **Claim size**.
5. [Later: not now] **Questions without code** (TRM/datasheet questions).

## 10. Acceptance (when built)

- Unit: a fact cannot be written by the model (harness test); a claim with a number not in its basis
  is refused with the fix; a superseded claim is not shown; `verify` finds a changed file, a conflict and
  a replay mismatch on prepared ledgers.
- On real runs, same question, Ornith and Inkling: the fact sets (compared by kind, subject, cite,
  value, ignoring ids and order) overlap at least [threshold to be set after the first pair].
- softuart and bootflow: answers built only from the ledger are not less accurate than r26–r28
  against the sealed references.

## 10. Claims by reference (user 2026-11-24: "make the wrong way impossible to write"; planned, implement after v2r14)

Observed cause: v2r13 claim C1 said PA27 on facts that never say it; a free-typed value is a place for a wrong value. Check-and-refuse (§4.2) still lets the model type it.

Rule: a claim states a value only by reference to a fact: `{F530}` (the fact's value as printed), `{F530.subject}`, `{F24.value}`, `{F24.name}` (function), `{F24.at}` (file:line).
The tool substitutes the text, stores both the template and the resolved text, and cites the fact in `basis` automatically.
- A pad (PAnn), a number, or a register/field name typed by hand (not produced by a reference) is refused, with the list of references that would give it: "use {F530.subject}".
- `--inference` text may not contain typed values either; it names the facts it starts from.
- Answer stage: numbers in the answer must come from ledger claims (answer checker already lists numbers in no fact or claim; v2r13 had 500, 67).
- Exception kept narrow: small integers 0 and 1 in prose ("pair channel IO_CC^1"), and words that are not values.
Acceptance: v2r15 with Ornith: refused claims < v2r13 (45), unsupported numbers in the answer = 0, PA27 impossible to write.

## 11. Claim rules: one mechanism (2026-11-25)

`check_claim` grew by one block per failing run: number, name, pad, inference-held, not-compiled, half-bit rate, doc fact. Each block has the same shape, so they become one registry in `claim_rules.py`:

    Rule(name, origin_run, applies(text, ctx), problems(text, ctx))      # ctx = basis facts, all facts, build names, inference flag

- Order is fixed; every rule returns `[]` or problems that each name the fix (a fact id to add, a reference to write, or the command to run). A refusal without a fix is a defect (v2r22: 213 refusals because the message did not name the doc facts the ledger held).
- Adding a rule = one entry + one test + the run that failed (`origin_run`). No rule without a failing run; a rule that never fires in ten runs is reviewed for deletion.
- A wording a rule or a grader judges lives in `wording.py` only (`HALF_BIT_RATE`, `HALF_BIT_LOOSE`). The grader imports it; it never keeps its own copy. Done 2026-11-25 for half-bit; the grader already imports it.
- The same registry feeds `coverage.py` (what a claim must say) and `check-answer` (what an answer may not say), so the three checks share vocabulary and the "STILL MISSING" hints.
- Do not edit the ledger or its rules during a run (tool-version check in `verify`): the refactor is staged and swapped in between runs.
