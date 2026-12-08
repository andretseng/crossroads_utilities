#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""vector_table.py PROJECT --build B [--section NAME] [--json] : the interrupt vector table of the LINKED image: where it is, and which handler sits in each slot (2026-11-25).

Why: "which ISR runs for this interrupt", "is the table where VTOR points" were answered from comments or from `.cmd` text. The linker output has the answer:
  1. the build's .out (ELF): the table section (`.intvecs` by default; --section for another name), its address and size  (tiarmreadelf -S)
  2. the words in it  (tiarmobjdump -s)
  3. each word is a handler address (bit 0 = Thumb): its function name from the symbol table  (tiarmnm); slot 0 is the initial stack pointer
  4. slot 1..15 are the Arm exception names (Arm architecture: Reset, NMI, HardFault, ...), slot 16+ is IRQ number slot-16, named from the device header's IRQn enumeration when it can be found
A slot whose handler is the one most slots share is marked `default`; only the other slots are listed in full unless --all. Cortex-M resets VTOR to 0 (Arm architecture): a table linked at 0 needs no VTOR write;
at any other address the firmware (or the bootloader that jumps in) must write SCB->VTOR: firmware_facts.py on `VTOR` finds the write. Every printed slot is a ledger fact (the .out and the section). Standard library only."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "ledger"))
import ledger  # noqa: E402

ARM_EXC = {1: "Reset", 2: "NMI", 3: "HardFault", 4: "MemManage", 5: "BusFault", 6: "UsageFault", 7: "SecureFault", 11: "SVCall", 12: "DebugMonitor", 14: "PendSV", 15: "SysTick"}


def tool(name: str):
    for d in sorted(Path.home().glob("ti/ccs*/ccs/tools/compiler/ti-cgt-armllvm_*/bin"), reverse=True):
        if (d / name).is_file():
            return str(d / name)
    return None


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    return p.stdout


def irq_names(project: Path, build: str) -> dict[int, str]:
    """IRQn enumeration of the device header of the project's SDK: {number: NAME}."""
    roots = []
    try:
        import syscfg_run
        mode = syscfg_run._project_mode(str(project), build)
        for sdk in (mode.get("project_facts") or {}).get("sdks", []):
            if sdk.get("path"):
                roots.append(Path(sdk["path"]))
    except Exception:
        pass
    for r in dict.fromkeys(roots):
        for pat in ("source/device/*/include/hw/*.h", "source/device/*/include/*.h", "source/ti/devices/*/*/*.h", "source/device/*/*.h"):
            for h in sorted(r.glob(pat)):
                try:
                    t = h.read_text(errors="replace")
                except OSError:
                    continue
                found = {int(m.group(2)): m.group(1) for m in re.finditer(r"^\s*(\w+)_IRQn\s*=\s*(-?\d+)", t, re.M)}
                if len(found) > 8:
                    return found
    return {}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="vector_table.py")
    p.add_argument("project"); p.add_argument("--build", required=True); p.add_argument("--section", default=None)
    p.add_argument("--all", action="store_true"); p.add_argument("--json", action="store_true")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    argv_rec = sys.argv[1:] if argv is None else list(argv)
    me = str(Path(__file__).resolve())
    project = Path(a.project).expanduser().resolve()
    outs = sorted((project / a.build).glob("*.out"), key=lambda x: x.stat().st_mtime, reverse=True)
    readelf, objdump, nm = tool("tiarmreadelf"), tool("tiarmobjdump"), tool("tiarmnm")
    if not outs or not (readelf and objdump and nm):
        print("vector_table: no .out in the build folder, or the TI Arm LLVM tools (tiarmreadelf / tiarmobjdump / tiarmnm) are not installed (a GCC build is not supported yet)", file=sys.stderr)
        return 2
    elf = outs[0]
    secs = {}
    for l in run([readelf, "-S", str(elf)]).splitlines():
        m = re.match(r"\s*\[\s*\d+\]\s+(\S+)\s+\w+\s+([0-9a-fA-F]{8})\s+[0-9a-fA-F]+\s+([0-9a-fA-F]{6})", l)
        if m:
            secs[m.group(1)] = (int(m.group(2), 16), int(m.group(3), 16))
    name = a.section or next((n for n in secs if re.search(r"intvec|vectors|isr_vector", n, re.I)), None)
    if not name or name not in secs:
        print(f"vector_table: no vector section in {elf.name} (sections: {', '.join(secs)[:200]}); give --section NAME", file=sys.stderr)
        return 2
    base, size = secs[name]
    words = []
    for l in run([objdump, "-s", "-j", name, str(elf)]).splitlines():
        m = re.match(r"\s*([0-9a-fA-F]{4,})\s+((?:[0-9a-fA-F]{8}\s*){1,4})", l)
        if m:
            for w in m.group(2).split():
                words.append(int.from_bytes(bytes.fromhex(w), "little"))
    syms = []
    for l in run([nm, "-n", str(elf)]).splitlines():
        m = re.match(r"([0-9a-fA-F]{8})\s+(\w)\s+(\S+)", l)
        if m and m.group(2) in "TtWw":
            syms.append((int(m.group(1), 16), m.group(3)))
    aliases = {}
    for ad, nme in syms:
        aliases.setdefault(ad, []).append(nme)
    by_addr = {}
    for ad, names_ in aliases.items():                       # several weak handlers share one address (the default handler): say so instead of naming one at random
        pref = next((n for n in names_ if re.search(r"default|dummy|unexpected|unused", n, re.I)), None)
        by_addr[ad] = pref or (names_[0] if len(names_) == 1 else f"{names_[0]} (and {len(names_) - 1} other names at the same address)")
    irqs = irq_names(project, a.build)

    def handler(w):
        ad = w & ~1
        return by_addr.get(ad) or next((f"{n}+{ad - x:#x}" for x, n in reversed(syms) if x <= ad), f"{ad:#x}")
    slots = []
    for i, w in enumerate(words[:size // 4]):
        entry = {"slot": i, "word": w}
        if i == 0:
            entry.update(kind="initial SP", name=f"{w:#010x}")
        elif w == 0:
            entry.update(kind="empty", name="(0)")
        else:
            entry.update(kind="handler", name=handler(w))
        entry["label"] = ARM_EXC.get(i) if i < 16 else (f"{irqs[i - 16]}_IRQn (IRQ {i - 16})" if (i - 16) in irqs else f"IRQ {i - 16}")
        if i == 0:
            entry["label"] = "initial stack pointer"
        slots.append(entry)
    common = Counter(s["name"] for s in slots if s["kind"] == "handler").most_common(1)
    default = common[0][0] if common and common[0][1] > 3 else None
    for s in slots:
        s["default"] = bool(default and s["name"] == default)
    out = {"elf": str(elf), "section": name, "address": base, "size": size, "default_handler": default, "slots": slots}
    ids = {}

    def fact(subject, value, text):
        return ledger.record_fact("vector_table", argv_rec, "derived", str(elf), 1, 1, subject, value, text=text, name="vector table", build=a.build, tool_path=me)
    top = fact("vector table location", f"{name} at {base:#x}, {size:#x} bytes in {elf.name}",
               f"the vector table is the section {name} at address {base:#x} ({size:#x} bytes) of the linked image {elf.name}; Cortex-M VTOR is {base:#x} after reset only if the table is at 0")
    out["fact"] = top
    for s in slots:
        if s["kind"] == "handler" and (a.all or not s["default"]):
            s["fact"] = fact(f"vector slot {s['slot']} {s['label']}", s["name"], f"vector slot {s['slot']} ({s['label']}) at {base + 4 * s['slot']:#x} holds {s['word']:#010x}: handler {s['name']}")
        elif s["kind"] == "initial SP":
            s["fact"] = fact("vector slot 0 initial stack pointer", s["name"], f"vector slot 0 holds the initial stack pointer {s['name']}")
    if a.json:
        print(json.dumps(out, indent=1)); return 0
    print(f"[{top}] vector table = section {name} at {base:#x}, {size:#x} bytes ({elf.name})" + ("  <- the Cortex-M reset value of VTOR (0): no VTOR write is needed for it" if base == 0 else "  <- NOT at 0: SCB->VTOR must be written (by this firmware or by the bootloader that jumps in) or interrupts use the table at 0"))
    if default:
        print(f"default handler (shared by {sum(1 for s in slots if s['default'])} slots): {default}")
    for s in slots:
        if s["kind"] in ("initial SP",) or (s["kind"] == "handler" and (a.all or not s["default"])):
            print(f"[{s.get('fact')}] slot {s['slot']:3d} {s['label']:34s} {s['name']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
