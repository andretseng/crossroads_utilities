# foc — FOC theory checks

Physics and math of field-oriented control that hold for any FOC firmware. Each module computes or states one fact so the model does not write it from memory. Chip and peripheral facts (MCPWM, ADC, timer) live in other folders.

| Module | What it states | Called by |
|---|---|---|
| `transform_response.py` | Runs a Clarke/Park/SVGEN-style C function on a balanced three-phase set or rotating vector: peaks, VCOM, linear/affine/clamp, power factor | `firmware/relations.py` (func_formulas), CLI |
| `deadtime_voltage_error.py` | Dead-time voltage error sign follows the phase current; `delta_duty*i < 0` in both directions | `firmware/syscfg_query.py`, `firmware/overwrite_trace.py` |
| `apparent_power_check.py` | A product of two vector lengths is apparent, not real, power | `firmware/relations.py` |
| `half_bridge_average.py` | Leg average voltage (rail vs midpoint) and bus current `D*i_k` | `firmware/compare_context.py` |

Tests: `cd ~/utilities/foc && python3 -m unittest`.
