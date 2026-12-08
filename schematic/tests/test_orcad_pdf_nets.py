"""Tests for orcad_pdf_nets.py. Synthetic pages pin each rule; real files (skipped when absent) pin the measured cases.
Opt-in score against a native netlist: ORCAD_TRUTH=~/exploring_lab/answers/am275x_evm_pdf_netlist/reference/proc190a_truth.json.gz
(eda_netlist.py export of PROC190A_SCH.DSN from TI sprr511a.zip); needs RAW/PROC190A_SCH.pdf too."""
import collections
import gzip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pymupdf as fitz

HERE = Path(__file__).resolve().parent.parent   # the tools live in schematic/, the tests in schematic/tests/
sys.path.insert(0, str(HERE))
import orcad_pdf_nets as T  # noqa: E402

WIRE, RED, BLUE = (0.5, 0, 0.25), (1, 0, 0), (0, 0, 1)
NAVY, BLACK = (0, 0, 128 / 255), (0, 0, 0)
E63 = Path.home() / "llm-wiki/RAW/E63_Gan_ESC_2026_1203.pdf"
PROC = Path.home() / "llm-wiki/RAW/PROC190A_SCH.pdf"
ALTIUM = Path.home() / "llm-wiki/RAW/MCU103A(001)_Sch.PDF"


def line(pg, a, b, c):
    pg.draw_line(fitz.Point(*a), fitz.Point(*b), color=c, width=0.5)


def text(pg, at, s, c):
    pg.insert_text(fitz.Point(*at), s, fontsize=4, color=c)


def resistor(pg, x, ref, refdes_at=None):
    """horizontal two-pin part: body x..x+20, y 100..106; pins 10 pt each side; refdes above unless refdes_at."""
    pg.draw_rect(fitz.Rect(x, 100, x + 20, 106), color=BLUE, width=0.5)
    line(pg, (x - 10, 103), (x, 103), RED)
    line(pg, (x + 20, 103), (x + 30, 103), RED)
    text(pg, refdes_at or (x + 6, 98), ref, NAVY)


def offpage(pg, x, y, name):
    for a, b in (((x, y), (x + 3, y - 2)), ((x + 3, y - 2), (x + 6, y)), ((x + 6, y), (x + 3, y + 2)), ((x + 3, y + 2), (x, y))):
        line(pg, a, b, RED)
    text(pg, (x + 9, y + 1.4), name, RED)


def two_part_page(doc, r1, r2, label, link):
    """r1 -- wire (labelled) -- r2 -- wire -- off-page connector named link"""
    pg = doc.new_page(width=300, height=200)
    resistor(pg, 100, r1)
    resistor(pg, 160, r2)
    line(pg, (130, 103), (150, 103), WIRE)
    text(pg, (133, 102), label, RED)
    line(pg, (190, 103), (200, 103), WIRE)
    offpage(pg, 200, 103, link)
    return pg


def pins_of(r, ref):
    return [p for p in r["pins"] if p["ref"] == ref]


class Synthetic(unittest.TestCase):
    def setUp(self):
        self.doc = fitz.open()

    def test_wire_joins_two_parts_and_takes_its_label(self):
        r = T.page_nets(two_part_page(self.doc, "R1", "R2", "NETA", "SIGX"))
        net = [n for n in r["nets"] if "NETA" in n["labels"]]
        self.assertEqual(len(net), 1)
        self.assertEqual(sorted(x for x, _ in net[0]["pins"]), ["R1", "R2"])

    def test_offpage_name_is_not_a_label_of_another_wire(self):
        r = T.page_nets(two_part_page(self.doc, "R1", "R2", "NETA", "SIGX"))
        sig = [n for n in r["nets"] if "SIGX" in n["labels"]]
        self.assertEqual(len(sig), 1)
        self.assertEqual(sig[0]["pins"], [("R2", None)])      # only R2's right pin, the wire into the connector
        self.assertEqual(sig[0]["symbols"], ["SIGX"])

    def test_offpage_names_join_across_pages_plain_labels_do_not(self):
        two_part_page(self.doc, "R1", "R2", "NETA", "SIGX")
        two_part_page(self.doc, "R3", "R4", "NETA", "SIGX")
        nets = T.doc_nets(self.doc, [1, 2])
        sig = [n for n in nets if "SIGX" in n["names"]]
        self.assertEqual(len(sig), 1)
        self.assertEqual(sorted(r for r, _, _ in sig[0]["pins"]), ["R2", "R4"])
        neta = [n for n in nets if "NETA" in n["names"]]
        self.assertEqual(len(neta), 2)                          # same plain label on two pages: kept apart

    def test_refdes_between_two_bodies_is_left_unresolved(self):
        # 2026-12-05 PROC190A p.16/p.24: a row of parts printed each refdes between two bodies; nearest-first shifted the row by one
        pg = self.doc.new_page(width=300, height=200)
        for x in (100, 120):
            pg.draw_rect(fitz.Rect(x, 100, x + 4, 120), color=BLUE, width=0.5)
            line(pg, (x + 2, 90), (x + 2, 100), RED)
            line(pg, (x + 2, 120), (x + 2, 130), RED)
        w = fitz.get_text_length("R5", fontsize=4)
        text(pg, (112 - w / 2 + 0.5, 112), "R5", NAVY)          # midway: 0.5 pt nearer the right body, well inside the 3 pt margin
        r = T.page_nets(pg)
        self.assertEqual(len(r["pins"]), 4)
        self.assertTrue(all(p["ref"] is None for p in r["pins"]), [p["ref"] for p in r["pins"]])

    def test_arrowhead_on_the_outline_is_not_a_pin(self):
        # 2026-12-05 E63 U4: input-type arrowheads were counted as pins without numbers
        pg = self.doc.new_page(width=300, height=200)
        resistor(pg, 100, "R1")
        for a, b in (((108, 100), (110, 97)), ((110, 97), (112, 100)), ((108, 100), (112, 100))):
            line(pg, a, b, RED)
        self.assertEqual(len(pins_of(T.page_nets(pg), "R1")), 2)

    def test_pin_number_above_a_horizontal_pin(self):
        pg = self.doc.new_page(width=300, height=200)
        resistor(pg, 100, "U1")
        text(pg, (93, 102), "1", BLACK)
        text(pg, (123, 102), "2", BLACK)
        self.assertEqual(sorted(p["pin"] for p in pins_of(T.page_nets(pg), "U1")), ["1", "2"])

    def test_pin_name_on_a_shared_row_goes_to_the_nearer_pin(self):
        # 2026-12-05 task 12: the model paired a pin with the name printed on its neighbour's row; the tool now gives the name
        pg = self.doc.new_page(width=300, height=200)
        resistor(pg, 100, "U1")
        text(pg, (101, 104.4), "REF", (0, 64 / 255, 128 / 255))   # left inside, on the pin row
        text(pg, (113, 104.4), "OUT", (0, 64 / 255, 128 / 255))   # right inside, same row
        names = {round(p["tip"].x): p["name"] for p in pins_of(T.page_nets(pg), "U1")}
        self.assertEqual(names, {90: "REF", 130: "OUT"})

    def test_earth_glyph_needs_shrinking_bars(self):
        P = fitz.Point
        earth = [(P(-5.5, 0), P(5.5, 0)), (P(-3.85, 1.6), P(3.85, 1.6)), (P(-2.2, 3.2), P(2.2, 3.2)), (P(-0.5, 4.9), P(0.5, 4.9))]
        self.assertTrue(T.is_earth(P(0, 0), 0, 1, earth))
        self.assertTrue(T.is_earth(P(0, -5.5), 0, 1, earth))   # end of a stem above the glyph
        plates = [(P(-5.5, 0), P(5.5, 0)), (P(-5.5, 5.5), P(5.5, 5.5))]   # E63 p.3: two equal 10.9 pt bars are not ground
        self.assertFalse(T.is_earth(P(0, 0), 0, 1, plates))
        self.assertFalse(T.is_earth(P(0, 0), 0, -1, earth))    # glyph behind the end, not beyond it
        self.assertFalse(T.is_earth(P(3, 0), 0, 1, earth))     # bars not centred on the approach line

    def test_other_family_fails_loudly(self):
        pg = self.doc.new_page(width=300, height=200)
        pg.draw_line(fitz.Point(10, 10), fitz.Point(50, 10), color=(0, 0.59, 0))
        self.assertIn("not an OrCAD", T.check_family(pg))
        self.assertIsNone(T.check_family(self.doc.new_page()))   # empty page: nothing to rebuild, not an error

    def test_to_netlist_deduplicates_local_net_names_and_emits_schema_1_0(self):
        two_part_page(self.doc, "R1", "R2", "NETA", "SIGX")
        two_part_page(self.doc, "R3", "R4", "NETA", "SIGX")
        nl = T.to_netlist("", self.doc, [1, 2])
        self.assertEqual(nl["schema_version"], "1.0")
        self.assertEqual(nl["format"], "orcad-pdf-vector")
        self.assertEqual(nl["completeness"], "partial")
        names = [n["name"] for n in nl["nets"]]
        self.assertEqual(len(names), len(set(names)), f"duplicate net names: {names}")
        local_nets = [n for n in nl["nets"] if "NETA" in n["aliases"] or n["name"] == "NETA"]
        self.assertEqual(len(local_nets), 2)
        self.assertTrue(any(d["code"] == "pdf_vector_partial" for d in nl["diagnostics"]))


@unittest.skipUnless(E63.is_file(), "E63 schematic pdf missing")
class E63Page(unittest.TestCase):
    """2026-12-04 task 11: which end of shunt R13 the INA181 inputs see (read by eye from a crop: IN+ VS_AP via R23 to CS_A)."""
    @classmethod
    def setUpClass(cls):
        cls.r = T.page_nets(fitz.open(E63)[0])

    def net_with(self, ref, pin):
        return [n for n in self.r["nets"] if (ref, pin) in n["pins"]]

    def test_in_plus_reaches_cs_a_through_r23(self):
        vs_ap = [n for n in self.r["nets"] if "VS_AP" in n["labels"]][0]
        self.assertIn(("U7", "4"), vs_ap["pins"])
        cs_a = [n for n in self.r["nets"] if "CS_A" in n["labels"]][0]
        self.assertIn("R23", [x for x, _ in vs_ap["pins"]])
        self.assertIn("R23", [x for x, _ in cs_a["pins"]])
        self.assertIn("R13", [x for x, _ in cs_a["pins"]])

    def test_in_minus_chain_and_filter_cap(self):
        # 2026-12-05: R22 stayed unclear (C24's refdes 3.0 pt further than its own) and C24's plates (3.2 pt apart) were two parts;
        # the model had to read IN- -> R22 -> R74 -> shunt and the cap across the inputs from crops
        def refs_on(label):
            return {r for n in self.r["nets"] if label in n["labels"] for r, _ in n["pins"]}
        self.assertTrue({"R22", "C24"} <= refs_on("VS_AN"))
        self.assertTrue({"R23", "C24"} <= refs_on("VS_AP"))
        self.assertTrue(any({r for r, _ in n["pins"]} == {"R22", "R74"} for n in self.r["nets"]))
        # the shunt's far end goes to an earth glyph with no printed name: named by the glyph (2026-12-08)
        self.assertTrue(any({"R13", "R74"} <= {r for r, _ in n["pins"]} and T.EARTH in n["labels"] for n in self.r["nets"]))

    def test_u7_has_its_six_pins_only(self):
        self.assertEqual(sorted(p["pin"] for p in self.r["pins"] if p["ref"] == "U7"), ["1", "2", "3", "4", "5", "6"])

    def test_stacked_vertical_pins_keep_number_and_name(self):
        # 2026-12-05: U4 SRC1..SRC6 numbers 16,17 are rotated text centred past the short pin's end; names come with them
        cs_a = [n for n in self.r["nets"] if "CS_A" in n["labels"]][0]
        got = {(r, p): nm for (r, p), nm in zip(cs_a["pins"], cs_a["pin_names"]) if r == "U4"}
        self.assertEqual(got, {("U4", "6"): "SRC", ("U4", "16"): "SRC1", ("U4", "17"): "SRC2", ("U4", "18"): "SRC3",
                               ("U4", "25"): "SRC4", ("U4", "26"): "SRC5", ("U4", "27"): "SRC6"})

    def test_mcu_pin_name_is_on_its_own_line(self):
        # task 12: pin 27 carries IS_RC_B and is PA30_AIN32 (the model wrote PA29_AIN31, the name on pin 26's text row)
        r3 = T.page_nets(fitz.open(E63)[2])
        n = [n for n in r3["nets"] if "IS_RC_B" in n["labels"]][0]
        self.assertIn((("U12", "27"), "PA30_AIN32"), list(zip(n["pins"], n["pin_names"])))

    def test_stacked_resistors_and_capacitor_row_get_their_own_refdes(self):
        # 2026-12-05 E63 p.3: R57/R56/R58 stacked 5 pt apart were one merged outline; the model guessed C56 on phase A by order,
        # the drawing has IS_RC_A -> C58 and IS_RC_C -> C56
        r3 = T.page_nets(fitz.open(E63)[2])
        refs = {lab: {r for r, _ in n["pins"] if r} for n in r3["nets"] for lab in n["labels"] if lab.startswith("IS_RC_")}
        self.assertTrue({"R57", "C58"} <= refs["IS_RC_A"], refs)
        self.assertTrue({"R56", "C57"} <= refs["IS_RC_B"], refs)
        self.assertTrue({"R58", "C56"} <= refs["IS_RC_C"], refs)

    def test_amp_output_reaches_offpage_and_test_points(self):
        # 2026-12-05 round 3: OUT stops inside the ">>" of IS_A without touching its lines; a column of test points was one merged part.
        # The model read both from crops and wrote TP31 on IS_RC_C (TP31 is NTC; the drawing has TP25)
        nets = T.doc_nets(fitz.open(E63), [1, 2, 3])
        def refs(name):
            return {(r, p) for n in nets if name in n["names"] for r, p, _ in n["pins"]}
        self.assertTrue({("U7", "6"), ("R57", None)} <= refs("IS_A"))
        self.assertIn(("TP28", None), refs("IS_RC_A"))
        self.assertIn(("TP27", None), refs("IS_RC_B"))
        self.assertIn(("TP25", None), refs("IS_RC_C"))

    def test_netlist_feeds_the_csa_tools(self):
        # 2026-12-05: the model computed the CSA filter by hand because csa_circuit.py needs a netlist; --netlist writes one
        nl = T.to_netlist(str(E63), fitz.open(E63), [1, 2, 3])
        comp = {c["ref"]: c["value"] for c in nl["components"]}
        self.assertEqual((comp["U7"], comp["R13"], comp["C24"]), ("INA181A2IDCKR", "0.0003_1%_2512", "0.1u/16V_4"))
        nets = {n["name"]: {(x["ref"], x["pin"]) for x in n["nodes"]} for n in nl["nets"]}
        self.assertTrue({("U7", "6"), ("R57", "a")} <= nets["IS_A"] or {("U7", "6"), ("R57", "b")} <= nets["IS_A"])
        sys.path.insert(0, str(Path.home() / "utilities/csa"))
        import csa_circuit
        c = csa_circuit.walk(nl, "U7", {"REF": "1", "GND": "2", "VS": "3", "IN+": "4", "IN-": "5", "OUT": "6"})
        self.assertEqual(c["input"]["shunt"]["ref"], "R13")
        self.assertEqual([x["ref"] for x in c["input"]["links"]], ["R74"])
        self.assertEqual({k: v["ref"] for k, v in c["input"]["r_leg"].items()}, {"IN+": "R23", "IN-": "R22"})
        self.assertEqual(c["output"]["r_series"]["ref"], "R57")

    def test_netlist_schema_1_0_integrates_with_eda_evidence(self):
        nl = T.to_netlist(str(E63), fitz.open(E63), [1, 2, 3])
        self.assertEqual(nl["schema_version"], "1.0")
        self.assertEqual(nl["format"], "orcad-pdf-vector")
        self.assertEqual(nl["completeness"], "partial")
        self.assertEqual(len(nl["source"]["sha256"]), 64)
        self.assertEqual(len(nl["upstream_sources"]), 1)
        u7_nodes = [nd for n in nl["nets"] for nd in n["nodes"] if nd["ref"] == "U7"]
        self.assertIn(("4", "IN+"), {(nd["pin"], nd["pinfunction"]) for nd in u7_nodes})
        ev_py = Path.home() / "utilities/schematic/eda_evidence.py"
        ev_venv = Path.home() / "utilities/schematic/.venv/bin/python"
        if not (ev_py.is_file() and ev_venv.is_file()):
            self.skipTest("~/utilities/schematic environment missing")
        with tempfile.TemporaryDirectory() as td:
            out_json = Path(td) / "e63.netlist.json"
            out_json.write_text(json.dumps(nl, indent=2), encoding="utf-8")
            insp = subprocess.run([str(ev_venv), str(ev_py), "inspect", str(out_json)], capture_output=True, text=True, timeout=60)
            self.assertEqual(insp.returncode, 0, insp.stderr)
            insp_data = json.loads(insp.stdout)
            self.assertEqual(insp_data["status"], "partial")
            self.assertFalse(any(d["code"] == "legacy_json" for d in insp_data["diagnostics"]))
            self.assertEqual(insp_data["duplicate_net_names"], [])
            ver = subprocess.run([str(ev_venv), str(ev_py), "verify", str(out_json)], capture_output=True, text=True, timeout=60)
            self.assertEqual(ver.returncode, 1)                 # partial PDF netlist cannot pass strict complete verify
            comp = subprocess.run([str(ev_venv), str(ev_py), "component", str(out_json), "U7"], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            comp_data = json.loads(comp.stdout)
            self.assertEqual(comp_data["component"]["value"], "INA181A2IDCKR")
            self.assertIn(("4", "IN+", "VS_AP"), {(p["pin"], p["pinfunction"], p["net"]) for p in comp_data["pins"]})
            net_q = subprocess.run([str(ev_venv), str(ev_py), "net", str(out_json), "IS_A"], capture_output=True, text=True, timeout=60)
            self.assertEqual(net_q.returncode, 0, net_q.stderr)
            self.assertEqual(json.loads(net_q.stdout)["completeness"], "partial")

    def test_cli_part_query(self):
        out = subprocess.run([sys.executable, str(HERE / "orcad_pdf_nets.py"), str(E63), "--page", "1", "--part", "R13"],
                             capture_output=True, text=True, timeout=300).stdout
        self.assertIn("CS_A", out)
        self.assertIn(T.EARTH, out)                             # the other end: R74 and an earth glyph without a printed name

    def test_earth_glyphs_join_one_ground_across_pages(self):
        # 2026-12-08: 80 ground symbols without printed names stayed 80 separate '?gnd' nets, so U12.49 (VSS) looked unconnected.
        # The earth glyph joins them; the same pins must end on one net, and no named signal may be pulled into it.
        nets = T.doc_nets(fitz.open(E63), [1, 2, 3])
        gnd = [n for n in nets if T.EARTH in n["names"]]
        self.assertEqual(len(gnd), 1)
        g = gnd[0]
        self.assertEqual(g["names"], [T.EARTH])                 # no printed signal name merged in
        self.assertEqual(g["pages"], [1, 2, 3])
        pins = {(r, p) for r, p, _ in g["pins"]}
        self.assertIn(("U12", "49"), pins)                      # MCU VREFLO/VSS/VSSA
        self.assertIn(("U7", "2"), pins)                        # INA181 GND
        self.assertFalse(any(n["unnamed_symbol"] for n in nets))   # every unnamed symbol on E63 is an earth glyph


@unittest.skipUnless(ALTIUM.is_file(), "Altium pdf missing")
class OtherFamily(unittest.TestCase):
    def test_altium_pdf_is_refused(self):
        p = subprocess.run([sys.executable, str(HERE / "orcad_pdf_nets.py"), str(ALTIUM), "--page", "2"], capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 2)
        self.assertIn("NOT SUPPORTED", p.stderr)


TRUTH = Path(os.environ["ORCAD_TRUTH"]).expanduser() if os.environ.get("ORCAD_TRUTH") else None


@unittest.skipUnless(TRUTH and TRUTH.is_file() and PROC.is_file(), "set ORCAD_TRUTH to the PROC190A truth netlist (.json or .json.gz)")
class Proc190aScore(unittest.TestCase):
    """Whole-document score, pp.10-56, without using the truth to number anything: no wrong pin pair, no two-pin part on a wrong net."""
    def test_no_wrong_connection(self):
        truth = json.load(gzip.open(TRUTH, "rt") if TRUTH.suffix == ".gz" else open(TRUTH)); pages = range(10, 57)
        net_of = {}
        for n in truth["nets"]:
            for nd in n["nodes"]:
                pg = nd["source"]["page"].split("/")[-1].split(".")[0].strip()
                if pg.isdigit() and int(pg) in pages:
                    net_of[(nd["ref"], nd["pin"])] = n["name"]
        refs = {r for r, _ in net_of}
        norm = lambda x: x if not x or x in refs else (x[:-1] if x[-1].isalpha() and x[:-1] in refs else x)  # U136H -> U136
        nets = T.doc_nets(fitz.open(PROC), pages)
        wrong_pairs, placed, major = 0, set(), []
        for n in nets:
            ps = [(norm(r), p) for r, p, _ in n["pins"] if r and p and (norm(r), p) in net_of]
            cnt = collections.Counter(net_of[q] for q in ps); placed |= set(ps)
            wrong_pairs += len(ps) * (len(ps) - 1) // 2 - sum(v * (v - 1) // 2 for v in cnt.values())
            major.append(cnt.most_common(1)[0][0] if cnt else None)
        ends = collections.defaultdict(list)
        for i, n in enumerate(nets):
            for r, p, _ in n["pins"]:
                if r and p is None:
                    ends[norm(r)].append(i)
        right = wrong = 0
        for r, ix in ends.items():
            tp = [q for q in net_of if q[0] == r]
            got = [major[i] for i in ix]
            if len(ix) != 2 or len(tp) != 2 or None in got:
                continue
            tn = sorted({net_of[q] for q in tp})
            if sorted(got) == tn or (len(tn) == 1 and got[0] == got[1] == tn[0]):
                right += 1
            else:
                wrong += 1
        self.assertEqual(wrong_pairs, 0)
        self.assertEqual(wrong, 0)
        self.assertGreater(len(placed), 2150)                   # 2233 on 2026-12-05 (round 4)
        self.assertGreater(right, 850)                          # 898 on 2026-12-05 (round 4)


if __name__ == "__main__":
    unittest.main()
