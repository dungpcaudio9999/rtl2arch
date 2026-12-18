"""Tests for leaf-module behavioral datapath extraction (--datapath)."""

from __future__ import annotations

from pathlib import Path

from rtl2arch.cli import main
from rtl2arch.frontend.slang_loader import load_design
from rtl2arch.netgraph.data_control_path import build_data_control_path_ir


def test_datapath_alu_and_pipelined_mul(tmp_path: Path) -> None:
    alu_sv = tmp_path / "mini_alu.sv"
    alu_sv.write_text(
        """
module mini_alu (
  input  logic [1:0]  op_i,
  input  logic [31:0] a_i,
  input  logic [31:0] b_i,
  output logic [31:0] res_o
);
  logic [31:0] add_res;
  logic [31:0] shift_res;
  logic [31:0] xor_res;

  assign add_res   = a_i + b_i;
  assign shift_res = a_i << b_i[4:0];
  assign xor_res   = a_i ^ b_i;

  always_comb begin
    case (op_i)
      2'd0:    res_o = add_res;
      2'd1:    res_o = shift_res;
      default: res_o = xor_res;
    endcase
  end
endmodule
""",
        encoding="utf-8",
    )

    design = load_design(files=[str(alu_sv)], top="mini_alu")
    ir = build_data_control_path_ir(design.top_module)
    node_ids = {n.id for n in ir.nodes}
    assert "add_sub" in node_ids
    assert "shifter" in node_ids
    assert "bitwise" in node_ids
    assert "result_mux" in node_ids
    # Operators feed the result_mux
    edges = {(b.src, b.dst) for b in ir.bundles}
    assert ("add_sub", "result_mux") in edges
    assert ("shifter", "result_mux") in edges
    assert ("bitwise", "result_mux") in edges

    out_dir = tmp_path / "out_alu"
    rc = main([str(alu_sv), "--top", "mini_alu", "--template", "microarch", "--datapath", "--out", str(out_dir), "--no-cache"])
    assert rc == 0
    svg_txt = (out_dir / "mini_alu.svg").read_text(encoding="utf-8")
    assert "add_sub" in svg_txt
    assert "shifter" in svg_txt
    assert "MUX" in svg_txt


def test_datapath_pipelined_multiplier_ff(tmp_path: Path) -> None:
    mul_sv = tmp_path / "mini_mul.sv"
    mul_sv.write_text(
        """
module mini_mul (
  input  logic        clk_i,
  input  logic        rst_ni,
  input  logic [31:0] a_i,
  input  logic [31:0] b_i,
  output logic [63:0] prod_o
);
  logic [63:0] mul_d, mul_q;
  assign mul_d = a_i * b_i;

  always_ff @(posedge clk_i or negedge rst_ni) begin
    if (!rst_ni) mul_q <= '0;
    else         mul_q <= mul_d;
  end

  assign prod_o = mul_q;
endmodule
""",
        encoding="utf-8",
    )

    design = load_design(files=[str(mul_sv)], top="mini_mul")
    ir = build_data_control_path_ir(design.top_module)
    node_ids = {n.id for n in ir.nodes}
    assert "mul_unit" in node_ids
    assert "regs_ff" in node_ids
    edges = {(b.src, b.dst) for b in ir.bundles}
    assert ("mul_unit", "regs_ff") in edges


def test_data_control_path_fsm_and_dashed_ctrl_edges(tmp_path: Path) -> None:
    fsm_sv = tmp_path / "mini_fsm_mul.sv"
    fsm_sv.write_text(
        """
module mini_fsm_mul (
  input  logic        clk_i,
  input  logic        rst_ni,
  input  logic        valid_i,
  input  logic [31:0] a_i,
  input  logic [31:0] b_i,
  output logic        ready_o,
  output logic [63:0] prod_o
);
  logic state_q, state_d;
  logic [63:0] mul_d, mul_q;

  assign state_d = valid_i ? 1'b1 : 1'b0;
  assign ready_o = state_q;
  assign mul_d   = state_q ? (a_i * b_i) : 64'd0;

  always_ff @(posedge clk_i or negedge rst_ni) begin
    if (!rst_ni) begin
      state_q <= 1'b0;
      mul_q   <= '0;
    end else begin
      state_q <= state_d;
      mul_q   <= mul_d;
    end
  end

  assign prod_o = mul_q;
endmodule
""",
        encoding="utf-8",
    )

    out_dir = tmp_path / "out_fsm"
    rc = main([str(fsm_sv), "--top", "mini_fsm_mul", "--template", "microarch", "--data-control-path", "--out", str(out_dir), "--no-cache"])
    assert rc == 0
    svg_txt = (out_dir / "mini_fsm_mul.svg").read_text(encoding="utf-8")
    assert "fsm_ctrl" in svg_txt
    assert "mul_unit" in svg_txt
    assert "#d97706" in svg_txt
    assert 'stroke-dasharray="4,2"' in svg_txt
