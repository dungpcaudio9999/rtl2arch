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
  glue_mode: merge       # 'merge' | 'node' | 'collapse'
  group_same_def: 4      # fold >= N same-definition siblings into one ×N block (0 = off)
  edge_labels: named     # 'named' | 'signals' | 'width' | 'none'
```

### Architecture-level simplification

| Option | Default | Effect |
|---|---|---|
| `glue_mode` | `merge` | All parent-level `assign`/`always_*` logic becomes one `glue_logic` block, giving a star topology. `collapse` threads edges *through* logic and creates false block-to-block edges across shared decode/mux logic; `node` draws one glue block per statement. |
| `globals.fanout_ratio` | `0.6` | Only applies to broadcast nets that enter from a parent input port. Nets driven internally are datapath and are never hidden. |
| generate folding | on | Loop entries are grouped by instance path and definition, so a `for` with an inner `if` generate still folds into `×N`. |
| `group_same_def` | `4` | Sibling scalar instances of one definition fold into `<def> ×N`; edges between members are dropped. `--expand-arrays` disables it. |
| `edge_labels` | `named` | Aggregated edges show bus/struct/prefix names and total width; unnamed wires contribute width only. |
