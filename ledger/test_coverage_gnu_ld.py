import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import coverage

class GnuLdSymbolsTest(unittest.TestCase):
    def test_symbols_in_lds_outside_comments(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); (root/'memory.lds').write_text('''/* HIDDEN = 1; */\n// ALSO_HIDDEN = 2;\nPROVIDE(start_sym = .);\nplain_sym = ORIGIN(FLASH);\n''')
            self.assertEqual(coverage.linker_symbols(str(root)), [('start_sym','memory.lds'),('plain_sym','memory.lds')])

if __name__=='__main__': unittest.main()
