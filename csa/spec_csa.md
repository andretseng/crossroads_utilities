# spec: current-sense amplifier (CSA) front-end tools — draft 1

Written by Claude 2026-12-04. Code-free. Follows the vault note
[[專案事前解析工具（所有 profile 共用）— 設計與架構]]: tools compute, the model does not; stdlib only;
every value printed with its source; facts go to `$LEDGER_DIR` through `ledger.record_fact`.

## 1. Purpose

Given a board schematic and the CSA's datasheet, Pi must be able to state, without mental arithmetic:
- the full sensed range (current ↔ output voltage ↔ ADC counts, where it clips),
- the error the REF-pin drive adds (SBOA551),
- the cutoff frequencies of the input and output RC (Bode table, gain and phase: deferred, user 2026-12-04),
- and, for a requirement, which R/C values fit the topology.

## 2. What each source gives (checked 2026-12-04)

| Source | Gives | Does not give |
|---|---|---|
| Schematic (netlist + BOM via `~/utilities/schematic`) | parts on the CSA pins, their values and nets: shunt, input series R, input caps, REF network (divider, buffer op-amp, reference IC, caps), output R/C to the ADC pin | rail voltages (net name only), the CSA's internals |
| CSA datasheet (shipped with the task, read through `notes/pdf_facts.py`) | gain, pinout, output swing, REF input range, −3 dB bandwidth, input-filter gain error (INA240: Eq. 1–2, Table 9-1, p.19: factor = 3000/(R_S+3000)) | usually not the internal resistors Ri/Rf/Ri_2/Rf_2/RL, Vcm2, Vbias |
| INA181 datasheet (`RAW/ina181.pdf`, SBOS793H; worked example, §7.1) | pinout p.4; G, V_SP, V_SN, BW per gain, V_OS, gain error p.8; swing limits Eq. 3–4 p.24; input filter `f_-3dB = 1/(2π(R_F+R_F)C_F)`, R_F ≤ 10 Ω, gain error factor Eq. 5 p.25; R_INT per gain Table 8-1 p.26; design example Table 8-3, Eq. 7–8 p.30–31 | R_f, V_cm2 — not needed: single-stage, R_f = G·R_INT (SBOA551 p.14) |
| SBOA551 | five CSA topologies; REF Thevenin (Eq. 7–9); output error per topology (Eq. 12, 15, 18, 19); input-referred = output/G; internal values for INA181A2, INA240A2, INA186A2, INA241A3 only (p.14–15); Ri/Rf by measurement for single-stage (Eq. 20–21) | anything about frequency (one sentence: a REF cap "may help", p.7) |
| Circuit theory | first-order RC poles, Bode of a product of poles | — labelled `theory` in output |

Consequence: the amplifier's own frequency response is modelled as one pole at the datasheet −3 dB
bandwidth. That is a model, not a datasheet statement; every Bode row that includes it is marked `[model]`.

## 3. Inputs

1. `netlist.json` (+ `bom.json`) from `eda_netlist.py` / `eda_evidence.py export|bom`.
2. `device.json`, written by the model from the datasheet. Each value carries `{value, unit, doc, page}`.
   Keys: `part`, `topology` (one of the SBOA551 classes: `single_stage`, `diff_buffer`, `vfb_multistage`,
   `cfb_multistage`, `cfb_single_ina170`, `isolated_hall`), `gain`, `pins` (name → pin number for the
   package), `swing_hi`, `swing_lo`, `ref_range`, `bw_3db`, optional `input_filter_factor` (the
   datasheet's formula, as numbers), optional internals (`ri`, `rf`, `ri2`, `rf2`, `g1`, `rl`, `vcm2`, `vbias`).
   **Entry check** (deterministic): `csa_device.py check` opens each cited page with `pdf_facts` and
   refuses the file when the number is not on that page. Internals may cite SBOA551 p.14–15 only for
   the four parts listed there; any other gain variant is refused, not scaled.
3. `rails`: net name → voltage, from the model with its basis (schematic regulator part + its datasheet
   or a net label like `+5V`). The tool does not guess a voltage from a net name.
4. For selection: `requirements.json` — current range (bi/unidirectional), V_cm range (low-side, high-side,
   in-line 0…V_bus), ADC full scale and bits, error budget (input-referred), target cutoff or the
   frequency that must pass (current-loop bandwidth, PWM frequency), allowed phase lag at that frequency.

## 4. Tools (`~/utilities/csa/`)

| Tool | Does | Output |
|---|---|---|
| `csa_device.py check device.json` | entry check of §3.2 | pass, or each value not found on its page |
| `csa_circuit.py netlist.json --bom bom.json --csa U5 --device device.json --rails rails.json` | walks the nets from the CSA pins: shunt (R between the nets feeding IN+/IN−, possibly through series R), input series R per leg, differential and common-mode caps, REF network (resistors to rails / GND, cap, op-amp buffer or reference IC between source and REF, REF1/REF2 tied or split), output series R and shunt C up to the next IC pin | `circuit.json`: each element with refdes, value, both nets; anything on those nets the walk cannot classify is listed under `unclassified`, never assumed |
| `csa_calc.py circuit.json device.json --rails rails.json [--vcm V ...] [--imax A]` | the computations of §5 (1–4) | text + facts |
| `csa_select.py device.json requirements.json [--circuit circuit.json --fix R12,C4]` | the selection of §6 | ranked candidates in E24/E96 (R) and E12 (C), each with its resulting range, error, fc, phase |

One family: CSAs whose datasheet and SBOA551 class are given. A part with no class, or a topology that
the walk does not match (for example a discrete op-amp difference amplifier), is refused loudly.

## 5. Computations (`csa_calc`)

1. **Range**: `Vout = G·Vdiff + Vref` (SBOA551 Eq. 1/3/5; Eq. 4 for INA170, Eq. 6 for Hall).
   I_max± = (swing_hi − Vref)/(G·R_shunt), (Vref − swing_lo)/(G·R_shunt); then through the output divider
   (if any) to the ADC pin and counts; whichever limit clips first is named. Shunt power at I_max.
2. **REF drive**: divider → `Vref_x = Rb/(Ra+Rb)·Vs`, `Rx = Ra‖Rb` (Eq. 8–9); buffer or reference IC → Rx = its
   output (0 unless the model gives a value); split-supply REF1/REF2 → no external Rx. Output error per
   topology (Eq. 12/15/18/19) over the V_cm range, split into offset and gain-error terms, also input-referred
   (÷G) and as current. Missing internals → "not computable: datasheet gives no Ri+Rf", with the SBOA551
   Eq. 20–21 measurement route for single-stage parts, nothing for multi-stage (p.16).
   Also checks Vref within `ref_range`.
3. **Input filter**: R per leg, C_diff, C_cm → differential pole `1/(2π·2R·(C_diff + C_cm/2))` [theory];
   C_cm mismatch note; gain error from the datasheet formula when given (INA240 Eq. 2), else "not stated".
4. **Output filter**: `1/(2π·R·C)` [theory]; divider gain if a resistor to GND is there.
5. **Bode (deferred, user 2026-12-04 "skip bode plot first")**: product of input pole, amplifier pole `[model]`, output pole. For each requested frequency
   (defaults: each fc, PWM frequency, current-loop bandwidth if given, decade grid): |H| in dB, phase in
   degrees, group delay. The combined −3 dB point is solved numerically, not added by hand.

## 6. Selection (`csa_select`)

Order: shunt → REF → input filter → output filter; each step keeps the earlier choices.
- Shunt: largest E-value with full-range current inside the output swing (and ADC span) at the given margin;
  power at I_max reported.
- REF: Vref for the requested split (bidirectional mid / ratio, unidirectional to a rail); split-supply
  REF1/REF2 first when the part has two REF pins (SBOA551 p.5, p.16); else divider with the largest
  Rx whose REF error fits the budget (solves Eq. 12/15/18/19 for Rx); if none fits → buffer or reference IC,
  stated as the result.
- Input filter: R per leg within the datasheet gain-error budget; C for the target fc; flags a datasheet
  that advises against input filters (INA240 §9.1.1, p.18).
- Output filter: R/C for the target fc (phase lag at the loop bandwidth: with Bode, deferred).

## 7. Verification (tests written before the code)

- SBOA551 Tables 6-1…6-4: Err_Total for Rx = 1, 5, 10, 20, 50 kΩ to the printed precision. Known misprints
  (vault note §5: Table 6-1 Err_Vdiff ×2, Table 6-2 rows 5k/10k swapped, Table 6-3 C column swapped) are
  tested against the equation, not the print.
- INA240 Table 9-1: factor and gain error at 5, 10, 100 Ω.
- Circuit walk: a small hand-written netlist per REF variant (divider, divider+buffer, ref IC, split
  supply) and one with an unknown part on the REF net, which must appear under `unclassified`.
- Device check: a value with a wrong page is refused.

## 7.1 Worked example and acceptance: INA181 (single-stage, SBOA551 Eq. 12)

Every gain variant is computable without SBOA551's table: R_i = R_INT (Table 8-1, p.26), R_f = G·R_INT.
Expected numbers, checked by hand 2026-12-04 (python):

| Check | Inputs | Expected | Source |
|---|---|---|---|
| Swing limit, Eq. 3 | V_S 5 V, V_REF 2.5 V, I 20 A, R_SENSE 1 mΩ, V_SP = V_S − 0.03 | G_max = 123.5 | p.24, p.8 |
| Swing limit, Eq. 4 | V_SN = 0.005 V | G_max = 124.75 (printed 124.75) | p.24, p.30 |
| Gain pick | both limits | A3 (G 100), BW 150 kHz > 100 kHz | p.31, p.8 |
| Offset error, Eq. 7 | V_OS 500 µV, 20 A × 1 mΩ | 2.5 % | p.31 |
| Total error, Eq. 8 (RSS) | 1 % gain error | 2.69 % (printed 2.7 %) | p.31 |
| Input filter, Eq. 5 | A2, R_INT 10 kΩ, R_F 10 Ω | factor 0.99108, gain error 0.89 % | p.25–26 |
| REF error, SBOA551 Eq. 12 | A2, R_i+R_f 494 kΩ (measured sample), V_ref_x 2.5 V, V_cm 25 V, V_diff 50 mV, R_x 1/5/10/20/50 kΩ | ≈ Table 6-1 Err_Total 45.59 / 226.10 / 447.70 / 877.98 / 2073.83 mV, within the table's `m·V_diff` misprint | SBOA551 p.14 |
| REF error with datasheet values | same, R_i+R_f = 10 k + 500 k | 44.08 mV at R_x 1 kΩ (the tool's default: datasheet values, not one measured sample) | p.26 + Eq. 12 |
| Input filter cutoff | R_F 10 Ω, C_F 1 µF (example values) | 7.96 kHz | p.25 |

Document discrepancy (found here, not stated by TI): p.30 prints the Eq. 3 gain limit as 122.5; Eq. 3
with the p.8 V_SP max (V_S − 0.03 V) gives 123.5. 122.5 matches V_SP = V_S − 0.05 V. The conclusion (A3) is the same.
The tool computes from the equation and the p.8 value; the test records the printed 122.5 as a known mismatch.

Netlist test for the INA181 walk: SOT-23 pins (OUT 1, GND 2, IN+ 3, IN− 4, REF 5, VS 6, p.4); a 1 mΩ shunt,
10 Ω per leg + C_F across IN+/IN−, REF from a 2×10 kΩ divider on +5V (R_x 5 kΩ → Err_Total ≈ 218.7 mV at
V_cm 25 V with datasheet values), output R/C to an ADC pin.

## 8. Open points

- Bode (gain/phase table, plot, amplifier pole model): deferred by the user 2026-12-04.
- Where Pi uses these: a skill line in the `evidence` profile, or a new profile for schematic review.

## 9. Built 2026-12-04 (what differs from the draft)

- Built for `single_stage` only (device files, circuit calc, selection); `vfb_multistage` / `cfb_multistage` / `diff_buffer`
  exist as equations in `csa_core.py` (tested against SBOA551 Tables 6-2..6-4; Eq. 19 has no printed table, untested).
- Device check: the printed value must be on the row's own line; `near: 1` only where pdftotext splits a label from its values
  (INA181 `vsn`, `vos`). Found while testing: with +-1 line by default, A1's 350 kHz passed as A2's bandwidth.
- REF1/REF2 on different nets (split supply) is refused, not built. ADC input load and the ADC's own errors are not modelled.
- Not added from the draft: `csa_calc --freq`, `--csv` (Bode deferred).
