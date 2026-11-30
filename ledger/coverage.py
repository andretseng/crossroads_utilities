#!/usr/bin/env python3
"""coverage.py: what the question asks for, and whether some live claim says it (deterministic keyword rules, no model).
A rule = (what the question mentions, what a claim must then contain). `ledger.py verify` prints each missing item as a COVERAGE finding
(v2r17 2026-11-24: the question asked which pin, the answer never named a pad). Rules are plain data: add one per repeated omission. Standard library only."""
import os
import re

RULES = [
    # (name, question regex, claim regex, what to do)
    ("pin", r"哪(?:支|個|隻)?腳|每(?:一)?(?:支|個|隻)腳|腳位|\bpinmux\b|\bpins?\b|\bpad\b|which pin", r"\bP[A-D]\d{1,2}\b|\bpkg \d+|package pin \d+|\bball [A-Y]\d{1,2}\b|\b[A-Z][A-Z0-9_]*_X[IO]\b", "name the pad (PA26 ...; on a BGA device the ball or signal name, e.g. OSC1_XI ball C1). Run: pin_facts.py {P} --build {B} (pins set up in SysConfig) and gpio_pads.py {P} --build {B} (pins the code names with macros)"),
    ("timer instance", r"哪個\s*timer|which timer|用哪個|計時器", r"\b(?:TIM[AGB]\d+|EPWM\d+|GPTIMER\d*|TIMG\d+_\d+)\b", "name the timer instance (TIMG4 ...)"),
    ("clock", r"時脈|clock", r"\d[\d,.]*\s*[kMG]?Hz\b|(?<![A-Z_a-z])(?:clock|時脈)[^\n]{0,60}\b\d{6,}\b", "state the clock and its value. Run: syscfg_run.py {P} --build {B}"),
    ("timeout", r"逾時|timeout|time-out", r"(?:timeout|time-out|SysTick|COUNTFLAG)[^.\n]{0,160}\d+(?:\.\d+)?\s*(?:ms|us|µs|s|seconds?)\b|\d+(?:\.\d+)?\s*(?:ms|us|µs|s|seconds?)\b[^.\n]{0,160}(?:timeout|time-out|SysTick)", "state the timeout and its duration. Run: if the code waits on SysTick: systick_facts.py {P} --build {B} (period is in ticks, NOT a frequency); if it waits on another timer: c_eval.py the timer's divide, prescale and period macros, then seconds = (prescale+1) * divide * (period+1) / clock"),
    ("counter zeroing", r"歸零|zero(?:ed|ing)?\s+the counter|counter\s+zero", r"ZCOND|zero[sd]?\b[^.\n]{0,40}counter|counter[^.\n]{0,40}\bzero|\bCTR\s*=\s*0|歸零", "state what zeroes the counter and when. Run: write_meaning.py {P} --build {B} <file.c>:<line of the CCCTL/CTR write>"),
    ("timer event rate", r"(?s)\A(?!.*dshot).*?(?:取樣|sampl|compare|baud|bit.?rate|鮑率|位元時間|bit time)", r"(?:once|one)\s+(?:per|each|every)\s+(?:bit|period|counter period)|per\s+(?:bit|period)", "say how often the timer compare fires and at which tick (once per period?). Run: timer_events.py {P} --build {B} --source FILE --function FN --instance TIMGn --clock HZ"),
    ("start bit", r"起始位元|start bit", r"start", "describe the start bit"),
    ("stop bit", r"停止位元|stop bit", r"stop", "describe the stop bit check. Run: state_trace.py {P} --build {B} <file.c>:<function> <the bit counter variable>"),
    ("bit order", r"位元順序|bit order|LSB|MSB", r"LSB|MSB", "state the bit order. Run: bit_order.py {P} --build {B} src/FILE.c FUNCTION VAR  (once for the receive function, once for the send function; VAR is the byte variable)"),
    ("sampling", r"取樣|sampl", r"sampl", "describe where each bit is sampled"),
    ("edge", r"邊緣|\bedge\b", r"rising|falling|both edges|TRIG(?:GER)?_(?:EDGE|FALL|RISE)|雙邊緣|兩個?邊緣", "state which edge triggers (rising, falling or both edges)"),
]

# Checklists written for ONE case (a protocol, one customer question). They tell the model what to claim, so they are off unless a test sets
# EVIDENCE_CASE_RULES=1 (user 2026-11-27: the system stays general and addresses behaviour). A result with them on says nothing about a new question.
CASE_RULES = [
    ("dshot numbers", r"dshot", r"\b1\.2[45]\d*|\b5\s*/\s*4\b|\b0\.(?:79\d*|80\d*|8)(?![\d.])[^\n]{0,40}bit", "state how many DShot bit periods dshotarr1+1 is, the threshold z as a fraction of a bit, and the reply bit rate relative to DShot (spec 5/4): computed, not from comments. Run: escape32_dshot_fact.py {P} --build {B}"),
    ("dshot formulas", r"dshot", r"CLK_CNT\s*\(|arr1\s*=|dshotarr1\s*=", "write one claim with the timer period expressions as the code writes them (dshotarr1 / dshotarr2 = CLK_CNT(...<<m) - 1): firmware_facts.py PROJECT --build B dshotarr1 dshotarr2 ; c_eval.py for the value"),
    ("dshot reply delay", r"dshot", r"\b(?:29\.\d+|30(?:\.\d+)?)\s*(?:us\b|µs|μs|microsec)", "write one claim for the delay between the end of the frame and the reply (30 us): escape32_dshot_fact.py PROJECT --build B"),
    ("dshot pin switch", r"dshot", r"dshotreset|(switch|set|configur)\w*[^\n]{0,60}(output|capture|input)[^\n]{0,80}(back|capture|input)", "write one claim for how the pin goes to output for the reply and back to capture (the function dshotreset): find_name.py PROJECT --build B dshotreset ; firmware_facts.py PROJECT --build B dshotreset"),
    ("dshot pad and timer", r"dshot", r"(?m)^(?=.*(?:capture|dshot|input|IOTIM|IO_TIM))(?=.*\bP[A-C]\d+\b)(?=.*\bTIM[GA]?\d+)", "write ONE claim that names the input pad and the timer instance together (for example PA28 and TIMG7) and the capture channel: gpio_pads.py PROJECT --build B ; pin_facts.py PROJECT --build B"),
    ("dshot polarity", r"dshot", r"(idle|polarity)[^\n]{0,120}(interrupt|ISR|IRQ|handler|once|gap|LOAD)|(interrupt|ISR|IRQ|handler|gap|LOAD)[^\n]{0,120}(idle|polarity)", "write one claim for the polarity detection: when the idle level is read (which interrupt or function, once per frame or at start), from which register or pin, and what it changes: firmware_facts.py PROJECT --build B polarity ; escape32_dshot_fact.py PROJECT --build B"),
    ("timeout restart", r"(?s)\A(?=.*(?:UART|byte|位元組|frame|serial|序列))(?=.*(?:逾時[^\n、。，；,]{0,6}(?:處理|怎麼)|timeout (?:handling|handled)|how[^\n,.;]{0,30}timeout))", r"(?:after|for|at)? ?(?:each|every) (?:received |stored )?(?:byte|frame|character)[^\n]{0,120}(?:reset|restart|reload|clear|re-?arm|zero)|(?:reset|restart|reload|clear|re-?arm|zero)\w*[^\n]{0,100}(?:after|for|at)? ?(?:each|every) (?:received |stored )?(?:byte|frame|character)|每[^\n]{0,30}(?:byte|位元組|frame)[^\n]{0,60}(?:歸零|重)|(?:timeout|逾時)[^\n]{0,80}(?:not (?:reset|restarted|re-?armed)|不(?:歸零|重))|(?:timeout|逾時|SysTick|timer)[^\n]{0,120}(?:only (?:once|at the start)|once at the start|once per (?:call|packet|command)|never (?:reset|restarted|re-?armed))", "say whether the timeout counter is restarted after each byte or frame, or not at all, and what happens when it expires: func_actions.py {P} --build {B} src/FILE.c FUNCTION (the receive function): the lines that write the timeout timer and the branch they are in"),
    ("software clock selection", r"software[^\n]{0,80}select|select[^\n]{0,40}either source|clock parent", r"clock parent|_PARENT_|selects?\b[^\n]{0,160}(?:HFOSC|LFOSC|PLL)|(?:HFOSC|LFOSC)[^\n]{0,160}select", "say which clock parents the software selects and each one's root reference: tisci_clock_selects.py DIR [DIR ...] --source NAME (TI AM27x / AM6x generated code and sources)"),
    ("boot dependency", r"boot[- ]?time depend|boot depend|開機相依", r"(?:ROM|BOOTMODE|sbl|bootloader|boot loader)[^\n]{0,220}(?:depend|select|neither|none|need|use)|(?:depend|select|neither|none)[^\n]{0,160}(?:ROM|BOOTMODE|sbl|bootloader)", "write one claim for the boot-time dependency with what was checked: the bootloader sources (tisci_clock_selects.py BOOTLOADER_DIR) and the TRM boot chapter (pdf_facts.py TRM find BOOTMODE)"),
    ("trip level", r"\btrip\b|\bTZ\b|trip.?zone", r"active[- ]?low|low[- ]?active|active[- ]?high|high[- ]?active|低電位|高電位|level|edge", "state which level or edge trips: the comparator output level above the threshold, any X-BAR inversion (the route label Invert), and whether the trip-zone input is active low (register document: doc_lookup.py on the TZ field). Run: syscfg_graph.py {P} --build {B} path FROM TO ; doc_lookup.py {P} --build {B} --source FILE TZSEL_OST3"),
    ("reset cause", r"reset\s*原因|reset cause", r"RSTCAUSE|reset cause", "name the reset-cause register and its use"),
    ("write protection", r"寫入保護|write.?protect|WRP", r"WRP|protect", "describe the write-protection check"),
    ("jump", r"跳轉|跳進|\bjump\b", r"jump|\bbx\b|\bmsp\b|vec\[", "describe the jump check and the jump itself"),
]


# ---------- the parts of the question (user 2026-11-27: no list of topics; every thing the person asked is answered under its own id) ----------

MAX_PARTS = 24


def _split(text: str, seps: str) -> list[str]:
    """Split at the separators that are outside every bracket."""
    out, cur, depth = [], [], 0
    for ch in text:
        depth += ch in "（(［[「{"
        depth -= ch in "）)］]」}"
        if ch in seps and depth <= 0:
            out.append("".join(cur)); cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return [x.strip(" 。.,，、；;") for x in out if x.strip(" 。.,，、；;")]


def _expand(item: str) -> list[str]:
    """'values (bit time, sample point, timeout)' asks three things: one part each. A bracket with no list in it stays."""
    m = re.search(r"[（(]([^（）()]*)[）)]", item)
    if m:
        inner = _split(m.group(1), "、；;") if re.search(r"[、；;]", m.group(1)) else []
        if 2 <= len(inner) <= 8:
            head = item[:m.start()].strip()
            return [f"{head}: {x}" for x in inner]
    return [item]


REQUEST_VERBS = "check|detail|explain|describe|list|show|analy[sz]e|compare|summari[sz]e|trace|derive|find|identify|verify|calculate|review"


def question_parts(question: str) -> list[str]:
    """The things the question asks for, in its own words: numbered items; else the list after the full-width colon of a sentence; else the sentences that end
    with a question mark. [] when none of these shapes is there (then no part is demanded)."""
    numbered = re.findall(r"(?m)^\s*\d{1,2}[.)、]\s+(.+)$", question)
    items: list[str] = []
    if len(numbered) >= 2:
        for n in numbered:
            items += [s.strip() for s in re.split(r"(?<=[?？])\s+", n) if s.strip()]
    else:
        for sentence in re.split(r"[。\n]", question):
            if "：" in sentence:
                tail = sentence.split("：", 1)[1]
                found = _split(tail, "、；;")
                if len(found) < 2:
                    found = _split(tail, "，、；;")
                if len(found) >= 2:
                    for f in found:
                        items += _expand(f)
        if not items:                                   # "check how X works, detail the scheme and explain its theory": one part per request
            for sentence in re.split(r"(?<=[.?!])\s+|\n", question):
                found = [c.strip(" .,;") for c in re.split(rf"(?:,\s*(?:and\s+|then\s+)?|\band\s+|\bthen\s+|;\s*)(?=(?:{REQUEST_VERBS})\b)", sentence, flags=re.I) if c.strip(" .,;")]
                if len(found) >= 2 and all(re.match(rf"(?:please\s+)?(?:{REQUEST_VERBS})\b", c, re.I) for c in found):
                    items += found
        if not items:
            items = [s.strip() for s in re.findall(r"[^.?？!。\n]{8,}[?？]", question)]
    return items[:MAX_PARTS]


def hint(part: str, P: str, B: str) -> str:
    """A tool to try for this part, when a rule's words are in it (guidance only: it never decides whether the part is answered)."""
    for _, q, _, todo in RULES:
        if re.search(q, part, re.I):
            return todo.replace("{P}", P).replace("{B}", B)
    return ""


def part_gaps(question: str, claims: list[dict], P: str = "PROJECT", B: str = "BUILD") -> list[str]:
    out = []
    answered = {str(c.get("part", "")).strip().upper() for c in claims}
    for n, part in enumerate(question_parts(question), 1):
        if f"A{n}" not in answered:
            tip = hint(part, P, B)
            out.append(f"COVERAGE part A{n}: no claim answers \"{part[:110]}\" (record it with --part A{n}; theory or interpretation: add --inference" + (f"; to find it: {tip}" if tip else "") + ")")
    return out


def case_gaps(question: str, claims: list[str], P: str = "PROJECT", B: str = "BUILD") -> list[str]:
    """The one-case checklists, in test runs that ask for them."""
    if os.environ.get("EVIDENCE_CASE_RULES") != "1":
        return []
    names = {r[0] for r in CASE_RULES}
    return [g for g in missing(question, claims, P, B) if g.split(":", 1)[0][len("COVERAGE "):] in names]


def missing(question: str, claims: list[str], P: str = "PROJECT", B: str = "BUILD") -> list[str]:
    text = "\n".join(claims)
    return [f"COVERAGE {name}: the question asks for it and no live claim says it: {todo.replace('{P}', P).replace('{B}', B)}"
            for name, q, c, todo in RULES + (CASE_RULES if os.environ.get("EVIDENCE_CASE_RULES") == "1" else []) if re.search(q, question, re.I) and not re.search(c, text, re.I)]


# the question asks for the project's pins as a whole, not for the one pin of a function (DShot v2r4-r11: "which input pin" made 7-11 motor pads "missing")
ALL_PINS_Q = r"pin\s?mux|每(?:一)?(?:支|個|隻)腳|(?:所有|全部)[^\n]{0,6}腳|腳位(?:清單|表|整理|配置)|\ball (?:the )?pins\b|every pin|pin (?:list|table|map|usage|assignment)"


def unclaimed_pads(question: str, facts: list[dict], claims: list[str]) -> list[str]:
    """When the question asks about pins, every pad the build's SysConfig sets up (a syscfg_run fact whose subject is a pad name) must be
    named by some live claim (boottimer 2026-11-25: PA25 and the debug pins were muxed in the facts and absent from the answer)."""
    if not re.search(ALL_PINS_Q, question, re.I):
        return []
    text = "\n".join(claims)
    out, seen = [], set()
    for f in facts:
        if f.get("tool") not in ("syscfg_run", "pin_facts"):
            continue
        for pad in re.findall(r"(?<![A-Za-z0-9])P[A-D]\d{1,2}(?![0-9])", f"{f.get('subject', '')} {f.get('value', '')}".replace("_", " ")):
            if pad in seen:
                continue
            seen.add(pad)
            if not re.search(rf"\b{pad}\b", text):
                out.append(f"COVERAGE pad {pad}: the project's SysConfig sets it up ({f['id']}) and no live claim names it: say what it is used for in this build, or that it is muxed and unused")
    return out


SYMBOL_Q = r"哪裡用到|用到這些符號|符號[^\n]{0,20}用|symbols?\b[^\n]{0,40}\b(?:used|use)\b|where[^\n]{0,30}symbols?"


def linker_symbols(P: str) -> list[tuple[str, str]]:
    """(symbol, linker file) for every symbol the project's linker command file defines: `name = value;` outside comments, and LOAD_START/RUN_START/RUN_END(name).
    A program reads them, not the model (boot memory map 2026-11-25: the question asked where the symbols are used; only the linker half was answered)."""
    from pathlib import Path
    out, seen = [], set()
    root = Path(P)
    if not root.is_dir():
        return out
    candidates = [*root.glob("**/*.cmd"), *root.glob("**/*.lds")]
    try:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "firmware"))
        from linked_resources import linked_resources
        candidates.extend(Path(x["real_path"]) for x in linked_resources(root) if x["exists"] and x["real_path"].lower().endswith((".cmd", ".lds")))
    except (ImportError, OSError):
        pass
    for f in sorted(set(candidates)):
        if not f.is_file(): continue
        if any(x in f.parts for x in ("Debug", "Release", "Release_TIMER", "syscfg")) or f.name.startswith("device"):
            continue
        try:
            t = re.sub(r"/\*.*?\*/|//[^\n]*", "", f.read_text(errors="replace"), flags=re.S)
        except OSError:
            continue
        # TI command files and GNU ld scripts both define symbols; GNU PROVIDE wraps the name.
        for m in re.finditer(r"(?:PROVIDE\s*\(\s*)?([A-Za-z_]\w*)\s*=\s*[^;=]+;", t, re.M):
            if m.group(1) not in seen:
                seen.add(m.group(1)); out.append((m.group(1), f.name))
        for m in re.finditer(r"(?:LOAD_START|RUN_START|RUN_END)\(\s*(\w+)\s*\)", t):
            if m.group(1) not in seen:
                seen.add(m.group(1)); out.append((m.group(1), f.name))
    return out


def unclaimed_symbols(question: str, P: str, B: str, claims: list[str]) -> list[str]:
    """When the question asks where the linker symbols are used, each symbol of the linker file needs a live claim that names it with a file:line place (or says it is unused)."""
    if not re.search(SYMBOL_Q, question, re.I):
        return []
    out = []
    for sym, fname in linker_symbols(P):
        if not any(re.search(rf"\b{re.escape(sym)}\b", c) and re.search(r"\b\w+\.(?:c|h|S|s|cpp):\d+|not used|unused|no code", c, re.I) for c in claims):
            out.append(f"COVERAGE symbol {sym}: {fname} defines it and no live claim says where the code uses it (file:line) and for what: python3 ~/utilities/firmware/symbol_uses.py {P} --build {B} {sym}  (every use the compiler sees, with function, file:line and the source line); its linked address: link_facts.py {P} --build {B} symbol {sym}")
    return out


SECTION_Q = r"每個\s*section|each section|section[^\n]{0,30}(?:放在|placed|located)|載入位址|load address"


def linker_sections(P: str) -> list[tuple[str, str]]:
    """(section, linker file) for every output section the project's linker file places (`.name : ...` inside SECTIONS), comments removed."""
    from pathlib import Path
    out, seen = [], set()
    root = Path(P)
    if not root.is_dir():
        return out
    for f in sorted(root.glob("**/*.cmd")) + sorted(root.glob("**/*.lds")):
        if any(x in f.parts for x in ("Debug", "Release", "Release_TIMER", "syscfg")) or f.name.startswith("device"):
            continue
        try:
            t = re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", f.read_text(errors="replace"), flags=re.S))
        except OSError:
            continue
        if "SECTIONS" not in t:
            continue
        body = t[t.index("SECTIONS"):]
        for m in re.finditer(r"^\s*(\.[A-Za-z_][\w.]*)\s*(?:\([^)]*\))?\s*:", body, re.M):
            if m.group(1) not in seen:
                seen.add(m.group(1)); out.append((m.group(1), f.name))
    return out


# a question about what happens, in which order: any code, any chip
ORDER_Q = r"流程|(?<!位元)順序|時序步驟|(?:中斷|函式|迴圈)(?:裡|中)?做什麼|怎麼(?:切換|處理|運作|做|啟動|停|偵測|送出|檢查)|如何(?:切換|處理|運作)|sequence|in what order|step by step|how\b[^.?\n]{0,60}\b(?:switch|handl|work|restart|start|stop)\w*"


def order_gap(question: str, facts: list[dict], claims: list[dict]) -> list[str]:
    """The question asks how or in which order the code does something and no claim was written from step facts. Only for a build func_actions.py can read
    (gcc or clang family), so the gap can always be closed."""
    if not re.search(ORDER_Q, question, re.I) or any(c.get("steps") for c in claims):
        return []
    readable = any(f.get("tool") == "func_actions" or re.search(r"gcc|armllvm|tiarmclang|clang", str(f.get("build", ""))) for f in facts)
    if not readable:
        return []
    return ["COVERAGE order of actions: the question asks how or in which order the code does something and no claim was written from step facts. Run func_actions.py PROJECT "
            "--build B FILE FUNCTION [FUNCTION ...] on the functions concerned, then record each part with ledger.py claim --steps F..,F.. --part A.."]


def unclaimed_sections(question: str, P: str, B: str, claims: list[str]) -> list[str]:
    """When the question asks where each section is placed, every output section of the linker file needs a live claim that names it with a region or an address."""
    if not re.search(SECTION_Q, question, re.I):
        return []
    out = []
    for sec, fname in linker_sections(P):
        if not any(re.search(rf"(?<![\w.]){re.escape(sec)}\b", c) and re.search(r"0x[0-9a-fA-F]+|\b[A-Z][A-Z0-9_]{2,}\b", c) for c in claims):
            out.append(f"COVERAGE section {sec}: {fname} places it and no live claim says in which region / at which address it loads and runs: python3 ~/utilities/firmware/link_facts.py {P} --build {B} section {sec}")
    return out
