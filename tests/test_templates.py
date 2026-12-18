"""Tests for diagram templates: cpu_swimlane, cpu_banded, soc, microarch."""

from __future__ import annotations

from pathlib import Path

from rtl2arch.backend.drawio import write_drawio
from rtl2arch.backend.svg import write_svg
from rtl2arch.config import AVAILABLE_TEMPLATES, load_config
from rtl2arch.ir.model import IRBundle, IRNode, ModuleIR
from rtl2arch.layout.elk_runner import run_elk_layout


def _cpu_ir() -> ModuleIR:
    nodes = [
        IRNode(id="icache_i", definition="icache", kind="instance"),
        IRNode(id="if_stage_i", definition="if_stage", kind="instance"),
        IRNode(id="id_stage_i", definition="id_stage", kind="instance"),
        IRNode(id="issue_i", definition="issue_stage", kind="instance"),
        IRNode(id="ex_block_i", definition="ex_block", kind="instance"),
        IRNode(id="lsu_i", definition="load_store_unit", kind="instance"),
        IRNode(id="wb_stage_i", definition="wb_stage", kind="instance"),
        IRNode(id="l2_cache_i", definition="l2_cache", kind="instance"),
    ]
    bundles = [
        IRBundle(id="b0", label="icache_req", src="if_stage_i", dst="icache_i", source_kind="pair", width_fwd=32, width_bwd=32),
        IRBundle(id="b1", label="if_id", src="if_stage_i", dst="id_stage_i", source_kind="pair", width_fwd=64),
        IRBundle(id="b2", label="id_iss", src="id_stage_i", dst="issue_i", source_kind="pair", width_fwd=64),
        IRBundle(id="b3", label="iss_ex", src="issue_i", dst="ex_block_i", dsts=["ex_block_i", "lsu_i"], source_kind="pair", width_fwd=128),
        IRBundle(id="b4", label="ex_wb", src="ex_block_i", dst="wb_stage_i", source_kind="pair", width_fwd=64),
        IRBundle(id="b5", label="lsu_l2", src="lsu_i", dst="l2_cache_i", source_kind="pair", width_fwd=128, width_bwd=128),
    ]
    return ModuleIR(module="demo_cpu", nodes=nodes, bundles=bundles)


def _soc_ir() -> ModuleIR:
    nodes = [
        IRNode(id="cva6_0", definition="cva6_core", kind="instance"),
        IRNode(id="idma_i", definition="idma", kind="instance"),
        IRNode(id="axi_xbar_i", definition="axi_crossbar", kind="instance"),
        IRNode(id="sram_i", definition="sram_bank", kind="instance"),
        IRNode(id="uart_i", definition="apb_uart", kind="instance"),
        IRNode(id="plic_i", definition="rv_plic", kind="instance"),
    ]
    bundles = [
        IRBundle(id="b0", label="AXI4", src="cva6_0", dst="axi_xbar_i", source_kind="rule", width_fwd=64, width_bwd=64, bus_type="AXI"),
        IRBundle(id="b1", label="AXI4", src="idma_i", dst="axi_xbar_i", source_kind="rule", width_fwd=64, width_bwd=64, bus_type="AXI"),
        IRBundle(id="b2", label="AXI4", src="axi_xbar_i", dst="sram_i", source_kind="rule", width_fwd=64, width_bwd=64, bus_type="AXI"),
        IRBundle(id="b3", label="APB", src="axi_xbar_i", dst="uart_i", dsts=["uart_i", "plic_i"], source_kind="rule", width_fwd=32, width_bwd=32, bus_type="APB"),
    ]
    return ModuleIR(module="demo_soc", nodes=nodes, bundles=bundles)


def _microarch_ir() -> ModuleIR:
    nodes = [
        IRNode(id="instr_rdata_i", definition="input", kind="io"),
        IRNode(id="prefetch_buf_i", definition="prefetch_buffer", kind="instance"),
        IRNode(id="pc_mux_i", definition="mux2", kind="instance"),
        IRNode(id="comp_dec_i", definition="compressed_decoder", kind="instance"),
        IRNode(id="idex_pipe_i", definition="idex_reg", kind="instance"),
    ]
    bundles = [
        IRBundle(id="b0", label="rdata_i", src="instr_rdata_i", dst="prefetch_buf_i", source_kind="pair", width_fwd=32),
        IRBundle(id="b1", label="pc_next", src="prefetch_buf_i", dst="pc_mux_i", source_kind="pair", width_fwd=32),
        IRBundle(id="b2", label="instr_raw", src="pc_mux_i", dst="comp_dec_i", source_kind="pair", width_fwd=32),
        IRBundle(id="b3", label="instr_exp", src="comp_dec_i", dst="idex_pipe_i", source_kind="pair", width_fwd=32),
    ]
    return ModuleIR(module="demo_if_stage", nodes=nodes, bundles=bundles)


def test_load_all_template_configs() -> None:
    for tpl in AVAILABLE_TEMPLATES:
        cfg = load_config(template=tpl)
        assert cfg.layout.template == tpl


def test_cpu_swimlane_template(tmp_path: Path) -> None:
    cfg = load_config(template="cpu_swimlane")
    layout = run_elk_layout(_cpu_ir(), config=cfg)
    assert layout.template == "cpu_swimlane"
    band_labels = [b["label"] for b in layout.stage_bands]
    assert "Cache Subsystem" in band_labels
    assert any(n.shape == "pipe_reg" for n in layout.nodes.values())

    svg_path = write_svg(layout, tmp_path / "swimlane.svg", config=cfg)
    drawio_path = write_drawio(layout, tmp_path / "swimlane.drawio", config=cfg)
    assert svg_path.exists() and "<svg" in svg_path.read_text(encoding="utf-8")
    assert drawio_path.exists() and "<mxfile" in drawio_path.read_text(encoding="utf-8")


def test_cpu_banded_template(tmp_path: Path) -> None:
    cfg = load_config(template="cpu_banded")
    layout = run_elk_layout(_cpu_ir(), config=cfg)
    assert layout.template == "cpu_banded"
    assert layout.direction == "DOWN"
    band_labels = [b["label"] for b in layout.stage_bands]
    assert "FrontEnd" in band_labels
    assert "Execute" in band_labels
    assert "Load/Store Unit" in band_labels
    assert "L2 / Memory" in band_labels

    svg_path = write_svg(layout, tmp_path / "banded.svg", config=cfg)
    drawio_path = write_drawio(layout, tmp_path / "banded.drawio", config=cfg)
    assert svg_path.exists() and drawio_path.exists()


def test_soc_template(tmp_path: Path) -> None:
    cfg = load_config(template="soc")
    layout = run_elk_layout(_soc_ir(), config=cfg)
    assert layout.template == "soc"
    assert layout.nodes["axi_xbar_i"].shape == "bus"
    assert layout.nodes["cva6_0"].y < layout.nodes["axi_xbar_i"].y < layout.nodes["uart_i"].y
    labels = [b["label"] for b in layout.stage_bands]
    assert "Host Domain" in labels
    assert "Peripherals / I/O Domain" in labels

    svg_path = write_svg(layout, tmp_path / "soc.svg", config=cfg)
    drawio_path = write_drawio(layout, tmp_path / "soc.drawio", config=cfg)
    assert svg_path.exists() and drawio_path.exists()


def test_soc_carfield_multi_domain(tmp_path: Path) -> None:
    nodes = [
        IRNode(id="cva6_host", definition="cva6_core", kind="instance"),
        IRNode(id="idma_host", definition="idma", kind="instance"),
        IRNode(id="ot_ibex_sec", definition="ibex_sec", kind="instance"),
        IRNode(id="aes_crypto", definition="aes_unit", kind="instance"),
        IRNode(id="safe_lockstep", definition="lockstep_core", kind="instance"),
        IRNode(id="wdt_safe", definition="watchdog_timer", kind="instance"),
        IRNode(id="axi_matrix", definition="axi_crossbar", kind="instance"),
        IRNode(id="spatz_cluster", definition="spatz_vector", kind="instance"),
        IRNode(id="fpu_accel", definition="fpu_cluster", kind="instance"),
        IRNode(id="main_spm", definition="sram_spm", kind="instance"),
        IRNode(id="hyperram_mem", definition="hyperram_ctrl", kind="instance"),
        IRNode(id="uart_i", definition="apb_uart", kind="instance"),
        IRNode(id="gpio_i", definition="apb_gpio", kind="instance"),
    ]
    ir = ModuleIR(module="carfield_like_soc", nodes=nodes, bundles=[])
    cfg = load_config(template="soc")
    layout = run_elk_layout(ir, config=cfg)
    band_labels = [b["label"] for b in layout.stage_bands]
    for expected in (
        "Host Domain",
        "Secure Domain",
        "Safe / Control Domain",
        "Accelerator Domain",
        "Memory / SPM Domain",
        "Peripherals / I/O Domain",
    ):
        assert expected in band_labels
    assert _count_collinear_overlaps(layout.edges) == 0
    svg_path = write_svg(layout, tmp_path / "carfield_soc.svg", config=cfg)
    drawio_path = write_drawio(layout, tmp_path / "carfield_soc.drawio", config=cfg)
    assert svg_path.exists() and drawio_path.exists()


def test_microarch_template(tmp_path: Path) -> None:
    cfg = load_config(template="microarch")
    layout = run_elk_layout(_microarch_ir(), config=cfg)
    assert layout.template == "microarch"
    assert layout.nodes["pc_mux_i"].shape == "mux"
    assert layout.nodes["idex_pipe_i"].shape == "pipe_reg"

    svg_path = write_svg(layout, tmp_path / "microarch.svg", config=cfg)
    drawio_path = write_drawio(layout, tmp_path / "microarch.drawio", config=cfg)
    svg_txt = svg_path.read_text(encoding="utf-8")
    drawio_txt = drawio_path.read_text(encoding="utf-8")
    assert "<polygon" in svg_txt
    assert "shape=trapezoid" in drawio_txt


def _count_collinear_overlaps(edges) -> int:
    segs = []
    for e in edges:
        for a, b in zip(e.points, e.points[1:]):
            segs.append((a.x, a.y, b.x, b.y))
    overlaps = 0
    for i in range(len(segs)):
        x1, y1, x2, y2 = segs[i]
        for j in range(i + 1, len(segs)):
            x3, y3, x4, y4 = segs[j]
            if abs(x1 - x2) < 0.5 and abs(x3 - x4) < 0.5 and abs(x1 - x3) < 0.5:
                if max(min(y1, y2), min(y3, y4)) < min(max(y1, y2), max(y3, y4)) - 1.0:
                    overlaps += 1
            elif abs(y1 - y2) < 0.5 and abs(y3 - y4) < 0.5 and abs(y1 - y3) < 0.5:
                if max(min(x1, x2), min(x3, x4)) < min(max(x1, x2), max(x3, x4)) - 1.0:
                    overlaps += 1
    return overlaps


def test_templates_zero_collinear_wire_overlap() -> None:
    cases = [
        ("cpu_swimlane", _cpu_ir()),
        ("cpu_banded", _cpu_ir()),
        ("soc", _soc_ir()),
        ("microarch", _microarch_ir()),
    ]
    for tpl, ir in cases:
        cfg = load_config(template=tpl)
        layout = run_elk_layout(ir, config=cfg)
        assert _count_collinear_overlaps(layout.edges) == 0, f"{tpl} has overlapping wires"


def test_pulp_soc_no_text_overflow_and_balanced_domains() -> None:
    from lxml import etree

    from rtl2arch.backend.svg import _approx_px, render_svg
    from rtl2arch.ir.model import NodeDomains

    pad_children = [
        IRNode(id=f"padinst_cam_data{i}", definition="pad_functional_pd", kind="blackbox")
        for i in range(10)
    ] + [
        IRNode(id=f"padinst_bootsel{i}", definition="pad_functional_pu", kind="blackbox")
        for i in range(6)
    ]
    all_irs = {
        "pulp": ModuleIR(
            module="pulp",
            nodes=[
                IRNode(
                    id="soc_domain_i",
                    definition="soc_domain",
                    kind="instance",
                    domains=NodeDomains(
                        clk=[f"s_clk_{i}" for i in range(10)],
                        rst=[],
                    ),
                ),
                IRNode(id="safe_domain_i", definition="safe_domain", kind="instance"),
                IRNode(id="cluster_domain_i", definition="cluster_domain", kind="instance"),
                IRNode(id="pad_frame_i", definition="pad_frame", kind="instance"),
            ],
            bundles=[],
        ),
        "soc_domain": ModuleIR(
            module="soc_domain",
            nodes=[IRNode(id="pulp_soc_i", definition="pulp_soc", kind="blackbox")],
            bundles=[],
        ),
        "safe_domain": ModuleIR(
            module="safe_domain",
            nodes=[
                IRNode(id="i_rstgen", definition="rstgen", kind="blackbox"),
                IRNode(id="pad_control_i", definition="pad_control", kind="blackbox"),
            ],
            bundles=[],
        ),
        "cluster_domain": ModuleIR(
            module="cluster_domain",
            nodes=[IRNode(id="cluster_i", definition="pulp_cluster", kind="blackbox")],
            bundles=[],
        ),
        "pad_frame": ModuleIR(module="pad_frame", nodes=pad_children, bundles=[]),
    }

    cfg = load_config(template="soc")
    cfg.layout.embed_depth = 1
    layout = run_elk_layout(all_irs["pulp"], config=cfg, all_irs=all_irs)

    # pad_frame must NOT match Memory/SPM ('ram' inside 'frame'); soc_domain -> Host Domain
    band_labels = [b["label"] for b in layout.stage_bands]
    assert "Host Domain" in band_labels
    assert "Safe / Control Domain" in band_labels
    assert "Accelerator Domain" in band_labels
    assert "Peripherals / I/O Domain" in band_labels
    assert "Memory / SPM Domain" not in band_labels

    # Repetitive pads collapsed -> compact overall height (no 500px vertical void!)
    assert layout.height < 520.0
    for b in layout.stage_bands:
        assert b["height"] < 240.0

    # Verify zero text overflow in rendered SVG and legend stays inside viewBox width
    svg_txt = render_svg(layout, config=cfg)
    root = etree.fromstring(svg_txt.encode("utf-8"))
    ns = {"s": "http://www.w3.org/2000/svg"}
    vb = [float(v) for v in root.get("viewBox", "0 0 0 0").split()]
    vb_w = vb[2]

    for g in root.xpath("//s:g[@id='nodes']//s:g[@data-x] | //s:g[@id='containers']//s:g[@data-x]", namespaces=ns):
        rect = g.find("s:rect", namespaces=ns)
        assert rect is not None
        rw = float(rect.get("width", "0"))
        for t in g.findall("s:text", namespaces=ns):
            cls = t.get("class", "")
            cw = 7.2 if "node-title" in cls else 5.8
            assert _approx_px(t.text or "", cw) <= rw - 4.0, (
                f"Text {t.text!r} overflows box width {rw} in {g.get('id')}"
            )

    for t in root.xpath("//s:g[@id='legend']//s:text", namespaces=ns):
        tx = float(t.get("x", "0"))
        assert tx + _approx_px(t.text or "", 5.8) <= vb_w + 8.0, (
            f"Clock legend {t.text!r} overflows SVG width {vb_w}"
        )


def test_cpu_banded_embedded_no_band_or_text_overflow() -> None:
    from lxml import etree

    from rtl2arch.backend.svg import _approx_px, render_svg

    all_irs = {
        "cva6": ModuleIR(
            module="cva6",
            nodes=[
                IRNode(id="i_frontend", definition="frontend", kind="blackbox"),
                IRNode(id="id_stage_i", definition="id_stage", kind="instance"),
                IRNode(id="issue_stage_i", definition="issue_stage", kind="instance"),
                IRNode(id="ex_stage_i", definition="ex_stage", kind="instance"),
                IRNode(id="commit_stage_i", definition="commit_stage", kind="instance"),
                IRNode(id="controller_i", definition="controller", kind="instance"),
                IRNode(id="csr_regfile_i", definition="csr_regfile", kind="instance"),
                IRNode(
                    id="gen_cache_hpd.i_cache_subsystem",
                    definition="cva6_hpdcache_subsystem",
                    kind="blackbox",
                ),
            ],
            bundles=[],
        ),
        "id_stage": ModuleIR(
            module="id_stage",
            nodes=[
                IRNode(id="genblk1.genblk1[0].compressed_decoder_i", definition="compressed_decoder", kind="instance"),
                IRNode(id="genblk1.genblk6.i_cvxif_compressed_if_driver_i", definition="cvxif_compressed_if_driver", kind="instance"),
                IRNode(id="genblk2[0].decoder_i", definition="decoder", kind="instance"),
            ],
            bundles=[],
        ),
        "issue_stage": ModuleIR(
            module="issue_stage",
            nodes=[
                IRNode(id="i_issue_read_operands", definition="issue_read_operands", kind="instance"),
                IRNode(id="i_scoreboard", definition="scoreboard", kind="instance"),
            ],
            bundles=[],
        ),
        "ex_stage": ModuleIR(
            module="ex_stage",
            nodes=[
                IRNode(id="alu_wrapper_i", definition="alu_wrapper", kind="instance"),
                IRNode(id="branch_unit_i", definition="branch_unit", kind="instance"),
                IRNode(id="csr_buffer_i", definition="csr_buffer", kind="instance"),
                IRNode(id="gen_cvxif.cvxif_fu_i", definition="cvxif_fu", kind="instance"),
                IRNode(id="i_mult", definition="mult", kind="instance"),
                IRNode(id="lsu_i", definition="load_store_unit", kind="instance"),
            ],
            bundles=[],
        ),
    }

    for tpl in ("cpu_banded", "cpu_swimlane"):
        cfg = load_config(template=tpl)
        cfg.layout.embed_depth = 1
        layout = run_elk_layout(all_irs["cva6"], config=cfg, all_irs=all_irs)

        # Every top-level node must lie strictly within its band (no band overflow!)
        if tpl == "cpu_banded":
            ex_band = next(b for b in layout.stage_bands if b["label"] == "Execute")
            l2_band = next(b for b in layout.stage_bands if b["label"] == "L2 / Memory")
            cm = layout.nodes["commit_stage_i"]
            assert cm.x + cm.width <= ex_band["x"] + ex_band["width"] + 0.5
            assert cm.x + cm.width < l2_band["x"]

        # Zero text overflow in rendered SVG
        svg_txt = render_svg(layout, config=cfg)
        root = etree.fromstring(svg_txt.encode("utf-8"))
        ns = {"s": "http://www.w3.org/2000/svg"}
        for g in root.xpath("//s:g[@id='nodes']//s:g[@data-x] | //s:g[@id='containers']//s:g[@data-x]", namespaces=ns):
            rect = g.find("s:rect", namespaces=ns)
            if rect is None:
                continue
            rw = float(rect.get("width", "0"))
            for t in g.findall("s:text", namespaces=ns):
                if t.get("transform"):
                    continue
                cls = t.get("class", "")
                cw = 7.2 if "node-title" in cls else 5.8
                assert _approx_px(t.text or "", cw) <= rw - 4.0, (
                    f"{tpl}: Text {t.text!r} overflows box width {rw} in {g.get('id')}"
                )
