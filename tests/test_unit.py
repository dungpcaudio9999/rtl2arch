"""Unit tests for globals filter, bundler priority, directionality, and IR schema."""

from __future__ import annotations

import pytest

from rtl2arch.config import BundleRule, GlobalsConfig, load_config
from rtl2arch.ir.model import ModuleIR, validate_ir
from rtl2arch.netgraph.builder import NetEndpoint, NetGraph, NetNode, NetWire
from rtl2arch.rules.bundler import build_module_ir
from rtl2arch.rules.globals import classify_global_net


@pytest.mark.parametrize(
    ("net", "expected"),
    [
        ("clk", "clock"),
        ("clk_core", "clock"),
        ("CLK_SYS", "clock"),
        ("rst_n", "reset"),
        ("rst_core_ni", "reset"),
        ("reset_i", "reset"),
        ("scan_en", "scan"),
        ("test_mode", "scan"),
        ("dft_cg_en", "scan"),
        # Must NOT false-positive on substrings inside words
        ("latest_ptr", None),
        ("first_beat", None),
        ("burst_len", None),
        ("resetter_data", None),
    ],
)
def test_global_regex_classification(net: str, expected: str | None) -> None:
    cfg = GlobalsConfig(keep=[], extra_regex=[r"^dft_"], fanout_ratio=0.6)
    assert classify_global_net(net, fanout=2, num_instances=2, config=cfg) == expected


def test_global_keep_override() -> None:
    cfg = GlobalsConfig(keep=["clk_ref"], extra_regex=[], fanout_ratio=0.6)
    assert classify_global_net("clk_ref", fanout=4, num_instances=4, config=cfg) is None


def test_global_high_fanout_ratio() -> None:
    cfg = GlobalsConfig(keep=[], extra_regex=[], fanout_ratio=0.6)
    res = classify_global_net("global_stall", fanout=5, num_instances=6, config=cfg)
    assert res == "high_fanout"
    assert classify_global_net("local_sig", fanout=3, num_instances=6, config=cfg) is None


def test_bundler_prefix_and_pair_fallback() -> None:
    nodes = {
        "u_a": NetNode(id="u_a", definition="mod_a"),
        "u_b": NetNode(id="u_b", definition="mod_b"),
    }
    wires = [
        NetWire(
            net="dma_req_valid",
            width=1,
            driver=NetEndpoint(node_id="u_a", port_name="dma_req_valid", direction="out", width=1),
            loads=[NetEndpoint(node_id="u_b", port_name="dma_req_valid", direction="in", width=1)],
        ),
        NetWire(
            net="dma_req_addr",
            width=32,
            driver=NetEndpoint(node_id="u_a", port_name="dma_req_addr", direction="out", width=32),
            loads=[NetEndpoint(node_id="u_b", port_name="dma_req_addr", direction="in", width=32)],
        ),
        NetWire(
            net="dma_rsp_ready",
            width=1,
            driver=NetEndpoint(node_id="u_b", port_name="dma_rsp_ready", direction="out", width=1),
            loads=[NetEndpoint(node_id="u_a", port_name="dma_rsp_ready", direction="in", width=1)],
        ),
        NetWire(
            net="status_irq",
            width=1,
            driver=NetEndpoint(node_id="u_b", port_name="status_irq", direction="out", width=1),
            loads=[NetEndpoint(node_id="u_a", port_name="status_irq", direction="in", width=1)],
        ),
    ]
    graph = NetGraph(
        module="top",
        params={},
        nodes=nodes,
        wires=wires,
        net_endpoints={w.net: {"u_a", "u_b"} for w in wires},
    )
    cfg = load_config()
    cfg.bundles = [BundleRule(name="CUSTOM", match=r"^never_match$")]
    ir = build_module_ir(graph, cfg)

    by_kind = {b.source_kind: b for b in ir.bundles}
    assert "prefix" in by_kind
    assert by_kind["prefix"].label == "dma"
    assert by_kind["prefix"].src == "u_a"
    assert by_kind["prefix"].dst == "u_b"
    assert by_kind["prefix"].width_fwd == 33
    assert by_kind["prefix"].width_bwd == 1

    assert "pair" in by_kind
    assert by_kind["pair"].src == "u_b"
    assert by_kind["pair"].dst == "u_a"


def test_ir_schema_roundtrip() -> None:
    sample = {
        "ir_version": "1.0",
        "module": "soc_top",
        "params": {"NUM_CORE": 4},
        "nodes": [
            {
                "id": "u_cpu",
                "def": "cpu_core",
                "params": {"XLEN": 64},
                "array": None,
                "kind": "instance",
                "domains": {"clk": ["clk_core"], "rst": ["rst_core_n"]},
                "ports": [{"name": "axi_m", "dir": "out", "bundle": "b0"}],
            }
        ],
        "bundles": [
            {
                "id": "b0",
                "label": "AXI4",
                "src": "u_cpu",
                "dst": "u_xbar",
                "source_kind": "interface",
                "signals": [{"name": "awvalid", "dir": "fwd", "width": 1}],
                "width_fwd": 120,
                "width_bwd": 90,
            }
        ],
        "globals": [{"net": "clk_core", "kind": "clock", "fanout": 12}],
        "warnings": [{"code": "UNCONNECTED_PORT", "where": "u_dma.irq_o"}],
    }
    validate_ir(sample)
    ir = ModuleIR.from_dict(sample)
    assert ir.to_dict() == sample
