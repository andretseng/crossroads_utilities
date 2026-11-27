# spec: firmware_facts.py (P1, single entry point)

Written by Claude 2026-11-24. Claude designs, writes and accepts this tool (user 2026-11-24).

## Purpose

One command that gives the facts of the cited source lines for one build, so the model reads the
compiler's facts before it reads or records what the lines do. It chains existing tools only; it
computes nothing itself except which function holds a line.

```
firmware_facts.py PROJECT [--build B] CITE [CITE ...] [--json]
CITE = FILE:A or FILE:A-B   (FILE relative to PROJECT, or absolute)
```

## Steps

1. **Build (P3 rule, no model choice).** Read every build with `project_facts`.
   - `--build B` given: use it. Unknown name -> exit 3, list the builds.
   - not given: exactly one up-to-date build -> use it; else exactly one built build (stale) -> use it;
     else exit 3, list each build with its state, `ASK USER: which build? pass --build`.
   - an existing build is used even when stale, and the first line says so; only a build that is empty
     (never built) or built on another machine stops with exit 3 (user 2026-11-24).
2. **Per cite**, by extension:
   - `.c`: `preprocess.py --lines A-B --json` (compiled yes/no, expanded text). Then the functions
     that overlap A-B, from the compiler's text AST (`-fsyntax-only -Xclang -ast-dump`, top-level
     FunctionDecl with a body whose file is FILE; cached per compile command and file mtime under
     /tmp). For each function, `c_facts.py --function F --json`, keeping only items whose line is in
     A-B. A TI legacy compiler: no AST; say so in one line, do not guess function ranges.
   - `.h`: `preprocess.py --via SOURCE` where SOURCE is the first source of the build that includes the
     header, read from the build's own dependency files (`<build>/**/*.d`); name the other includers,
     because each can see the header differently. No includer: preprocess it alone and say so.
     (2026-11-24: a header alone gave all-NO for `Motor_param.h` while the build used its values.)
   - `.asm`, `.s`, `.S`, `.sa`: `asm_view.py --lines A-B --json` (address, section, encoding, `.set`
     symbols).
   - anything else, or a line range outside the file: an error line for that cite; other cites go on.
3. **Output** (text; `--json` gives the same data as JSON). The first lines are the summary:
   project, build and why it was chosen, compiler and family. Then per cite: the function(s) and
   their line range; each line as `N  yes|NO  source` with `=> expanded` when the expanded text
   differs (whitespace ignored); then `if`/`else` structure, `?:` choices with both values, assignments
   with the branch path they sit under, `++`/`--` in conditions.

Exit: 0 all facts given; 3 ask the user (build); 2 a compiler or tool error in any cite (the other
cites are still printed). Standard library only; Python 3.10+. Calls the sibling tools from its own
folder (never `~/utilities` by path). Writes only under /tmp.

## Acceptance tests (`test_firmware_facts.py`, real facts read from the files)

clang family, escape32_boot `Release_TIMER`, `src/io.c` (softuart case facts):
- `src/io.c:169-178` -> function `sendbuf` 158-185; line 178 `?:` then value 16, else value 8;
  `if 169` condition `!n++` with else-if at 170; assignment `p = 0` at 171 under 169 else > 170 then.
- `src/io.c:22-58` -> function `initio` 22-58; a cite 120-160 spans `recvbuf` (122-156) and `sendbuf`.
- build selection: no `--build` on this project -> Release_TIMER, "the only up-to-date build" (Debug is
  stale); `--build Debug` -> used, first line says stale; `--build Release` (never built) -> exit 3
  "ASK USER: build Release"; `--build Nope` -> exit 3 naming the builds.
- a line in an `#ifdef` branch this build does not compile -> `NO` (line found by the test from the
  preprocess output of the same file, not hard-coded twice).
TI legacy family, dab_F28003x `RELEASE`:
- `device/f28003x_codestartbranch.asm:80-84` -> 81 assembled in section `codestart`, 83 not; symbol
  `WD_DISABLE` = 1.
- `dab_hal.c:48-60` -> preprocess lines given; "AST facts not available" stated; exit 0 or 2 is
  checked as 2 only if c_facts reports an error (TI legacy -> no AST is not an error).
Outside the tests (spot check before copying): one more project, e.g. servo_drive_am261x-lp_r5fss0-0
`Debug`, a `.c` cite and a `.h` cite, compared by hand with the source.
