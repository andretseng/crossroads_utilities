import sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import spec


def rates(clock, reply_rate_mult=1.25):
    """Tick values a firmware computes for DShot150..1200 with a frame gap of 2 bits, threshold of half a bit and a reply at `reply_rate_mult` x the DShot rate."""
    out = []
    for m in range(4):
        bit = clock / (150000 << m)
        out.append({"m": m, "frame_gap_ticks": round(2 * bit), "threshold_ticks": round(2 * bit) >> 2, "reply_bit_ticks": round(bit / reply_rate_mult)})
    return out


def good(clock=80000000):
    return {"clock_hz": clock, "rates": rates(clock), "reply_delay_ticks": round(clock * 30e-6), "gcr_values": list(spec.GCR), "crc_mismatches": 0, "erpm_max": 511 << 7}


def status(result, item):
    return next(f["status"] for f in result["findings"] if f["item"] == item)


class CheckSpec(unittest.TestCase):
    def test_a_compliant_firmware_matches_everywhere_the_spec_gives_a_number(self):
        r = spec.check_spec(good())
        self.assertEqual(r["counts"]["differ"], 0); self.assertEqual(r["counts"]["missing"], 0)
        self.assertEqual(r["counts"]["match"], 4 * 2 + 4)            # per rate: threshold and reply rate; delay, gcr, crc, erpm
        self.assertEqual(r["counts"]["measured"], 4)                  # the frame gap has no specification number

    def test_a_reply_at_2_5_times_the_rate_differs(self):
        # AM13 escape32_drv8300: dshotarr2 uses 375000 << m, the specification rate is 187500 << m (5/4 of 150000 << m)
        m = good(100000000); m["rates"] = rates(100000000, 2.5)
        r = spec.check_spec(m)
        self.assertEqual(status(r, "DShot300 reply rate"), "differ")
        f = next(x for x in r["findings"] if x["item"] == "DShot300 reply rate")
        self.assertAlmostEqual(f["measured"], 0.4, delta=0.01)
        self.assertTrue(f["text"].startswith("DShot300 reply bit rate differs from the specification: 2.50"))
        self.assertEqual(status(r, "DShot300 decode threshold"), "match")

    def test_an_unknown_reply_bit_time_is_missing_with_the_reason(self):
        m = good(); m["reply_unread"] = "dshotarr2 is set but no compiled line reads it"
        for r in m["rates"]: r["reply_bit_ticks"] = None
        r = spec.check_spec(m)
        self.assertEqual(status(r, "DShot300 reply rate"), "missing")
        self.assertIn("no compiled line reads it", next(x for x in r["findings"] if x["item"] == "DShot300 reply rate")["text"])

    def test_a_missing_reply_delay_is_missing_not_zero(self):
        m = good(); m["reply_delay_ticks"] = None
        r = spec.check_spec(m)
        self.assertEqual(status(r, "reply delay"), "missing")

    def test_a_reply_delay_of_another_length_differs(self):
        m = good(); m["reply_delay_ticks"] = round(80000000 * 60e-6)
        self.assertEqual(status(spec.check_spec(m), "reply delay"), "differ")

    def test_a_corrupted_gcr_table_differs_at_the_changed_entry(self):
        m = good(); m["gcr_values"][5] ^= 1
        r = spec.check_spec(m)
        self.assertEqual(status(r, "gcr table"), "differ")
        self.assertIn("entries [5]", next(x for x in r["findings"] if x["item"] == "gcr table")["text"])

    def test_crc_mismatches_and_a_wrong_erpm_limit_differ(self):
        m = good(); m["crc_mismatches"] = 12; m["erpm_max"] = 65535
        r = spec.check_spec(m)
        self.assertEqual((status(r, "crc"), status(r, "erpm max")), ("differ", "differ"))

    def test_a_threshold_of_a_quarter_bit_differs_and_lies_outside_the_one_zero_interval(self):
        # DShot v2r1-v2r3: a model copied "one quarter bit time" from a comment; the threshold must be judged by its number
        m = good(); m["rates"][1]["threshold_ticks"] = round(m["rates"][1]["frame_gap_ticks"] / 8)
        f = next(x for x in spec.check_spec(m)["findings"] if x["item"] == "DShot300 decode threshold")
        self.assertEqual(f["status"], "differ"); self.assertIn("outside the interval", f["text"])

    def test_a_threshold_that_no_line_derives_is_missing(self):
        m = good(); m["rates"][0]["threshold_ticks"] = None
        self.assertEqual(status(spec.check_spec(m), "DShot150 decode threshold"), "missing")


class Constants(unittest.TestCase):
    def test_bit_rates_and_the_crc_formula(self):
        self.assertEqual([spec.bit_rate(m) for m in range(4)], [150000, 300000, 600000, 1200000])
        self.assertEqual(spec.crc(0x123, False), (0x1 ^ 0x2 ^ 0x3) & 0xf)
        self.assertEqual(spec.crc(0x123, True), ~(0x1 ^ 0x2 ^ 0x3) & 0xf)
        self.assertEqual(spec.ERPM_MAX, 65408)

    def test_the_module_imports_nothing_of_the_tool_folders(self):
        import ast
        tree = ast.parse((HERE / "spec.py").read_text())
        imported = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module]
        imported += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
        self.assertEqual([m for m in imported if m != "__future__"], [])


if __name__ == "__main__":
    unittest.main()
