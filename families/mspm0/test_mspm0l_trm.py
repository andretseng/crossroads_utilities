"""Focused acceptance checks for the MSPM0 L-series register indexes."""
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import trm_index_fixture  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "notes/register_index.py"
_BUILT = []  # (TemporaryDirectory, path): built once from the TRM PDF on first use (trm_index_fixture)
SDK = Path.home() / "ti/mspm0_sdk_2_11_00_07/source/ti/devices/msp/m0p"
HEADERS = {"l1106": "mspm0l110x.h", "l2228": "mspm0l222x.h"}


def idx():
    if not _BUILT:
        _BUILT.append(trm_index_fixture.build("slau847f.pdf", {d: SDK / h for d, h in HEADERS.items()},
                                               {"l1106": "mspm0l1106.pdf", "l2228": "mspm0l2228.pdf"}))
    return _BUILT[0][1]


def records(device):
    return [json.loads(line) for line in (idx() / device / "slau847f.jsonl").read_text().splitlines()]


def test_timg0_ctrctl_address_fields_and_query():
    regs = records("l1106")
    ctr = next(r for r in regs if r["module"] == "TIMx" and r["register"] == "CTRCTL")
    inst = next(i for i in ctr["instances"] if i["name"] == "TIMG0")
    assert inst["address"] + ctr["offset"] == 0x40085804
    assert ctr["offset"] == 0x1804
    fields = {f["name"]: (f["bits"], f["reset"]) for f in ctr["fields"]}
    assert {name: fields[name] for name in ("CZC", "CM", "REPEAT", "EN")} == {
        "CZC": ("15:13", "7h"), "CM": ("5:4", "0h"),
        "REPEAT": ("3:1", "0h"), "EN": ("0", "0h")}
    result = subprocess.run([sys.executable, str(INDEX), "query", "--doc", "SLAU847F",
                             "--dir", str(idx() / "l1106"), "--address", "0x40085804"],
                            capture_output=True, text=True, check=True)
    hit = json.loads(result.stdout)
    assert hit["register"] == "CTRCTL" and hit["instance"] == "TIMG0"


def test_sdk_bases_match_at_least_five_per_device():
    # These literal datasheet instance bases are deliberately selected away from
    # the RTC_A source-table discrepancy and peripherals with compound aliases.
    checks = {
        "l1106": ("mspm0l110x.h", {"ADC0": 0x40004000, "WWDT0": 0x40080000,
                  "VREF": 0x40030000, "TIMG0": 0x40084000, "TIMG4": 0x4008C000}),
        "l2228": ("mspm0l222x.h", {"ADC0": 0x40004000, "COMP0": 0x40008000,
                  "VREF": 0x40030000, "LCD": 0x40070000, "TIMG0": 0x40084000}),
    }
    for device, (header, expected) in checks.items():
        regs = records(device)
        instances = {i["name"]: i["address"] for r in regs for i in r["instances"]}
        source = (SDK / header).read_text(errors="replace")
        bases = {name: int(value, 16) for name, value in re.findall(
            r"#define\s+(\w+)_BASE\s+\(?\s*(0x[0-9A-Fa-f]+)", source)}
        for name, address in expected.items():
            assert instances[name] == address
            assert bases[name] == address


def load_tests(loader, tests, pattern):
    """unittest discover runs the plain test_ functions too (2026-12-07: before this, discover ran none of them)."""
    suite = unittest.TestSuite()
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            suite.addTest(unittest.FunctionTestCase(fn, description=name))
    return suite


if __name__ == "__main__":      # plain functions: run them all, exit non-zero on the first failure (Claude 2026-11-24: without this the file ran nothing)
    import inspect
    n = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and inspect.isfunction(fn):
            fn(); n += 1; print("PASS", name)
    print(f"Ran {n} tests\nOK")
