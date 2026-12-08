"""Tests for altium_pdf_nets.py. Synthetic pages pin each rule; real Altium PDFs and native ZIPs pin measured accuracy."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import pymupdf as fitz

HERE = Path(__file__).resolve().parent.parent   # the tools live in schematic/, the tests in schematic/tests/
sys.path.insert(0, str(HERE))
import altium_pdf_nets as A  # noqa: E402

NAVY = (0.0, 0.0, 0.5)
BLUE = (0.0, 0.0, 1.0)
BLACK = (0.0, 0.0, 0.0)
MAROON = (0.5, 0.0, 0.0)
RED = (1.0, 0.0, 0.0)

MCU178 = Path.home() / "llm-wiki/RAW/MCU178E2(001)_Sch.PDF"
MD030A = Path.home() / "llm-wiki/RAW/MD030A(001)_Sch.PDF"
E63_ORCAD = Path.home() / "llm-wiki/RAW/E63_Gan_ESC_2026_1203.pdf"
SLVMET8A = Path.home() / "Downloads/slvmet8a.zip"
SLVC816 = Path.home() / "Downloads/slvc816.zip"


def line(pg, a, b, c, w=0.72):
    pg.draw_line(fitz.Point(*a), fitz.Point(*b), color=c, width=w)


def text(pg, at, s, c, size=6.0):
    pg.insert_text(fitz.Point(*at), s, fontsize=size, color=c)


def part_box(pg, x, y, ref, pins_lr):
    """Draw a blue rect (x..x+20, y..y+20) with black pins and Smart PDF PI* anchors."""
    pg.draw_rect(fitz.Rect(x, y, x + 20, y + 20), color=BLUE, width=0.72)
    text(pg, (x + 4, y - 3), ref, BLACK, size=5.0)
    for side, py, pnum in pins_lr:
        if side == "L":
            line(pg, (x - 10, py), (x, py), BLACK)
            text(pg, (x - 9, py + 1.0), f"PI{ref}0{pnum}", BLACK, size=3.0)
        else:
            line(pg, (x + 20, py), (x + 30, py), BLACK)
            text(pg, (x + 21, py + 1.0), f"PI{ref}0{pnum}", BLACK, size=3.0)


class Synthetic(unittest.TestCase):
    def setUp(self):
        self.doc = fitz.open()

    def test_wire_crossover_arc_bridges_without_shorting_crossed_wire(self):
        pg = self.doc.new_page(width=300, height=200)
        part_box(pg, 40, 90, "U1", [("R", 100, "1")])
        part_box(pg, 160, 90, "U2", [("L", 100, "1")])
        part_box(pg, 100, 30, "U3", [("R", 40, "1")])
        # Horizontal wire with semicircular crossover arc at x=110..114, y=100
        line(pg, (70, 100), (108, 100), NAVY)
        sh = pg.new_shape()
        sh.draw_bezier(fitz.Point(108, 100), fitz.Point(109, 98), fitz.Point(111, 98), fitz.Point(112, 100))
        sh.finish(color=NAVY, width=0.72)
        sh.commit()
        line(pg, (112, 100), (150, 100), NAVY)
        text(pg, (75, 99), "SIG_H", MAROON)
        # Vertical wire crossing at x=110 without a junction dot
        line(pg, (130, 40), (110, 40), NAVY)
        line(pg, (110, 40), (110, 140), NAVY)
        text(pg, (110, 129), "SIG_V", MAROON)

        toc_pins = [("U1", "1"), ("U2", "1"), ("U3", "1")]
        res = A.page_nets(pg, toc_pins=toc_pins)
        by_lbl = {n["labels"][0]: sorted(n["pins"]) for n in res["nets"] if n["labels"]}
        self.assertEqual(by_lbl["SIG_H"], [("U1", "1"), ("U2", "1")])
        self.assertEqual(by_lbl["SIG_V"], [("U3", "1")])

    def test_stacked_power_ports_pick_outward_label_only(self):
        pg = self.doc.new_page(width=300, height=200)
        part_box(pg, 120, 80, "U1", [("L", 90, "1"), ("L", 104, "2")])
        # Two stacked horizontal wires ending at x=80 with upward T-bar power ports
        line(pg, (80, 90), (110, 90), NAVY)
        line(pg, (80, 90), (80, 83), MAROON)
        line(pg, (76, 83), (84, 83), MAROON)
        text(pg, (65, 81), "+5V0", MAROON)

        line(pg, (80, 104), (110, 104), NAVY)
        line(pg, (80, 104), (80, 97), MAROON)
        line(pg, (76, 97), (84, 97), MAROON)
        text(pg, (65, 95), "+3V3", MAROON)

        res = A.page_nets(pg, toc_pins=[("U1", "1"), ("U1", "2")])
        by_lbl = {n["labels"][0]: n["pins"] for n in res["nets"] if n["labels"]}
        self.assertEqual(by_lbl.get("+5V0"), [("U1", "1")])
        self.assertEqual(by_lbl.get("+3V3"), [("U1", "2")])

    def test_stacked_red_chevrons_do_not_merge_adjacent_signals(self):
        pg = self.doc.new_page(width=300, height=200)
        part_box(pg, 40, 80, "U1", [("R", 90, "1"), ("R", 97, "2")])
        for y, name in ((90, "SIG_A"), (97, "SIG_B")):
            line(pg, (70, y), (100, y), NAVY)
            # Red chevron >> at x=100..104, touching adjacent row at y +/- 3.5
            line(pg, (100, y - 3.5), (103, y), RED)
            line(pg, (100, y + 3.5), (103, y), RED)
            text(pg, (108, y + 2.0), name, RED)

        res = A.page_nets(pg, toc_pins=[("U1", "1"), ("U1", "2")])
        by_lbl = {n["labels"][0]: n["pins"] for n in res["nets"] if n["labels"]}
        self.assertEqual(by_lbl.get("SIG_A"), [("U1", "1")])
        self.assertEqual(by_lbl.get("SIG_B"), [("U1", "2")])

    def test_non_altium_family_fails_loudly(self):
        pg = self.doc.new_page(width=300, height=200)
        line(pg, (10, 10), (50, 10), (0.5, 0.0, 0.25))  # OrCAD wire colour
        self.assertIn("not an Altium", A.check_family(pg))
        self.assertIsNone(A.check_family(self.doc.new_page()))


@unittest.skipUnless(MCU178.is_file(), "MCU178E2 PDF missing")
class RealAltiumBoards(unittest.TestCase):
    def test_mcu178e2_mcan_and_schema_1_0_integration(self):
        doc = fitz.open(MCU178)
        pages = [pg for pg in range(1, len(doc) + 1) if A._page_has_altium_wires(doc[pg - 1])]
        self.assertEqual(pages, [3, 4, 5, 6, 7, 8, 9])
        nl = A.to_netlist(str(MCU178), doc, pages)
        self.assertEqual(nl["schema_version"], "1.0")
        self.assertEqual(nl["format"], "altium-pdf-vector")
        self.assertEqual(nl["completeness"], "partial")
        self.assertEqual(len(nl["source"]["sha256"]), 64)
        self.assertEqual(nl["unresolved"], [])

        # Check MCAN nets on p.8 and cross-page PA11/MCAN0_RX
        by_name = {n["name"]: {(nd["ref"], nd["pin"]) for nd in n["nodes"]} for n in nl["nets"]}
        self.assertIn(("U14", "7"), by_name["CANA_P"])
        self.assertIn(("U14", "6"), by_name["CANA_N"])
        self.assertIn(("S4", "2"), by_name["PA11/MCAN0_RX"])

        # Integrate with eda_evidence.py
        ev_py = Path.home() / "utilities/schematic/eda_evidence.py"
        ev_venv = Path.home() / "utilities/schematic/.venv/bin/python"
        if ev_py.is_file() and ev_venv.is_file():
            with tempfile.TemporaryDirectory() as td:
                out_json = Path(td) / "mcu178e2.netlist.json"
                out_json.write_text(json.dumps(nl, indent=2), encoding="utf-8")
                insp = subprocess.run([str(ev_venv), str(ev_py), "inspect", str(out_json)], capture_output=True, text=True, timeout=60)
                self.assertEqual(insp.returncode, 0, insp.stderr)
                insp_data = json.loads(insp.stdout)
                self.assertEqual(insp_data["status"], "partial")
                self.assertEqual(insp_data["duplicate_net_names"], [])
                self.assertEqual(insp_data["multi_net_endpoints"], [])

    @unittest.skipUnless(SLVMET8A.is_file(), "slvmet8a.zip missing")
    def test_mcu178e2_zero_splits_zero_merges_against_native_truth(self):
        sys.path.insert(0, str(Path.home() / "utilities/schematic"))
        import eda_evidence as ev  # noqa: E402
        import eda_netlist as ex  # noqa: E402
        truth = ex.export_design(SLVMET8A, "MCU178_Design_File_Package/MCU178E2/MCU178E2.PrjPCB")
        doc = fitz.open(MCU178)
        pages = [pg for pg in range(1, len(doc) + 1) if A._page_has_altium_wires(doc[pg - 1])]
        nl = A.to_netlist(str(MCU178), doc, pages)
        cmp = ev.compare(truth, nl)
        self.assertEqual(cmp["common_endpoints"], 656)
        self.assertEqual(cmp["left_only_endpoints"], 0)
        self.assertEqual(cmp["split_left_nets"], {})
        self.assertEqual(cmp["merged_left_nets"], {})

    @unittest.skipUnless(MD030A.is_file() and SLVC816.is_file(), "MD030A PDF or slvc816.zip missing")
    def test_md030a_zero_splits_and_only_expected_power_merges_against_native_truth(self):
        sys.path.insert(0, str(Path.home() / "utilities/schematic"))
        import eda_evidence as ev  # noqa: E402
        import eda_netlist as ex  # noqa: E402
        truth = ex.export_design(SLVC816, "MD030A/MD030A.PrjPcb")
        doc = fitz.open(MD030A)
        pages = [pg for pg in range(1, len(doc) + 1) if A._page_has_altium_wires(doc[pg - 1])]
        nl = A.to_netlist(str(MD030A), doc, pages)
        cmp = ev.compare(truth, nl)
        self.assertEqual(cmp["common_endpoints"], 509)
        self.assertEqual(cmp["left_only_endpoints"], 0)
        self.assertEqual(cmp["split_left_nets"], {})
        # Native truth withholds cross-sheet power joins for HierarchyMode=3; PDF joins only those 4 power rails
        for merged_net, parts in cmp["merged_left_nets"].items():
            base_names = {k.split("@")[0] for k in parts}
            self.assertEqual(len(base_names), 1, f"Unexpected merge of distinct nets into {merged_net}: {parts}")

    @unittest.skipUnless(E63_ORCAD.is_file(), "E63 OrCAD PDF missing")
    def test_orcad_pdf_is_refused(self):
        p = subprocess.run([sys.executable, str(HERE / "altium_pdf_nets.py"), str(E63_ORCAD), "--pages", "auto"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 2)
        self.assertIn("NOT SUPPORTED", p.stderr)


if __name__ == "__main__":
    unittest.main()
