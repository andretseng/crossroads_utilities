"""Opt-in, read-only corpus checks: SCHEMATIC_CORPUS=/path/to/Downloads."""
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

import eda_evidence as ev
import eda_netlist as ex


CORPUS = os.environ.get("SCHEMATIC_CORPUS")


@unittest.skipUnless(CORPUS, "Set SCHEMATIC_CORPUS for the local TI packages")
class LocalCorpusTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(CORPUS)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)

    def member(self, archive, entry, name):
        with zipfile.ZipFile(self.base / archive) as z:
            path = self.out / name
            path.write_bytes(z.read(entry))
        return path

    def check_pair(self, schematic, ipc, expected_common):
        pcb = ev.load_netlist(ipc)
        self.assertEqual(ev.validate(schematic)["multi_net_endpoints"], [])
        result = ev.compare(pcb, schematic)
        self.assertEqual(result["common_endpoints"], expected_common)
        self.assertEqual(result["left_only_endpoints"], 0)
        self.assertEqual(result["ambiguous_common_endpoints"], 0)
        saved = self.out / "netlist.json"
        saved.write_text(json.dumps(schematic))
        reloaded = ev.load_netlist(saved)
        self.assertEqual(reloaded["nets"], schematic["nets"])
        self.assertEqual(reloaded["source"], schematic["source"])
        self.assertEqual(reloaded["upstream_sources"], schematic["upstream_sources"])
        return result

    def check_bom(self, path, expected, columns=None):
        bom = ev.load_bom(path, columns=columns)
        self.assertEqual(len(bom["entries"]), expected)
        self.assertTrue(all("raw_cells" in row and "extra_fields" in row for row in bom["entries"]))
        saved = self.out / "bom.json"
        saved.write_text(json.dumps(bom))
        self.assertEqual(ev.load_bom(saved)["entries"], bom["entries"])

    def test_mcu178e2(self):
        base = self.base / "MCU178_Design_File_Package/MCU178E2"
        schematic = ex.export_design(base / "MCU178E2.PrjPCB")
        ipc = base / "Project Outputs/Gerber_NCdrills_IPC/MCU178E2.ipc"
        result = self.check_pair(schematic, ipc, 654)
        self.assertEqual(result["split_left_nets"], {})
        self.assertEqual(result["merged_left_nets"], {})
        self.check_bom(base / "Project Outputs/MCU178E2(001)_BOM.xlsx", 206)

    def test_proc193_boards(self):
        for board, endpoints, bom_count, ipc_tail in (
            ("PROC193A", 3340, 985, "GerberNCdrills/PROC193A.ipc"),
            ("PROC193E2", 3020, 863, "IPC-D-356A Netlist/PROC193E2_IPC-D-356A Netlist.ipc"),
        ):
            with self.subTest(board=board):
                base = f"sprcal3b/sprcal3/{board}"
                schematic = ex.export_zip(self.base / "sprcal3c.zip", base + "/AM261x_LP.PrjPcb")
                ipc = self.member("sprcal3c.zip", base + "/Project Outputs for AM261x_LP/Fabrication/" + ipc_tail, board + ".ipc")
                result = self.check_pair(schematic, ipc, endpoints)
                self.assertEqual(result["split_left_nets"], {})
                self.assertEqual(result["merged_left_nets"], {})
                bom = self.member("sprcal3c.zip", base + f"/Project Outputs for AM261x_LP/{board}_BOM.xlsx", board + ".xlsx")
                self.check_bom(bom, bom_count)
                self.assertNotIn("native-eda-", json.dumps(schematic))

    def test_proc190a_cross_page_connectivity(self):
        schematic = ex.export_zip(self.base / "sprr511a.zip", "sprr511A/A/PROC190A_SCH.DSN")
        ipc = self.member("sprr511a.zip", "sprr511A/A/PROC190A_IPC.ipc", "a.ipc")
        result = self.check_pair(schematic, ipc, 4924)
        self.assertEqual(result["right_only_endpoints"], 0)
        self.assertEqual(result["merged_left_nets"], {})
        self.assertEqual(result["split_left_nets"], {})
        self.assertEqual(schematic["completeness"], "complete")
        self.assertEqual(schematic["diagnostics"], [])
        connectors = schematic["connectors"]
        self.assertEqual(len(connectors), 1859)
        self.assertEqual(sum(c["kind"] == "globals" for c in connectors), 1044)
        self.assertEqual(sum(c["kind"] == "off_page" for c in connectors), 815)
        self.assertTrue(all(c["status"] == "resolved" for c in connectors))
        cc1 = ev.query_net(schematic, "USBC_CONN2_CC1")["net"]
        self.assertEqual({(n["ref"], n["pin"]) for n in cc1["nodes"]},
                         {("J25", "A5"), ("U129", "45"), ("C305", "1"), ("D8", "1")})
        self.assertGreater(len({n["source"]["page"] for n in cc1["nodes"]}), 1)
        self.assertTrue(any(j["rule"] == "folder_off_page" for j in cc1["joins"]))
        self.assertTrue(all(j["connectors"] for j in cc1["joins"] if j["rule"] != "page_alias"))
        saved = self.out / "netlist.json"
        self.assertEqual(ev.load_netlist(saved)["connectors"], connectors)
        bom = self.member("sprr511a.zip", "sprr511A/A/PROC190A_BOM.xlsx", "a.xlsx")
        self.check_bom(bom, 1552, {"designator_separator": "whitespace", "dni_fields": ["value", "part_number"]})

    def test_proc190e1_cross_page_connectivity(self):
        schematic = ex.export_zip(self.base / "sprr511a.zip", "sprr511A/E1/PROC190E1_SCH.DSN")
        ipc = self.member("sprr511a.zip", "sprr511A/E1/PROC190E1_BRD.ipc", "e1.ipc")
        result = self.check_pair(schematic, ipc, 4887)
        self.assertEqual(result["right_only_endpoints"], 0)
        self.assertEqual(result["split_left_nets"], {})
        self.assertEqual(result["merged_left_nets"], {})
        self.assertEqual(schematic["completeness"], "complete")
        self.assertEqual(schematic["diagnostics"], [])
        self.assertEqual(len(schematic["connectors"]), 1840)
        self.assertTrue(all(c["status"] == "resolved" for c in schematic["connectors"]))


if __name__ == "__main__":
    unittest.main()
