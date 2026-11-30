import csv
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from eda_evidence import ParseError, compare, load_bom, load_bundle, load_netlist, query_component, sexpr, validate


SEXPR = '''(export (design (source "demo.kicad_sch") (tool "KiCad") (sheet (name "/")))
 (components (comp (ref "R1") (value "10k") (footprint "R_0603") (sheetpath (names "/")))
             (comp (ref "U1") (value "chip") (sheetpath (names "/"))))
 (nets (net (code "1") (name "SIG") (node (ref "R1") (pin "1")) (node (ref "U1") (pin "2")))
       (net (code "2") (name "GND") (node (ref "R1") (pin "2")))))'''
XML = '''<?xml version="1.0"?><export><design><source>demo.kicad_sch</source><tool>KiCad</tool><sheet><name>/</name></sheet></design>
<components><comp ref="R1"><value>10k</value><footprint>R_0603</footprint><sheetpath names="/"/></comp>
<comp ref="U1"><value>chip</value><sheetpath names="/"/></comp></components>
<nets><net code="1" name="SIG"><node ref="R1" pin="1"/><node ref="U1" pin="2"/></net>
<net code="2" name="GND"><node ref="R1" pin="2"/></net></nets></export>'''


class ParserTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write(self, name, text):
        path = self.root / name
        path.write_text(text)
        return path

    def test_kicad_sexpr_xml_and_bom_csv(self):
        sx = load_netlist(self.write("a.net", SEXPR))
        xml = load_netlist(self.write("b.xml", XML))
        self.assertEqual(compare(sx, xml)["split_left_nets"], {})
        bom = load_bom(self.write("b.csv", "Designator,Fitted,Quantity,Value,PartNumber\nR1,Fitted,1,10k,MPN\nU1,Not Fitted,0,,CHIP\n"))
        result = query_component(sx, "R1", bom)
        self.assertEqual(result["pins"][0]["net"], "SIG")
        self.assertEqual(query_component(sx, "U1", bom)["bom"]["population"], "not_fitted")
        self.assertEqual(validate(sx, bom)["counts"]["endpoints"], 3)

    def test_ipc_partition_split_and_alias(self):
        ipc = "P  VER IPC-D-356A\nP  NNAME1     SIG\n"
        for net, ref, pin in [("NNAME1", "R1", "1"), ("NNAME1", "U1", "2"), ("GND", "R1", "2")]:
            ipc += f"327{net:<17}{ref:<6}-{pin:<3}        PA01X 000001Y000001\n"
        board = load_netlist(self.write("b.ipc", ipc))
        schematic = load_netlist(self.write("a.net", SEXPR))
        self.assertEqual(compare(board, schematic)["split_left_nets"], {})
        altered = SEXPR.replace('(node (ref "U1") (pin "2"))', '')
        altered = altered.replace('(net (code "2")', '(net (code "3") (name "OTHER") (node (ref "U1") (pin "2"))) (net (code "2")')
        split = compare(board, load_netlist(self.write("split.net", altered)))
        self.assertIn("SIG", split["split_left_nets"])

    def test_reject_ambiguous_or_invalid_inputs(self):
        self.assertEqual(sexpr('(export (design (source "(")))')[1][1][1], '(')
        with self.assertRaises(ParseError):
            sexpr('(export (design)')
        bad = self.write("bad.csv", "Designator,Quantity\nR1-R4,4\n")
        with self.assertRaises(ParseError):
            load_bom(bad)
        bad.write_text("Designator,Quantity\nR1,2\n")
        self.assertEqual(len(load_bom(bad)["quantity_differences"]), 1)
        bad.write_text("Designator,Quantity\nR1,two\n")
        with self.assertRaises(ParseError):
            load_bom(bad)

    def test_whitespace_grouped_designators_are_opt_in(self):
        bom_path = self.write("grouped.csv", "Part Reference,Quantity\nC1 C2 C3,3\n")
        with self.assertRaises(ParseError):
            load_bom(bom_path, columns={"designator": "Part Reference"})
        parsed = load_bom(bom_path, columns={"designator": "Part Reference", "designator_separator": "whitespace"})
        self.assertEqual([row["ref"] for row in parsed["entries"]], ["C1", "C2", "C3"])

    def test_pdf_and_zip_bundle_with_source_provenance(self):
        pdf = self.root / "drawing.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        archive = self.root / "design.zip"
        ipc = "P  VER IPC-D-356A\n"
        for net, ref, pin in [("SIG", "R1", "1"), ("SIG", "U1", "2"), ("GND", "R1", "2")]:
            ipc += f"327{net:<17}{ref:<6}-{pin:<3}        PA01X 000001Y000001\n"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("eda/board.net", SEXPR)
            z.writestr("assembly/board.csv", "Designator,Fitted,Quantity,Value\nR1,Fitted,1,10k\nU1,Not Fitted,0,\n")
            z.writestr("pcb/board.ipc", ipc)
            z.writestr("../unused.txt", "ignore")
        result = load_bundle(archive, pdf, component="R1")
        self.assertEqual(result["validation"]["counts"]["components"], 2)
        self.assertEqual(result["connectivity_comparison"]["common_endpoints"], 3)
        self.assertEqual(result["component"]["bom"]["population"], "fitted")
        self.assertIn("design.zip!eda/board.net", result["component"]["netlist_source"]["path"])
        self.assertNotIn("schematic-bundle-", str(result))
        with zipfile.ZipFile(archive, "a") as z:
            z.writestr("other.net", SEXPR)
        with self.assertRaises(ParseError):
            load_bundle(archive, pdf)
        selected = load_bundle(archive, pdf, netlist_entry="eda/board.net")
        self.assertEqual(selected["validation"]["counts"]["nets"], 2)

    def test_native_json_preprocess_and_pdf_bom_bundle(self):
        native = {
            "format": "orcad-dsn-native", "design_source": "board.DSN", "tool": "OrCAD Capture DSN (Python)",
            "sheets": ["PAGE1"],
            "components": [
                {"ref": "R1", "value": "10k", "footprint": "R_0603", "sheet": "PAGE1", "fields": {}},
                {"ref": "U1", "value": "chip", "footprint": "", "sheet": "PAGE1", "fields": {}},
            ],
            "nets": [
                {"name": "SIG", "code": "1", "nodes": [{"ref": "R1", "pin": "1"}, {"ref": "U1", "pin": "2"}]},
                {"name": "GND", "code": "2", "nodes": [{"ref": "R1", "pin": "2"}]},
            ],
        }
        native_path = self.root / "netlist.json"
        native_path.write_text(json.dumps(native), encoding="utf-8")
        loaded = load_netlist(native_path)
        self.assertEqual(loaded["format"], "orcad-dsn-native")
        self.assertEqual(query_component(loaded, "R1")["pins"][0]["net"], "SIG")

        archive = self.root / "native-package.zip"
        ipc = "P  VER IPC-D-356A\n"
        for net, ref, pin in [("SIG", "R1", "1"), ("SIG", "U1", "2"), ("GND", "R1", "2")]:
            ipc += f"327{net:<17}{ref:<6}-{pin:<3}        PA01X 000001Y000001\n"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("eda/netlist.json", native_path.read_text(encoding="utf-8"))
            z.writestr("assembly/board.csv", "Designator,Fitted,Quantity,Value\nR1,Fitted,1,10k\nU1,Not Fitted,0,\n")
            z.writestr("pcb/board.ipc", ipc)
        pdf = self.root / "drawing.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        result = load_bundle(archive, pdf, component="R1")
        self.assertEqual(result["validation"]["counts"]["components"], 2)
        self.assertEqual(result["connectivity_comparison"]["common_endpoints"], 3)
        self.assertEqual(result["component"]["bom"]["population"], "fitted")
        self.assertIn("native-package.zip!eda/netlist.json", result["component"]["netlist_source"]["path"])


if __name__ == "__main__":
    unittest.main()
