# rtl2arch

Generate clean architecture block diagrams (`.svg` and `.drawio`) from Verilog / SystemVerilog RTL.

**Pipeline:** `pyslang` → Net graph → Rules engine → IR v1.0 JSON → `elkjs` layout → SVG / `.drawio` (+ optional `netlistsvg` JSON)

## Installation

```bash
npm install
pip install -e ".[dev]"
```

Requirements:
- Python >= 3.10 (`pyslang==11.0.0`, `PyYAML`, `jsonschema`, `lxml`)
- Node.js >= 18 (`elkjs`)

## Quick Start

```bash
rtl2arch -f filelist.f --top soc_top --out out/
```

With configuration, hierarchy drill-down, and blackbox tolerance:

```bash
rtl2arch -f filelist.f --top soc_top --config rtl2arch.yaml --depth 2 --ignore-unknown-modules --out out/
```

Render directly from an existing IR JSON (for integration with `drawio-skill` or custom post-processing):

```bash
rtl2arch --from-ir out/ir/soc_top.json --out out/
```

## Outputs

- `out/ir/<module>.json` — Versioned Intermediate Representation (`ir_version: "1.0"`)
- `out/<module>.svg` — Vector block diagram with clock-domain legend and drill-down links
- `out/<module>.drawio` — Editable Draw.io diagram with identical block coordinates (0 px discrepancy)
- `out/report.md` — Summary of nodes, bundles, filtered globals, CDC/RDC crossings, and warnings

## Configuration (`rtl2arch.yaml`)

```yaml
globals:
  keep: []
  extra_regex: ['^dft_']
  fanout_ratio: 0.6
bundles:
  - name: AXI4
    match: '^(m|s)?_?axi_?(aw|w|b|ar|r)'
    initiator_hint: 'valid'
    bus_type: 'AXI'
layout:
  pin:
    u_cpu: [0, 0]
  glue_mode: collapse  # or 'node'
```
