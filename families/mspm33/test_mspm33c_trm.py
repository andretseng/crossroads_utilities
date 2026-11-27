"""MSPM33C3 SDK-header-based register-index acceptance checks."""
import hashlib
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "notes/register_index.py"
IDX = Path("/tmp/utilities_codex/idx6/m33c")
HEADER = Path.home() / "ti/mspm33_sdk_1_04_00_00/source/ti/devices/msp/m33/mspm33c321x.h"


def records():
    return [json.loads(line) for line in (IDX / "slau962a.jsonl").read_text().splitlines()]


def query(address):
    p = subprocess.run([sys.executable, str(INDEX), "query", "--doc", "SLAU962A",
                        "--dir", str(IDX), "--address", hex(address)],
                       capture_output=True, text=True, check=True)
    return [json.loads(line) for line in p.stdout.splitlines()]


class MSPM33C3Index(unittest.TestCase):
    def test_timer_ctrctl_nearest_available_timer_and_fields(self):
        ctr = next(r for r in records() if r["module"] == "TIMx" and r["register"] == "CTRCTL")
        timer = next(i for i in ctr["instances"] if i["name"] == "TIMG4_0")
        # TRM line 75968: CTRCTL offset 1804h; SDK header line 289: TIMG4_0_BASE=0x400C0000.
        self.assertEqual(timer["address"] + ctr["offset"], 0x400C1804)
        fields = {f["name"]: (f["bits"], f["reset"]) for f in ctr["fields"]}
        self.assertEqual({n: fields[n] for n in ("CZC", "CM", "REPEAT", "EN")}, {
            "CZC": ("15:13", "7h"), "CM": ("5:4", "0h"),
            "REPEAT": ("3:1", "0h"), "EN": ("0", "0h")})
        self.assertEqual([(r["register"], r["instance"]) for r in query(0x400C1804)],
                         [("CTRCTL", "TIMG4_0")])

    def test_gpioa_register_in_both_security_aliases(self):
        self.assertEqual([(r["register"], r["instance"]) for r in query(0x400F1280)],
                         [("DOUT31_0", "GPIOA")])
        self.assertEqual([(r["register"], r["instance"]) for r in query(0x500F1280)],
                         [("DOUT31_0", "GPIOA_S")])

    def test_header_provenance_and_secure_pair(self):
        meta = json.loads((IDX / "slau962a.meta.json").read_text())
        self.assertEqual(meta["instance_source"], "sdk_header")
        self.assertEqual(meta["instance_header_sha256"], hashlib.sha256(HEADER.read_bytes()).hexdigest())
        text = HEADER.read_text(errors="replace")
        macros = {}
        for name, secure, value in re.findall(
                r"^#define\s+(\w+)_BASE(_S)?\s+\(?\s*(0x[0-9A-Fa-f]+)", text, re.M):
            macros.setdefault(name, {})["address_secure" if secure else "address"] = int(value, 16)
        self.assertEqual(macros["GPIOA"], {"address": 0x400F0000, "address_secure": 0x500F0000})
        self.assertNotIn("TIMG0", macros)


if __name__ == "__main__":
    unittest.main()
