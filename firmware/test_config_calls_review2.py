"""Review 2 (Claude, 2026-11-24): a function counts as defined in the file only when the AST says it is in that file.
Before the fix, byte offsets alone let inline functions of SDK headers through: 84 entries for io.c, 54 of them from
headers, e.g. DL_Common_delayCycles calls reported at the blank line io.c:187 (found by `ledger.py verify --replay all`)."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE / "config_calls.py"
BOOT = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_lp-am13e230x")


@unittest.skipUnless((BOOT / "Release_TIMER/makefile").is_file(), "escape32_boot missing")
class OnlyThisFile(unittest.TestCase):
    def test_no_header_inline_functions(self):
        p = subprocess.run([sys.executable, str(TOOL), str(BOOT), "--build", "Release_TIMER", "src/io.c", "--json"],
                           capture_output=True, text=True, timeout=600)
        writes = json.loads(p.stdout)["writes"]
        src = (BOOT / "src/io.c").read_text().splitlines()
        self.assertTrue(writes)
        self.assertEqual([w for w in writes if not src[w["line"] - 1].strip()], [])           # no blank lines
        self.assertNotIn("DL_Common_delayCycles", {w["target"] for w in writes})
        self.assertEqual({w["function"] for w in writes} - {"initio", "recvbuf", "sendbuf", "recvval", "sendval", "recvdata", "senddata"}, set())


@unittest.skipUnless((BOOT / "Release_TIMER/makefile").is_file(), "escape32_boot missing")
class MacroCallValue(unittest.TestCase):
    def test_function_like_macro_rhs(self):
        # io.c:52 `CC_01[IO_CC] = CLK_CNT(IO_TIMER_BAUD * 2);` came out as value "CLK_CNT", value_int null (2026-11-24)
        p = subprocess.run([sys.executable, str(TOOL), str(BOOT), "--build", "Release_TIMER", "src/io.c", "--json"],
                           capture_output=True, text=True, timeout=600)
        w = next(x for x in json.loads(p.stdout)["writes"] if x["line"] == 52)
        self.assertEqual((w["value"], w["value_int"]), ("CLK_CNT(IO_TIMER_BAUD * 2)", 417))


if __name__ == "__main__":
    unittest.main()
