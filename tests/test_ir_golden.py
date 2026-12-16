"""IR golden comparison and M4/M5 corner-case tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from deepdiff import DeepDiff

from rtl2arch.config import load_config
from rtl2arch.frontend.slang_loader import load_design
from rtl2arch.netgraph.builder import build_netgraph
from rtl2arch.rules.bundler import build_module_ir

TESTS_DIR = Path(__file__).resolve().parent
RTL_DIR = TESTS_DIR / "rtl"
GOLDEN_DIR = TESTS_DIR / "golden"


@pytest.mark.parametrize(
    "name",
    ["basic_2blocks", "axi_apb_bus", "struct_req_rsp", "if_modport", "cdc_fifo"],
)
def test_golden_ir_matches(name: str) -> None:
    cfg = load_config()
    design = load_design(files=[str(RTL_DIR / f"{name}.sv")], top=name)
    ng = build_netgraph(design.top_module)
    actual = build_module_ir(ng, cfg).to_dict()
    expected = json.loads((GOLDEN_DIR / f"{name}.json").read_text(encoding="utf-8"))

    diff = DeepDiff(expected, actual, ignore_order=True)
    assert diff == {}, f"IR mismatch for {name}: {diff}"


def test_glue_and_collapse_vs_node() -> None:
    cfg = load_config()
    design = load_design(files=[str(RTL_DIR / "glue_and.sv")], top="glue_and")

    # Collapse mode: u_a -> u_b directly
    ng_col = build_netgraph(design.top_module, glue_mode="collapse")
    ir_col = build_module_ir(ng_col, cfg)
    assert [n.id for n in ir_col.nodes] == ["u_a", "u_b"]
    assert len(ir_col.bundles) == 1
    assert ir_col.bundles[0].src == "u_a"
    assert ir_col.bundles[0].dst == "u_b"

    # Node mode: u_a -> glue_0 -> u_b
    ng_node = build_netgraph(design.top_module, glue_mode="node")
    ir_node = build_module_ir(ng_node, cfg)
    kinds = {n.id: n.kind for n in ir_node.nodes}
    assert any(k == "glue" for k in kinds.values())
    glue_id = next(nid for nid, k in kinds.items() if k == "glue")
    pairs = {(b.src, b.dst) for b in ir_node.bundles}
    assert ("u_a", glue_id) in pairs
    assert (glue_id, "u_b") in pairs


def test_concat2_two_edges_to_same_port() -> None:
    cfg = load_config()
    design = load_design(files=[str(RTL_DIR / "concat2.sv")], top="concat2")
    ir = build_module_ir(build_netgraph(design.top_module), cfg)

    assert len(ir.bundles) == 2
    srcs = {b.src for b in ir.bundles}
    dsts = {b.dst for b in ir.bundles}
    dst_ports = {sig.dst_port for b in ir.bundles for sig in b.signals}
    assert srcs == {"u_a", "u_b"}
    assert dsts == {"u_c"}
    assert dst_ports == {"d"}


def test_fanout3_hyperedge() -> None:
    cfg = load_config()
    design = load_design(files=[str(RTL_DIR / "fanout3.sv")], top="fanout3")
    ir = build_module_ir(build_netgraph(design.top_module), cfg)

    assert len(ir.bundles) == 1
    b = ir.bundles[0]
    assert b.src == "u_src"
    assert sorted(b.dsts) == ["u_a", "u_b", "u_c"]


def test_tieoff_warnings_no_edges() -> None:
    cfg = load_config()
    design = load_design(files=[str(RTL_DIR / "tieoff.sv")], top="tieoff")
    ir = build_module_ir(build_netgraph(design.top_module), cfg)

    assert ir.bundles == []
    codes = {(w.code, w.where) for w in ir.warnings}
    assert ("TIE_OFF", "u_dma.en") in codes
    assert ("TIE_OFF", "u_dma.mode") in codes
    assert ("UNCONNECTED_PORT", "u_dma.irq_o") in codes


def test_gen_array_collapsed_and_expanded() -> None:
    cfg = load_config()

    d_col = load_design(files=[str(RTL_DIR / "gen_array.sv")], top="gen_array", expand_arrays=False)
    ir_col = build_module_ir(build_netgraph(d_col.top_module), cfg)
    u_y = next(n for n in ir_col.nodes if n.id == "u_y")
    assert u_y.array == {"count": 8, "range": "[0:7]", "kind": "generate"}

    d_exp = load_design(files=[str(RTL_DIR / "gen_array.sv")], top="gen_array", expand_arrays=True)
    ir_exp = build_module_ir(build_netgraph(d_exp.top_module), cfg)
    workers = [n for n in ir_exp.nodes if n.definition == "worker"]
    assert len(workers) == 8


def test_feedthru_io_to_io() -> None:
    cfg = load_config()
    design = load_design(files=[str(RTL_DIR / "feedthru.sv")], top="feedthru")
    ir = build_module_ir(build_netgraph(design.top_module), cfg)

    assert {n.id for n in ir.nodes} == {"io_in", "io_out"}
    assert len(ir.bundles) == 1
    assert ir.bundles[0].src == "io_in"
    assert ir.bundles[0].dst == "io_out"


def test_blackbox_unknown_module() -> None:
    cfg = load_config()
    design = load_design(
        files=[str(RTL_DIR / "bbox.sv")],
        top="bbox",
        ignore_unknown_modules=True,
    )
    ir = build_module_ir(build_netgraph(design.top_module), cfg)

    u_bb = next(n for n in ir.nodes if n.id == "u_bb")
    assert u_bb.kind == "blackbox"
    assert any(w.code == "BLACKBOX_MODULE" and w.where == "u_bb" for w in ir.warnings)
    pairs = {(b.src, b.dst) for b in ir.bundles}
    assert ("u_src", "u_bb") in pairs
    assert ("u_bb", "io_out") in pairs


def test_diff_params_not_deduplicated() -> None:
    cfg = load_config()
    design = load_design(files=[str(RTL_DIR / "diff_params.sv")], top="diff_params")
    ir = build_module_ir(build_netgraph(design.top_module), cfg)

    fifos = {n.id: n for n in ir.nodes if n.definition == "fifo"}
    assert set(fifos.keys()) == {"u_fifo_sm", "u_fifo_lg"}
    assert fifos["u_fifo_sm"].params["DEPTH"] == 16
    assert fifos["u_fifo_lg"].params["DEPTH"] == 32


def test_cdc_domain_crossing_detection() -> None:
    cfg = load_config()
    design = load_design(files=[str(RTL_DIR / "cdc_fifo.sv")], top="cdc_fifo")
    ir = build_module_ir(build_netgraph(design.top_module), cfg)

    direct = next(b for b in ir.bundles if b.src == "u_src" and b.dst == "u_dst")
    assert direct.crossing is not None
    assert direct.crossing["cdc"] is True

    to_fifo = next(b for b in ir.bundles if b.src == "u_src" and b.dst == "u_afifo")
    from_fifo = next(b for b in ir.bundles if b.src == "u_afifo" and b.dst == "u_dst")
    assert to_fifo.crossing is None
    assert from_fifo.crossing is None
