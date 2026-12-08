"""Tests for the CSA tools. The expected numbers are printed in SBOA551 and the INAx181 datasheet (SBOS793H); where a print
disagrees with its own equation the test follows the equation and names the misprint.
Run: cd ~/utilities/csa && python3 -m unittest -v"""
import copy
import json
import math
import os
import tempfile
import unittest
from pathlib import Path

import csa_calc
import csa_circuit
import csa_core as cc
import csa_device
import csa_select

HERE = Path(__file__).resolve().parent
EX = HERE / "examples"
os.environ.pop("LEDGER_DIR", None)                              # tests never write a ledger


def dev(variant="a2"):
    return csa_device.load(EX / f"ina181{variant}.json", record=False)


class RefErrorSBOA551(unittest.TestCase):
    """SBOA551 Tables 6-1..6-4 (p.14-15), Err_Total in mV for Rx = 1, 5, 10, 20, 30, 40, 50 kOhm."""
    RX = [1e3, 5e3, 10e3, 20e3, 30e3, 40e3, 50e3]

    def check(self, topo, p, vref, vdiff, printed, vcm=None, rel=0.0, abs_mv=0.015):
        for rx, want in zip(self.RX, printed):
            got = cc.ref_error(topo, p, rx, vref, vdiff, vcm)["total"] * 1e3
            self.assertLessEqual(abs(got - want), max(abs_mv, rel * abs(want)), f"Rx {rx:g}: {got:.3f} vs printed {want}")

    def test_table_6_1_ina181a2(self):
        # Measured Ri+Rf = 494 k (Eq. 21). The table's Err_Vdiff column is m*Vdiff, Eq. 12 says m*Vdiff/2 (vault note, misprint):
        # with Eq. 12 the totals sit 0.04-0.2 % below the print, so this table is matched to 0.25 %.
        ri = 494e3 / 51
        self.check("single_stage", {"ri": ri, "rf": 50 * ri}, 2.5, 0.05,
                   [45.59, 226.10, 447.70, 877.98, 1291.82, 1690.15, 2073.83], vcm=25.0, rel=0.0025)

    def test_table_6_2_ina240a2(self):
        self.check("vfb_multistage", {"ri2": 50e3, "rf2": 125e3, "g1": 20, "vcm2": 2.5}, 1.0, 0.05,
                   [11.36, 55.56, 108.11, 205.13, 292.68, 372.09, 444.44])

    def test_table_6_3_ina186a2(self):
        self.check("vfb_multistage", {"ri2": 400e3, "rf2": 1e6, "g1": 20, "vcm2": 5 / 3}, 2.5, 0.05,
                   [-0.24, -1.19, -2.36, -4.69, -6.99, -9.26, -11.49])

    def test_table_6_4_ina241a3(self):
        self.check("cfb_multistage", {"ri": 10e3, "rl": 106e3, "rf": 500e3, "vbias": -9.0}, 2.5, 0.05,
                   [-18.51, -91.94, -182.39, -358.95, -529.95, -695.67, -856.33])

    def test_vref_equal_vcm2_cancels(self):
        # SBOA551 p.15: Vref_x = Vcm2 leaves only the Vdiff term, whatever Rx
        e = cc.ref_error("vfb_multistage", {"ri2": 50e3, "rf2": 125e3, "g1": 20, "vcm2": 2.5}, 50e3, 2.5, 0.0)
        self.assertAlmostEqual(e["total"], 0.0, places=15)

    def test_shared_ref_one_load_is_eq12(self):
        # the node solution with one CSA must be SBOA551 Eq. 12; with three it must be larger (the divider carries three loads)
        p = {"ri": 10e3, "rf": 500e3}
        for rx, vcm, vdiff in ((500, 0.0, 0.03), (5e3, 25.0, 0.05)):
            one = cc.ref_error_shared(1.65, rx, [(510e3, vcm + vdiff / 2)])
            self.assertAlmostEqual(one, cc.ref_error("single_stage", p, rx, 1.65, vdiff, vcm)["total"], places=15)
        three = cc.ref_error_shared(1.65, 500, [(510e3, 0.0)] * 3)
        self.assertAlmostEqual(three, -1.65 * (3 / 510e3) / (1 / 500 + 3 / 510e3), places=15)

    def test_single_stage_needs_vcm(self):
        with self.assertRaises(ValueError):
            cc.ref_error("single_stage", {"ri": 10e3, "rf": 500e3}, 1e3, 2.5, 0.05)


class Ina181Datasheet(unittest.TestCase):
    """SBOS793H numbers."""

    def test_eq5_matches_its_simplified_table(self):
        # Table 8-2 p.26 gives a simplified factor per gain; Eq. 5 with Table 8-1's R_INT must equal it
        simplified = {25e3: lambda r: 25000 / (21 * r + 25000), 10e3: lambda r: 10000 / (9 * r + 10000),
                      5e3: lambda r: 1000 / (r + 1000), 2.5e3: lambda r: 2500 / (3 * r + 2500)}
        for rint, f in simplified.items():
            for r in (1.0, 10.0, 100.0):
                self.assertAlmostEqual(cc.ina181_gain_error_factor(rint, r), f(r), places=12)

    def test_eq5_printed_example(self):
        gef = cc.ina181_gain_error_factor(10e3, 10.0)            # p.26: A2, 10 ohm -> 0.991, about 0.89 %
        self.assertEqual(round(gef, 3), 0.991)
        self.assertEqual(round((1 - gef) * 100, 2), 0.89)

    def test_design_example_gain_limits(self):
        g_pos, g_neg = cc.gain_limits(20, 20, 1e-3, 5.0, 0.03, 0.005, 2.5)
        self.assertAlmostEqual(g_neg, 124.75)                    # printed 124.75 (p.30)
        self.assertAlmostEqual(g_pos, 123.5)                     # printed 122.5: Eq. 3 with p.8 V_SP max gives 123.5 (datasheet mismatch)

    def test_design_example_error(self):
        off = cc.offset_error_pct(500e-6, 20, 1e-3)
        self.assertAlmostEqual(off, 2.5)                         # p.31
        self.assertEqual(round(cc.rss(1.0, off), 1), 2.7)        # p.31

    def test_input_filter_fc(self):
        self.assertAlmostEqual(cc.input_filter_fc(10, 1e-6), 1 / (2 * math.pi * 20e-6))
        self.assertAlmostEqual(cc.input_filter_fc(10, 0, 2e-6), cc.input_filter_fc(10, 1e-6))   # 2 x C_cm = 1 x C_diff


class Values(unittest.TestCase):
    def test_parse(self):
        for text, want in [("10k", 1e4), ("4k7", 4700), ("0R001", 1e-3), ("1m", 1e-3), ("100nF/50V", 1e-7), ("4.7 uF", 4.7e-6),
                           ("10K 1%", 1e4), ("2.2µF", 2.2e-6), ("1M", 1e6), ("DNP", None), ("", None), ("4.7k7", None)]:
            got = cc.parse_value(text)
            if want is None:
                self.assertIsNone(got, text)
            else:
                self.assertAlmostEqual(got, want, delta=want * 1e-9, msg=text)

    def test_series(self):
        self.assertEqual(len(cc.E_SERIES["E96"]), 96)
        self.assertEqual(cc.floor_value(1.125e-3, "E6"), 1e-3)  # datasheet example picks 1 mOhm (p.30)
        self.assertEqual(cc.nearest(7.96e3, "E12"), 8.2e3)


class DeviceCheck(unittest.TestCase):
    def test_examples_pass(self):
        for v in ("a1", "a2", "a3", "a4"):
            d = dev(v)
            self.assertEqual(d["values"]["rf"], 500e3)            # every INA181 variant: G * R_INT = 500 k
        self.assertEqual(dev("a3")["values"]["bw"], 150e3)

    def mutate(self, f):
        d = json.loads((EX / "ina181a2.json").read_text())
        d["doc"] = str(Path(d["doc"]).expanduser())
        f(d)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as t:
            json.dump(d, t, ensure_ascii=False)
        try:
            return csa_device.load(t.name, record=False)
        finally:
            os.unlink(t.name)

    def test_wrong_page_refused(self):
        with self.assertRaisesRegex(csa_device.DeviceError, "bw"):
            self.mutate(lambda d: d["params"]["bw"].update(page=9))

    def test_wrong_number_refused(self):
        # A2 bandwidth is 210 kHz; 350 is printed on p.8 but on the A1 line, not on 'A2 devices, CLOAD'
        with self.assertRaisesRegex(csa_device.DeviceError, "bw"):
            self.mutate(lambda d: d["params"]["bw"].update(printed="350"))

    def test_wrong_pin_refused(self):
        with self.assertRaisesRegex(csa_device.DeviceError, "REF = 1"):
            self.mutate(lambda d: d["pins"]["map"].update(REF="1"))   # 1 is REF on SC70, not SOT-23

    def test_missing_param_refused(self):
        with self.assertRaisesRegex(csa_device.DeviceError, "r_int: missing"):
            self.mutate(lambda d: d["params"].pop("r_int"))


def netlist(ref_variant="divider", extra=None):
    """INA181 (SOT-23: OUT 1, GND 2, IN+ 3, IN- 4, REF 5, VS 6) with a 1 mOhm shunt, 10 ohm + 1 uF input filter,
    REF variants, 100 ohm + 1 nF to an MCU ADC pin."""
    comps = {"U1": "INA181A2", "RS1": "1m", "R1": "10", "R2": "10", "C1": "1uF", "R5": "100", "C3": "1nF", "U2": "MCU"}
    nets = {"VBUS": [("RS1", "1"), ("R1", "1")], "LOAD": [("RS1", "2"), ("R2", "1")],
            "INP": [("R1", "2"), ("U1", "3"), ("C1", "1")], "INN": [("R2", "2"), ("U1", "4"), ("C1", "2")],
            "+5V": [("U1", "6")], "GND": [("U1", "2"), ("C3", "2"), ("U2", "2")],
            "CSA_OUT": [("U1", "1"), ("R5", "1")], "ADC_IN": [("R5", "2"), ("C3", "1"), ("U2", "1")], "VREF": [("U1", "5")]}
    if ref_variant == "divider":
        comps.update({"R3": "10k", "R4": "10k", "C2": "100n"})
        nets["+5V"] += [("R3", "1")]; nets["VREF"] += [("R3", "2"), ("R4", "1"), ("C2", "1")]; nets["GND"] += [("R4", "2"), ("C2", "2")]
    elif ref_variant == "refic":
        comps.update({"U3": "REF3025"})
        nets["VREF"] += [("U3", "2")]; nets["GND"] += [("U3", "3")]; nets["+5V"] += [("U3", "1")]
    elif ref_variant == "gnd":
        nets["GND"] += nets.pop("VREF")
    for ref, value, pairs in extra or []:
        comps[ref] = value
        for net, pin in pairs:
            nets.setdefault(net, []).append((ref, pin))
    return {"components": [{"ref": r, "value": v} for r, v in comps.items()],
            "nets": [{"name": n, "nodes": [{"ref": r, "pin": p} for r, p in nodes]} for n, nodes in nets.items()]}


PINS = {"OUT": "1", "GND": "2", "IN+": "3", "IN-": "4", "REF": "5", "VS": "6"}
RAILS = {"+5V": {"volts": 5.0, "basis": "test"}}


class CircuitWalk(unittest.TestCase):
    def test_divider(self):
        c = csa_circuit.walk(netlist(), "U1", PINS)
        self.assertEqual(c["input"]["shunt"]["ref"], "RS1")
        self.assertEqual(c["input"]["shunt"]["value"], 1e-3)
        self.assertEqual({k: v["ref"] for k, v in c["input"]["r_leg"].items()}, {"IN+": "R1", "IN-": "R2"})
        self.assertEqual([x["ref"] for x in c["input"]["c_diff"]], ["C1"])
        r = c["ref"][0]
        self.assertEqual(([x["ref"] for x in r["r_up"]], [x["ref"] for x in r["r_down"]], [x["ref"] for x in r["c"]]), (["R3"], ["R4"], ["C2"]))
        o = c["output"]
        self.assertEqual((o["r_series"]["ref"], [x["ref"] for x in o["c_at_far"]], [x["ref"] for x in o["ics"]]), ("R5", ["C3"], ["U2"]))
        self.assertEqual(c["unclassified"], [])

    def test_zero_ohm_link_to_the_shunt_and_unnamed_grounds(self):
        # 2026-12-05 E63 from orcad_pdf_nets.py --netlist: IN- reaches the shunt through a "*Short_0201" link (R74), and every ground
        # symbol is its own unnamed net '?gnd...'. Before: shunt not found, the REF pull-down read as a pull-up, caps unclassified.
        n = netlist()
        nets = {x["name"]: x for x in n["nets"]}
        nets["LOAD"]["nodes"] = [{"ref": "RS1", "pin": "2"}, {"ref": "R9", "pin": "a"}]
        n["nets"].append({"name": "MID", "nodes": [{"ref": "R9", "pin": "b"}, {"ref": "R2", "pin": "1"}]})
        n["components"].append({"ref": "R9", "value": "*Short_0201"})
        g = nets.pop("GND"); n["nets"].remove(g)
        for i, node in enumerate(g["nodes"]):                  # each ground node on its own unnamed symbol
            n["nets"].append({"name": f"?gndp1_{i}", "nodes": [node]})
        c = csa_circuit.walk(n, "U1", PINS)
        self.assertEqual(c["input"]["shunt"]["ref"], "RS1")
        self.assertEqual([x["ref"] for x in c["input"]["links"]], ["R9"])
        r = c["ref"][0]
        self.assertEqual(([x["ref"] for x in r["r_up"]], [x["ref"] for x in r["r_down"]], [x["ref"] for x in r["c"]]), (["R3"], ["R4"], ["C2"]))
        self.assertEqual([x["ref"] for x in c["output"]["c_at_far"]], ["C3"])
        self.assertTrue(c["assumptions"] and "unnamed ground" in c["assumptions"][0])

    def test_unknown_part_on_ref_is_listed_not_guessed(self):
        c = csa_circuit.walk(netlist(extra=[("D1", "BAT54", [("VREF", "1"), ("GND", "2")])]), "U1", PINS)
        # an IC-like part on REF is recorded as a driver; the calculation then refuses (needs its voltage)
        self.assertIn("D1", [i["ref"] for i in c["ref"][0]["ics"]])
        with self.assertRaisesRegex(csa_calc.CalcError, "IC and divider"):
            csa_calc.calc(c, dev(), {**RAILS, "VREF": {"volts": 2.5}}, [25.0], None)

    def test_unparsed_value_is_listed(self):
        n = netlist()
        next(x for x in n["components"] if x["ref"] == "R3")["value"] = "TBD"
        c = csa_circuit.walk(n, "U1", PINS)
        self.assertTrue(any(u["ref"] == "R3" for u in c["unclassified"]))

    def test_extra_part_on_out_far_net(self):
        c = csa_circuit.walk(netlist(extra=[("L1", "FB", [("ADC_IN", "1"), ("X", "2")])]), "U1", PINS)
        self.assertIn("L1", [i["ref"] for i in c["output"]["ics"]])


class SharedRef(unittest.TestCase):
    def test_three_csas_on_one_divider(self):
        n = netlist(extra=[("U8", "INA181A2", [("VREF", "5")]), ("U9", "INA181A2", [("VREF", "5")])])
        c = csa_circuit.walk(n, "U1", PINS)
        self.assertEqual([x["ref"] for x in c["ref"][0]["csa_loads"]], ["U8", "U9"])
        self.assertEqual(c["ref"][0]["ics"], [])
        r = {(s, k): v for s, k, v, u, src in csa_calc.calc(c, dev(), RAILS, [0.0], None)}
        self.assertAlmostEqual(r[("REF", "Vcm 0 V: error at OUT")], cc.ref_error_shared(2.5, 5e3, [(510e3, 0.0)] * 3))

    def test_other_part_on_ref_pin_number_is_a_driver(self):
        n = netlist(extra=[("U8", "INA240A2", [("VREF", "5")])])     # different part: not counted as a load
        c = csa_circuit.walk(n, "U1", PINS)
        self.assertEqual([x["ref"] for x in c["ref"][0]["ics"]], ["U8"])


class Calc(unittest.TestCase):
    def rows(self, variant="divider", vcm=(25.0,), imax=None, rails=RAILS, d="a2"):
        c = csa_circuit.walk(netlist(variant), "U1", PINS)
        return {(s, k): v for s, k, v, u, src in csa_calc.calc(c, dev(d), rails, list(vcm), imax)}

    def test_divider_ref_error_is_eq12(self):
        r = self.rows()
        self.assertAlmostEqual(r[("range", "Vref (Thevenin)")], 2.5)
        self.assertAlmostEqual(r[("REF", "Rx")], 5e3)
        # spec 7.1: A2 datasheet values (10 k + 500 k), Rx 5 k, Vcm 25 V, Vdiff 0 -> m*(25-2.5), m = C/(1+C) = 5/515
        self.assertAlmostEqual(r[("REF", "Vcm 25 V: error at OUT")], 5 / 515 * 22.5, places=12)

    def test_range_and_filters(self):
        r = self.rows(imax=20)
        self.assertAlmostEqual(r[("range", "I at swing to VS")], (5 - 0.03 - 2.5) / (50 * 1e-3))
        self.assertAlmostEqual(r[("range", "I at swing to GND")], (0.005 - 2.5) / (50 * 1e-3))
        self.assertAlmostEqual(r[("input", "fc differential")], 1 / (2 * math.pi * 20 * 1e-6))
        self.assertAlmostEqual(r[("input", "added gain error")], (1 - cc.ina181_gain_error_factor(10e3, 10)) * 100)
        self.assertAlmostEqual(r[("output", "fc")], 1 / (2 * math.pi * 100 * 1e-9))

    def test_ref_ic_needs_its_voltage(self):
        with self.assertRaisesRegex(csa_calc.CalcError, "give its voltage"):
            self.rows("refic")
        r = self.rows("refic", rails={**RAILS, "VREF": {"volts": 2.5, "basis": "REF3025 2.5 V"}})
        self.assertEqual(r[("REF", "Rx")], 0.0)

    def test_gnd_ref_unidirectional(self):
        r = self.rows("gnd")
        self.assertEqual(r[("range", "Vref (Thevenin)")], 0.0)

    def test_vs_voltage_never_guessed_from_name(self):
        with self.assertRaisesRegex(csa_calc.CalcError, r"\+5V"):
            self.rows(rails={})


class Select(unittest.TestCase):
    REQ = {"vs": 5.0, "i_pos": 20, "i_neg": 20, "p_shunt_max": 0.45, "vref": 2.5, "error_max_pct": 3.5, "bw_min": 100e3, "vcm": [12.0]}

    def test_datasheet_design_example_picks_a3(self):
        res = csa_select.select(self.REQ, [dev(v) for v in ("a1", "a2", "a3", "a4")])
        self.assertEqual(res["rs"], 1e-3)                         # p.30
        self.assertEqual(res["device"], "INA181A3")               # p.31

    def test_divider_respects_budget_or_says_buffer(self):
        req = copy.deepcopy(self.REQ)
        req["ref_divider"] = {"top_volts": 5.0, "error_max_pct": 0.5, "series": "E96", "vref_tol_pct": 0.5}
        res = csa_select.select(req, [dev("a3")])
        p = {"ri": 5e3, "rf": 500e3}
        for rx, ra, rb, vx, pct, worst in res["ref_divider"]:
            self.assertLessEqual(pct, 0.5)
            e = cc.ref_error("single_stage", p, rx, vx, 20e-3, 12.0)["total"]
            self.assertAlmostEqual(abs(e) / 100 / 20e-3 * 100, pct)
        req["ref_divider"]["error_max_pct"] = 1e-6
        res = csa_select.select(req, [dev("a3")])
        self.assertNotIn("ref_divider", res)
        self.assertTrue(any("buffer" in t for s, t in res["steps"]))


if __name__ == "__main__":
    unittest.main()
