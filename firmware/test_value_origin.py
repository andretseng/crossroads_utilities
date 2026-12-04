import subprocess, sys, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
E63 = Path.home() / "workspace_ccstheia/drone/escape32_drv8300_lp-am13e230x"


def run(*names):
    return subprocess.run([sys.executable, str(HERE / "value_origin.py"), str(E63), "--build", "Debug", *names],
                          capture_output=True, text=True, timeout=900, cwd=str(E63))


@unittest.skipUnless((E63 / "Debug").is_dir(), "e63 Debug build missing")
class ValueOrigin(unittest.TestCase):
    """2026-12-04: Pi chased VdcBus_V <- voltage_sf <- gdVolSF <- DRV8300_VOLTAGE_SF by reading code in 60-line pieces (126 reads in 4 runs)."""

    @classmethod
    def setUpClass(cls):
        cls.out = run("_HAL_ADCData_t_.VdcBus_V", "voltage_sf", "No_such_field_9x").stdout

    def test_chain_reaches_the_constant_with_its_value(self):
        self.assertIn("_HAL_ADCData_t_.voltage_sf = objUser->voltage_sf", self.out)
        self.assertIn("_USER_Params_.voltage_sf = gdHandle->gdVolSF", self.out)
        self.assertIn("_HAL_GD_DATA_Obj_.gdVolSF = DRV8300_VOLTAGE_SF   [= 0.026929521, c_eval]", self.out)

    def test_same_field_name_in_other_structs_is_kept_apart(self):
        # ESMO's voltage_sf is a different variable; it must not appear inside the ADC chain
        self.assertIn("voltage_sf: 3 different variables/fields carry this name", self.out)
        adc_tree = self.out.split("\n\n")[0]
        self.assertNotIn("esmo.c", adc_tree)

    def test_header_code_keeps_its_own_file(self):
        # clang omits repeated file names in its JSON; the write is in hal_3sh_foc_interface.h, not hal.h
        self.assertIn("hal_3sh_foc_interface.h:106)", self.out)

    def test_nested_initializer_is_not_reported_as_never_written(self):
        self.assertIn("_HAL_FOC_Config_t.adcVoltageCfg = { initializer list }", self.out)
        self.assertIn("adcVoltageCfg[3].adcResultBase", self.out)
        self.assertNotIn("adcVoltageCfg: no assignment", self.out)

    def test_local_shows_nearest_earlier_assignment(self):
        self.assertIn("adcVoltageCfg[3])", self.out)
        self.assertIn("3 other assignment(s) of it in the function", self.out)

    def test_c_expression_is_read_as_its_field(self):
        # 2026-12-04 task 9: Pi passed 'objSets->overCurrent_A' and got "no assignment"
        out = run("objSets->overCurrent_A").stdout
        self.assertIn("read as field overCurrent_A", out)
        self.assertIn("_MOTOR_SetVars_t_.overCurrent_A = motorParams->OverCurrentLim_A", out)

    def test_array_field_written_through_a_pointer_is_found(self):
        # dataHandle->compOffsetData[index] = ...: a write of the field, not of the pointer
        out = run("compOffsetData").stdout
        self.assertIn("_HAL_FOC_Data_Obj_.compOffsetData = HAL_COMP_DAC_SWEEP_MID_COUNTS   [= 2047, c_eval]", out)
        self.assertNotIn("HAL_3S_CompCalCtx: no assignment", out)

    def test_local_vector_is_the_local_not_every_vector(self):
        # Idc.value[0] is local Idc; pIdc1->value[0] leads to the pointer parameter; the shared MATH_Vec2.value is not expanded
        out = run("_DCLINK_SS_Obj_.I_A").stdout
        self.assertIn("DCLINK_SS_runCurrentReconstruction():Idc = pIdc1->value[0]", out)
        self.assertIn("DCLINK_SS_runCurrentReconstruction():pIdc1: a parameter", out)
        self.assertNotIn("StateMachine_handleIPD", out)

    def test_unknown_name_says_so_with_scope(self):
        self.assertIn("No_such_field_9x: no assignment or initializer", self.out)
        self.assertIn("(scope: assignments and initializers", self.out)


if __name__ == "__main__":
    unittest.main()
