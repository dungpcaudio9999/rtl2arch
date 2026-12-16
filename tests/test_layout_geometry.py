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
