"""Tests for standardized --project RTL auto-discovery (Bender, FuseSoC, .f, fallback scan)."""

from __future__ import annotations

from pathlib import Path

from rtl2arch.cli import main
from rtl2arch.frontend.project_discovery import discover_project


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_discover_bender_manifest(tmp_path: Path) -> None:
    proj = tmp_path / "my_soc"
    _write(proj / "include" / "defs.svh", "`define DATA_W 32\n")
    _write(proj / "rtl" / "soc_pkg.sv", "package soc_pkg; typedef logic [31:0] word_t; endpackage\n")
    _write(proj / "rtl" / "axi_xbar.sv", "module axi_xbar(input logic clk_i, input logic [31:0] a, output logic [31:0] b); assign b = a; endmodule\n")
    _write(
        proj / "rtl" / "my_soc_top.sv",
        "module my_soc_top(input logic clk_i, input logic [31:0] in_d, output logic [31:0] out_d);\n"
        "  axi_xbar u_xbar(.clk_i(clk_i), .a(in_d), .b(out_d));\n"
        "endmodule\n",
    )
    _write(proj / "tb" / "tb_soc.sv", "module tb_soc; endmodule\n")
    _write(
        proj / "Bender.yml",
        """
package:
  name: my_soc
sources:
  - include_dirs:
      - include
    defines:
      SYNTHESIS: 1
    files:
      - rtl/my_soc_top.sv
      - rtl/axi_xbar.sv
      - rtl/soc_pkg.sv
  - target: test
    files:
      - tb/tb_soc.sv
""",
    )

    res = discover_project(proj)
    assert res.source_kind == "bender"
    assert res.manifest_path == (proj / "Bender.yml").resolve()
    names = [p.name for p in res.files]
    assert names[0] == "soc_pkg.sv"  # package ordered first
    assert "tb_soc.sv" not in names  # test target excluded
    assert any(p.name == "include" for p in res.incdirs)
    assert "SYNTHESIS=1" in res.defines
    assert res.inferred_top == "my_soc_top"
    assert res.inferred_template == "soc"


def test_discover_fusesoc_core_manifest(tmp_path: Path) -> None:
    proj = tmp_path / "ibex_mini"
    _write(proj / "rtl" / "defs.svh", "`define W 32\n")
    _write(proj / "rtl" / "cpu_pkg.sv", "package cpu_pkg; endpackage\n")
    _write(proj / "rtl" / "if_stage.sv", "module if_stage(input logic clk_i); endmodule\n")
    _write(proj / "rtl" / "id_stage.sv", "module id_stage(input logic clk_i); endmodule\n")
    _write(proj / "rtl" / "ex_block.sv", "module ex_block(input logic clk_i); endmodule\n")
    _write(
        proj / "rtl" / "ibex_core.sv",
        "module ibex_core(input logic clk_i);\n"
        "  if_stage u_if(.clk_i(clk_i));\n"
        "  id_stage u_id(.clk_i(clk_i));\n"
        "  ex_block u_ex(.clk_i(clk_i));\n"
        "endmodule\n",
    )
    _write(proj / "tb" / "tb_core.sv", "module tb_core; endmodule\n")
    _write(
        proj / "ibex_mini.core",
        """CAPI=2:
name: "demo:cpu:ibex_mini:0.1"
filesets:
  files_rtl:
    files:
      - rtl/defs.svh: {is_include_file: true, file_type: systemVerilogSource}
      - rtl/ibex_core.sv
      - rtl/if_stage.sv
      - rtl/id_stage.sv
      - rtl/ex_block.sv
      - rtl/cpu_pkg.sv
    file_type: systemVerilogSource
  files_sim:
    files:
      - tb/tb_core.sv
    file_type: systemVerilogSource
""",
    )

    res = discover_project(proj)
    assert res.source_kind == "fusesoc"
    names = [p.name for p in res.files]
    assert names[0] == "cpu_pkg.sv"
    assert "tb_core.sv" not in names
    assert res.inferred_top == "ibex_core"
    assert res.inferred_template == "cpu_pipeline"


def test_discover_filelist_manifest(tmp_path: Path) -> None:
    proj = tmp_path / "flist_proj"
    _write(proj / "inc" / "h.svh", "`define X 1\n")
    _write(proj / "rtl" / "sub.sv", "module sub(input logic a, output logic b); assign b = a; endmodule\n")
    _write(
        proj / "rtl" / "top_mod.sv",
        "module top_mod(input logic a, output logic b); sub u_sub(.a(a), .b(b)); endmodule\n",
    )
    _write(
        proj / "rtl.f",
        "+incdir+inc\n+define+RTL_MODE=1\nrtl/top_mod.sv\nrtl/sub.sv\n",
    )

    res = discover_project(proj)
    assert res.source_kind == "filelist"
    assert res.inferred_top == "top_mod"
    assert "RTL_MODE=1" in res.defines
    assert any(p.name == "inc" for p in res.incdirs)


def test_discover_fallback_scan_and_cli_end_to_end(tmp_path: Path) -> None:
    proj = tmp_path / "demo_chip"
    _write(proj / "rtl" / "base_pkg.sv", "package base_pkg; localparam int W = 8; endpackage\n")
    _write(
        proj / "rtl" / "derived_pkg.sv",
        "package derived_pkg; import base_pkg::*; localparam int W2 = W; endpackage\n",
    )
    _write(
        proj / "rtl" / "u_left.sv",
        "module u_left(input logic [7:0] a, output logic [7:0] b); assign b = a; endmodule\n",
    )
    _write(
        proj / "rtl" / "u_right.sv",
        "module u_right(input logic [7:0] a, output logic [7:0] b); assign b = a; endmodule\n",
    )
    _write(
        proj / "rtl" / "demo_chip_top.sv",
        "module demo_chip_top(input logic [7:0] in_d, output logic [7:0] out_d);\n"
        "  import derived_pkg::*;\n"
        "  logic [W2-1:0] mid;\n"
        "  u_left  u0(.a(in_d), .b(mid));\n"
        "  u_right u1(.a(mid),  .b(out_d));\n"
        "endmodule\n",
    )
    _write(proj / "tb" / "tb_ignore.sv", "module tb_ignore; endmodule\n")

    res = discover_project(proj)
    assert res.source_kind == "scan"
    names = [p.name for p in res.files]
    assert names.index("base_pkg.sv") < names.index("derived_pkg.sv")
    assert "tb_ignore.sv" not in names
    assert res.inferred_top == "demo_chip_top"

    out_dir = tmp_path / "out_chip"
    rc = main(["--project", str(proj), "--out", str(out_dir), "--no-cache"])
    assert rc == 0
    assert (out_dir / "auto.f").is_file()
    assert (out_dir / "run_commands.sh").is_file()
    assert (out_dir / "ir" / "demo_chip_top.json").is_file()
    assert (out_dir / "demo_chip_top.svg").is_file()
    assert (out_dir / "demo_chip_top.drawio").is_file()
    assert (out_dir / "report.md").is_file()
    runbook_txt = (out_dir / "run_commands.sh").read_text(encoding="utf-8")
    assert "--from-ir" in runbook_txt
    assert "auto.f" in runbook_txt
