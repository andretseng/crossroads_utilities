"""SDK-header-based acceptance tests for MSPM0 C-series register indexes."""
import hashlib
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
IDX = None  # built by setUpModule from the TRM PDF (trm_index_fixture)
SDK = Path.home() / "ti/mspm0_sdk_2_11_00_07/source/ti/devices/msp/m0p"
HEADERS = {"c110x": "mspm0c110x.h", "c1105_c1106": "mspm0c1105_c1106.h"}
_TMP = None


def setUpModule():
    global IDX, _TMP
    _TMP, IDX = trm_index_fixture.build("slau893c.pdf", {d: SDK / h for d, h in HEADERS.items()})


def tearDownModule():
    _TMP.cleanup()


def records(device):
    return [json.loads(line) for line in (IDX / device / "slau893c.jsonl").read_text().splitlines()]


class CSeriesIndex(unittest.TestCase):
    def query(self, device, address):
        result = subprocess.run(
            [sys.executable, str(INDEX), "query", "--doc", "SLAU893C", "--dir",
             str(IDX / device), "--address", hex(address)],
            capture_output=True, text=True, check=True)
        return [json.loads(line) for line in result.stdout.splitlines()]

    def test_timer_ctrctl_address_fields_and_query(self):
        ctr = next(r for r in records("c110x") if r["module"] == "TIMx" and r["register"] == "CTRCTL")
        timer = next(i for i in ctr["instances"] if i["name"] == "TIMG14")
        # TRM line 54605: CTRCTL offset 1804h. SDK mspm0c110x.h line 210: TIMG14_BASE=0x40084000.
        self.assertEqual(timer["address"] + ctr["offset"], 0x40085804)
        fields = {f["name"]: (f["bits"], f["reset"]) for f in ctr["fields"]}
        self.assertEqual({n: fields[n] for n in ("CZC", "CM", "REPEAT", "EN")}, {
            "CZC": ("15:13", "7h"), "CM": ("5:4", "0h"),
            "REPEAT": ("3:1", "0h"), "EN": ("0", "0h")})
        hit = self.query("c110x", 0x40085804)
        self.assertEqual([(r["register"], r["instance"]) for r in hit], [("CTRCTL", "TIMG14")])

    def test_gpio_and_uart_absolute_addresses(self):
        gpio = self.query("c110x", 0x400A1280)
        uart = self.query("c110x", 0x40109120)
        self.assertEqual([(r["register"], r["instance"]) for r in gpio], [("DOUT31_0", "GPIOA")])
        self.assertEqual([(r["register"], r["instance"]) for r in uart], [("TXDATA", "UART0")])

    def test_both_device_headers_and_metadata(self):
        expected = {
            "c110x": {"TIMG14": 0x40084000, "GPIOA": 0x400A0000, "UART0": 0x40108000},
            "c1105_c1106": {"TIMG14": 0x40084000, "GPIOA": 0x400A0000, "UART0": 0x40108000},
        }
        for device, values in expected.items():
            meta = json.loads((IDX / device / "slau893c.meta.json").read_text())
            header = SDK / HEADERS[device]
            self.assertEqual(meta["instance_source"], "sdk_header")
            self.assertEqual(meta["instance_header_sha256"], hashlib.sha256(header.read_bytes()).hexdigest())
            source = header.read_text(errors="replace")
            bases = {name: int(value, 16) for name, value in re.findall(
                r"^#define\s+(\w+)_BASE\s+\(?\s*(0x[0-9A-Fa-f]+)", source, re.M)}
            joined = {i["name"]: i["address"] for r in records(device) for i in r["instances"]}
            for name, address in values.items():
                self.assertEqual(joined[name], address)
                self.assertEqual(bases[name], address)


if __name__ == "__main__":
    unittest.main()
