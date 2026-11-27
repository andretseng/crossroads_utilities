"""Acceptance tests for register_index.py (Claude 2026-11-24). Facts read from RAW/spruj94b.pdf (AM261x Register Addendum)."""
import json
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from register_index import build

HERE = Path(__file__).resolve().parent
TOOL = HERE / "register_index.py"
PDF = Path.home() / "llm-wiki/RAW/spruj94b.pdf"


@unittest.skipUnless(PDF.is_file(), "AM261x Register Addendum missing")
class Addendum(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        p = subprocess.run([sys.executable, str(TOOL), "build", str(PDF), "--out", cls.dir], capture_output=True, text=True, timeout=1800)
        cls.meta = json.loads(p.stdout)

    def query(self, *args):
        p = subprocess.run([sys.executable, str(TOOL), "query", "--doc", "spruj94b", "--dir", self.dir, *args], capture_output=True, text=True, timeout=300)
        return [json.loads(x) for x in p.stdout.splitlines()]

    def test_counts(self):
        self.assertGreater(self.meta["registers"], 5000)
        self.assertEqual(self.meta["without_instances"], 0)

    def test_epwm_tbctl_exact(self):
        # page 1648: EPWM_TBCTL (Offset = 0h) [reset = 83h], field table 3-531, continued over a page break
        hits = self.query("--address", "0x50000000")
        self.assertEqual([(h["register"], h["instance"]) for h in hits], [("EPWM_TBCTL", "EPWM00_G0")])
        h = hits[0]
        self.assertEqual((h["offset"], h["reset"], h["page"], h["description"]), (0, "83", 1648, "Time Base Control Register."))
        self.assertEqual([(f["bits"], f["name"], f["reset"]) for f in h["fields"]],
                         [("15:14", "FREE_SOFT", "0h"), ("13", "PHSDIR", "0h"), ("12:10", "CLKDIV", "0h"), ("9:7", "HSPCLKDIV", "1h"),
                          ("6", "SWFSYNC", "0h"), ("5:4", "RESERVED_1", "0h"), ("3", "PRDLD", "0h"), ("2", "PHSEN", "0h"), ("1:0", "CTRMODE", "3h")])
        hsp = next(f for f in h["fields"] if f["name"] == "HSPCLKDIV")
        self.assertIn("000:/1", hsp["description"])          # the rows after the page break belong to the same field

    def test_other_instance_and_single_instance_module(self):
        self.assertEqual([(h["register"], h["instance"]) for h in self.query("--address", "0x50041000")], [("EPWM_TBCTL", "EPWM01_G1")])
        top = self.query("--register", "TOP_CTRL_EFUSE_DIEID0")
        self.assertEqual((top[0]["offset"], top[0]["module"]), (0x10, "TOP_CTRL"))
        self.assertEqual(self.query("--address", hex(0x50D80000 + 0x10))[0]["register"], "TOP_CTRL_EFUSE_DIEID0")

    def test_instances_from_summary_rows(self):
        # CMPSSA has no instance table; its summary rows give every instance's address (CMPSSA5 = 5020 5000h)
        hits = self.query("--address", "0x50205000")
        self.assertEqual([h["register"] for h in hits], ["CMPSSA_COMPCTL"])
        self.assertEqual(hits[0]["page"], 1539)

    def test_field_query(self):
        f = self.query("--register", "EPWM_TBCTL", "--field", "CTRMODE")[0]["fields"]
        self.assertEqual([(x["bits"], x["type"]) for x in f], [("1:0", "R/W")])


TRM = Path.home() / "llm-wiki/RAW/sprujf2a.pdf"


@unittest.skipUnless(TRM.is_file(), "AM13E230x TRM missing")
class Am13Trm(unittest.TestCase):
    """The TRM layout (AM13E230x SPRUJF2A, 2026-11-24): Base Address Table, "<STRUCT> Registers" sections, bit ranges
    written 31-30, offsets with a formula for array registers."""
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        p = subprocess.run([sys.executable, str(TOOL), "build", str(TRM), "--out", cls.dir], capture_output=True, text=True, timeout=1800)
        cls.meta = json.loads(p.stdout)

    def query(self, *args):
        p = subprocess.run([sys.executable, str(TOOL), "query", "--doc", "sprujf2a", "--dir", self.dir, *args], capture_output=True, text=True, timeout=300)
        return [json.loads(x) for x in p.stdout.splitlines()]

    def test_ctrctl(self):
        h = self.query("--address", "0x40181804")             # TIMG4 0x4018_0000 + CTRCTL 1804h
        self.assertEqual([(x["register"], x["instance"], x["page"]) for x in h], [("CTRCTL", "TIMG4", 2316)])
        f = {x["name"]: (x["bits"], x["reset"]) for x in h[0]["fields"]}
        self.assertEqual((f["CVAE"], f["CM"], f["REPEAT"], f["EN"]), (("29:28", "0h"), ("5:4", "0h"), ("3:1", "0h"), ("0", "0h")))
        self.assertIn("2h = Counter counts up", next(x for x in h[0]["fields"] if x["name"] == "CM")["description"])
        self.assertEqual([x["instance"] for x in self.query("--address", "0x40189804")], ["TIMG12"])

    def test_array_register_and_ccpd(self):
        h = self.query("--address", "0x40181874")             # CCACT_01_y, y = 1: 1870h + 1 * 4h
        self.assertEqual([(x["register"], x["instance"]) for x in h], [("CCACT_01_y", "TIMG4 [1]")])
        lact = next(x for x in h[0]["fields"] if x["name"] == "LACT")
        self.assertEqual(lact["bits"], "4:3")
        self.assertIn("load event", lact["description"])
        self.assertEqual(self.query("--address", "0x40181878"), [])     # y = 2 is outside "y = 0h to 1h"
        self.assertIn("input or an output", self.query("--address", "0x40181100")[0]["description"])   # CCPD


class LoudFailure(unittest.TestCase):
    def test_empty_pdf_text_fails_with_layout_error(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as d:
            pdf = Path(d) / "empty.pdf"
            pdf.write_bytes(b"synthetic")
            out = Path(d) / "index"
            with patch("register_index.subprocess.run", return_value=SimpleNamespace(stdout="", stderr="", returncode=0)):
                with contextlib.redirect_stderr(io.StringIO()) as err:
                    status = build(pdf, out)
            self.assertEqual(status, 3)
            self.assertIn("ERROR layout unknown:", err.getvalue())
            self.assertFalse((out / "empty.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
