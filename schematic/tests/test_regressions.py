import contextlib
import io
import json
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import altium_native as al
import orcad_native as orc
import eda_evidence as ev
import eda_netlist as ex
from eda_common import ArchiveReader


def stream(records):
    records = [{"HEADER": "Protel Schematic"}, *records]
    out = bytearray()
    for row in records:
        data = ("|" + "|".join(f"{k}={v}" for k, v in row.items()) + "|\0").encode()
        out.extend(struct.pack("<I", len(data)) + data)
    return bytes(out)


class FakeOle:
    def __init__(self, path):
        self.raw = Path(path).read_bytes()
    def openstream(self, name):
        return io.BytesIO(self.raw)
    def exists(self, name):
        return False
    def close(self):
        pass


def component(rows, ref, x, y, **settings):
    owner = len(rows)
    rows.extend([{"RECORD": 1, **settings},
                 {"RECORD": 34, "OWNERINDEX": owner, "NAME": "Designator", "TEXT": ref},
                 {"RECORD": 2, "OWNERINDEX": owner, "DESIGNATOR": "1", "LOCATION.X": x, "LOCATION.Y": y}])
    return owner


def label(x, y, name, kind=25):
    return {"RECORD": kind, "LOCATION.X": x, "LOCATION.Y": y, "TEXT": name}


class RegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def native(self, rows, name="sheet.SchDoc"):
        path = self.root / name
        path.write_bytes(stream(rows))
        with patch.object(al.olefile, "OleFileIO", FakeOle):
            return al.parse_altium_sheet(path)

    def model(self):
        return {"schema_version": "1.0", "format": "altium-native", "components": [{"ref": "R1"}],
                "nets": [{"name": "A", "nodes": [{"ref": "R1", "pin": "1"}]}],
                "source": {"archive_sha256": "original", "path": "design.zip!sheet.SchDoc"}}

    def test_bom_dnp_polarity_extras_and_roundtrip(self):
        bom = ev.load_bom(self.write("b.csv", "Board title\nDesignator,DNP,Quantity,Alternate MPN\nSH-J1,Yes,0,ALT\nR2,No,1,ALT2\n"))
        self.assertEqual([r["population"] for r in bom["entries"]], ["not_fitted", "fitted"])
        self.assertEqual(bom["entries"][0]["extra_fields"][0]["value"], "ALT")
        path = self.write("bom.json", json.dumps(bom))
        loaded = ev.load_bom(path)
        self.assertEqual(loaded["source"], bom["source"])
        self.assertEqual(loaded["entries"], bom["entries"])
        self.assertEqual(loaded["artifact_source"]["path"], str(path))

    def test_bom_range_invalid_quantity_and_dni_mapping(self):
        for ref in ("R1-R4", "R1-4", "C1~C4"):
            with self.assertRaises(ev.ParseError):
                ev.load_bom(self.write("b.csv", f"Designator,Quantity\n{ref},4\n"))
        for qty in ("nan", "inf", "-1", "1.5"):
            with self.assertRaises(ev.ParseError):
                ev.load_bom(self.write("b.csv", f"Designator,Quantity\nR1,{qty}\n"))
        path = self.write("b.csv", "Part Reference,Value\nR1 R2,DNI\n")
        bom = ev.load_bom(path, columns={"designator_separator": "whitespace", "dni_fields": ["value"]})
        self.assertEqual([r["population"] for r in bom["entries"]], ["not_fitted"]*2)

    def test_ipc_full_pin_and_raw_records_roundtrip(self):
        text = "P  VER IPC-D-356A\nP  UNITS CUST 0\n"
        for name, pin in (("A", "AA10"), ("B", "AA11")):
            text += f"327{name:<17}{'U1':<6}-{pin:<4}       PA01X000001Y000002\n"
        text += "379original extra record\n"
        data = ev.load_netlist(self.write("a.ipc", text))
        self.assertEqual([n["nodes"][0]["pin"] for n in data["nets"]], ["AA10", "AA11"])
        self.assertEqual(ev.validate(data)["multi_net_endpoints"], [])
        self.assertEqual(data["records"][-1]["raw"], "379original extra record")
        loaded = ev.load_netlist(self.write("ipc.json", json.dumps(data)))
        self.assertEqual(loaded["records"], data["records"])

    def test_json_provenance_schema_types_and_kicad(self):
        data = self.model()
        path = self.write("n.json", json.dumps(data))
        self.assertEqual(ev.load_netlist(path)["source"], data["source"])
        data["format"] = "kicad-sexpr"
        self.assertEqual(ev.load_netlist(self.write("n.json", json.dumps(data)))["format"], "kicad-sexpr")
        for mutation in (lambda d: d.update(schema_version="future"),
                         lambda d: d["components"][0].update(ref=123),
                         lambda d: d["nets"][0]["nodes"][0].update(pin=1),
                         lambda d: d.update(sheets={})):
            bad = self.model(); mutation(bad)
            with self.assertRaises(ev.ParseError):
                ev.load_netlist(self.write("bad.json", json.dumps(bad)))

    def test_cli_validation_does_not_pass_conflict(self):
        data = self.model()
        data["nets"].append({"name": "B", "nodes": [{"ref": "R1", "pin": "1"}]})
        path = self.write("n.json", json.dumps(data))
        for command in ("inspect", "verify"):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ev.main([command, str(path)]), 1)

    def test_comparison_keeps_excluded_endpoint_identities(self):
        a = self.model(); b = self.model()
        a["nets"].append({"name": "B", "nodes": [{"ref": "R1", "pin": "1"}]})
        b["nets"][0]["nodes"].append({"ref": "R1", "pin": "2"})
        comparison = ev.compare(a, b)
        self.assertEqual(comparison["ambiguous_endpoint_details"][0]["endpoint"], ["R1", "1"])
        self.assertEqual(comparison["right_only_endpoint_details"][0]["endpoint"], ["R1", "2"])

    def test_explicit_missing_ipc_is_error(self):
        archive = self.root / "a.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("n.json", json.dumps(self.model()))
            z.writestr("b.csv", "Designator\nR1\n")
        with self.assertRaises(ev.ParseError):
            ev.load_bundle(archive, self.write("a.pdf", "%PDF-1.4\n"), ipc_entry="missing.ipc")

    def test_utf8_override_and_empty_sexpr(self):
        records = al.read_records(stream([{"RECORD": 25, "TEXT": "fallback", "%UTF8%TEXT": "power"}]))
        self.assertEqual(records[1]["TEXT"], "power")
        with self.assertRaises(ev.ParseError): ev.sexpr("()")

    def test_xml_entities_rejected_in_utf16(self):
        path = self.root / "a.xml"
        path.write_bytes('<!DOCTYPE export [<!ENTITY x "text">]><export/>'.encode('utf-16'))
        with self.assertRaises(ev.ParseError): ev.load_netlist(path, "kicad-xml")

    def test_bom_mechanical_refs_and_formula_diagnostics(self):
        data = ev.load_bom(self.write("b.csv", "Designator,Quantity,Note\n!PCB1,1,=A1\n"))
        self.assertEqual(data["entries"][0]["ref"], "!PCB1")
        self.assertEqual(data["entries"][0]["extra_fields"][0]["value"], "=A1")
        self.assertEqual(data["completeness"], "partial")

    def test_altium_additional_failure_is_visible(self):
        rows = []; component(rows, "R1", 0, 0); rows.append(label(0, 0, "A"))
        path = self.root / "a.SchDoc"; path.write_bytes(stream(rows))
        class AdditionalOle(FakeOle):
            def exists(self, name): return name == "Additional"
            def openstream(self, name):
                return io.BytesIO(b"broken") if name == "Additional" else super().openstream(name)
        with patch.object(al.olefile, "OleFileIO", AdditionalOle): result = al.parse_altium_sheet(path)
        self.assertEqual(result["completeness"], "partial")
        self.assertEqual(result["diagnostics"][0]["code"], "altium_additional")

    def test_legacy_and_explicit_partial_cannot_pass_verify(self):
        for legacy in (False, True):
            data = self.model()
            if legacy: data.pop("schema_version")
            else: data["completeness"] = "partial"
            path = self.write("a.json", json.dumps(data))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ev.main(["verify", str(path)]), 1)

    def test_altium_active_display_and_part_only(self):
        rows = []
        owner = component(rows, "J1", 0, 0, DISPLAYMODE=0, CURRENTPARTID=1)
        rows.extend([label(0, 0, "GOOD"),
                     {"RECORD": 2, "OWNERINDEX": owner, "DESIGNATOR": 1, "OWNERPARTDISPLAYMODE": 1, "LOCATION.X": 100},
                     label(100, 0, "BAD_MODE"),
                     {"RECORD": 2, "OWNERINDEX": owner, "DESIGNATOR": 1, "OWNERPARTID": 2, "LOCATION.X": 200},
                     label(200, 0, "BAD_PART")])
        result = self.native(rows)
        self.assertEqual([n["name"] for n in result["nets"]], ["GOOD"])

    def test_altium_alias_port_comment_and_junction(self):
        rows = []
        owner = component(rows, "R1", 0, 0)
        rows.extend([{"RECORD": 41, "OWNERINDEX": owner, "NAME": "Comment", "TEXT": "10k"}, label(0, 0, "SIG"), label(0, 0, "ALIAS")])
        component(rows, "R2", 100, 0); rows.append(label(100, 0, "SIG"))
        component(rows, "U1", 0, 100); rows.append(label(0, 100, "PORT", 18))
        component(rows, "R3", 0, 200); component(rows, "R4", 50, 150)
        rows.extend([{"RECORD": 27, "LOCATIONCOUNT": 2, "X1": 0, "Y1": 200, "X2": 100, "Y2": 200},
                     {"RECORD": 27, "LOCATIONCOUNT": 2, "X1": 50, "Y1": 150, "X2": 50, "Y2": 250},
                     {"RECORD": 29, "LOCATION.X": 50, "LOCATION.Y": 200}])
        data = self.native(rows)
        self.assertEqual(data["components"][0]["value"], "10k")
        self.assertEqual(len(ev.query_net(data, "SIG")["net"]["nodes"]), 2)
        self.assertIn("ALIAS", ev.query_net(data, "SIG")["net"]["aliases"])
        self.assertEqual(len(ev.query_net(data, "PORT")["net"]["nodes"]), 1)
        self.assertTrue(any({"R3", "R4"} == {n["ref"] for n in net["nodes"]} for net in data["nets"]))
        without = self.native(rows[:-1], "no-dot.SchDoc")
        self.assertFalse(any({"R3", "R4"} <= {n["ref"] for n in net["nodes"]} for net in without["nets"]))

    def test_altium_flat_scope_does_not_short_local_names(self):
        for sheet, ref in (("a", "R1"), ("b", "R2")):
            rows = []; component(rows, ref, 0, 0); rows.append(label(0, 0, "LOCAL"))
            component(rows, ref+"P", 100, 0); rows.append(label(100, 0, "GLOBAL_PORT", 18))
            (self.root / f"{sheet}.SchDoc").write_bytes(stream(rows))
        project = self.write("board.PrjPcb", "HierarchyMode=0\nDocumentPath=a.SchDoc\nDocumentPath=b.SchDoc\n")
        with patch.object(al.olefile, "OleFileIO", FakeOle): data = al.altium_project(project)
        self.assertEqual(data["scope"], "flat")
        self.assertEqual(len(data["nets"]), 3)
        self.assertEqual(len(ev.query_net(data, "GLOBAL_PORT")["net"]["nodes"]), 2)
        with self.assertRaises(ev.ParseError): ev.query_net(data, "LOCAL")

    def test_archive_limits_collision_and_traversal(self):
        archive = self.root / "a.zip"
        with zipfile.ZipFile(archive, "w") as z: z.writestr("large", "12345")
        with zipfile.ZipFile(archive) as z:
            with self.assertRaises(ValueError): ArchiveReader(z, member_limit=4).read("large")
        with zipfile.ZipFile(archive) as z:
            reader = ArchiveReader(z, total_limit=7)
            reader.read("large")
            with self.assertRaises(ValueError): reader.read("large")
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("A", "a"); z.writestr("a", "b")
        with zipfile.ZipFile(archive) as z:
            with self.assertRaises(ValueError): ArchiveReader(z)
        with self.assertRaises(ValueError): ex._safe_member("../escape")

    def test_zip_dependency_paths_hashes_and_no_temporary_locators(self):
        archive = self.root / "a.zip"
        rows = []; component(rows, "R1", 0, 0); rows.append(label(0, 0, "A"))
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("Project/board.PrjPcb", "HierarchyMode=0\nDocumentPath=../Sheets/sheet.SchDoc\n")
            z.writestr("Sheets/sheet.SchDoc", stream(rows))
        with patch.object(al.olefile, "OleFileIO", FakeOle):
            data = ex.export_design(archive)
        self.assertEqual(len(data["upstream_sources"]), 2)
        self.assertIn("!Sheets/sheet.SchDoc", data["components"][0]["source"]["file"])
        self.assertNotIn("native-eda-", json.dumps(data))
        self.assertEqual(ev.load_netlist(self.write("n.json", json.dumps(data)))["source"], data["source"])

    def test_orcad_unnamed_scoped_nets_and_occurrences(self):
        path = self.write("a.DSN", "fixture")
        pages = []
        for page, pin_name in (("P1", "1"), ("P2", "2")):
            pages.append({"name": page, "net_table": {10: ["LOCAL"]}, "wires": [
                {"id": 1, "net_id": 10, "bus": False, "aliases": []},
                {"id": 2, "net_id": 20, "bus": False, "aliases": []}],
                "instances": [{"reference": "U1", "package": "chip", "source_package": "chip", "section": int(pin_name)-1,
                    "value_idx": 0, "db_id": page, "pins": [{"index": 1, "wire_id": 1, "net_id": 10}, {"index": 2, "wire_id": 2, "net_id": 20}]}]})
        class Ole:
            def __init__(self, _): pass
            def listdir(self): return [["Library"], ["Cache"], ["Views", "ROOT", "Pages", "P1"], ["Views", "ROOT", "Pages", "P2"]]
            def openstream(self, _): return io.BytesIO(b"")
            def close(self): pass
        package = {"chip": {"devices": [{"pins": ["1", "3"], "ignored": []}, {"pins": ["2", "4"], "ignored": []}]}}
        with patch.object(orc.olefile, "OleFileIO", Ole), patch.object(orc, "parse_library_strings", return_value=(["chip"], "ROOT")), \
             patch.object(orc, "parse_cache", return_value=package), patch.object(orc, "parse_page", side_effect=pages):
            data = orc.parse_orcad(path)
        self.assertEqual(len(data["nets"]), 4)
        self.assertEqual(len(data["components"][0]["occurrences"]), 2)
        self.assertEqual({n["pin"] for net in data["nets"] for n in net["nodes"]}, {"1", "2", "3", "4"})
        self.assertEqual(data["completeness"], "complete")

    def test_pdf_vector_netlist_json_roundtrip_and_partial_status(self):
        payload = {
            "schema_version": "1.0",
            "parser_version": "0.2.1-pdf-orcad",
            "format": "orcad-pdf-vector",
            "completeness": "partial",
            "source": {"path": "/raw/board.pdf", "sha256": "a" * 64, "pages": [1], "tool": "orcad_pdf_nets.py"},
            "upstream_sources": [{"path": "/raw/board.pdf", "sha256": "a" * 64}],
            "sheets": ["page_1"],
            "components": [{"ref": "U7", "value": "INA181", "footprint": "", "sheet": "page_1", "fields": {"dni": False}}],
            "nets": [{"name": "VS_AP", "code": "", "aliases": [], "source": {"file": "/raw/board.pdf", "pages": [1]},
                      "nodes": [{"ref": "U7", "pin": "4", "pinfunction": "IN+", "pintype": "", "source": {"file": "/raw/board.pdf", "page": 1}}]}],
            "diagnostics": [{"code": "pdf_vector_partial", "message": "Reconstructed from PDF only", "severity": "unsupported", "source": {"pages": [1]}}],
        }
        p = self.write("board.netlist.json", json.dumps(payload))
        loaded = ev.load_netlist(p)
        self.assertEqual(loaded["format"], "orcad-pdf-vector")
        self.assertEqual(loaded["completeness"], "partial")
        self.assertEqual(loaded["source"]["sha256"], "a" * 64)
        self.assertFalse(any(d["code"] == "legacy_json" for d in loaded["diagnostics"]))
        self.assertEqual(ev.validate(loaded)["status"], "partial")
        q = ev.query_component(loaded, "U7")
        self.assertEqual(q["pins"][0]["pinfunction"], "IN+")
        self.assertEqual(ev.main(["inspect", str(p)]), 0)
        self.assertEqual(ev.main(["verify", str(p)]), 1)


if __name__ == "__main__":
    unittest.main()
