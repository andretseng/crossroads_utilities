import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import platforms
import project_facts
from backends import gnu

class GnuBackendTest(unittest.TestCase):
    def test_versioned_gcc_recognized(self):
        self.assertEqual(platforms.for_compiler('/x/arm-none-eabi-gcc-9.2.1')['family_kind'],'gnu')
    def test_integer_expression(self):
        compiler='/home/andre/ti/gcc_arm_none_eabi_9_2_1/bin/arm-none-eabi-gcc-9.2.1'
        if not Path(compiler).is_file(): self.skipTest('cross GCC unavailable')
        self.assertEqual(gnu.evaluate(compiler,'-mcpu=cortex-m0plus -march=armv6-m -mthumb',['1+2'],[],Path('/tmp')),[3])
    def test_zero_and_negative_values(self):
        # 2026-11-25: gcc emits 0 as zero-fill, not as .word: c_eval said "not a constant" for 0 / 1-1 / 0U (a MSPM0 prescale of 0U)
        compiler='/home/andre/ti/gcc_arm_none_eabi_9_2_1/bin/arm-none-eabi-gcc-9.2.1'
        if not Path(compiler).is_file(): self.skipTest('cross GCC unavailable')
        self.assertEqual(gnu.evaluate(compiler,'-mcpu=cortex-m0plus -march=armv6-m -mthumb',['0','1-1','0U','-5','7'],[],Path('/tmp')),[0,0,0,-5,7])
    def test_project_macro_if_project_present(self):
        project=Path('/home/andre/workspace_ccstheia/drone/escape32_boot_mspm0g3507_gcc')
        compiler='/home/andre/ti/gcc_arm_none_eabi_9_2_1/bin/arm-none-eabi-gcc-9.2.1'
        if not project.is_dir(): self.skipTest('sample project unavailable')
        build=project/'Debug'; comp,flags=project_facts.compile_command(project,'Debug','main.c')
        from linked_resources import resolve_in_project
        src=resolve_in_project(project,'main.c')
        self.assertEqual(gnu.evaluate(comp,' '.join([*flags,'-include',str(src)]),['REVISION'],[],build),[4])

if __name__=='__main__': unittest.main()
