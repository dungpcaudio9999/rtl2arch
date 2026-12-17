"""Backend tests: SVG & Draw.io well-formedness, 0-px coordinate parity, NetlistSVG JSON."""

from __future__ import annotations

from pathlib import Path

import pytest
from lxml import etree

from rtl2arch.backend.drawio import render_drawio
from rtl2arch.backend.netlistsvg import ir_to_yosys_json
from rtl2arch.backend.svg import SVG_NS, render_svg
from rtl2arch.config import load_config
from rtl2arch.frontend.slang_loader import load_design
from rtl2arch.layout.elk_runner import run_elk_layout
from rtl2arch.netgraph.builder import build_netgraph
from rtl2arch.rules.bundler import build_module_ir

RTL_DIR = Path(__file__).resolve().parent / "rtl"


@pytest.mark.parametrize("name", ["axi_apb_bus", "cdc_fifo", "gen_array", "diff_params"])
def test_svg_and_drawio_zero_pixel_parity(name: str) -> None:
    cfg = load_config()
    design = load_design(files=[str(RTL_DIR / f"{name}.sv")], top=name)
    ir = build_module_ir(build_netgraph(design.top_module), cfg)
    layout = run_elk_layout(ir, cfg)

    svg_xml = etree.fromstring(render_svg(layout, cfg).encode("utf-8"))
    drawio_xml = etree.fromstring(render_drawio(layout, cfg).encode("utf-8"))

    # Verify Draw.io structure and orthogonal/rounded=0 styles
    mx_edges = drawio_xml.xpath("//mxCell[@edge='1']")
    assert len(mx_edges) == len(layout.edges)
    for me in mx_edges:
        st = me.get("style", "")
        assert "rounded=0" in st
        assert "edgeStyle=orthogonalEdgeStyle" in st
        assert "jumpStyle=arc" in st

    # Verify 0.0 px coordinate parity for every node
    for nid, lnode in layout.nodes.items():
        svg_rects = svg_xml.xpath(f"//svg:g[@id='node_{nid}']/svg:rect", namespaces={"svg": SVG_NS})
        assert len(svg_rects) == 1
        sr = svg_rects[0]
        sx, sy, sw, sh = (
            float(sr.get("x")),
            float(sr.get("y")),
            float(sr.get("width")),
            float(sr.get("height")),
        )

        # Node in Draw.io may be mxCell[@id] or UserObject[@id]/mxCell
        dio_geoms = drawio_xml.xpath(
            f"//mxCell[@id='node_{nid}']/mxGeometry | "
            f"//UserObject[@id='node_{nid}']/mxCell/mxGeometry"
        )
        assert len(dio_geoms) == 1
        dg = dio_geoms[0]
        dx, dy, dw, dh = (
            float(dg.get("x")),
            float(dg.get("y")),
            float(dg.get("width")),
            float(dg.get("height")),
        )

        assert sx == pytest.approx(dx, abs=0.01)
        assert sy == pytest.approx(dy, abs=0.01)
        assert sw == pytest.approx(dw, abs=0.01)
        assert sh == pytest.approx(dh, abs=0.01)
        assert sx == pytest.approx(lnode.x, abs=0.1)
        assert sy == pytest.approx(lnode.y, abs=0.1)


def test_netlistsvg_json_export() -> None:
    cfg = load_config()
    design = load_design(files=[str(RTL_DIR / "axi_apb_bus.sv")], top="axi_apb_bus")
    ir = build_module_ir(build_netgraph(design.top_module), cfg)
    yjson = ir_to_yosys_json(ir)

    assert "axi_apb_bus" in yjson["modules"]
    mod = yjson["modules"]["axi_apb_bus"]
    assert set(mod["cells"].keys()) == {"u_cpu", "u_uart", "u_xbar"}
    assert "AXI4" in mod["netnames"]
    assert "APB_CFG" in mod["netnames"]


def test_svg_crossing_arc_jump_and_junction_exclusion() -> None:
    from rtl2arch.backend.svg import _build_edge_paths_with_jumps
    from rtl2arch.layout.elk_runner import LaidOutEdge, Point

    def _mk_edge(eid: str, src_p: str, dst_p: str, pts: list[tuple[float, float]]) -> LaidOutEdge:
        return LaidOutEdge(
            id=eid,
            bundle_id=eid,
            src_node="a",
            dst_node="b",
            src_port_id=src_p,
            dst_port_id=dst_p,
            source_kind="cluster",
            label_text="",
            width_fwd=8,
            width_bwd=0,
            bidirectional=False,
            color="#334155",
            cdc=False,
            rdc=False,
            points=[Point(x, y) for x, y in pts],
        )

    # Distinct nets crossing at (50, 50) -> horizontal edge gets an arc jump
    e_h = _mk_edge("e0", "p_s0", "p_d0", [(0.0, 50.0), (100.0, 50.0)])
    e_v = _mk_edge("e1", "p_s1", "p_d1", [(50.0, 0.0), (50.0, 100.0)])
    paths = _build_edge_paths_with_jumps([e_h, e_v])
    assert " A " in paths[0]
    assert " A " not in paths[1]

    # Shared electrical port (fanout T-junction) -> no arc jump
    e_h_same = _mk_edge("e2", "p_shared", "p_d2", [(0.0, 50.0), (100.0, 50.0)])
    e_v_same = _mk_edge("e3", "p_shared", "p_d3", [(50.0, 0.0), (50.0, 100.0)])
    paths_same = _build_edge_paths_with_jumps([e_h_same, e_v_same])
    assert " A " not in paths_same[0]
