"""The direction of the dead-time error of a half-bridge leg, printed by the tools that report dead-band settings (syscfg_query, overwrite_trace in ../firmware).
Idc_A run 17 (2026-12-03): a dead band was written as always reducing on-time and bus current; the sign depends on the phase current."""
import re

# PWM dead-band settings only (SysConfig deadBand.*, driver configureDeadBand calls, DBRED/DBFED registers, dead time);
# a joystick or throttle "deadband" is a different thing and does not match.
DEADBAND = re.compile(r"deadBand\.|configure_?dead_?band|\bDB[RF]ED|delay[RF]ED|(?:Rising|Falling)EdgeDelay|dead[-_ ]?time", re.I)

SENTENCE = ("DEAD-TIME DIRECTION (half-bridge physics, not read from this build): while both switches of a leg are off, the phase current flows "
            "through the diode its direction selects. Current out of the leg (into the motor, i > 0): the lower diode conducts in both dead intervals, "
            "so the leg is low until the upper switch actually turns on: effective high time = commanded - T_on_upper, delta_duty = -T_on_upper / Tpwm. "
            "Current into the leg (i < 0): the upper diode conducts in both dead intervals, so the leg stays high until the lower switch turns on: "
            "effective high time = commanded + T_on_lower, delta_duty = +T_on_lower / Tpwm. T_on_upper / T_on_lower are the delays before the upper / "
            "lower switch turns on (rising-edge and falling-edge delays of the dead band, which one is which depends on which output drives which "
            "switch: a board connection) plus driver delays; when they differ the two directions differ in size, not only in sign; near i = 0 neither "
            "rule holds. Because delta_duty has the sign opposite to i, the product delta_duty * i is -T_on_upper/Tpwm * |i| for i > 0 and "
            "-T_on_lower/Tpwm * |i| for i < 0: negative for BOTH directions (only delta_duty flips sign, the product does not). "
            "Write any dead-time effect with this current-direction condition and both delays.")


def applies(*texts):
    """True when any text names a dead-band / dead-time setting."""
    return any(DEADBAND.search(str(t or "")) for t in texts)
