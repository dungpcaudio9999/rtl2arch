"""Geometric layout checks: non-overlapping blocks, orthogonal wires, port anchoring."""

from __future__ import annotations

from pathlib import Path

import pytest

from rtl2arch.config import load_config
from rtl2arch.frontend.slang_loader import load_design
from rtl2arch.layout.elk_runner import LaidOutNode, run_elk_layout
from rtl2arch.netgraph.builder import build_netgraph
from rtl2arch.rules.bundler import build_module_ir

RTL_DIR = Path(__file__).resolve().parent / "rtl"


def _boxes_overlap(a: LaidOutNode, b: LaidOutNode) -> bool:
    return not (
        a.x + a.width <= b.x
        or b.x + b.width <= a.x
        or a.y + a.height <= b.y
        or b.y + b.height <= a.y
    )


@pytest.mark.parametrize(
    "name",
    ["basic_2blocks", "axi_apb_bus", "concat2", "fanout3", "gen_array", "cdc_fifo"],
)
def test_layout_no_overlaps_and_orthogonal_edges(name: str) -> None:
    cfg = load_config()
    design = load_design(files=[str(RTL_DIR / f"{name}.sv")], top=name)
    ir = build_module_ir(build_netgraph(design.top_module), cfg)
    layout = run_elk_layout(ir, cfg)

    # Check pairwise node non-overlap
    node_list = list(layout.nodes.values())
    for i in range(len(node_list)):
        for j in range(i + 1, len(node_list)):
            assert not _boxes_overlap(node_list[i], node_list[j]), (
                f"Overlap between {node_list[i].id} and {node_list[j].id} in {name}"
            )

    # Check orthogonal segments and port anchoring
    for edge in layout.edges:
        assert len(edge.points) >= 2
        for p0, p1 in zip(edge.points, edge.points[1:], strict=False):
            dx = abs(p0.x - p1.x)
            dy = abs(p0.y - p1.y)
            assert dx < 1e-3 or dy < 1e-3, f"Non-orthogonal segment in {name}: {p0} -> {p1}"

        src_n = layout.nodes[edge.src_node]
        dst_n = layout.nodes[edge.dst_node]
        start = edge.points[0]
        end = edge.points[-1]
        assert src_n.x - 1.0 <= start.x <= src_n.x + src_n.width + 1.0
        assert src_n.y - 1.0 <= start.y <= src_n.y + src_n.height + 1.0
        assert dst_n.x - 1.0 <= end.x <= dst_n.x + dst_n.width + 1.0
        assert dst_n.y - 1.0 <= end.y <= dst_n.y + dst_n.height + 1.0


def test_fanout3_junction_and_concat2_shared_port() -> None:
    cfg = load_config()

    d_fan = load_design(files=[str(RTL_DIR / "fanout3.sv")], top="fanout3")
    l_fan = run_elk_layout(build_module_ir(build_netgraph(d_fan.top_module), cfg), cfg)
    assert len(l_fan.edges) == 3
    all_jpts = [j for e in l_fan.edges for j in e.junction_points]
    assert len(all_jpts) >= 1

    d_cat = load_design(files=[str(RTL_DIR / "concat2.sv")], top="concat2")
    cfg_detail = load_config()
    cfg_detail.layout.edge_mode = "detail"
    ir_cat = build_module_ir(build_netgraph(d_cat.top_module), cfg)
    l_cat = run_elk_layout(ir_cat, cfg_detail)
    assert len(l_cat.edges) == 2
    assert l_cat.edges[0].dst_port_id == l_cat.edges[1].dst_port_id


def test_aggregate_mode_one_edge_per_block_pair() -> None:
    cfg = load_config()
    d_cat = load_design(files=[str(RTL_DIR / "concat2.sv")], top="concat2")
    layout = run_elk_layout(build_module_ir(build_netgraph(d_cat.top_module), cfg), cfg)
    pairs = [(e.src_node, e.dst_node) for e in layout.edges]
    assert len(pairs) == len(set(pairs))


def test_node_width_fits_label_tightly() -> None:
    from rtl2arch.ir.model import IRNode
    from rtl2arch.layout.elk_runner import _compute_node_size, _estimate_text_width

    short_node = IRNode(id="u_a", definition="mod_a", kind="instance")
    w_short, _ = _compute_node_size(short_node, west_ports=1, east_ports=1)
    assert 60.0 <= w_short <= 90.0

    long_node = IRNode(
        id="u_dma_ctrl_0",
        definition="dma_controller",
        kind="instance",
        params={"AW": 32, "DW": 64},
    )
    w_long, _ = _compute_node_size(long_node, west_ports=1, east_ports=1)
    sub_est = _estimate_text_width("dma_controller #(AW=32, DW=64)", 10.0)
    assert w_long >= sub_est + 16.0
    assert w_long <= sub_est + 36.0

    bb_node = IRNode(id="u_bb", definition="unknown_ip", kind="blackbox")
    w_bb, _ = _compute_node_size(bb_node, west_ports=0, east_ports=1)
    bb_est = _estimate_text_width("unknown_ip [blackbox]", 10.0)
    assert w_bb >= bb_est + 16.0
    assert w_bb <= bb_est + 36.0

    io_node = IRNode(id="io_in", definition="IO_IN", kind="io")
    w_io, _ = _compute_node_size(io_node, west_ports=0, east_ports=1)
    assert 50.0 <= w_io <= 72.0


def test_pipeline_partitioning_semantic_shapes_and_a4_fit() -> None:
    from lxml import etree

    from rtl2arch.backend.drawio import render_drawio
    from rtl2arch.backend.svg import render_svg
    from rtl2arch.ir.model import IRBundle, IRNode, ModuleIR

    cfg = load_config()
    cfg.layout.page = "a4_portrait"

    # Synthetic 4-stage CPU core with feedback loops + auxiliary CSR & RegFile
    nodes = [
        IRNode(id="io_in", definition="IO_IN", kind="io"),
        IRNode(id="u_if_stage", definition="ibex_if_stage", kind="instance"),
        IRNode(id="u_id_stage", definition="ibex_id_stage", kind="instance"),
        IRNode(id="u_regfile", definition="ibex_register_file_ff", kind="instance"),
        IRNode(id="u_ex_block", definition="ibex_ex_block", kind="instance"),
        IRNode(id="u_alu", definition="ibex_alu", kind="instance"),
        IRNode(id="u_wb_stage", definition="ibex_wb_stage", kind="instance"),
        IRNode(id="u_cs_registers", definition="ibex_cs_registers", kind="instance"),
        IRNode(id="io_out", definition="IO_OUT", kind="io"),
    ]
    bundles = [
        IRBundle(id="b0", label="instr", src="io_in", dst="u_if_stage", source_kind="prefix", width_fwd=32),
        IRBundle(id="b1", label="if_id", src="u_if_stage", dst="u_id_stage", source_kind="prefix", width_fwd=64),
        IRBundle(id="b2", label="rf_rd", src="u_regfile", dst="u_id_stage", source_kind="prefix", width_fwd=64),
        IRBundle(id="b3", label="id_ex", src="u_id_stage", dst="u_ex_block", source_kind="prefix", width_fwd=64),
        IRBundle(id="b4", label="ex_alu", src="u_ex_block", dst="u_alu", source_kind="prefix", width_fwd=32),
        IRBundle(id="b5", label="ex_wb", src="u_ex_block", dst="u_wb_stage", source_kind="prefix", width_fwd=32),
        IRBundle(id="b6", label="wb_out", src="u_wb_stage", dst="io_out", source_kind="prefix", width_fwd=32),
        # Feedback paths (should not break left-to-right pipeline ordering)
        IRBundle(id="b7", label="wb_rf", src="u_wb_stage", dst="u_regfile", source_kind="prefix", width_fwd=32),
        IRBundle(id="b8", label="branch", src="u_ex_block", dst="u_if_stage", source_kind="prefix", width_fwd=32),
        IRBundle(id="b9", label="csr", src="u_id_stage", dst="u_cs_registers", source_kind="prefix", width_fwd=32, width_bwd=32),
    ]
    ir = ModuleIR(module="demo_core", nodes=nodes, bundles=bundles)
    layout = run_elk_layout(ir, cfg)

    # Strict horizontal left-to-right pipeline order: IO_IN < IF < ID < EX < WB < IO_OUT
    stages = ["io_in", "u_if_stage", "u_id_stage", "u_ex_block", "u_wb_stage", "io_out"]
    xs = [layout.nodes[s].x for s in stages]
    assert all(a < b for a, b in zip(xs, xs[1:], strict=False)), (
        f"Pipeline stages not strictly left-to-right: xs={xs}"
    )
    assert layout.direction == "RIGHT"
    assert layout.width > layout.height  # horizontal pipeline strip on portrait A4

    # Semantic shapes assigned properly
    assert layout.nodes["io_in"].shape == "io"
    assert layout.nodes["u_if_stage"].shape == "stage"
    assert layout.nodes["u_regfile"].shape == "memory"
    assert layout.nodes["u_alu"].shape == "alu"
    assert layout.nodes["u_cs_registers"].shape == "control"

    svg_xml = etree.fromstring(render_svg(layout, cfg).encode("utf-8"))
    assert svg_xml.get("width") == "170mm"
    phys_h_mm = float(svg_xml.get("height", "999mm").removesuffix("mm"))
    assert phys_h_mm < 120.0  # compact horizontal strip, not full portrait A4 height

    dio_xml = etree.fromstring(render_drawio(layout, cfg).encode("utf-8"))
    model = dio_xml.xpath("//mxGraphModel")[0]
    assert model.get("pageWidth") == "827"
    assert model.get("pageHeight") == "1169"


def test_embedded_pipeline_submodules_ibex_style() -> None:
    from rtl2arch.ir.model import IRBundle, IRNode, ModuleIR

    cfg = load_config()
    cfg.layout.page = "a4_portrait"
    cfg.layout.embed_depth = 1

    top_ir = ModuleIR(
        module="ibex_core",
        nodes=[
            IRNode(id="if_stage_i", definition="ibex_if_stage", kind="instance"),
            IRNode(id="id_stage_i", definition="ibex_id_stage", kind="instance"),
            IRNode(id="ex_block_i", definition="ibex_ex_block", kind="instance"),
            IRNode(id="wb_stage_i", definition="ibex_wb_stage", kind="instance"),
        ],
        bundles=[
            IRBundle(id="b0", label="if_id", src="if_stage_i", dst="id_stage_i", source_kind="prefix", width_fwd=64),
            IRBundle(id="b1", label="id_ex", src="id_stage_i", dst="ex_block_i", source_kind="prefix", width_fwd=64),
            IRBundle(id="b2", label="ex_wb", src="ex_block_i", dst="wb_stage_i", source_kind="prefix", width_fwd=32),
        ],
    )
    if_ir = ModuleIR(
        module="ibex_if_stage",
        nodes=[
            IRNode(id="prefetch_buffer_i", definition="ibex_prefetch_buffer", kind="instance"),
            IRNode(id="compressed_decoder_i", definition="ibex_compressed_decoder", kind="instance"),
            IRNode(id="glue_logic", definition="logic", kind="glue"),
        ],
        bundles=[
            IRBundle(id="b0", label="instr", src="prefetch_buffer_i", dst="compressed_decoder_i", source_kind="prefix", width_fwd=32),
        ],
    )
    ex_ir = ModuleIR(
        module="ibex_ex_block",
        nodes=[
            IRNode(id="alu_i", definition="ibex_alu", kind="instance"),
            IRNode(id="multdiv_i", definition="ibex_multdiv_fast", kind="instance"),
        ],
        bundles=[],
    )
    all_irs = {"ibex_core": top_ir, "ibex_if_stage": if_ir, "ibex_ex_block": ex_ir}
    layout = run_elk_layout(top_ir, cfg, all_irs=all_irs)

    assert layout.nodes["if_stage_i"].is_container
    assert layout.nodes["ex_block_i"].is_container
    assert "if_stage_i::prefetch_buffer_i" in layout.nodes
    assert "if_stage_i::compressed_decoder_i" in layout.nodes
    assert "if_stage_i::glue_logic" not in layout.nodes  # synthetic glue excluded inside stages
    assert layout.nodes["ex_block_i::alu_i"].shape == "alu"
    assert layout.nodes["if_stage_i::prefetch_buffer_i"].shape == "memory"
    # Horizontal pipeline order preserved even with embedded containers
    assert layout.nodes["if_stage_i"].x < layout.nodes["id_stage_i"].x < layout.nodes["ex_block_i"].x < layout.nodes["wb_stage_i"].x
