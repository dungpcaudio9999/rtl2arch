# rtl2arch — Architecture Diagram Generator from RTL (Verilog / SystemVerilog)

`rtl2arch` automatically analyzes Verilog/SystemVerilog RTL source code (via `pyslang`), bundles signal interconnects, and generates 0-px coordinate-matched architecture diagrams in both **SVG** and **Draw.io (`.drawio`)**, along with intermediate **IR JSON** files and a summary **`report.md`**.

## Key Features
- **Pipeline-Aware Layout for CPU Cores:** Automatically detects pipeline stages (`IF → ID → EX → WB`), aligns blocks within each stage into equal-width columns, embeds real submodules inside stage containers (when `embed_depth: 1`), and frames the core with left/right vertical external interface bars.
- **Portrait A4 Width Fit (`a4_portrait`):** Produces a clean horizontal diagram strip (`width="170mm"` in SVG, `pageWidth="827" pageHeight="1169"` in Draw.io) ready to drop directly into Word/LaTeX papers and technical reports.
- **Color-Coded Roles & Legend:** All blocks use crisp sharp-cornered rectangles (`rx="0"` / `rounded=0`), color-coded by architectural role (`Pipeline Stage`, `Compute / ALU`, `Memory / Buffer`, `Control / CSR`, `Mux / Glue`, `I/O`, `Blackbox`, `Submodule`) with an automatic **Legend** at the bottom.
- **Clean Orthogonal Routing:** Merges opposite-direction connections into bidirectional arrows (`↔`), prevents edge-label overlaps with blocks, and renders **arc jumps (bridges)** at wire crossings in both SVG and Draw.io.

---

## 1. Requirements
- **Python 3.10+** with `pyslang`, `lxml`, and `pyyaml` installed (note: if your shell has a `conda (base)` environment active without these packages, run with `/usr/bin/python3` or run `conda deactivate` first).
- **Node.js (`node`)** and `elkjs` under `rtl2arch/node_modules` (included in the repository).

---

## 2. Inputs Required to Run `rtl2arch`

To generate diagrams, provide **one of the following primary inputs**, plus optional build/styling inputs:

| Input | Required? | Description |
|---|---|---|
| **Project directory** (`--project <dir>`) | Recommended (Standardized) | Point directly to an RTL project directory. Automatically discovers RTL files from `Bender.yml`, FuseSoC `*.core`, `*.f` filelists, or recursive RTL scan; orders packages → interfaces → modules; generates `<out>/auto.f`, IR JSON, diagrams, and `<out>/run_commands.sh`. |
| **RTL source files** (`files ...`) | One of `--project` / RTL / `-f` / `--from-ir` | One or more Verilog / SystemVerilog files (`.v`, `.sv`), including package files (`*_pkg.sv`) before modules that use them. |
| **Filelist** (`-f <file.f>`) | One of `--project` / RTL / `-f` / `--from-ir` | Standard EDA filelist containing RTL paths, `+incdir+` / `-I`, and `+define+` / `-D` flags. |
| **Existing IR JSON** (`--from-ir <mod.json>`) | One of `--project` / RTL / `-f` / `--from-ir` | Re-render SVG / Draw.io directly from a previously generated IR JSON (skips `pyslang` parsing). |
| **Top module** (`--top <module>`) | Recommended | Name of the top-level module to elaborate and draw (auto-detected if omitted). |
| **Include dirs** (`-I <dir>`) | Optional | Repeatable include search paths for `` `include `` headers. |
| **Defines** (`-D <MACRO[=VAL]>`) | Optional | Repeatable preprocessor macros. |
| **Diagram Template** (`--template <name>`) | Optional | Layout preset: `cpu_pipeline` (default), `cpu_swimlane`, `cpu_banded`, `soc`, or `microarch`. |
| **Custom Config** (`--config <file.yaml>`) | Optional | YAML overrides for bundle rules, colors, shapes, or explicit stage mapping (merged over `configs/default.yaml` and the selected template). |

---

## 3. Diagram Templates (`--template`)

`rtl2arch` ships with 5 built-in templates under `configs/templates/`:

| Template | Reference Style | Best For |
|---|---|---|
| `cpu_pipeline` *(default)* | Ibex-style horizontal pipeline | In-order CPU cores with `IF → ID → EX → WB` stages and left/right external interface bars. |
| `cpu_swimlane` | Ariane / CVA6 overview | Pipelined/OoO CPUs with a top **Cache Subsystem** band, pastel vertical stage swimlanes (`Frontend`, `ID`, `Issue`, `Execute`, `Commit`), and vertical pipeline register dividers. |
| `cpu_banded` | BOOM architecture | Top-to-bottom banded CPU cores (`FrontEnd → Execute → Load/Store Unit`) with an optional right-side `L2 / Memory` band. |
| `soc` | Cheshire / Carfield SoC | System-on-Chip diagrams with a central horizontal **System Bus / Crossbar**, Initiators/Masters on top, and Targets/Peripherals/Memory below. |
| `microarch` | Ibex `if_stage` / `de_ex_stage` / `icache` | Single-stage or single-unit microarchitecture datapath analysis with hardware **MUX trapezoids**, vertical **Pipeline Register** bars, and detailed bit-width wire labels. |

### Template CLI Examples
```bash
# Ariane/CVA6-style CPU swimlane diagram
/usr/bin/python3 -m rtl2arch.cli --from-ir out_ibex/ir/ibex_core.json --template cpu_swimlane --out out_swimlane

# BOOM-style vertical banded CPU diagram
/usr/bin/python3 -m rtl2arch.cli --from-ir out_ibex/ir/ibex_core.json --template cpu_banded --out out_banded

# Cheshire/Carfield-style SoC architecture diagram
/usr/bin/python3 -m rtl2arch.cli tests/rtl/axi_apb_bus.sv --top axi_apb_bus --template soc --out out_soc

# Single-stage CPU microarchitecture datapath diagram
/usr/bin/python3 -m rtl2arch.cli --from-ir out_ibex/ir/ibex_if_stage.json --template microarch --out out_microarch
```

---

## 4. Quick Start

Navigate to the `rtl2arch` directory:
```bash
cd /home/dungpcicd/ndmoney4porsche/tools/draw_diagram/rtl2arch
```

### Standardized One-Command Project Mode (`--project`, Recommended)
Point `rtl2arch` at any RTL repository — it automatically reads `Bender.yml`, FuseSoC `*.core`, `*.f`, or scans RTL sources, generates `auto.f` + IR JSON + diagrams, and writes ready-to-use commands to `<out>/run_commands.sh`:
```bash
/usr/bin/python3 -m rtl2arch.cli --project /path/to/rtl_project --out out_project
```

### Single RTL File
```bash
/usr/bin/python3 -m rtl2arch.cli tests/rtl/axi_apb_bus.sv --top axi_apb_bus --out out
```

### Using a Filelist (`.f`)
```bash
/usr/bin/python3 -m rtl2arch.cli -f path/to/filelist.f --top my_top --out out
```

### Real-World Example (Ibex Core)
```bash
/usr/bin/python3 -m rtl2arch.cli \
  /home/dungpcicd/ndmoney4porsche/projects/ibex/rtl/ibex_pkg.sv \
  /home/dungpcicd/ndmoney4porsche/projects/ibex/rtl/*.sv \
  -I /home/dungpcicd/ndmoney4porsche/projects/ibex/rtl \
  -I /home/dungpcicd/ndmoney4porsche/projects/ibex/vendor/lowrisc_ip/ip/prim/rtl \
  -I /home/dungpcicd/ndmoney4porsche/projects/ibex/shared/rtl \
  --top ibex_core \
  --ignore-unknown-modules \
  --out out_ibex \
  --no-cache
```

### Re-render Directly from Existing IR JSON (Skip RTL Parsing)
```bash
/usr/bin/python3 -m rtl2arch.cli --from-ir out_ibex/ir/ibex_core.json --out out_ibex
```

---

## 5. Command-Line Options (CLI)

| Option | Description |
|---|---|
| `--project <dir>` | Auto-discover RTL project (`Bender.yml`, FuseSoC `*.core`, `*.f`, or fallback scan) and emit `auto.f` + `run_commands.sh` |
| `files` | List of RTL source files (`.v`, `.sv`) |
| `-f, --filelist <file.f>` | Path to a filelist containing source files, `-I`, and `-D` flags |
| `--top <module>` | Top module name to render |
| `--out <dir>` | Output directory (default: `out/`) |
| `--ir-dir <dir>` | Optional separate directory for IR JSON files (default: `<out>/ir/`) |
| `--config <file.yaml>` | Custom YAML configuration file (merged over `configs/default.yaml`) |
| `--template <name>` | Diagram template preset: `cpu_pipeline`, `cpu_swimlane`, `cpu_banded`, `soc`, `microarch` |
| `--depth <N>` | Hierarchy extraction depth (automatically at least `1 + embed_depth`) |
| `-I, --incdir <dir>` | Include directory (repeatable) |
| `-D, --define <MACRO>` | Preprocessor macro definition (repeatable) |
| `--page <mode>` | Target page format: `a4-portrait` (default) or `auto` |
| `--no-pipeline` | Disable automatic pipeline stage partitioning |
| `--ignore-unknown-modules` | Treat unresolved module definitions as `blackbox` blocks |
| `--glue-mode <mode>` | Top-level glue logic handling: `merge` (default), `node`, or `collapse` |
| `--expand-arrays` | Expand instance/generate arrays instead of folding into `×N` |
| `--keep-globals` | Keep global nets (`clk`, `rst`, `scan`) instead of filtering them out |
| `--compact-labels` | Show concise bus labels without bit-width breakdown |
| `--no-cache` | Bypass IR cache and force a fresh parse and render |
| `--from-ir <file.json>` | Render directly from an IR JSON file (automatically loads sibling child IRs) |
| `--netlistsvg` | Also emit Yosys-compatible JSON for `netlistsvg` comparison |
| `--list-instances` | Print instances found in the top module |

---

## 6. Output Structure

Running the tool populates `--out` (e.g., `out_ibex/`) with:
- `<module>.svg` — Vector architecture diagram (view in any browser or embed in reports).
- `<module>.drawio` — Editable Draw.io diagram with exact 0-px coordinate parity with the SVG.
- `ir/<module>.json` — Intermediate Representation (IR) JSON with all modules, parameters, and bundles.
- `report.md` — Markdown summary listing modules, parameters, and signal bus tables.
- `auto.f` *(when using `--project`)* — Auto-generated standardized filelist (`+incdir+`, `+define+`, packages → interfaces → modules).
- `run_commands.sh` *(when using `--project`)* — Executable runbook with reproducible CLI commands and template-switching flags.

---

## 7. Configuration via YAML (`configs/default.yaml`)

Create a custom YAML file and pass `--config my_config.yaml` to override defaults:

```yaml
layout:
  page: 'a4_portrait'      # 'a4_portrait' | 'auto'
  pipeline_mode: 'auto'    # 'auto' | 'off'
  embed_depth: 1           # 1 = embed child submodules inside each stage; 0 = off
  edge_mode: 'aggregate'   # 'aggregate' (one edge per block pair) | 'detail'
  edge_labels: 'named'     # 'named' | 'signals' | 'width' | 'none'
  group_same_def: 4        # fold >= N sibling instances of one definition into ×N (0 = off)
  # Optional explicit pipeline stage mapping for custom module names:
  pipeline_stages:
    - [if_stage_i]
    - [id_stage_i, cs_registers_i]
    - [ex_block_i, load_store_unit_i]
    - [wb_stage_i]

styles:
  # Optional per-node/definition color-role override (stage|alu|memory|control|mux|io|blackbox|default)
  shapes:
    my_custom_unit: alu
```

---

## 8. Running Tests

```bash
cd /home/dungpcicd/ndmoney4porsche/tools/draw_diagram/rtl2arch
pytest tests/test_project_discovery.py tests/test_templates.py tests/test_layout_geometry.py tests/test_backends.py tests/test_arch_view.py tests/test_cli_pipeline.py tests/test_ir_golden.py
```
