# csa — current-sense amplifier front end

Range, REF-drive error, filter cutoffs and R/C selection for a CSA on a schematic, from its datasheet. Spec: `spec_csa.md`.
Only `single_stage` devices (SBOA551 class; INAx181 checked) have device files and the selection; the error equations of the
three other SBOA551 classes are in `csa_core.py` and tested against SBOA551 Tables 6-2..6-4. Bode (gain/phase) is deferred.

| Tool | What it states |
|---|---|
| `csa_device.py check DEVICE.json` | every datasheet value of the device file is printed on its page and row (pdftotext); refuses otherwise. `which` (min/typ/max) is recorded, not checked |
| `csa_circuit.py NETLIST.json --csa U1 --device DEVICE.json --out circuit.json` | parts on the CSA pins from the normalized netlist (`schematic/eda_evidence.py export`, or for a PDF-only board `schematic_pdf/orcad_pdf_nets.py PDF --pages A-B --netlist NETLIST.json`): shunt (also through zero-ohm links such as `*Short_0201`), series R, input C, REF divider/IC, output RC; anything else is `unclassified`. Unnamed ground symbols of a PDF netlist (`?gnd...`) are taken as GND and the output says so under `assumptions` |
| `csa_calc.py circuit.json DEVICE.json --rails rails.json --vcm V --imax A [--adc-vref V --adc-bits N]` | current range at the swing and ADC limits, REF Thevenin and its error (SBOA551 Eq. 12) per Vcm, input/output cutoff, datasheet error budget (Eq. 7-8) |
| `csa_select.py req.json DEVICE.json ...` | shunt (Eq. 2), gain variant (Eq. 3-4, BW, Eq. 7-8), REF divider pairs within an error budget (else buffer/ref IC), input and output R/C |

Inputs the model supplies, each with a basis: the device file (from the datasheet; see `examples/ina181a*.json`; `ina181a2_sc70.json` is the DCK/SC70 pinout), and the rail
voltages (`rails.json`: net -> volts + basis); net names are never read as voltages.

Tests: `cd ~/utilities/csa && python3 -m unittest` (needs `pdftotext` and `~/llm-wiki/RAW/ina181.pdf`).
