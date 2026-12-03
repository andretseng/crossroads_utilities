# adc_adc12 — ADC12 SAR IP adapter (AM13E230x)

Facts about the ADC path that SysConfig does not give: what the code does with a result count. One family: AM13E230x DriverLib (`dl_adc.h`).

| Module | What it states | Called by |
|---|---|---|
| `adc_scale.py` | For `y = (raw - offset) * sf` / `y = raw * sf` with raw from `DL_ADC_readResult`: the scale as the build writes it (followed through assignments and struct initializers to literals), every write of the offset (run-time measurement or constant), and the range over 0..4095 (span is peak-to-peak) | `firmware/relations.py` (firmware_facts source reads), CLI |
| `adc_trigger_timing.py` | Per ADC sequence: trigger, SOC order and channels, sample window (driver rounding), the MCPWM SOC event and its time in the period, then every runtime write that can move period / compare C / trigger / prescale (overwrite_trace) | CLI (not wired yet) |

Tests: `cd ~/utilities/periph/adc_adc12 && uv run --project ~/utilities python -m unittest`.
