"""Verified register/address checks for MSPM0 G3507 SLAU846E + SLASEX6C."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "notes" / "register_index.py"
TRM = Path.home() / "llm-wiki/RAW/slau846e.pdf"
DATASHEET = Path.home() / "llm-wiki/RAW/mspm0g3507.pdf"
SDK_HEADER = Path.home() / "ti/mspm0_sdk_2_11_00_07/source/ti/devices/msp/m0p/mspm0g350x.h"


@unittest.skipUnless(TRM.is_file(), "MSPM0 G-series SLAU846E TRM missing")
class Mspm0GRegisterIndex(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.index_dir = Path(cls.temp.name)
        built = subprocess.run([sys.executable, str(TOOL), "build", str(TRM), "--out", str(cls.index_dir)],
                               capture_output=True, text=True, timeout=1800)
        if built.returncode:
            raise AssertionError(f"register index build failed ({built.returncode}): {built.stderr}\n{built.stdout}")
        cls.meta = json.loads(built.stdout)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def query(self, address):
        result = subprocess.run([sys.executable, str(TOOL), "query", "--doc", "slau846e", "--dir",
                                 str(self.index_dir), "--address", hex(address)],
                                capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]

    def test_timg0_ctrctl_fields_and_query(self):
        # SLASEX6C Table 8-6: TIMG0 0x40084000 (printed row 4236); SLAU846E 35.3.41: CTRCTL offset 1804h, reset 0000FF80h (line 104130).
        # SLAU846E Table 35-68: CZC 15-13/reset 7h, CM 5-4/reset 0h, REPEAT 3-1/reset 0h, EN 0/reset 0h (lines 104207, 104268-104273, 104502).
        hits = self.query(0x40085804)
        self.assertEqual(len(hits), 1)
        reg = hits[0]
        self.assertEqual((reg["register"], reg["instance"], reg["offset"], reg["reset"]),
                         ("CTRCTL", "TIMG0", 0x1804, "0000FF80"))
        fields = {f["name"]: (f["bits"], f["reset"]) for f in reg["fields"]}
        self.assertEqual({k: fields[k] for k in ("CM", "REPEAT", "EN", "CZC")},
                         {"CM": ("5:4", "0h"), "REPEAT": ("3:1", "0h"),
                          "EN": ("0", "0h"), "CZC": ("15:13", "7h")})

    def test_gpio_output_register_absolute_address(self):
        # SLASEX6C Table 8-6 GPIO0=0x400A0000 (line 4249); SLAU846E 9.3.38 DOUT31_0 offset 1280h/reset 00000000h (line 32039).
        hits = self.query(0x400A1280)
        self.assertEqual([(h["register"], h["instance"]) for h in hits], [("DOUT31_0", "GPIO0")])

    def test_uart0_transmit_register_absolute_address(self):
        # SLASEX6C Table 8-6 UART0=0x40108000 (line 4259); SLAU846E 24.3.35 TXDATA offset 1120h/reset 00000000h (line 60435).
        hits = self.query(0x40109120)
        self.assertEqual([(h["register"], h["instance"]) for h in hits], [("TXDATA", "UART0")])

    def test_datasheet_timer_bases_agree_with_sdk_header(self):
        # SLASEX6C Table 8-6 rows and SDK mspm0g350x.h:295, 298-301 independently list these timer bases.
        text = subprocess.run(["pdftotext", "-layout", str(DATASHEET), "-"], capture_output=True,
                              text=True, check=True, timeout=1800).stdout
        sys.path.insert(0, str(ROOT / "families"))
        from mspm0.mspm0_trm import parse_datasheet
        rows = {row["name"]: row["address"] for row in parse_datasheet(text)}
        header = SDK_HEADER.read_text(encoding="utf-8")
        names = ("TIMG0", "TIMG6", "TIMG7", "TIMG8", "TIMG12", "TIMA0", "TIMA1")
        self.assertGreaterEqual(len(names), 5)
        for name in names:
            match = re.search(rf"^#define {name}_BASE\s+\(\s*(0x[0-9A-Fa-f]+)U\s*\)", header, re.M)
            self.assertIsNotNone(match, f"SDK base definition missing: {name}")
            self.assertEqual(rows[name], int(match.group(1), 16), name)

    def test_timer_array_formula_is_preserved(self):
        rows = [json.loads(line) for line in (self.index_dir / "slau846e.jsonl").read_text().splitlines()]
        reg = next(r for r in rows if r["module"] == "TIMx" and r["register"] == "CC_01[y]")
        self.assertEqual(reg["array"], {"stride": 4, "first": 0, "last": 1})


if __name__ == "__main__":
    unittest.main()
