"""Template-specific layout engines matching reference architectures in refs/.

Templates:
- cpu_swimlane: Ariane/CVA6-style (top horizontal Cache Subsystem band + adjacent vertical
  stage swimlanes Frontend | ID | Issue | Execute | Commit with embedded submodules and
  pipeline register bars connecting adjacent stages).
- cpu_banded: BOOM-style (strict top-to-bottom bands FrontEnd -> Execute -> Load/Store Unit
  with embedded submodules + right-hand vertical Cache / L2 band).
- soc: Cheshire/Carfield-style (Masters row on top -> full-width horizontal System Bus /
  Crossbar -> Slaves & Peripherals row on bottom, with straight vertical drop connections).
- microarch: Ibex if_stage / de_ex_stage style (clean stage frame, boundary I/O arrows
  instead of bulky io_in/io_out boxes, MUX trapezoids, and right-edge pipeline register bar).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

from rtl2arch.config import Rtl2ArchConfig
from rtl2arch.ir.model import IRBundle, IRNode, ModuleIR
from rtl2arch.layout.elk_runner import (
    _ELK_SCRIPT,
    InterfaceBar,
    LaidOutEdge,
    LaidOutLabel,
    LaidOutNode,
    LayoutResult,
    Point,
    _find_node_binary,
    _place_label_on_edge,
    format_node_subtitle,
)

# Verification / debug / non-architectural blocks filtered from top-level architecture views
_DEBUG_RE = re.compile(
    r"(rvfi|tracer|sva|assert|monitor|checker|perf_cnt|debug_probe)",
    re.IGNORECASE,
)


def _is_debug_node(n: IRNode) -> bool:
    return bool(_DEBUG_RE.search(f"{n.id} {n.definition}"))


def _infer_node_shape(node: IRNode, config: Rtl2ArchConfig) -> str:
    if node.id in config.styles.shapes:
        return config.styles.shapes[node.id]
    if node.definition in config.styles.shapes:
        return config.styles.shapes[node.definition]
    if node.kind == "io":
        return "io"
    if node.kind == "glue":
        return "mux"
    if node.kind == "blackbox":
        return "blackbox"
    sig = f"{node.id} {node.definition}".lower()
    if any(k in sig for k in ("stage", "frontend", "commit", "issue")):
        return "stage"
    if any(k in sig for k in ("alu", "mul", "div", "fpu", "decod", "ex_block", "exec")):
        return "alu"
    if any(
        k in sig
        for k in ("mem", "ram", "rom", "cache", "fifo", "buf", "regfile", "rf_", "tlb", "lsu", "store", "load")
    ):
        return "memory"
    if any(k in sig for k in ("csr", "ctrl", "control", "pmp", "plic", "clint", "debug", "jtag")):
        return "control"
    if any(k in sig for k in ("mux", "arb", "sel")):
        return "mux"
    return "default"


_GENBLK_PREFIX_RE = re.compile(r"^(?:(?:genblk\d+|gen_[a-zA-Z0-9_]+)(?:\[\d+\])?\.)+")


def _clean_display_name(raw_id: str) -> str:
    """Strip noisy SystemVerilog generate-block prefixes from long instance names."""
    if len(raw_id) > 18 and "." in raw_id:
        cleaned = _GENBLK_PREFIX_RE.sub("", raw_id)
        if cleaned:
            return cleaned
        leaf = raw_id.rsplit(".", 1)[-1]
        if leaf:
            return leaf
    return raw_id


def _truncate(text: str, max_len: int = 24) -> str:
    if len(text) <= max_len:
        return text
    return text[: max_len - 1] + "…"


_NARROW_CHARS = frozenset("iljI.,:;!|'tfr()[]1")
_WIDE_CHARS = frozenset("mwMW@%#")


def _estimate_text_w(text: str, char_w: float = 7.2) -> float:
    """Conservative proportional text width estimate with horizontal padding."""
    if not text:
        return 44.0
    total = 0.0
    for ch in text:
        if ch in _NARROW_CHARS:
            total += char_w * 0.62
        elif ch in _WIDE_CHARS:
            total += char_w * 1.28
        elif ch.isupper():
            total += char_w * 1.12
        else:
            total += char_w
    return max(44.0, total + 24.0)


def _node_rendered_texts(node: IRNode, is_child: bool = False) -> tuple[str, str]:
    title = _truncate(_clean_display_name(node.id), 24)
    if node.array and node.array.get("count", 1) > 1:
        title = f"{title} ×{node.array['count']}"
    sub_def = _truncate(node.definition, 24)
    sub = format_node_subtitle(sub_def, node.params, node.kind, include_params=not is_child)
    return title, sub


def _compute_leaf_size(node: IRNode, shape: str, is_child: bool = False) -> tuple[float, float]:
    if shape == "pipe_reg":
        return 22.0, 96.0
    if shape == "mux":
        return 56.0, 62.0
    title, sub = _node_rendered_texts(node, is_child=is_child)
    w_title = _estimate_text_w(title, char_w=7.4)
    w_sub = _estimate_text_w(sub, char_w=6.0)
    min_w = 108.0 if is_child else 124.0
    w = min(240.0, max(min_w, w_title, w_sub))
    h = 42.0 if is_child else 46.0
    return round(w, 1), h


def _node_clks(n: IRNode) -> list[str]:
    return list(n.domains.clk) if n.domains else []


def _node_rsts(n: IRNode) -> list[str]:
    return list(n.domains.rst) if n.domains else []


def _bundle_dsts(b: IRBundle) -> list[str]:
    return list(b.dsts) if b.dsts else ([b.dst] if b.dst else [])


def _bundle_cdc_rdc(b: IRBundle) -> tuple[bool, bool]:
    if not b.crossing:
        return False, False
    return bool(b.crossing.get("cdc", False)), bool(b.crossing.get("rdc", False))


def _edge_color(bundle: IRBundle, config: Rtl2ArchConfig) -> str:
    cdc, rdc = _bundle_cdc_rdc(bundle)
    if cdc:
        return config.styles.bus_colors.get("cdc", "#dc2626")
    if rdc:
        return config.styles.bus_colors.get("rdc", "#d97706")
    if bundle.color:
        return bundle.color
    if bundle.bus_type == "CTRL" or bundle.source_kind == "ctrl":
        return "#d97706"
    if bundle.bus_type == "AXI":
        return "#1d4ed8"
    return "#475569"


def _get_embedded_children(
    node: IRNode,
    all_irs: dict[str, ModuleIR] | None,
    eff_embed: int,
    max_children: int = 8,
) -> list[IRNode]:
    """Return real architectural child instances from all_irs when embed_depth >= 1.

    Collapses repetitive homogeneous instances (e.g. 50 identical pad cells) into
    compact array summary nodes so a single pad frame never blows up diagram height.
    """
    if eff_embed <= 0 or not all_irs:
        return []
    child_ir = all_irs.get(node.definition)
    if child_ir is None:
        return []
    kids = [
        c
        for c in child_ir.nodes
        if c.kind in ("instance", "blackbox") and not _is_debug_node(c)
    ]
    if len(kids) > 4:
        by_def: dict[str, list[IRNode]] = defaultdict(list)
        for c in kids:
            by_def[c.definition].append(c)
        if any(len(g) >= 3 for g in by_def.values()):
            collapsed: list[IRNode] = []
            seen_defs: set[str] = set()
            for c in kids:
                grp = by_def[c.definition]
                if len(grp) >= 3:
                    if c.definition in seen_defs:
                        continue
                    seen_defs.add(c.definition)
                    total_cnt = sum(
                        (x.array.get("count", 1) if x.array else 1) for x in grp
                    )
                    collapsed.append(
                        IRNode(
                            id=c.definition,
                            definition=c.definition,
                            params={},
                            array={"count": total_cnt},
                            kind=c.kind,
                            domains=c.domains,
                            ports=[],
                            drill_down=c.drill_down,
                        )
                    )
                else:
                    collapsed.append(c)
            kids = collapsed
    return kids[:max_children]


def _make_node(
    ir_n: IRNode,
    x: float,
    y: float,
    w: float,
    h: float,
    shape: str,
    parent_id: str | None = None,
    is_container: bool = False,
    node_id_override: str | None = None,
) -> LaidOutNode:
    nid = node_id_override or ir_n.id
    return LaidOutNode(
        id=nid,
        definition=_truncate(ir_n.definition, 24),
        kind=ir_n.kind,
        params=dict(ir_n.params),
        array=dict(ir_n.array) if ir_n.array else None,
        domains_clk=_node_clks(ir_n),
        domains_rst=_node_rsts(ir_n),
        drill_down=ir_n.drill_down,
        x=round(x, 1),
        y=round(y, 1),
        width=round(w, 1),
        height=round(h, 1),
        rel_x=round(x, 1),
        rel_y=round(y, 1),
        parent_id=parent_id,
        is_container=is_container,
        display_name=_truncate(_clean_display_name(ir_n.id), 24),
        shape=shape,
        ports=[],
    )


def _measure_container_or_leaf(
    ir_n: IRNode,
    target_w: float,
    config: Rtl2ArchConfig,
    all_irs: dict[str, ModuleIR] | None,
    eff_embed: int,
    child_cols: int = 1,
) -> tuple[float, float]:
    """Compute exact (width, height) needed for a leaf or container with embedded children."""
    kids = _get_embedded_children(ir_n, all_irs, eff_embed)
    shape = _infer_node_shape(ir_n, config)
    if not kids:
        lw, lh = _compute_leaf_size(ir_n, shape, is_child=False)
        return round(max(target_w, lw), 1), lh

    pad_x = 12.0
    hdr_h = 38.0
    gap_x = 10.0
    gap_y = 10.0
    cols = max(1, min(child_cols, len(kids)))
    rows = (len(kids) + cols - 1) // cols
    kid_h = 42.0
    kid_nat_w = max(
        _compute_leaf_size(k, _infer_node_shape(k, config), is_child=True)[0]
        for k in kids
    )
    hdr_title, hdr_sub = _node_rendered_texts(ir_n, is_child=False)
    hdr_w = max(_estimate_text_w(hdr_title, 7.4), _estimate_text_w(hdr_sub, 6.0)) + 8.0
    kid_w = max(kid_nat_w, (target_w - 2 * pad_x - (cols - 1) * gap_x) / cols)
    cont_w = max(target_w, hdr_w, cols * kid_w + (cols - 1) * gap_x + 2 * pad_x)
    cont_h = hdr_h + rows * kid_h + max(0, rows - 1) * gap_y + 12.0
    return round(cont_w, 1), round(cont_h, 1)


def _place_container_or_leaf(
    ir_n: IRNode,
    x: float,
    y: float,
    target_w: float,
    config: Rtl2ArchConfig,
    all_irs: dict[str, ModuleIR] | None,
    eff_embed: int,
    child_cols: int = 1,
    laid_nodes: dict[str, LaidOutNode] | None = None,
) -> tuple[LaidOutNode, float]:
    """Place a node; if it has embedded children in all_irs, lay them out inside it."""
    kids = _get_embedded_children(ir_n, all_irs, eff_embed)
    shape = _infer_node_shape(ir_n, config)
    if not kids:
        lw, lh = _compute_leaf_size(ir_n, shape, is_child=False)
        actual_w = round(max(target_w, lw), 1)
        ln = _make_node(ir_n, x, y, actual_w, lh, shape=shape)
        if laid_nodes is not None:
            laid_nodes[ln.id] = ln
        return ln, lh

    pad_x = 12.0
    hdr_h = 38.0
    gap_x = 10.0
    gap_y = 10.0
    cols = max(1, min(child_cols, len(kids)))
    rows = (len(kids) + cols - 1) // cols
    kid_h = 42.0
    kid_nat_w = max(
        _compute_leaf_size(k, _infer_node_shape(k, config), is_child=True)[0]
        for k in kids
    )
    hdr_title, hdr_sub = _node_rendered_texts(ir_n, is_child=False)
    hdr_w = max(_estimate_text_w(hdr_title, 7.4), _estimate_text_w(hdr_sub, 6.0)) + 8.0
    kid_w = max(kid_nat_w, (target_w - 2 * pad_x - (cols - 1) * gap_x) / cols)
    cont_w = round(max(target_w, hdr_w, cols * kid_w + (cols - 1) * gap_x + 2 * pad_x), 1)
    kid_w = round((cont_w - 2 * pad_x - (cols - 1) * gap_x) / cols, 1)
    cont_h = round(hdr_h + rows * kid_h + max(0, rows - 1) * gap_y + 12.0, 1)

    parent = _make_node(ir_n, x, y, cont_w, cont_h, shape=shape, is_container=True)
    if laid_nodes is not None:
        laid_nodes[parent.id] = parent
        for idx, kid in enumerate(kids):
            r, c = idx // cols, idx % cols
            kx = x + pad_x + c * (kid_w + gap_x)
            ky = y + hdr_h + r * (kid_h + gap_y)
            k_id = f"{ir_n.id}::{kid.id}"
            k_shape = _infer_node_shape(kid, config)
            k_node = _make_node(
                kid, kx, ky, kid_w, kid_h, shape=k_shape, parent_id=parent.id, node_id_override=k_id
            )
            laid_nodes[k_id] = k_node
    return parent, cont_h


def _short_edge_label(names: list[str], w_tot: int) -> str:
    if names:
        first = _truncate(names[0], 14)
        return f"{first} ({w_tot}b)" if w_tot > 0 else first
    return f"{w_tot}b" if w_tot > 0 else ""


def _collect_pair_edges(
    ir: ModuleIR,
    valid_ids: set[str],
    config: Rtl2ArchConfig,
) -> dict[tuple[str, str], dict[str, Any]]:
    pair_map: dict[tuple[str, str], dict[str, Any]] = {}
    for b in ir.bundles:
        if b.src not in valid_ids:
            continue
        cdc, rdc = _bundle_cdc_rdc(b)
        for dst in _bundle_dsts(b):
            if dst not in valid_ids or dst == b.src:
                continue
            key = (b.src, dst)
            rev = (dst, b.src)
            if rev in pair_map:
                rec = pair_map[rev]
                rec["width_bwd"] += b.width_fwd
                rec["bidirectional"] = True
                if b.label and b.label not in rec["labels"]:
                    rec["labels"].append(b.label)
                continue
            if key not in pair_map:
                pair_map[key] = {
                    "bundle_id": b.id,
                    "src": b.src,
                    "dst": dst,
                    "source_kind": b.source_kind,
                    "labels": [b.label] if b.label else [],
                    "width_fwd": b.width_fwd,
                    "width_bwd": b.width_bwd,
                    "bidirectional": b.width_bwd > 0,
                    "color": _edge_color(b, config),
                    "cdc": cdc,
                    "rdc": rdc,
                }
            else:
                rec = pair_map[key]
                rec["width_fwd"] += b.width_fwd
                rec["width_bwd"] += b.width_bwd
                rec["bidirectional"] = rec["bidirectional"] or b.width_bwd > 0
                if b.label and b.label not in rec["labels"]:
                    rec["labels"].append(b.label)
    return pair_map


def _make_straight_edge(
    eid: str,
    src: str,
    dst: str,
    pts: list[Point],
    label: str = "",
    color: str = "#475569",
    bidirectional: bool = False,
    width_fwd: int = 32,
    width_bwd: int = 0,
    placed_labels: list[LaidOutLabel] | None = None,
    laid_nodes: dict[str, LaidOutNode] | None = None,
) -> LaidOutEdge:
    lbl_obj: LaidOutLabel | None = None
    if label and len(pts) >= 2:
        mid_i = len(pts) // 2
        pa, pb = pts[mid_i - 1], pts[mid_i]
        lw = _estimate_text_w(label, char_w=5.8)
        lh = 14.0
        lx = round((pa.x + pb.x) / 2.0 - lw / 2.0, 1)
        ly = round((pa.y + pb.y) / 2.0 - lh - 2.0, 1)
        cand = LaidOutLabel(text=label, x=lx, y=ly, width=round(lw, 1), height=lh)
        ok = True
        if placed_labels is not None:
            for pl in placed_labels:
                if not (
                    cand.x + cand.width + 4 <= pl.x
                    or pl.x + pl.width + 4 <= cand.x
                    or cand.y + cand.height + 4 <= pl.y
                    or pl.y + pl.height + 4 <= cand.y
                ):
                    ok = False
                    break
        if ok and laid_nodes is not None:
            for n in laid_nodes.values():
                if n.is_container:
                    continue
                if not (
                    cand.x + cand.width + 2 <= n.x
                    or n.x + n.width + 2 <= cand.x
                    or cand.y + cand.height + 2 <= n.y
                    or n.y + n.height + 2 <= cand.y
                ):
                    ok = False
                    break
        if ok:
            lbl_obj = cand
            if placed_labels is not None:
                placed_labels.append(cand)

    return LaidOutEdge(
        id=eid,
        bundle_id=eid,
        src_node=src,
        dst_node=dst,
        src_port_id=f"{src}_{eid}",
        dst_port_id=f"{dst}_{eid}",
        source_kind="pair",
        label_text=label,
        width_fwd=width_fwd,
        width_bwd=width_bwd,
        bidirectional=bidirectional,
        color=color,
        cdc=False,
        rdc=False,
        points=pts,
        bend_points=pts[1:-1],
        label=lbl_obj,
    )


# ---------------------------------------------------------------------------
# 1. CPU Swimlane Template (matches refs/ariane_overview.drawio.png)
# ---------------------------------------------------------------------------

_CACHE_RE = re.compile(r"(icache|dcache|cache|tlb|mmu|ptw|l1|l2)", re.IGNORECASE)
_SWIMLANE_STAGES: list[tuple[int, str, str, re.Pattern[str]]] = [
    (0, "Frontend", "#f0fdf4", re.compile(r"(^if_|fetch|prefetch|bht|btb|ras|bp_|branch_pred|pc_|frontend)", re.IGNORECASE)),
    (1, "ID", "#f8fafc", re.compile(r"(^id_|decod|comp_dec|instr_q|realign)", re.IGNORECASE)),
    (2, "Issue", "#f1f5f9", re.compile(r"(issue|scoreboard|rename|dispatch|regfile|rf_)", re.IGNORECASE)),
    (3, "Execute", "#eff6ff", re.compile(r"(^ex_|exec|alu|fpu|mul|div|lsu|load_store|branch|agu|csr)", re.IGNORECASE)),
    (4, "Commit", "#fef2f2", re.compile(r"(^wb_|commit|retire|writeback|ctrl|controller|pmp|exc)", re.IGNORECASE)),
]


def run_cpu_swimlane_layout(
    ir: ModuleIR,
    config: Rtl2ArchConfig,
    all_irs: dict[str, ModuleIR] | None = None,
    eff_embed: int = 1,
) -> LayoutResult:
    """Ariane/CVA6-style layout: top horizontal Cache Subsystem + adjacent vertical stage swimlanes."""
    arch_nodes = [
        n for n in ir.nodes if n.kind != "io" and n.kind != "glue" and not _is_debug_node(n)
    ]
    if not arch_nodes:
        arch_nodes = [n for n in ir.nodes if n.kind != "io"]

    cache_nodes: list[IRNode] = []
    stage_buckets: dict[int, list[IRNode]] = defaultdict(list)
    for n in arch_nodes:
        sig = f"{n.id} {n.definition}"
        if _CACHE_RE.search(sig):
            cache_nodes.append(n)
            continue
        placed = False
        for s_idx, _, _, pat in _SWIMLANE_STAGES:
            if pat.search(sig):
                stage_buckets[s_idx].append(n)
                placed = True
                break
        if not placed:
            stage_buckets[3].append(n)

    active_stages = [idx for idx in range(len(_SWIMLANE_STAGES)) if stage_buckets[idx]]
    if not active_stages:
        active_stages = [0]

    margin_x = 28.0
    top_y = 40.0
    col_w = 186.0
    pad_in = 16.0
    pipe_w = 22.0
    pipe_gap = 22.0
    gap_y = 14.0

    laid_nodes: dict[str, LaidOutNode] = {}
    stage_bands: list[dict[str, Any]] = []
    stage_top_nodes: dict[int, list[LaidOutNode]] = defaultdict(list)

    # 1. Measure adjacent vertical stage swimlanes first so we know exact widths & total width
    stage_child_cols: dict[str, int] = {}
    stage_col_widths: dict[int, float] = {}
    stage_content_heights: dict[int, float] = {}
    for s_idx in active_stages:
        grp = stage_buckets[s_idx]
        s_col_w = col_w
        tot_h = 0.0
        for idx, n in enumerate(grp):
            kids = _get_embedded_children(n, all_irs, eff_embed)
            c_cols = 2 if len(kids) >= 4 else 1
            stage_child_cols[n.id] = c_cols
            nw, nh = _measure_container_or_leaf(
                n, target_w=col_w, config=config, all_irs=all_irs,
                eff_embed=eff_embed, child_cols=c_cols,
            )
            s_col_w = max(s_col_w, nw)
            tot_h += nh + (gap_y if idx > 0 else 0.0)
        # Re-measure height at final s_col_w
        tot_h = 0.0
        for idx, n in enumerate(grp):
            _, nh = _measure_container_or_leaf(
                n, target_w=s_col_w, config=config, all_irs=all_irs,
                eff_embed=eff_embed, child_cols=stage_child_cols[n.id],
            )
            tot_h += nh + (gap_y if idx > 0 else 0.0)
        stage_col_widths[s_idx] = s_col_w
        stage_content_heights[s_idx] = tot_h

    # Compute total horizontal width of the swimlanes
    swim_total_w = 0.0
    for pos, s_idx in enumerate(active_stages):
        swim_total_w += stage_col_widths[s_idx] + 2 * pad_in
        if pos < len(active_stages) - 1:
            swim_total_w += pipe_gap + pipe_w + pipe_gap

    # 2. Top horizontal Cache Subsystem band (centered cleanly across full width)
    swim_top_y = top_y
    cache_laid: list[LaidOutNode] = []
    cache_band_w = swim_total_w
    if cache_nodes:
        cache_dims = [
            _measure_container_or_leaf(
                cn, target_w=172.0, config=config, all_irs=all_irs,
                eff_embed=eff_embed, child_cols=2,
            )
            for cn in cache_nodes
        ]
        cache_inner_w = sum(w for w, _ in cache_dims) + max(0, len(cache_dims) - 1) * 18.0
        cache_band_w = max(420.0, swim_total_w, cache_inner_w + 36.0)
        cx = margin_x + (cache_band_w - cache_inner_w) / 2.0
        cy = top_y + 28.0
        max_ch = 48.0
        for cn, (cw, _) in zip(cache_nodes, cache_dims, strict=False):
            c_node, ch = _place_container_or_leaf(
                cn, cx, cy, target_w=cw, config=config, all_irs=all_irs, eff_embed=eff_embed,
                child_cols=2, laid_nodes=laid_nodes,
            )
            cache_laid.append(c_node)
            max_ch = max(max_ch, ch)
            cx += c_node.width + 18.0
        cache_band_h = max_ch + 40.0
        stage_bands.append(
            {
                "stage": -1,
                "label": "Cache Subsystem",
                "color": "#fefce8",
                "x": round(margin_x, 1),
                "y": round(top_y, 1),
                "width": round(cache_band_w, 1),
                "height": round(cache_band_h, 1),
            }
        )
        swim_top_y = top_y + cache_band_h + 24.0

    # 3. Place adjacent vertical stage swimlanes (Frontend | ID | Issue | Execute | Commit)
    max_content_h = max(stage_content_heights.values(), default=80.0)
    lane_h = max(120.0, max_content_h + 48.0)

    cur_x = margin_x
    stage_x_ranges: list[tuple[int, float, float]] = []
    for pos, s_idx in enumerate(active_stages):
        grp = stage_buckets[s_idx]
        s_col_w = stage_col_widths[s_idx]
        avail_h = lane_h - 34.0 - 12.0
        v_offset = max(0.0, (avail_h - stage_content_heights[s_idx]) / 2.0)
        ny = swim_top_y + 34.0 + v_offset
        placed_in_stage: list[LaidOutNode] = []
        for n in grp:
            ln, nh = _place_container_or_leaf(
                n, cur_x + pad_in, ny, target_w=s_col_w, config=config, all_irs=all_irs,
                eff_embed=eff_embed, child_cols=stage_child_cols[n.id], laid_nodes=laid_nodes,
            )
            placed_in_stage.append(ln)
            ny += nh + gap_y
        stage_top_nodes[s_idx] = placed_in_stage
        lane_w = s_col_w + 2 * pad_in
        stage_x_ranges.append((s_idx, cur_x, lane_w))
        cur_x += lane_w
        if pos < len(active_stages) - 1:
            cur_x += pipe_gap + pipe_w + pipe_gap

    pipe_nodes: list[tuple[int, int, LaidOutNode]] = []
    for pos, (s_idx, sx, sw) in enumerate(stage_x_ranges):
        _, s_name, s_color, _ = _SWIMLANE_STAGES[s_idx]
        stage_bands.append(
            {
                "stage": s_idx,
                "label": s_name,
                "color": s_color,
                "x": round(sx, 1),
                "y": round(swim_top_y, 1),
                "width": round(sw, 1),
                "height": round(lane_h, 1),
            }
        )
        if pos < len(stage_x_ranges) - 1:
            next_s_idx = stage_x_ranges[pos + 1][0]
            next_name = _SWIMLANE_STAGES[next_s_idx][1]
            px = round(sx + sw + pipe_gap, 1)
            py = round(swim_top_y + 28.0, 1)
            ph = round(max(80.0, lane_h - 42.0), 1)
            reg_id = f"__pipe_{s_idx}_{next_s_idx}"
            p_node = LaidOutNode(
                id=reg_id,
                definition="",
                kind="instance",
                params={},
                array=None,
                domains_clk=[],
                domains_rst=[],
                drill_down=None,
                x=px,
                y=py,
                width=pipe_w,
                height=ph,
                rel_x=px,
                rel_y=py,
                display_name=f"{s_name} | {next_name}",
                shape="pipe_reg",
            )
            laid_nodes[reg_id] = p_node
            pipe_nodes.append((s_idx, next_s_idx, p_node))

    total_content_w = max(cur_x - margin_x, cache_band_w)
    if cache_nodes and stage_bands and stage_bands[0]["stage"] == -1:
        stage_bands[0]["width"] = round(total_content_w, 1)

    # 3. Clean, zero-overlap stage-to-pipe-to-stage and Cache-to-stage connections
    pair_map = _collect_pair_edges(ir, {n.id for n in arch_nodes}, config)
    laid_edges: list[LaidOutEdge] = []
    placed_labels: list[LaidOutLabel] = []
    e_seq = 0

    # Connect adjacent stages through their intervening pipe_reg bar (no wire passes through pipe_reg!)
    for s_left, s_right, p_node in pipe_nodes:
        left_nodes = stage_top_nodes[s_left]
        right_nodes = stage_top_nodes[s_right]
        # Left stage nodes -> pipe_reg west face
        for idx, ln in enumerate(left_nodes):
            y_conn = round(ln.y + ln.height / 2.0, 1)
            y_conn = max(p_node.y + 8.0, min(p_node.y + p_node.height - 8.0, y_conn))
            # Find strongest matching bundle label to next stage
            lbl = ""
            for rn in right_nodes:
                rec = pair_map.get((ln.id, rn.id)) or pair_map.get((rn.id, ln.id))
                if rec:
                    lbl = _short_edge_label(rec["labels"], rec["width_fwd"] + rec["width_bwd"])
                    break
            e_seq += 1
            laid_edges.append(
                _make_straight_edge(
                    f"e_sl_{e_seq}", ln.id, p_node.id,
                    [Point(round(ln.x + ln.width, 1), y_conn), Point(p_node.x, y_conn)],
                    label=lbl, placed_labels=placed_labels, laid_nodes=laid_nodes,
                )
            )
        # pipe_reg east face -> right stage nodes
        for idx, rn in enumerate(right_nodes):
            y_conn = round(rn.y + rn.height / 2.0, 1)
            y_conn = max(p_node.y + 8.0, min(p_node.y + p_node.height - 8.0, y_conn))
            e_seq += 1
            laid_edges.append(
                _make_straight_edge(
                    f"e_sr_{e_seq}", p_node.id, rn.id,
                    [Point(round(p_node.x + p_node.width, 1), y_conn), Point(rn.x, y_conn)],
                    label="", placed_labels=placed_labels, laid_nodes=laid_nodes,
                )
            )

    # Clean vertical drop arrows from top Cache Subsystem band down to Frontend & Execute
    if cache_laid:
        cache_bottom = stage_bands[0]["y"] + stage_bands[0]["height"]
        for target_stage in (0, 3):
            if stage_top_nodes.get(target_stage):
                tn = stage_top_nodes[target_stage][0]
                vx = round(tn.x + tn.width / 2.0, 1)
                e_seq += 1
                laid_edges.append(
                    _make_straight_edge(
                        f"e_cache_{e_seq}", cache_laid[0].id, tn.id,
                        [Point(vx, round(cache_bottom, 1)), Point(vx, tn.y)],
                        label="I$" if target_stage == 0 else "D$",
                        bidirectional=True,
                        color="#0369a1",
                        placed_labels=placed_labels,
                        laid_nodes=laid_nodes,
                    )
                )

    total_w = round(margin_x * 2 + total_content_w, 1)
    total_h = round(swim_top_y + lane_h + 44.0, 1)
    all_clks = sorted({c for n in arch_nodes for c in _node_clks(n)})
    return LayoutResult(
        module=ir.module,
        width=max(560.0, total_w),
        height=max(280.0, total_h),
        nodes=laid_nodes,
        edges=laid_edges,
        globals_summary=[g.to_dict() for g in ir.globals],
        all_clk_domains=all_clks,
        page_mode=config.layout.page,
        direction="RIGHT",
        stage_bands=stage_bands,
        template="cpu_swimlane",
    )


# ---------------------------------------------------------------------------
# 2. CPU Vertical Banded Template (matches refs/boom_architecture.png)
# ---------------------------------------------------------------------------

_BOOM_L2_RE = re.compile(r"(l2|llc|cache|last_level|main_mem|dram)", re.IGNORECASE)
_BOOM_FE_RE = re.compile(r"(^if_|fetch|prefetch|icache|btb|bht|ras|decod|comp_dec|frontend|^id_)", re.IGNORECASE)
_BOOM_LSU_RE = re.compile(r"(lsu|load|store|dcache|pmp|dmem|mshr|agu)", re.IGNORECASE)


def run_cpu_banded_layout(
    ir: ModuleIR,
    config: Rtl2ArchConfig,
    all_irs: dict[str, ModuleIR] | None = None,
    eff_embed: int = 1,
) -> LayoutResult:
    """BOOM-style layout: FrontEnd -> Execute -> Load/Store Unit stacked vertically + side Cache/L2 band."""
    arch_nodes = [
        n for n in ir.nodes if n.kind != "io" and n.kind != "glue" and not _is_debug_node(n)
    ]
    if not arch_nodes:
        arch_nodes = [n for n in ir.nodes if n.kind != "io"]

    fe_nodes: list[IRNode] = []
    ex_nodes: list[IRNode] = []
    lsu_nodes: list[IRNode] = []
    side_nodes: list[IRNode] = []

    for n in arch_nodes:
        sig = f"{n.id} {n.definition}"
        if _BOOM_L2_RE.search(sig):
            side_nodes.append(n)
        elif _BOOM_FE_RE.search(sig):
            fe_nodes.append(n)
        elif _BOOM_LSU_RE.search(sig):
            lsu_nodes.append(n)
        else:
            ex_nodes.append(n)

    # Order Execute nodes cleanly: issue/rename first, then ex/alu/csr, then commit/ctrl
    def _ex_order(n: IRNode) -> int:
        s = f"{n.id} {n.definition}".lower()
        if any(k in s for k in ("issue", "rename", "rob", "sched")):
            return 0
        if any(k in s for k in ("ex_", "alu", "fpu", "mul")):
            return 1
        return 2

    ex_nodes.sort(key=_ex_order)

    margin_x = 28.0
    top_y = 42.0
    gap_x = 18.0
    band_gap = 34.0
    node_w = 184.0

    laid_nodes: dict[str, LaidOutNode] = {}
    stage_bands: list[dict[str, Any]] = []
    band_specs = [
        (0, "FrontEnd", "#fefce8", fe_nodes),
        (1, "Execute", "#ecfdf5", ex_nodes),
        (2, "Load/Store Unit", "#f5f3ff", lsu_nodes),
    ]

    # Pre-measure every band row using true node/container widths so nothing overflows its band
    band_rows_measured: list[tuple[int, str, str, list[list[tuple[IRNode, float, float]]]]] = []
    max_measured_row_w = 0.0
    for b_idx, b_name, b_color, grp in band_specs:
        if not grp:
            continue
        rows = [grp[i : i + 3] for i in range(0, len(grp), 3)]
        m_rows: list[list[tuple[IRNode, float, float]]] = []
        for row in rows:
            m_row: list[tuple[IRNode, float, float]] = []
            for n in row:
                mw, mh = _measure_container_or_leaf(
                    n, target_w=node_w, config=config, all_irs=all_irs,
                    eff_embed=eff_embed, child_cols=2,
                )
                m_row.append((n, mw, mh))
            row_w = sum(mw for _, mw, _ in m_row) + max(0, len(m_row) - 1) * gap_x
            max_measured_row_w = max(max_measured_row_w, row_w)
            m_rows.append(m_row)
        band_rows_measured.append((b_idx, b_name, b_color, m_rows))

    main_w = round(max(520.0, max_measured_row_w + 36.0), 1)

    cur_y = top_y
    band_boxes: list[tuple[int, float, float, float, float, list[LaidOutNode]]] = []
    for b_idx, b_name, b_color, m_rows in band_rows_measured:
        ny = cur_y + 34.0
        placed_band: list[LaidOutNode] = []
        for m_row in m_rows:
            row_w = sum(mw for _, mw, _ in m_row) + max(0, len(m_row) - 1) * gap_x
            nx = margin_x + (main_w - row_w) / 2.0
            row_h = 46.0
            for n, mw, _ in m_row:
                ln, nh = _place_container_or_leaf(
                    n, nx, ny, target_w=mw, config=config, all_irs=all_irs,
                    eff_embed=eff_embed, child_cols=2, laid_nodes=laid_nodes,
                )
                placed_band.append(ln)
                row_h = max(row_h, nh)
                nx += ln.width + gap_x
            ny += row_h + 14.0
        bh = ny - cur_y + 6.0
        stage_bands.append(
            {
                "stage": b_idx,
                "label": b_name,
                "color": b_color,
                "x": round(margin_x, 1),
                "y": round(cur_y, 1),
                "width": round(main_w, 1),
                "height": round(bh, 1),
            }
        )
        band_boxes.append((b_idx, margin_x, cur_y, main_w, bh, placed_band))
        cur_y += bh + band_gap

    total_w = margin_x * 2 + main_w
    side_laid: list[LaidOutNode] = []
    if side_nodes:
        sx = margin_x + main_w + 34.0
        side_dims = [
            _measure_container_or_leaf(
                sn, target_w=172.0, config=config, all_irs=all_irs,
                eff_embed=eff_embed, child_cols=1,
            )
            for sn in side_nodes
        ]
        side_inner_w = max(w for w, _ in side_dims)
        sw = round(max(200.0, side_inner_w + 28.0), 1)
        side_content_h = sum(h for _, h in side_dims) + max(0, len(side_dims) - 1) * 16.0
        sh = max(160.0, cur_y - top_y - band_gap, side_content_h + 52.0)
        stage_bands.append(
            {
                "stage": 99,
                "label": "L2 / Memory",
                "color": "#ecfeff",
                "x": round(sx, 1),
                "y": round(top_y, 1),
                "width": round(sw, 1),
                "height": round(sh, 1),
            }
        )
        sy = top_y + max(36.0, (sh - side_content_h) / 2.0)
        for sn in side_nodes:
            ln, nh = _place_container_or_leaf(
                sn, sx + 14.0, sy, target_w=sw - 28.0, config=config, all_irs=all_irs,
                eff_embed=eff_embed, child_cols=1, laid_nodes=laid_nodes,
            )
            side_laid.append(ln)
            sy += nh + 16.0
        total_w = sx + sw + margin_x

    # Clean vertical datapath arrows between consecutive bands + horizontal arrows to side Cache/L2
    laid_edges: list[LaidOutEdge] = []
    placed_labels: list[LaidOutLabel] = []
    e_seq = 0
    for b_top, b_bot in zip(band_boxes, band_boxes[1:], strict=False):
        _, bx, by, bw, bh, top_nodes = b_top
        _, _, by2, _, _, bot_nodes = b_bot
        # 2 clean evenly-spaced datapath arrows between bands
        for frac in (0.35, 0.65):
            ax = round(bx + bw * frac, 1)
            e_seq += 1
            laid_edges.append(
                _make_straight_edge(
                    f"e_band_{e_seq}", top_nodes[0].id, bot_nodes[0].id,
                    [Point(ax, round(by + bh, 1)), Point(ax, round(by2, 1))],
                    label="µOP" if b_top[0] == 0 and frac < 0.5 else "",
                    color="#334155",
                    placed_labels=placed_labels,
                    laid_nodes=laid_nodes,
                )
            )

    if side_laid and band_boxes:
        side_x = margin_x + main_w + 34.0
        for b_idx, bx, by, bw, bh, b_nodes in (band_boxes[0], band_boxes[-1]):
            ay = round(by + bh / 2.0, 1)
            e_seq += 1
            laid_edges.append(
                _make_straight_edge(
                    f"e_l2_{e_seq}", b_nodes[0].id, side_laid[0].id,
                    [Point(round(bx + bw, 1), ay), Point(round(side_x, 1), ay)],
                    label="I$" if b_idx == 0 else "D$",
                    bidirectional=True,
                    color="#0369a1",
                    placed_labels=placed_labels,
                    laid_nodes=laid_nodes,
                )
            )

    total_h = round(max(cur_y + 24.0, 280.0), 1)
    all_clks = sorted({c for n in arch_nodes for c in _node_clks(n)})
    return LayoutResult(
        module=ir.module,
        width=round(total_w, 1),
        height=total_h,
        nodes=laid_nodes,
        edges=laid_edges,
        globals_summary=[g.to_dict() for g in ir.globals],
        all_clk_domains=all_clks,
        page_mode=config.layout.page,
        direction="DOWN",
        stage_bands=stage_bands,
        template="cpu_banded",
    )


# ---------------------------------------------------------------------------
# 3. SoC Architecture Template (matches refs/carfield.svg Multi-Domain Island SoC)
# ---------------------------------------------------------------------------

_BUS_RE = re.compile(
    r"(xbar|crossbar|interconnect|axi_?bus|apb_?bus|ahb_?bus|regbus|demux|tcdm|matrix|bus_)",
    re.IGNORECASE,
)

# Carfield-style domain islands: top row (row=0) above System Bus, bottom row (row=1) below System Bus
_SOC_DOMAINS: list[tuple[str, int, str, re.Pattern[str]]] = [
    (
        "Host Domain",
        0,
        "#eff6ff",
        re.compile(
            r"(host|cheshire|cva6|cpu|core|rv64|rv32|dma|idma|jtag|debug|bootrom|clint|plic|soc_domain|pulp_soc|fabric_ctrl|fc_subsystem)",
            re.IGNORECASE,
        ),
    ),
    (
        "Secure Domain",
        0,
        "#fef2f2",
        re.compile(r"(sec|opentitan|aes|sha|hmac|kmac|otbn|rng|crypto|otp|keymgr|alert|lc_ctrl|ibex_sec)", re.IGNORECASE),
    ),
    (
        "Safe / Control Domain",
        0,
        "#fefce8",
        re.compile(r"(safe|lockstep|wdt|watchdog|aon|pwrmgr|clkmgr|rstmgr|can|eth|timer|pmu|ctrl)", re.IGNORECASE),
    ),
    (
        "Accelerator Domain",
        1,
        "#ecfdf5",
        re.compile(r"(accel|cluster|snitch|spatz|fpu|vector|tensor|dsp|ipu|pmca|hmr|npu|gpu)", re.IGNORECASE),
    ),
    (
        "Memory / SPM Domain",
        1,
        "#f0f9ff",
        re.compile(
            r"(sram|spm|dram|hyperram|llc|(?<![a-z])mem|(?<![a-z])ram(?![a-z])|(?<![a-z])rom(?![a-z])|flash|ddr|cache)",
            re.IGNORECASE,
        ),
    ),
    (
        "Peripherals / I/O Domain",
        1,
        "#f8fafc",
        re.compile(r"(uart|spi|qspi|i2c|gpio|usb|pwm|periph|apb|io|pad|slink|vga|mailbox)", re.IGNORECASE),
    ),
]


def run_soc_layout(
    ir: ModuleIR,
    config: Rtl2ArchConfig,
    all_irs: dict[str, ModuleIR] | None = None,
    eff_embed: int = 1,
) -> LayoutResult:
    """Carfield-style Multi-Domain Island SoC layout around a full-width central System Bus."""
    arch_nodes = [
        n for n in ir.nodes if n.kind != "io" and n.kind != "glue" and not _is_debug_node(n)
    ]
    if not arch_nodes:
        arch_nodes = [n for n in ir.nodes if n.kind != "io"]

    buses: list[IRNode] = []
    domain_buckets: dict[str, list[IRNode]] = defaultdict(list)
    for n in arch_nodes:
        sig = f"{n.id} {n.definition}"
        if _BUS_RE.search(sig):
            buses.append(n)
            continue
        matched = False
        for d_name, _, _, pat in _SOC_DOMAINS:
            if pat.search(sig):
                domain_buckets[d_name].append(n)
                matched = True
                break
        if not matched:
            domain_buckets["Peripherals / I/O Domain"].append(n)

    top_domains = [(d, c, domain_buckets[d]) for d, r, c, _ in _SOC_DOMAINS if r == 0 and domain_buckets[d]]
    bot_domains = [(d, c, domain_buckets[d]) for d, r, c, _ in _SOC_DOMAINS if r == 1 and domain_buckets[d]]

    # Balance rows if all non-bus nodes landed on one side
    if not top_domains and len(bot_domains) > 1:
        top_domains, bot_domains = [bot_domains[0]], bot_domains[1:]
    elif not bot_domains and len(top_domains) > 1:
        bot_domains, top_domains = [top_domains[-1]], top_domains[:-1]

    margin_x = 28.0
    top_y = 42.0
    domain_gap_x = 22.0
    bus_gap_y = 36.0
    base_cell_w = 136.0
    cell_gap_x = 12.0
    cell_gap_y = 12.0
    pad_in = 14.0

    def _measure_domain(
        d_name: str, grp: list[IRNode]
    ) -> tuple[float, float, int, float, list[float], list[int]]:
        cols = 2 if len(grp) >= 2 else 1
        if len(grp) >= 7:
            cols = 3
        c_cols_list: list[int] = []
        node_dims: list[tuple[float, float]] = []
        for n in grp:
            kids = _get_embedded_children(n, all_irs, eff_embed)
            c_cols = 2 if (len(kids) >= 2 and cols == 1) or len(kids) >= 3 else 1
            c_cols_list.append(c_cols)
            node_dims.append(
                _measure_container_or_leaf(
                    n, target_w=base_cell_w, config=config, all_irs=all_irs,
                    eff_embed=eff_embed, child_cols=c_cols,
                )
            )
        cell_w = max(base_cell_w, max((w for w, _ in node_dims), default=base_cell_w))
        # Re-measure heights at final uniform cell_w
        rows_count = (len(grp) + cols - 1) // cols
        row_heights: list[float] = []
        for r in range(rows_count):
            rh = 46.0
            for c in range(cols):
                idx = r * cols + c
                if idx < len(grp):
                    _, nh = _measure_container_or_leaf(
                        grp[idx], target_w=cell_w, config=config, all_irs=all_irs,
                        eff_embed=eff_embed, child_cols=c_cols_list[idx],
                    )
                    rh = max(rh, nh)
            row_heights.append(rh)
        lbl_min_w = _estimate_text_w(d_name, char_w=6.6) + 12.0
        w = max(lbl_min_w, cols * cell_w + (cols - 1) * cell_gap_x + 2 * pad_in)
        if cols == 1:
            cell_w = max(cell_w, w - 2 * pad_in)
        h = 34.0 + sum(row_heights) + max(0, len(row_heights) - 1) * cell_gap_y + 14.0
        return round(w, 1), round(h, 1), cols, round(cell_w, 1), row_heights, c_cols_list

    top_dims = [_measure_domain(d, grp) for d, _, grp in top_domains]
    bot_dims = [_measure_domain(d, grp) for d, _, grp in bot_domains]
    top_row_w = sum(x[0] for x in top_dims) + max(0, len(top_dims) - 1) * domain_gap_x
    bot_row_w = sum(x[0] for x in bot_dims) + max(0, len(bot_dims) - 1) * domain_gap_x
    main_w = round(max(440.0, top_row_w, bot_row_w), 1)

    laid_nodes: dict[str, LaidOutNode] = {}
    stage_bands: list[dict[str, Any]] = []
    top_anchors: list[tuple[str, str, float, float]] = []  # (node_id, label, cx, bottom_y)
    bot_anchors: list[tuple[str, str, float, float]] = []  # (node_id, label, cx, top_y)

    # 1. Top Row of Domain Islands (Host, Secure, Safe/Control)
    cur_y = top_y
    if top_domains:
        top_max_h = max(x[1] for x in top_dims)
        top_min_h = min(x[1] for x in top_dims)
        equalize_top = (top_max_h / max(top_min_h, 1.0)) <= 1.65
        dx = margin_x + (main_w - top_row_w) / 2.0
        for idx, ((d_name, d_color, grp), (dw, dh, cols, cell_w, row_heights, c_cols_list)) in enumerate(
            zip(top_domains, top_dims, strict=False)
        ):
            band_h = top_max_h if equalize_top else dh
            # Bottom-align shorter domains to the System Bus so trunk arrows have uniform length
            band_y = cur_y + (top_max_h - band_h)
            ny = band_y + 32.0
            first_node_id = ""
            row_y = ny
            for r, rh in enumerate(row_heights):
                for c in range(cols):
                    i = r * cols + c
                    if i >= len(grp):
                        break
                    nx = dx + pad_in + c * (cell_w + cell_gap_x)
                    ln, _ = _place_container_or_leaf(
                        grp[i], nx, row_y, target_w=cell_w, config=config, all_irs=all_irs,
                        eff_embed=eff_embed, child_cols=c_cols_list[i], laid_nodes=laid_nodes,
                    )
                    if not first_node_id:
                        first_node_id = ln.id
                row_y += rh + cell_gap_y
            stage_bands.append(
                {
                    "stage": idx,
                    "label": d_name,
                    "color": d_color,
                    "x": round(dx, 1),
                    "y": round(band_y, 1),
                    "width": round(dw, 1),
                    "height": round(band_h, 1),
                }
            )
            top_anchors.append((first_node_id, d_name, round(dx + dw / 2.0, 1), round(band_y + band_h, 1)))
            dx += dw + domain_gap_x
        cur_y += top_max_h + bus_gap_y

    # 2. Central Full-Width System Bus (64-bit AXI4 Matrix / Crossbar)
    bus_h = 46.0
    bus_y = cur_y
    bus_targets: list[LaidOutNode] = []
    if buses:
        per_w = (main_w - (len(buses) - 1) * domain_gap_x) / len(buses)
        bx = margin_x
        for bn in buses:
            b_node = _make_node(bn, bx, bus_y, per_w, bus_h, shape="bus")
            laid_nodes[b_node.id] = b_node
            bus_targets.append(b_node)
            bx += per_w + domain_gap_x
    else:
        b_node = LaidOutNode(
            id="__sys_bus",
            definition="64-bit AXI4 Matrix / Crossbar",
            kind="instance",
            params={},
            array=None,
            domains_clk=[],
            domains_rst=[],
            drill_down=None,
            x=round(margin_x, 1),
            y=round(bus_y, 1),
            width=round(main_w, 1),
            height=bus_h,
            rel_x=round(margin_x, 1),
            rel_y=round(bus_y, 1),
            display_name="System Bus (AXI4 Matrix)",
            shape="bus",
        )
        laid_nodes[b_node.id] = b_node
        bus_targets.append(b_node)
    cur_y += bus_h + bus_gap_y

    # 3. Bottom Row of Domain Islands (Accelerator, Memory/SPM, Peripherals/IO)
    if bot_domains:
        bot_max_h = max(x[1] for x in bot_dims)
        bot_min_h = min(x[1] for x in bot_dims)
        equalize_bot = (bot_max_h / max(bot_min_h, 1.0)) <= 1.65
        dx = margin_x + (main_w - bot_row_w) / 2.0
        base_stage = len(stage_bands)
        for idx, ((d_name, d_color, grp), (dw, dh, cols, cell_w, row_heights, c_cols_list)) in enumerate(
            zip(bot_domains, bot_dims, strict=False)
        ):
            band_h = bot_max_h if equalize_bot else dh
            ny = cur_y + 32.0
            first_node_id = ""
            row_y = ny
            for r, rh in enumerate(row_heights):
                for c in range(cols):
                    i = r * cols + c
                    if i >= len(grp):
                        break
                    nx = dx + pad_in + c * (cell_w + cell_gap_x)
                    ln, _ = _place_container_or_leaf(
                        grp[i], nx, row_y, target_w=cell_w, config=config, all_irs=all_irs,
                        eff_embed=eff_embed, child_cols=c_cols_list[i], laid_nodes=laid_nodes,
                    )
                    if not first_node_id:
                        first_node_id = ln.id
                row_y += rh + cell_gap_y
            stage_bands.append(
                {
                    "stage": base_stage + idx,
                    "label": d_name,
                    "color": d_color,
                    "x": round(dx, 1),
                    "y": round(cur_y, 1),
                    "width": round(dw, 1),
                    "height": round(band_h, 1),
                }
            )
            bot_anchors.append((first_node_id, d_name, round(dx + dw / 2.0, 1), round(cur_y, 1)))
            dx += dw + domain_gap_x
        cur_y += bot_max_h + 24.0

    # 4. Clean vertical trunk connections: 1 bus trunk per Domain Island -> central System Bus
    laid_edges: list[LaidOutEdge] = []
    placed_labels: list[LaidOutLabel] = []
    primary_bus = bus_targets[0]
    e_seq = 0
    for nid, d_name, cx, by in top_anchors:
        e_seq += 1
        bus_lbl = "TLUL/AXI" if "Secure" in d_name else ("OBI/AXI" if "Safe" in d_name else "AXI4")
        laid_edges.append(
            _make_straight_edge(
                f"e_dom_t_{e_seq}", nid, primary_bus.id,
                [Point(cx, by), Point(cx, round(bus_y, 1))],
                label=bus_lbl, bidirectional=True, color="#1d4ed8",
                placed_labels=placed_labels, laid_nodes=laid_nodes,
            )
        )
    for nid, d_name, cx, ty in bot_anchors:
        e_seq += 1
        bus_lbl = "APB/Regbus" if "Peripheral" in d_name else ("AXI4" if "Memory" in d_name else "AXI/TCDM")
        col = "#475569" if "Peripheral" in d_name else "#1d4ed8"
        laid_edges.append(
            _make_straight_edge(
                f"e_dom_b_{e_seq}", primary_bus.id, nid,
                [Point(cx, round(bus_y + bus_h, 1)), Point(cx, ty)],
                label=bus_lbl, bidirectional=True, color=col,
                placed_labels=placed_labels, laid_nodes=laid_nodes,
            )
        )

    total_w = round(margin_x * 2 + main_w, 1)
    total_h = round(max(cur_y + 24.0, 280.0), 1)
    all_clks = sorted({c for n in arch_nodes for c in _node_clks(n)})
    return LayoutResult(
        module=ir.module,
        width=total_w,
        height=total_h,
        nodes=laid_nodes,
        edges=laid_edges,
        globals_summary=[g.to_dict() for g in ir.globals],
        all_clk_domains=all_clks,
        page_mode=config.layout.page,
        direction="DOWN",
        stage_bands=stage_bands,
        template="soc",
    )


# ---------------------------------------------------------------------------
# 4. CPU Microarchitecture Template (matches refs/if_stage.svg & de_ex_stage.svg)
# ---------------------------------------------------------------------------

_PIPE_REG_RE = re.compile(r"(pipe|idex|ifid|exwb|skid|flop|reg_q|latch)", re.IGNORECASE)
_MUX_RE = re.compile(r"(mux|arb|sel)", re.IGNORECASE)


def _microarch_shape(node: IRNode, config: Rtl2ArchConfig) -> str:
    sig = f"{node.id} {node.definition}"
    if _PIPE_REG_RE.search(sig):
        return "pipe_reg"
    if node.kind == "glue":
        return "default"
    if _MUX_RE.search(sig):
        return "mux"
    return _infer_node_shape(node, config)


def run_microarch_layout(
    ir: ModuleIR,
    config: Rtl2ArchConfig,
    all_irs: dict[str, ModuleIR] | None = None,
    eff_embed: int = 0,
) -> LayoutResult:
    """Ibex if_stage/de_ex_stage style: stage frame + boundary I/O bars + MUX trapezoids + right pipe_reg."""
    del all_irs, eff_embed
    real_nodes = [
        n for n in ir.nodes if n.kind not in ("io", "glue") and not _is_debug_node(n)
    ]
    glue_nodes = [n for n in ir.nodes if n.kind == "glue" and not _is_debug_node(n)]
    io_nodes = [n for n in ir.nodes if n.kind == "io"]

    # If real submodules exist, keep only glue nodes that actually bridge >=2 internal blocks
    # (prevents orphan/floating glue fragments with missing inputs from cluttering the diagram).
    if real_nodes:
        real_ids = {n.id for n in real_nodes}
        all_internal_ids = real_ids | {n.id for n in glue_nodes}
        full_pairs = _collect_pair_edges(ir, all_internal_ids, config)
        kept_glue: list[IRNode] = []
        for gn in glue_nodes:
            in_cnt = sum(1 for (_, dst) in full_pairs if dst == gn.id)
            out_cnt = sum(1 for (src, _) in full_pairs if src == gn.id)
            if in_cnt > 0 and out_cnt > 0:
                kept_glue.append(gn)
        internal_nodes = real_nodes + kept_glue
    else:
        internal_nodes = glue_nodes if glue_nodes else list(ir.nodes)

    shapes = {n.id: _microarch_shape(n, config) for n in internal_nodes}
    pair_map = _collect_pair_edges(ir, {n.id for n in internal_nodes}, config)

    # Run ELK Layered ONLY on internal blocks (zero bulky io_in/io_out boxes!)
    node_ports: dict[str, list[dict[str, Any]]] = defaultdict(list)
    port_counts: dict[tuple[str, str], int] = defaultdict(int)
    elk_edges: list[dict[str, Any]] = []
    edge_meta: dict[str, dict[str, Any]] = {}
    for idx, rec in enumerate(pair_map.values()):
        eid = f"e_{idx}"
        sp = f"{rec['src']}__out_{eid}"
        dp = f"{rec['dst']}__in_{eid}"
        node_ports[rec["src"]].append({"id": sp, "layoutOptions": {"elk.port.side": "EAST"}})
        node_ports[rec["dst"]].append({"id": dp, "layoutOptions": {"elk.port.side": "WEST"}})
        port_counts[(rec["src"], "EAST")] += 1
        port_counts[(rec["dst"], "WEST")] += 1
        elk_edges.append({"id": eid, "sources": [sp], "targets": [dp]})
        edge_meta[eid] = rec

    elk_children: list[dict[str, Any]] = []
    for n in internal_nodes:
        sh = shapes[n.id]
        nw, nh = _compute_leaf_size(n, sh)
        max_p = max(port_counts.get((n.id, "EAST"), 0), port_counts.get((n.id, "WEST"), 0), 1)
        nh = max(nh, max_p * 14.0 + 18.0)
        elk_children.append(
            {
                "id": n.id,
                "width": round(nw, 1),
                "height": round(nh, 1),
                "ports": node_ports.get(n.id, []),
                "layoutOptions": {"elk.portConstraints": "FIXED_SIDE"},
            }
        )

    elk_graph = {
        "id": "root",
        "layoutOptions": {
            "elk.algorithm": "layered",
            "elk.direction": "RIGHT",
            "elk.edgeRouting": "ORTHOGONAL",
            "elk.layered.crossingMinimization.strategy": "LAYER_SWEEP",
            "elk.layered.nodePlacement.strategy": "BRANDES_KOEPF",
            "elk.layered.mergeEdges": "false",
            "elk.spacing.nodeNode": "30",
            "elk.spacing.portPort": "12",
            "elk.spacing.edgeNode": "18",
            "elk.spacing.edgeEdge": "14",
            "elk.layered.spacing.nodeNodeBetweenLayers": "64",
            "elk.padding": "[top=54,left=110,bottom=52,right=128]",
        },
        "children": elk_children,
        "edges": elk_edges,
    }

    node_bin = _find_node_binary()
    env = dict(os.environ)
    repo_nm = Path(__file__).resolve().parent.parent.parent / "node_modules"
    if repo_nm.exists():
        existing_np = env.get("NODE_PATH", "")
        env["NODE_PATH"] = f"{repo_nm}{os.pathsep}{existing_np}" if existing_np else str(repo_nm)

    proc = subprocess.run(
        [node_bin, str(_ELK_SCRIPT)],
        input=json.dumps(elk_graph),
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ELK microarch layout failed: {proc.stderr}")
    laid = json.loads(proc.stdout)

    node_map = {n.id: n for n in internal_nodes}
    laid_nodes: dict[str, LaidOutNode] = {}
    for ch in laid.get("children", []):
        nid = ch["id"]
        laid_nodes[nid] = _make_node(
            node_map[nid],
            float(ch.get("x", 0.0)),
            float(ch.get("y", 0.0)),
            float(ch.get("width", 120.0)),
            float(ch.get("height", 48.0)),
            shape=shapes[nid],
        )

    laid_edges: list[LaidOutEdge] = []
    all_pts: list[list[Point]] = []
    for e_elk in laid.get("edges", []):
        eid = e_elk["id"]
        rec = edge_meta.get(eid)
        if rec is None:
            continue
        pts: list[Point] = []
        for sec in e_elk.get("sections", []):
            if sec.get("startPoint"):
                pts.append(Point(round(float(sec["startPoint"]["x"]), 1), round(float(sec["startPoint"]["y"]), 1)))
            for bp in sec.get("bendPoints", []):
                pts.append(Point(round(float(bp["x"]), 1), round(float(bp["y"]), 1)))
            if sec.get("endPoint"):
                pts.append(Point(round(float(sec["endPoint"]["x"]), 1), round(float(sec["endPoint"]["y"]), 1)))
        if len(pts) < 2:
            continue
        all_pts.append(pts)
        lbl = _short_edge_label(rec["labels"], rec["width_fwd"] + rec["width_bwd"])
        laid_edges.append(
            LaidOutEdge(
                id=eid,
                bundle_id=rec["bundle_id"],
                src_node=rec["src"],
                dst_node=rec["dst"],
                src_port_id=f"{rec['src']}_{eid}",
                dst_port_id=f"{rec['dst']}_{eid}",
                source_kind=rec["source_kind"],
                label_text=lbl,
                width_fwd=rec["width_fwd"],
                width_bwd=rec["width_bwd"],
                bidirectional=rec["bidirectional"],
                color=rec["color"],
                cdc=rec["cdc"],
                rdc=rec["rdc"],
                points=pts,
                bend_points=pts[1:-1],
                label=None,
            )
        )

    placed_labels: list[LaidOutLabel] = []
    all_segs = [list(zip(p, p[1:], strict=False)) for p in all_pts]
    for idx, edge in enumerate(laid_edges):
        if not edge.label_text:
            continue
        other_segs = [s for j, segs in enumerate(all_segs) if j != idx for s in segs]
        cand = _place_label_on_edge(edge.points, edge.label_text, laid_nodes, placed_labels, other_segments=other_segs)
        if cand is not None:
            edge.label = cand
            placed_labels.append(cand)

    total_w = max(480.0, float(laid.get("width", 560.0)))
    total_h = max(260.0, float(laid.get("height", 300.0)) + 28.0)

    # Stage frame + clean left/right external interface bars (like refs/if_stage.svg)
    frame_x = 84.0
    frame_y = 28.0
    frame_w = round(total_w - 178.0, 1)
    frame_h = round(total_h - 68.0, 1)
    core_frame = (frame_x, frame_y, frame_w, frame_h)

    # Add right-edge stage pipeline register if none exists in internal nodes
    if not any(n.shape == "pipe_reg" for n in laid_nodes.values()):
        pr_x = round(frame_x + frame_w - 11.0, 1)
        pr_y = round(frame_y + 28.0, 1)
        pr_h = round(max(64.0, frame_h - 46.0), 1)
        laid_nodes["__stage_pipe"] = LaidOutNode(
            id="__stage_pipe",
            definition="",
            kind="instance",
            params={},
            array=None,
            domains_clk=[],
            domains_rst=[],
            drill_down=None,
            x=pr_x,
            y=pr_y,
            width=22.0,
            height=pr_h,
            rel_x=pr_x,
            rel_y=pr_y,
            display_name="STAGE | NEXT",
            shape="pipe_reg",
        )

    # Compact left/right boundary interface bars for external I/O (instead of bulky io_in/io_out boxes)
    interface_bars: list[InterfaceBar] = []
    if io_nodes or ir.bundles:
        io_ids = {n.id for n in io_nodes}
        in_targets: list[LaidOutNode] = []
        out_sources: list[LaidOutNode] = []
        for b in ir.bundles:
            if b.src in io_ids:
                for dst in _bundle_dsts(b):
                    if dst in laid_nodes and laid_nodes[dst] not in in_targets:
                        in_targets.append(laid_nodes[dst])
            if b.src in laid_nodes:
                if any(dst in io_ids for dst in _bundle_dsts(b)):
                    if laid_nodes[b.src] not in out_sources:
                        out_sources.append(laid_nodes[b.src])

        left_conns: list[tuple[float, float, float, float, str, str]] = []
        if in_targets:
            for tn in sorted(in_targets, key=lambda n: n.y):
                cy = round(tn.y + tn.height / 2.0, 1)
                left_conns.append((46.0, cy, round(frame_x, 1), cy, "in", "in"))
        else:
            cy = round(frame_y + frame_h * 0.5, 1)
            left_conns.append((46.0, cy, round(frame_x, 1), cy, "in", "in"))

        right_conns: list[tuple[float, float, float, float, str, str]] = []
        if out_sources:
            for sn in sorted(out_sources, key=lambda n: n.y):
                cy = round(sn.y + sn.height / 2.0, 1)
                right_conns.append((round(frame_x + frame_w + 11.0, 1), cy, round(total_w - 46.0, 1), cy, "out", "out"))
        else:
            cy = round(frame_y + frame_h * 0.5, 1)
            right_conns.append((round(frame_x + frame_w + 11.0, 1), cy, round(total_w - 46.0, 1), cy, "out", "out"))

        left_bar = InterfaceBar(
            side="left",
            label="Stage Inputs",
            x=18.0,
            y=round(frame_y + 20.0, 1),
            width=28.0,
            height=round(max(80.0, frame_h - 40.0), 1),
            connections=left_conns,
        )
        right_bar = InterfaceBar(
            side="right",
            label="Stage Outputs",
            x=round(total_w - 46.0, 1),
            y=round(frame_y + 20.0, 1),
            width=28.0,
            height=round(max(80.0, frame_h - 40.0), 1),
            connections=right_conns,
        )
        interface_bars = [left_bar, right_bar]

    all_clks = sorted({c for n in internal_nodes for c in _node_clks(n)})
    return LayoutResult(
        module=ir.module,
        width=round(total_w, 1),
        height=round(total_h, 1),
        nodes=laid_nodes,
        edges=laid_edges,
        globals_summary=[g.to_dict() for g in ir.globals],
        all_clk_domains=all_clks,
        page_mode=config.layout.page,
        direction="RIGHT",
        stage_bands=[],
        core_frame=core_frame,
        interface_bars=interface_bars,
        template="microarch",
    )
