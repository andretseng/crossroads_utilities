# Schematic evidence tools

Read-only Python parsers for native Altium/OrCAD schematics, KiCad exported
netlists, IPC-D-356A and Excel/CSV BOMs. Source files are never modified or deleted.
The parsers are not replacements for an EDA compiler: unsupported constructs are
reported as partial evidence. Review diagnostics before using connectivity.

Run from this directory using the existing uv environment:

```sh
uv run --offline python eda_netlist.py project.PrjPcb --output netlist.json
uv run --offline python eda_netlist.py board.DSN --output netlist.json
uv run --offline python eda_netlist.py package.zip --entry path/to/project.PrjPcb --output netlist.json
uv run --offline python eda_evidence.py export board.net > kicad.json
uv run --offline python eda_evidence.py export board.ipc > ipc.json
uv run --offline python eda_evidence.py bom board.xlsx > bom.json
uv run --offline python eda_evidence.py component netlist.json U14 --bom bom.json
uv run --offline python eda_evidence.py net netlist.json CAN_STB
uv run --offline python eda_evidence.py compare ipc.json netlist.json
uv run --offline python eda_evidence.py inspect netlist.json --bom bom.json
uv run --offline python eda_evidence.py verify netlist.json --bom bom.json
uv run --offline python eda_prepare.py ingest --package package.zip --board BOARD_001 --stage /tmp/stage
uv run --offline python eda_prepare.py ingest --pdf-only drawing.pdf --board BOARD_PDF --stage /tmp/stage
uv run --offline python eda_prepare.py verify /tmp/stage [--allow-partial]
uv run --offline python eda_prepare.py promote /tmp/stage --raw-dir /path/to/RAW [--allow-partial]
uv run --offline python eda_prepare.py query /path/to/RAW --board BOARD_001 --component U14
```

`eda_prepare.py` unifies Track A (design package ZIP/directory) and Track B (PDF-only, auto-detecting Altium via `altium_pdf_nets.py` and OrCAD via `orcad_pdf_nets.py`, falling back to `pdf_only_visual` for unsupported/scanned PDFs) into flat sidecar retention (`<board>.pdf`, `<board>.netlist.json`, optional `<board>.bom.json`/`<board>.ipc.json`, `<board>.validation.json`, `<board>.manifest.json`). `eda_evidence.py` accepts `schema_version: "1.0"` PDF-vector netlists (`altium-pdf-vector`, `orcad-pdf-vector`, `kicad-pdf-vector`), keeping their `partial` status visible.

`export` writes the full normalized netlist/IPC model; `bom` writes the full BOM
model. Both can be reloaded from JSON. Do not redirect output onto an input file.
Native ZIP input automatically selects a single project/DSN (or a single SchDoc
when there is no project); multiple designs require `--entry`.

## JSON and validation

New artifacts use `schema_version: "1.0"` and record the parser version.
Unsupported schema versions and invalid core field types are rejected. Legacy
unversioned JSON is readable but carries a warning and partial status. Original
`source` and `upstream_sources` remain intact when a JSON file is loaded;
`artifact_source` identifies the file currently being read. Native project exports
hash all consumed sheets and preserve per-record/per-sheet locators. ZIP locators
refer to archive members rather than removed temporary files.

`inspect` reports `complete`, `partial` or `failed`. Structural conflicts such as
a pin on multiple nets produce exit code 1. `verify` additionally returns 1 for
partial evidence, source/BOM differences or parser warnings. Parsing errors return
2. A complete result establishes only these structural checks, not EDA equivalence,
assembly revision agreement, correct electrical behavior or authorization to
remove originals. Empty required models cannot pass. PDF import/publication and
manifest verification are not implemented by this command.

Queries include diagnostics, completeness and validation status. Duplicate or
ambiguous net names/aliases require an exact qualified name returned by `export`.
Comparison retains counts and detailed endpoint lists for ambiguous and unmatched
pins; zero splits/merges applies only to the explicitly compared endpoint subset.

## Native format boundaries

Altium selects the active part/display pins, retains component occurrences,
interprets junction dots and same-kind logical identifiers, and preserves aliases.
Automatic `HierarchyMode=0` projects with no sheet symbols/entries use Flat scope
when ports exist, otherwise Global. In Flat scope net labels remain local and
ports connect across sheets; different identifier kinds are not equated merely
by equal text. Other serialized scope settings and hierarchical constructs are
reported as unresolved; cross-sheet joins are withheld. Variant overrides and
hidden `CONNECTTO` pins are not applied. Buses, harnesses and off-sheet constructs
outside the implemented subset emit diagnostics. Additional-stream parse failures
are reported. Unsupported binary record framing fails parsing.

OrCAD retains unnamed connected nets, unconnected pins, aliases and component
occurrences. Parser version `0.2.1` decodes global and off-page connector records.
Their logical names resolve against the native page net identifiers. Same-page
aliases join locally; matching off-page connectors join within one schematic
folder; global identifiers also connect matching local aliases. Equal names on
separate pages alone do not join ordinary local nets. Every cross-page join
retains its rule and source connector offsets, object IDs and page/net locators.
The `connectors` array survives JSON export/reload with status and attachment evidence.

This is our direct Python DSN reader: KiCad installation, conversion and exports
are not required. OpenOrCadParser and KiCad's open-source reader were consulted
for binary record layout; they are not runtime dependencies.

PROC190A and PROC190E1 pass full IPC endpoint partition comparisons (4,924 and
4,887 shared endpoints respectively; zero missing/ambiguous endpoints, splits
or merges). The regression suite also tests isolation of equal-name local nets
and different schematic folders. These checks establish the tested scalar-net
subset, not equivalence to every OrCAD feature. Hierarchical ports/blocks,
connector name overrides, unmapped connectors, omitted views and buses remain
explicit partial diagnostics; they are not silently treated as resolved.

Scope references used during repair:
- [Altium project net identifier scope](https://www.altium.com/documentation/altium-designer/accessing-defining-managing-project-options)
- [Altium connectivity and distinct identifier kinds](https://www.altium.com/documentation/altium-designer/schematic/creating-circuit-connectivity)
- [OpenOrCadParser connector records](https://github.com/Werni2A/OpenOrCadParser/blob/main/src/Structures/StructGraphicInst.cpp)
- [KiCad OrCAD structure reader](https://docs.kicad.org/doxygen/orcad__structures_8cpp_source.html)
- [Cadence off-page connectivity](https://community.cadence.com/cadence_technology_forums/pcb-design/f/allegro-x-capture-cis/52453/orcad---tip-of-the-week-connectivity-across-different-pages-in-a-design)

## BOM interpretation

Use `--sheet` for multi-sheet workbooks and `--columns columns.json` for explicit
header/assembly conventions. Headers can follow banner rows. `header_row` in the
mapping is an optional one-based row selector. Canonical fields are `designator`,
`fitted`, `quantity`, `value`, `part_number`, `manufacturer`, `footprint`, and
`description`. Unknown columns are retained as indexed `extra_fields`; complete
`raw_cells`, headers, preamble and worksheet names are also retained. Formulas are
not executed; formula cells remain raw and are diagnosed (a formula in a required
numeric field fails parsing).

DNP/DNI columns have inverse boolean polarity: `Yes` means not fitted. For a
custom header set `population_polarity` to `dnp` or `fitted`. Missing population
information remains unknown. DNI markers in arbitrary value/MPN columns are not
assumed: opt in using `dni_fields`. Conflicting fitted and DNI evidence is flagged.
Real hyphenated references such as `SH-J1` and mechanical `!PCB1` are accepted;
numeric ranges such as `R1-R4` are rejected. Whitespace reference groups remain
opt-in. Nonfinite, negative and fractional quantities are rejected.

For the local PROC190A BOM use this mapping:

```json
{"designator_separator":"whitespace","dni_fields":["value","part_number"]}
```

Then use `bom board.xlsx --columns columns.json > bom.json`. An absent DNI marker
does not establish fitted status. Quantity conventions remain visible as review
items; they never silently change population.

## IPC and ZIP handling

IPC indexes supported 317/327 component-pin records with four-character pin IDs.
Every input line is retained in `records` with opcode and line number, including
unindexed opcodes, units, physical fields and N/C/VIA records. This preserves the
raw information; it does not claim to interpret all physical geometry fields.

Both ZIP readers use bounded member/total reads and reject selected unsafe or
encrypted paths and duplicate/case-colliding member names. Native project-relative
`..` dependencies are normalized within the archive root; escapes are rejected.
XLSX ZIP expansion is checked before parsing. Limits are engineering bounds, not a
claim that all untrusted documents are harmless.

The legacy `bundle` command accepts a separate PDF plus a ZIP containing netlist,
original BOM and optional IPC. Explicit missing selectors always fail. It checks
only the PDF signature/hash and does not implement PDF rendering or semantic
analysis. Direct normalized JSON commands above do not require repackaging a ZIP.

## Tests

```sh
uv run --offline python -m unittest discover -s tests -v
SCHEMATIC_CORPUS=/home/andre/Downloads uv run --offline python -m unittest discover -s tests -v
```

The default suite uses isolated fixtures. The optional corpus suite reads local
MCU178E2, PROC193A, PROC193E2, PROC190A and PROC190E1 packages without modifying them. It
checks recovered endpoints, Altium IPC agreement, BOM retention and JSON reloads.
The OrCAD corpus tests require resolved connectors, complete status and no
IPC partition differences. Synthetic cases retain partial diagnostics for
unsupported or unresolved connector semantics. No VLM, scanned-PDF OCR or end-to-end ZIP publication is tested here.
