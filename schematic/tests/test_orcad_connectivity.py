import struct
import unittest
from collections import defaultdict
from pathlib import Path

import orcad_native as o


def connector_record(kind, name_index=0, orientation=4):
    type_id = {"globals": 37, "off_page": 38, "ports": 23}[kind]
    symbol_type = {"globals": 33, "off_page": 35, "ports": 34}[kind]
    symbol = b"SYMBOL"
    body = struct.pack("<IIH", name_index, 1, len(symbol)) + symbol + b"\0"
    body += struct.pack("<I6h4BHB", 42, 100, 200, 120, 240, 200, 100,
                        0, orientation, 0, 0, 0, symbol_type)
    if kind == "ports":
        body += bytes(9)
    count = 3 if kind == "ports" else 2
    size = count * 9 + 3 + len(body)
    prefix = b"".join(struct.pack("<BII", type_id, size - n*9 - 9, 0) for n in range(count))
    return prefix + struct.pack("<Bh", type_id, 0) + body


class OrCADConnectivityTests(unittest.TestCase):
    def setup_model(self, specs):
        strings = []
        pages = []
        nodes, aliases = defaultdict(list), defaultdict(set)
        for folder, page_name, nets, connectors in specs:
            page_key = f"Views/{folder}/Pages/{page_name}"
            page = {"name": page_name, "stream": page_key, "net_table": nets,
                    "connectors": [], "connector_counts": {}}
            for net_id, names in nets.items():
                nodes[(page_key, net_id)].append({"ref": page_name, "pin": str(net_id)})
                aliases[(page_key, net_id)].update(names)
            for kind, name in connectors:
                index = len(strings); strings.append(name)
                c = o.parse_connector(o.Reader(connector_record(kind, index)), kind)
                page["connectors"].append(c)
                page["connector_counts"][kind] = page["connector_counts"].get(kind, 0) + 1
            pages.append(page)
        return pages, strings, nodes, aliases

    def resolve(self, model):
        diagnostics = []
        nets, connectors = o.resolve_connectivity(*model, diagnostics, Path("fixture.DSN"))
        return nets, connectors, diagnostics

    def test_connector_binary_fields_and_frame_end(self):
        for kind in ("globals", "off_page", "ports"):
            with self.subTest(kind=kind):
                blob = connector_record(kind, 7)
                r = o.Reader(blob + b"next")
                c = o.parse_connector(r, kind)
                self.assertEqual((c["x"], c["y"]), (200, 100))
                self.assertEqual(c["name_index"], 7)
                self.assertEqual(c["symbol"], "SYMBOL")
                self.assertEqual(c["orientation"], 4)
                self.assertEqual(r.read(4), b"next")
                self.assertEqual((c["offset"], c["end"]), (0, len(blob)))

    def test_truncated_wrong_kind_and_bad_boundary_fail(self):
        blob = connector_record("globals")
        for broken in (blob[:-1], blob[:10], blob[:1] + struct.pack("<I", 999999) + blob[5:]):
            with self.subTest(length=len(broken)), self.assertRaises(o.ParseError):
                o.parse_connector(o.Reader(broken), "globals")
        with self.assertRaises(o.ParseError):
            o.parse_connector(o.Reader(blob), "off_page")

    def test_equal_local_names_are_not_cross_page_connections(self):
        model = self.setup_model([("F", "A", {1: ["CLK"]}, []),
                                  ("F", "B", {1: ["CLK"]}, [])])
        nets, _, diagnostics = self.resolve(model)
        self.assertEqual(len(nets), 2)
        self.assertNotEqual(nets[0]["name"], nets[1]["name"])
        self.assertEqual(diagnostics, [])

    def test_offpage_requires_interfaces_on_both_pages(self):
        model = self.setup_model([("F", "A", {1: ["CLK"]}, [("off_page", "CLK")]),
                                  ("F", "B", {1: ["CLK"]}, [])])
        self.assertEqual(len(self.resolve(model)[0]), 2)

    def test_offpage_connects_only_within_folder_and_keeps_evidence(self):
        model = self.setup_model([("F", "A", {1: ["CLK"]}, [("off_page", "CLK")]),
                                  ("F", "B", {2: ["CLK"]}, [("off_page", "CLK")]),
                                  ("OTHER", "C", {3: ["CLK"]}, [("off_page", "CLK")])])
        nets, connectors, diagnostics = self.resolve(model)
        self.assertEqual(len(nets), 2)
        merged = next(n for n in nets if len(n["nodes"]) == 2)
        self.assertEqual({n["ref"] for n in merged["nodes"]}, {"A", "B"})
        self.assertEqual(merged["joins"][0]["rule"], "folder_off_page")
        self.assertEqual(len(merged["joins"][0]["connectors"]), 2)
        self.assertEqual(len(merged["source"]["local_nets"]), 2)
        self.assertTrue(all(c["status"] == "resolved" for c in connectors))
        self.assertEqual(diagnostics, [])

    def test_global_identifier_connects_alias_without_duplicate_symbol(self):
        model = self.setup_model([("F", "A", {1: ["DGND"]}, [("globals", "DGND")]),
                                  ("F", "B", {2: ["DGND"]}, [])])
        nets, _, diagnostics = self.resolve(model)
        self.assertEqual(len(nets), 1)
        self.assertEqual(nets[0]["joins"][0]["rule"], "global_alias")
        self.assertEqual(diagnostics, [])

    def test_same_page_alias_bridge_to_offpage_identifier(self):
        model = self.setup_model([("F", "A", {1: ["CLK", "ALT"], 2: ["ALT"]}, [("off_page", "CLK")]),
                                  ("F", "B", {3: ["CLK"]}, [("off_page", "CLK")])])
        nets, _, _ = self.resolve(model)
        self.assertEqual(len(nets), 1)
        self.assertEqual(len(nets[0]["nodes"]), 3)
        self.assertEqual(set(nets[0]["aliases"]), {"CLK", "ALT"})

    def test_unknown_name_and_unattached_connector_stay_unresolved(self):
        model = self.setup_model([("F", "A", {1: ["CLK"]}, [("off_page", "OTHER")])])
        _, connectors, diagnostics = self.resolve(model)
        self.assertEqual(connectors[0]["status"], "unresolved")
        self.assertEqual(diagnostics[0]["code"], "orcad_connector_attachment")
        model[0][0]["connectors"][0]["name_index"] = 999
        self.assertEqual(self.resolve(model)[2][0]["code"], "orcad_connector_name")

    def test_hierarchy_and_incomplete_inventory_cannot_be_complete(self):
        model = self.setup_model([("F", "A", {1: ["CLK"]}, [("ports", "CLK")])])
        _, connectors, diagnostics = self.resolve(model)
        self.assertEqual(connectors[0]["status"], "unresolved")
        self.assertEqual(diagnostics[0]["code"], "orcad_hierarchy")
        model[0][0]["connectors"] = []
        self.assertEqual(self.resolve(model)[2][0]["code"], "orcad_connectors")

    def test_power_override_is_not_silently_joined(self):
        model = self.setup_model([("F", "A", {1: ["GND"]}, [("globals", "GND")]),
                                  ("F", "B", {2: ["GND"]}, [("globals", "GND")])])
        model[1].extend(["Name", "ISOLATED_GND"])
        model[0][0]["connectors"][0]["properties"] = [(2, 3)]
        nets, connectors, diagnostics = self.resolve(model)
        self.assertEqual(len(nets), 2)
        self.assertEqual(connectors[0]["status"], "unresolved")
        self.assertEqual(diagnostics[0]["code"], "orcad_connector_override")


if __name__ == "__main__":
    unittest.main()
