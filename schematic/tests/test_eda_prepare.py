"""Tests for eda_prepare.py covering Track A, Track B, flat sidecar RAW/ publication, and R01-R07 gates."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import altium_native as al  # noqa: E402
import eda_prepare as prep  # noqa: E402
from test_regressions import FakeOle, component, label, stream  # noqa: E402


MINIMAL_PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
E63_PDF = Path.home() / "llm-wiki/RAW/E63_Gan_ESC_2026_1203.pdf"
ALTIUM_PDF = Path.home() / "llm-wiki/RAW/MCU103A(001)_Sch.PDF"
CORPUS = Path(os.environ["SCHEMATIC_CORPUS"]) if os.environ.get("SCHEMATIC_CORPUS") else None


def _ipc_rec(net: str, ref: str, pin: str) -> str:
    return f"317{net:<17}{ref:<6}-{pin:<4}D0100PA00X+000000Y+000000X0100Y0100R000 S0"


def make_altium_zip(path: Path, *, include_bom: bool = True, include_ipc: bool = True,
                    split_ipc: bool = False, extra_pdf: bool = False) -> Path:
    rows = []
    component(rows, "R1", 0, 0)
    rows.append(label(0, 0, "NET_A"))
    bom_csv = "Designator,Quantity,Value,DNP\nR1,1,10k,No\n"
    ipc_lines = [
        "P  JOB   TEST",
        "P  UNITS CUST 0",
        _ipc_rec("NET_A", "R1", "1"),
        "999",
    ]
    if split_ipc:
        # Force a partition split on two pins that share NET_A in schematic.
        component(rows, "R2", 10, 0)
        rows.append(label(10, 0, "NET_A"))
        bom_csv += "R2,1,10k,No\n"
        ipc_lines = [
            "P  JOB   TEST",
            "P  UNITS CUST 0",
            _ipc_rec("NET_A1", "R1", "1"),
            _ipc_rec("NET_A2", "R2", "1"),
            "999",
        ]
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Project/board.PrjPcb", "HierarchyMode=0\nDocumentPath=../Sheets/sheet1.SchDoc\n")
        zf.writestr("Sheets/sheet1.SchDoc", stream(rows))
        zf.writestr("Outputs/board_Sch.PDF", MINIMAL_PDF)
        if extra_pdf:
            zf.writestr("Outputs/board_Assy.PDF", MINIMAL_PDF)
        if include_bom:
            zf.writestr("Outputs/board_BOM.csv", bom_csv)
        if include_ipc:
            zf.writestr("Outputs/board.ipc", "\n".join(ipc_lines) + "\n")
    return path


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def test_r01_r02_r07_track_a_zip_promote_and_isolated_query_after_deleting_sources(self):
        pkg = make_altium_zip(self.root / "design.zip")
        stage = self.root / "stage"
        raw = self.root / "RAW"
        with patch.object(al.olefile, "OleFileIO", FakeOle):
            res = prep.ingest_package(
                pkg, "TEST_BOARD_001", stage,
                design="TEST_BOARD", revision="RevA", assembly="001",
                download_url="https://example.invalid/design.zip",
            )
        self.assertEqual(res["manifest"]["import_mode"], "native_package")
        self.assertEqual(res["manifest"]["missing_roles"], [])
        self.assertEqual(res["validation"]["status"], "pass")
        self.assertNotIn("eda-prep-", (stage / "TEST_BOARD_001.bom.json").read_text())
        self.assertNotIn("eda-prep-", (stage / "TEST_BOARD_001.ipc.json").read_text())

        ver = prep.verify_directory(stage)
        self.assertEqual(ver["status"], "pass")

        pub = prep.promote_stage(stage, raw)
        self.assertEqual(pub["status"], "pass")
        expected_files = {
            "TEST_BOARD_001.pdf",
            "TEST_BOARD_001.netlist.json",
            "TEST_BOARD_001.bom.json",
            "TEST_BOARD_001.ipc.json",
            "TEST_BOARD_001.validation.json",
            "TEST_BOARD_001.manifest.json",
        }
        self.assertEqual({p.name for p in raw.iterdir()}, expected_files)

        # R07: Copy ONLY flat sidecars to an isolated directory and delete ZIP + stage completely.
        isolated = self.root / "isolated_raw"
        isolated.mkdir()
        for name in expected_files:
            shutil.copy2(raw / name, isolated / name)
        pkg.unlink()
        shutil.rmtree(stage)

        iso_ver = prep.verify_directory(isolated, "TEST_BOARD_001")
        self.assertEqual(iso_ver["status"], "pass")
        q = prep.query_retained(isolated, "TEST_BOARD_001", component="R1", net="NET_A", compare_ipc=True)
        self.assertEqual(q["verification_status"], "pass")
        self.assertEqual(q["component"]["bom"]["value"], "10k")
        self.assertEqual(q["net"]["net"]["name"], "NET_A")
        self.assertEqual(q["ipc_comparison"]["common_endpoints"], 1)
        self.assertEqual(q["ipc_comparison"]["split_left_nets"], {})

    def test_r01_track_a_extracted_directory(self):
        pkg_dir = self.root / "extracted"
        pkg_dir.mkdir()
        rows = []
        component(rows, "R1", 0, 0)
        rows.append(label(0, 0, "NET_A"))
        (pkg_dir / "board.PrjPcb").write_text("HierarchyMode=0\nDocumentPath=sheet1.SchDoc\n")
        (pkg_dir / "sheet1.SchDoc").write_bytes(stream(rows))
        (pkg_dir / "board.pdf").write_bytes(MINIMAL_PDF)
        (pkg_dir / "board.csv").write_text("Designator,Quantity,Value,DNP\nR1,1,10k,No\n")

        stage = self.root / "stage_dir"
        with patch.object(al.olefile, "OleFileIO", FakeOle):
            res = prep.ingest_package(pkg_dir, "DIR_BOARD", stage)
        self.assertEqual(res["manifest"]["missing_roles"], ["ipc"])
        self.assertEqual(res["validation"]["status"], "partial")
        self.assertEqual(prep.main(["verify", str(stage)]), 1)
        self.assertEqual(prep.main(["verify", str(stage), "--allow-partial"]), 0)

    def test_r03_missing_roles_multiple_candidates_and_explicit_selector_errors(self):
        dup_zip = make_altium_zip(self.root / "dup.zip", extra_pdf=True)
        with patch.object(al.olefile, "OleFileIO", FakeOle):
            with self.assertRaises(prep.PrepareError):
                prep.ingest_package(dup_zip, "DUP_BOARD", self.root / "s1")
            with self.assertRaises(prep.PrepareError):
                prep.ingest_package(dup_zip, "DUP_BOARD", self.root / "s2",
                                    pdf_entry="Outputs/board_Sch.PDF", ipc_entry="Outputs/missing.ipc")
        # Explicit selection succeeds
        with patch.object(al.olefile, "OleFileIO", FakeOle):
            res = prep.ingest_package(dup_zip, "DUP_BOARD", self.root / "s3", pdf_entry="Outputs/board_Sch.PDF")
        self.assertEqual(res["validation"]["status"], "pass")

        # Missing BOM and IPC -> partial, cannot promote without --allow-partial
        no_opt = make_altium_zip(self.root / "no_opt.zip", include_bom=False, include_ipc=False)
        stage_p = self.root / "stage_p"
        with patch.object(al.olefile, "OleFileIO", FakeOle):
            res = prep.ingest_package(no_opt, "PARTIAL_B", stage_p)
        self.assertEqual(res["manifest"]["missing_roles"], ["bom", "ipc"])
        self.assertFalse((stage_p / "PARTIAL_B.bom.json").exists())
        self.assertFalse((stage_p / "PARTIAL_B.ipc.json").exists())
        with self.assertRaises(prep.PrepareError):
            prep.promote_stage(stage_p, self.root / "raw_p", allow_partial=False)
        pub = prep.promote_stage(stage_p, self.root / "raw_p", allow_partial=True)
        self.assertEqual(pub["status"], "partial")

    def test_r04_mutations_corruption_and_ipc_conflict_block_publication(self):
        pkg = make_altium_zip(self.root / "good.zip")
        stage = self.root / "stage_mut"
        with patch.object(al.olefile, "OleFileIO", FakeOle):
            prep.ingest_package(pkg, "MUT_B", stage)

        # Mutate PDF bytes -> hash mismatch fails verify and blocks promote even with --allow-partial
        (stage / "MUT_B.pdf").write_bytes(MINIMAL_PDF + b"tamper")
        ver = prep.verify_directory(stage)
        self.assertEqual(ver["status"], "fail")
        self.assertTrue(any("SHA-256 mismatch" in e for e in ver["errors"]))
        with self.assertRaises(prep.PrepareError):
            prep.promote_stage(stage, self.root / "raw_mut", allow_partial=True)

        # IPC partition split conflict -> fails verify and cannot promote
        conflict_zip = make_altium_zip(self.root / "conflict.zip", split_ipc=True)
        stage_c = self.root / "stage_c"
        with patch.object(al.olefile, "OleFileIO", FakeOle):
            res = prep.ingest_package(conflict_zip, "CONF_B", stage_c)
        self.assertEqual(res["validation"]["status"], "fail")
        self.assertIn("ipc_schematic_partition_conflict", res["validation"]["blocking_issues"])
        with self.assertRaises(prep.PrepareError):
            prep.promote_stage(stage_c, self.root / "raw_c", allow_partial=True)

    def test_r05_unsafe_board_id_and_archive_collisions(self):
        with self.assertRaises(prep.PrepareError):
            prep.validate_board_id("../escape")
        with self.assertRaises(prep.PrepareError):
            prep.validate_board_id("a/b")
        bad_zip = self.root / "collide.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("A.pdf", MINIMAL_PDF)
            zf.writestr("a.pdf", MINIMAL_PDF)
        with self.assertRaises(ValueError):
            prep.ingest_package(bad_zip, "BAD_B", self.root / "s_bad")

    def test_r06_no_overwrite_and_concurrent_lock_refusal(self):
        pkg = make_altium_zip(self.root / "ok.zip")
        stage = self.root / "stage_lock"
        raw = self.root / "raw_lock"
        with patch.object(al.olefile, "OleFileIO", FakeOle):
            prep.ingest_package(pkg, "LOCK_B", stage)

        # Simulated concurrent lock held
        raw.mkdir(parents=True)
        lock = raw / ".eda_prepare.LOCK_B.lock"
        lock.write_text("99999\n")
        with self.assertRaises(prep.PrepareError):
            prep.promote_stage(stage, raw)
        lock.unlink()

        # First promotion succeeds; second refuses to overwrite
        prep.promote_stage(stage, raw)
        with self.assertRaises(prep.PrepareError):
            prep.promote_stage(stage, raw)

    @unittest.skipUnless(E63_PDF.is_file(), "E63 PDF missing")
    def test_track_b_pdf_only_orcad_vector_promote_and_isolated_query(self):
        stage = self.root / "stage_e63"
        raw = self.root / "raw_e63"
        res = prep.ingest_pdf_only(E63_PDF, "E63_TEST", stage, pages="auto", design="E63", revision="2026_1203")
        self.assertEqual(res["manifest"]["import_mode"], "pdf_vector")
        self.assertEqual(res["manifest"]["missing_roles"], ["native_schematic", "bom", "ipc"])
        self.assertEqual(res["validation"]["status"], "partial")
        self.assertEqual(prep.verify_directory(stage)["status"], "partial")

        with self.assertRaises(prep.PrepareError):
            prep.promote_stage(stage, raw, allow_partial=False)
        pub = prep.promote_stage(stage, raw, allow_partial=True)
        self.assertEqual(pub["status"], "partial")
        self.assertEqual(
            {p.name for p in raw.iterdir()},
            {"E63_TEST.pdf", "E63_TEST.netlist.json", "E63_TEST.validation.json", "E63_TEST.manifest.json"},
        )
        shutil.rmtree(stage)

        q = prep.query_retained(raw, "E63_TEST", component="U7", net="IS_A")
        self.assertEqual(q["import_mode"], "pdf_vector")
        self.assertEqual(q["component"]["component"]["value"], "INA181A2IDCKR")
        self.assertIn(("4", "IN+", "VS_AP"), {(p["pin"], p["pinfunction"], p["net"]) for p in q["component"]["pins"]})

    @unittest.skipUnless((Path.home() / "llm-wiki/RAW/MCU178E2(001)_Sch.PDF").is_file(), "MCU178E2 PDF missing")
    def test_track_b_pdf_only_altium_vector_promote_and_isolated_query(self):
        mcu178_pdf = Path.home() / "llm-wiki/RAW/MCU178E2(001)_Sch.PDF"
        stage = self.root / "stage_alt"
        raw = self.root / "raw_alt"
        res = prep.ingest_pdf_only(mcu178_pdf, "MCU178E2_PDF", stage, pages="auto")
        self.assertEqual(res["manifest"]["import_mode"], "pdf_vector")
        self.assertEqual(res["manifest"]["missing_roles"], ["native_schematic", "bom", "ipc"])
        self.assertTrue((stage / "MCU178E2_PDF.netlist.json").is_file())
        pub = prep.promote_stage(stage, raw, allow_partial=True)
        self.assertEqual(pub["status"], "partial")
        shutil.rmtree(stage)
        q = prep.query_retained(raw, "MCU178E2_PDF", component="U14", net="PA11/MCAN0_RX")
        self.assertEqual(q["import_mode"], "pdf_vector")
        self.assertEqual(q["net"]["net"]["name"], "PA11/MCAN0_RX")
        self.assertIn(("7", "CANA_P"), {(p["pin"], p["net"]) for p in q["component"]["pins"]})

    def test_track_b_unsupported_pdf_family_falls_back_to_pdf_only_visual(self):
        # A minimal PDF with no vector schematic wires falls back cleanly to pdf_only_visual
        unsup_pdf = self.root / "scanned_like.pdf"
        unsup_pdf.write_bytes(MINIMAL_PDF)
        stage = self.root / "stage_vis"
        raw = self.root / "raw_vis"
        res = prep.ingest_pdf_only(unsup_pdf, "SCANNED_VIS", stage, pages="auto")
        self.assertEqual(res["manifest"]["import_mode"], "pdf_only_visual")
        self.assertEqual(res["manifest"]["missing_roles"], ["native_schematic", "netlist", "bom", "ipc"])
        self.assertFalse((stage / "SCANNED_VIS.netlist.json").exists())
        self.assertTrue(any(d["code"] == "pdf_family_unsupported" for d in res["validation"]["diagnostics"]))
        pub = prep.promote_stage(stage, raw, allow_partial=True)
        self.assertEqual(pub["status"], "partial")
        q = prep.query_retained(raw, "SCANNED_VIS")
        self.assertEqual(q["import_mode"], "pdf_only_visual")
        with self.assertRaises(prep.PrepareError):
            prep.query_retained(raw, "SCANNED_VIS", component="U1")

    @unittest.skipUnless(CORPUS and (CORPUS / "sprr511a.zip").is_file(), "Set SCHEMATIC_CORPUS for real corpus check")
    def test_real_corpus_orcad_zip_full_four_source_promote_and_isolated_query(self):
        stage = self.root / "stage_proc190a"
        raw = self.root / "raw_proc190a"
        res = prep.ingest_package(
            CORPUS / "sprr511a.zip",
            "PROC190A_TEST",
            stage,
            pdf_entry="sprr511A/A/PROC190A_SCH.pdf",
            design_entry="sprr511A/A/PROC190A_SCH.DSN",
            bom_entry="sprr511A/A/PROC190A_BOM.xlsx",
            ipc_entry="sprr511A/A/PROC190A_IPC.ipc",
            bom_columns={"designator_separator": "whitespace", "dni_fields": ["value", "part_number"]},
            design="PROC190A",
            revision="A",
        )
        self.assertEqual(res["manifest"]["missing_roles"], [])
        self.assertEqual(res["validation"]["ipc_comparison"]["common_endpoints"], 4924)
        self.assertEqual(res["validation"]["ipc_comparison"]["split_left_nets"], {})
        self.assertEqual(res["validation"]["ipc_comparison"]["merged_left_nets"], {})
        pub = prep.promote_stage(stage, raw, allow_partial=True)
        self.assertIn(pub["status"], {"pass", "partial"})
        shutil.rmtree(stage)
        q = prep.query_retained(raw, "PROC190A_TEST", net="USBC_CONN2_CC1", compare_ipc=True)
        self.assertEqual(q["ipc_comparison"]["common_endpoints"], 4924)
        nodes = {(n["ref"], n["pin"]) for n in q["net"]["net"]["nodes"]}
        self.assertTrue({("U129", "45"), ("C305", "1"), ("J25", "A5"), ("D8", "1")} <= nodes)


if __name__ == "__main__":
    unittest.main()
