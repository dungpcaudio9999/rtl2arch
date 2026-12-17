"""Architecture-level simplification: merged glue, generate folding, grouping, labels."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rtl2arch.cli import main
from rtl2arch.config import GlobalsConfig
from rtl2arch.ir.model import IRBundle, IRNode, ModuleIR, NodePort
from rtl2arch.rules.globals import classify_global_net
from rtl2arch.rules.grouping import group_same_definition

RTL_DIR = Path(__file__).resolve().parent / "rtl"


def _run(tmp_path: Path, *extra: str) -> dict:
    out = tmp_path / "out"
    rc = main([str(RTL_DIR / "csr_mux.sv"), "--top", "csr_mux", "--out", str(out),
               "--no-cache", *extra])
    assert rc == 0
    return json.loads((out / "ir" / "csr_mux.json").read_text())


def _pairs(ir: dict) -> set[tuple[str, str]]:
    pairs = set()
    for b in ir["bundles"]:
        for d in b.get("dsts") or [b["dst"]]:
            pairs.add((b["src"], d))
    return pairs


def test_merge_mode_gives_star_topology(tmp_path: Path) -> None:
    ir = _run(tmp_path, "--expand-arrays")  # keep instances separate to inspect edges
    ids = {n["id"] for n in ir["nodes"]}
    assert "glue_logic" in ids
    regs = {f"u_r{i}" for i in range(4)}
    # No false register-to-register edges through the shared decode logic
    assert not any(s in regs and d in regs for s, d in _pairs(ir))
    linked = {frozenset(p) for p in _pairs(ir)}
    assert all(frozenset(("glue_logic", r)) in linked for r in regs)
    assert {g["net"] for g in ir["globals"]} == {"clk_i", "rst_ni"}


def test_collapse_mode_still_available(tmp_path: Path) -> None:
    ir = _run(tmp_path, "--expand-arrays", "--glue-mode", "collapse")
    assert "glue_logic" not in {n["id"] for n in ir["nodes"]}
    assert ("u_r0", "u_r1") in _pairs(ir)  # the false edge merge mode removes


def test_partial_if_generate_loop_collapses(tmp_path: Path) -> None:
    ir = _run(tmp_path)
    cnt = [n for n in ir["nodes"] if n["def"] == "csr_cnt"]
    assert len(cnt) == 1
    assert cnt[0]["array"]["count"] == 4
    assert cnt[0]["array"]["range"] == "[0:3]"


def test_same_definition_grouping(tmp_path: Path) -> None:
    ir = _run(tmp_path)
    regs = [n for n in ir["nodes"] if n["def"] == "csr_reg"]
    assert len(regs) == 1
    assert regs[0]["array"]["kind"] == "group"
    assert regs[0]["array"]["count"] == 4
    assert regs[0]["array"]["members"] == ["u_r0", "u_r1", "u_r2", "u_r3"]
    assert all(s != d for s, d in _pairs(ir))


def test_grouping_threshold_and_internal_edges() -> None:
    nodes = [IRNode(id=f"u{i}", definition="r", ports=[NodePort("q", "out", f"b{i}")])
             for i in range(3)] + [IRNode(id="x", definition="other")]
    bundles = [
        IRBundle(id="b0", label="l", src="u0", dst="u1", source_kind="pair"),
        IRBundle(id="b1", label="l", src="u1", dst="x", source_kind="pair",
                 dsts=["x", "u2"]),
    ]
    ir = group_same_definition(ModuleIR(module="m", nodes=nodes, bundles=bundles), 3)
    assert [n.id for n in ir.nodes] == ["r", "x"]
    assert [(b.src, b.dst, b.dsts) for b in ir.bundles] == [("r", "x", [])]

    untouched = ModuleIR(module="m", nodes=[IRNode(id="a", definition="r"),
                                            IRNode(id="b", definition="r")])
    assert len(group_same_definition(untouched, 3).nodes) == 2


@pytest.mark.parametrize("from_parent, expected", [(True, "high_fanout"), (False, None)])
def test_high_fanout_only_for_parent_inputs(from_parent: bool, expected: str | None) -> None:
    cfg = GlobalsConfig(fanout_ratio=0.6)
    assert classify_global_net("csr_wdata", 9, 10, cfg, from_parent) == expected


def test_edge_labels_named_hide_wire_names(tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert main([str(RTL_DIR / "csr_mux.sv"), "--top", "csr_mux", "--out", str(out),
                 "--no-cache"]) == 0
    svg = (out / "csr_mux.svg").read_text()
    assert "wr_data" not in svg and "rd_data" not in svg
    assert "b]" in svg  # width-only labels such as "[64b]"
