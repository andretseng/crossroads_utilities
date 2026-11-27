import json, subprocess, sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
BOOT = Path.home() / "workspace_ccstheia/drone/escape32_boot_lp-am13e230x"


def run(fn, var="b"):
    return subprocess.run([sys.executable, str(HERE / "bit_order.py"), str(BOOT), "--build", "Release_TIMER", "src/io.c", fn, var, "--json"], capture_output=True, text=True, timeout=300)


class BitOrder(unittest.TestCase):
    def test_receive_and_send_are_lsb_first(self):
        # v2r27 2026-11-25: a model wrote "MSB first" for `b >>= 1; if (p) b |= 0x80;`
        for fn in ("recvbuf", "sendbuf"):
            p = run(fn)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(json.loads(p.stdout)["bit_order"], "LSB first", fn)

    def test_unknown_shape_is_not_established(self):
        p = run("initio", "n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIsNone(json.loads(p.stdout)["bit_order"])


if __name__ == "__main__":
    unittest.main()
