"""Review 4 (Claude, 2026-11-24): the expanded text must be the text of THAT line.

The old identifier-overlap pairing put a nearby line's expansion on the wrong line (io.c:172 `b >>= 1;`
was shown as `b = 0;`) and gave wrong register values. Expected values are from the SDK headers:
GPTIMER_CPU_INT_ICLR_Z_CLR = 0x00000001U (hw_gptimer.h:3462), NVMNW_CMDTYPE_COMMAND_CLEARSTATUS =
0x00000005U (hw_nvmnw.h:298), GSC_FPC_WEPROTB0_WEPROT_PAGE_MASK = 0x0000FFF0U (hw_gsc.h:859)."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE / "preprocess.py"
BOOT = Path("/home/andre/workspace_ccstheia/drone/escape32_boot_lp-am13e230x")
DAB = Path("/home/andre/workspace_ccstheia/power/dab_F28003x")


def rows(project, build, source, lines):
    proc = subprocess.run([sys.executable, str(TOOL), str(project), "--build", build, source, "--lines", lines, "--json"],
                          capture_output=True, text=True, timeout=600)
    return {r["line"]: r for r in json.loads(proc.stdout)["lines"]}


def flat(s):
    return "".join((s or "").split())


@unittest.skipUnless((BOOT / "Release_TIMER/makefile").is_file(), "escape32_boot missing")
class ExpandedIsThatLine(unittest.TestCase):
    def test_io(self):
        r = rows(BOOT, "Release_TIMER", "src/io.c", "166-178")
        self.assertEqual(flat(r[166]["expanded"]), "TIMG4->CPU_INT.ICLR=((uint32_t)0x00000001U);")
        self.assertEqual(flat(r[172]["expanded"]), "b>>=1;")
        self.assertEqual(flat(r[178]["expanded"]),
                         "TIMG4->COUNTERREGS.CCACT_01[0]=p?((uint32_t)0x00000010U):((uint32_t)0x00000008U);")

    def test_util_and_main(self):
        self.assertEqual(flat(rows(BOOT, "Release_TIMER", "src/util.c", "28")[28]["expanded"]),
                         "NVMNW->GEN.CMDTYPE=((uint32_t)0x00000005U);")
        self.assertEqual(flat(rows(BOOT, "Release_TIMER", "src/main.c", "137")[137]["expanded"]),
                         "GSC->FPC_WEPROTB0=((uint32_t)0x0000FFF0U);")

    def test_every_compiled_line_keeps_its_own_words(self):
        # a line's expansion keeps the line's lower-case identifiers (variables, members; macros are upper case,
        # except the standard <stdbool.h> macros bool/true/false)
        src = (BOOT / "src/io.c").read_text().splitlines()
        r = rows(BOOT, "Release_TIMER", "src/io.c", f"1-{len(src)}")
        import re
        for n, row in r.items():
            if row["compiled"] and row["expanded"] and not src[n - 1].lstrip().startswith(("#", "//", "/*", "*")):
                words = {w for w in re.findall(r"\b[a-z_][a-z0-9_]*\b", src[n - 1].split("//")[0])} - {"bool", "true", "false"}
                self.assertTrue(words <= set(re.findall(r"\b\w+\b", row["expanded"])), (n, src[n - 1], row["expanded"]))


@unittest.skipUnless((DAB / "RELEASE/makefile").is_file(), "dab_F28003x missing")
class TiLegacy(unittest.TestCase):
    def test_compiled_follows_the_compiler(self):
        # dab_hal.c:351 `#if DAB_BOARD_PROTECTION_VPRIM_OVERVOLTAGE == 1`: cl2000's own .pp output keeps 352-353
        # (`ASysCtl_selectCMPHPMux(ASYSCTL_CMPHPMUX_SELECT_4, 5);`); a Python re-evaluation of #if said not compiled
        r = rows(DAB, "RELEASE", "dab_hal.c", "349-353")
        self.assertTrue(r[352]["compiled"])
        self.assertTrue(r[353]["compiled"])
        self.assertEqual(flat(r[352]["expanded"]), "ASysCtl_selectCMPHPMux(ASYSCTL_CMPHPMUX_SELECT_4,")
        self.assertIsNone(r[351]["compiled"])

    def test_dab_hal(self):
        r = rows(DAB, "RELEASE", "dab_hal.c", "54-59")
        self.assertEqual(flat(r[54]["expanded"]), "Device_init();")
        self.assertEqual(flat(r[59]["expanded"]), "Device_initGPIO();")


if __name__ == "__main__":
    unittest.main()
