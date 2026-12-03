"""Idc_A run 32: the 110 A full scale was written as +-110 A and the current offset was assumed to be 2048. adc_scale computes the scale
from the build's writes, says the offset is measured at run time, and gives the span as peak-to-peak."""
import json, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "firmware"))
import c_facts
import adc_scale as A

CC = shutil.which("clang") or str(Path.home() / "ti/ccs2101/ccs/tools/compiler/ti-cgt-armllvm_5.1.1.LTS/bin/tiarmclang")

SRC = """typedef struct { float value[3]; } Vec3;
typedef struct { float sf; float sign; } GD;
typedef struct _ADCD_ { Vec3 off; float sf; float vsf; float i; float v; } ADCD;
static const GD gd = { .sf = (110.0f / 4096.0f), .sign = -1.0f };
unsigned short DL_ADC_readResult(void *base, int soc);
static inline float rd(void) { return (float)DL_ADC_readResult(0, 0); }
float notadc(void) { return 1.0f; }
void init(ADCD *a) {
    a->sf = gd.sf * gd.sign;
    a->vsf = 3.3f / 4096.0f;
    a->off.value[0] = 0.0f;
}
void cal(ADCD *a, float acc) {
    a->off.value[0] = acc / a->sf;
}
void conv(ADCD *a) {
    float v;
    v = rd();
    a->i = (v - a->off.value[0]) * a->sf;
    a->v = v * a->vsf;
}
void other(ADCD *a) { float v = notadc(); a->i = (v - a->off.value[0]) * a->sf; }
"""


def setup():
    d = Path(tempfile.mkdtemp())
    p = d / "x.c"
    p.write_text(SRC)
    r = subprocess.run([CC, "-fsyntax-only", "-Xclang", "-ast-dump=json", str(p)], capture_output=True, text=True)
    ast = c_facts._parse_concatenated_json(r.stdout)
    defs = {n.get("name"): n for top in ast for n in A.walk(top)
            if n.get("kind") == "FunctionDecl" and any(c.get("kind") == "CompoundStmt" for c in A.kids(n))}
    return SRC, defs, A.Writes.from_asts([(ast, str(p))])


class AdcScale(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text, cls.defs, cls.writes = setup()
        cls.line_of = staticmethod(c_facts._make_offset_to_line(cls.text))

    def run_on(self, name):
        return A.describe(self.defs[name], self.text, self.line_of, self.defs.get, lambda: self.writes)

    def test_scale_followed_through_initializer_and_sign(self):
        out = "\n".join(s for _, s in self.run_on("conv"))
        self.assertIn(f"= {-110 / 4096:.6g}", out)              # gd.sf * gd.sign, both from the initializer
        self.assertIn("initializer: static const GD gd = { .sf = (110.0f / 4096.0f), .sign = -1.0f };", out)

    def test_span_is_peak_to_peak_not_plus_minus_full_scale(self):
        out = "\n".join(s for _, s in self.run_on("conv"))
        self.assertIn("4096 counts span 110 peak-to-peak (4096*|sf|), not +-110", out)
        self.assertIn("offset 2048 counts (mid-scale, an illustration only): 55 .. -54.9731", out)

    def test_runtime_offset_is_not_a_constant(self):
        out = "\n".join(s for _, s in self.run_on("conv"))
        self.assertIn("It is NOT a build constant", out)
        self.assertIn("cal(): a->off.value[0] = acc / a->sf;", out)
        self.assertIn("init(): a->off.value[0] = 0.0f;", out)

    def test_negative_scale_inverts(self):
        out = "\n".join(s for _, s in self.run_on("conv"))
        self.assertIn("The scale is negative", out)

    def test_no_offset_range_from_zero(self):
        rows = self.run_on("conv")
        v = next(s for _, s in rows if "a->v = v * a->vsf" in s)
        self.assertIn(f"from 0 to {4095 * 3.3 / 4096:.6g}", v)

    def test_value_not_from_adc_gives_nothing(self):
        self.assertEqual(self.run_on("other"), [])


if __name__ == "__main__":
    unittest.main()
