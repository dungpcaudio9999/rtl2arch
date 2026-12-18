"""ELK layout runner: converts ModuleIR (plus optional embedded submodules) to coordinates."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rtl2arch.config import Rtl2ArchConfig
from rtl2arch.ir.model import IRBundle, IRNode, ModuleIR

_ELK_SCRIPT = Path(__file__).resolve().parent / "elk_layout.mjs"


@dataclass
class Point:
    """2D coordinate."""

    x: float
    y: float


@dataclass
class LaidOutPort:
    """Positioned port on a node."""

    id: str
    name: str
    side: str  # "WEST" | "EAST"
    x: float  # absolute x on canvas
    y: float  # absolute y on canvas
    width: float
    height: float
    rel_x: float  # relative to parent node [0..1]
    rel_y: float  # relative to parent node [0..1]


@dataclass
class LaidOutNode:
    """Positioned node with exact bounding box (supports 1+ levels of nesting)."""

    id: str
    definition: str
    kind: str
    params: dict[str, Any]
    array: dict[str, Any] | None
    domains_clk: list[str]
    domains_rst: list[str]
    drill_down: str | None
    x: float  # absolute canvas x
    y: float  # absolute canvas y
    width: float
    height: float
    rel_x: float = 0.0  # relative to parent_id (equals x if parent_id is None)
    rel_y: float = 0.0  # relative to parent_id (equals y if parent_id is None)
    parent_id: str | None = None
    is_container: bool = False
    display_name: str = ""
    shape: str = "default"  # stage | alu | mux | memory | control | io | blackbox | default
    ports: list[LaidOutPort] = field(default_factory=list)


@dataclass
class LaidOutLabel:
    """Positioned edge label (absolute canvas coordinates)."""

    text: str
    x: float
    y: float
    width: float
    height: float


@dataclass
class LaidOutEdge:
    """Positioned orthogonal edge segment for one (bundle, src, dst) connection."""

    id: str
    bundle_id: str
    src_node: str
    dst_node: str
    src_port_id: str
    dst_port_id: str
    source_kind: str
    label_text: str
    width_fwd: int
    width_bwd: int
    bidirectional: bool
    color: str
    cdc: bool
    rdc: bool
    container_id: str | None = None
    points: list[Point] = field(default_factory=list)
    bend_points: list[Point] = field(default_factory=list)
    junction_points: list[Point] = field(default_factory=list)
    label: LaidOutLabel | None = None


@dataclass
class IOStub:
    """Compact local external I/O arrow stub attached to the module boundary."""

    node_id: str
    direction: str  # "in" | "out" | "inout"
    label: str
    width_bits: int


@dataclass
class InterfaceBar:
    """Tall vertical external interface bar on the left or right of the core frame."""

    side: str  # "left" | "right"
    label: str
    x: float
    y: float
    width: float
    height: float
    connections: list[tuple[float, float, float, float, str, str]] = field(
        default_factory=list
    )  # (x1, y1, x2, y2, direction, label)


@dataclass
class LayoutResult:
    """Single source of truth for SVG and Draw.io backends."""

    module: str
    width: float
    height: float
    nodes: dict[str, LaidOutNode] = field(default_factory=dict)
    edges: list[LaidOutEdge] = field(default_factory=list)
    globals_summary: list[dict[str, Any]] = field(default_factory=list)
    all_clk_domains: list[str] = field(default_factory=list)
    page_mode: str = "auto"
    direction: str = "RIGHT"
    stage_bands: list[dict[str, Any]] = field(default_factory=list)
    io_stubs: list[IOStub] = field(default_factory=list)
    core_frame: tuple[float, float, float, float] | None = None
    interface_bars: list[InterfaceBar] = field(default_factory=list)
    template: str = "cpu_pipeline"


def format_bundle_label(bundle: IRBundle, compact: bool = False) -> str:
    """Format bundle label per M3 spec."""
    if compact:
        return bundle.label
    if bundle.width_bwd > 0:
        return f"{bundle.label} [fwd {bundle.width_fwd}b / bwd {bundle.width_bwd}b]"
    if bundle.width_fwd > 0:
        return f"{bundle.label} [{bundle.width_fwd}b]"
    return bundle.label


_NARROW_CHARS = frozenset("iljI.,:;!|'tfr()[]")
_WIDE_CHARS = frozenset("mwMW@%#")

_STAGE_PATTERNS: list[tuple[int, re.Pattern[str]]] = [
    (1, re.compile(r"(^|_)(if_stage|frontend|fetch|prefetch|bpred|branch_pred)($|_)", re.I)),
    (2, re.compile(r"(^|_)(id_stage|decode|dec_stage|regfile|register_file|rf)($|_)", re.I)),
    (3, re.compile(r"(^|_)(issue|issue_stage|dispatch)($|_)", re.I)),
    (4, re.compile(r"(^|_)(ex_block|ex_stage|exec|execute|alu|multdiv|muldiv|lsu|load_store|fpu)($|_)", re.I)),
    (5, re.compile(r"(^|_)(wb_stage|writeback|wb|commit|commit_stage|retire)($|_)", re.I)),
]

_TOP_ZONE_PAT = re.compile(r"(^|_)(cache_subsystem|hpdcache|icache|dcache|l1_cache|l2_cache)($|_)", re.I)
_BOT_ZONE_PAT = re.compile(r"(^|_)(controller|ctrl|csr_regfile|cs_registers|csr|pmp|debug|tracer|rvfi|probes|perf)($|_)", re.I)

_SHAPE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("alu", re.compile(r"(^|_)(alu|multdiv|muldiv|mult|div|fpu|mac|shifter|adder)($|_)", re.I)),
    ("memory", re.compile(r"(^|_)(regfile|register_file|rf|sram|ram|rom|cache|icache|dcache|fifo|afifo|buf|buffer|queue|mem)($|_)", re.I)),
    ("stage", re.compile(r"(^|_)(if_stage|id_stage|ex_block|ex_stage|wb_stage|mem_stage|fetch|pipeline)($|_)", re.I)),
    ("mux", re.compile(r"(^|_)(mux|arbiter|arb|xbar|crossbar|router|switch|interconnect|bridge)($|_)", re.I)),
    ("control", re.compile(r"(^|_)(ctrl|controller|csr|cs_registers|pmp|fsm|decoder|dec|debug|irq|intc)($|_)", re.I)),
]


def classify_node_shape(
    node: IRNode, config: Rtl2ArchConfig, is_container: bool = False
) -> str:
    """Determine architectural semantic shape for a node."""
    overrides = config.styles.shapes
    if node.id in overrides:
        return overrides[node.id]
    if node.definition in overrides:
        return overrides[node.definition]
    if node.kind == "io":
        return "io"
    if node.kind == "blackbox":
        return "blackbox"
    if node.kind == "glue":
        return "mux"
    text = f"{node.id}_{node.definition}"
    for shape_name, pat in _SHAPE_PATTERNS:
        if pat.search(text):
            return shape_name
    if is_container:
        return "stage"
    return "default"


def _compute_pipeline_partitions(
    scope_nodes: list[IRNode], ir: ModuleIR, config: Rtl2ArchConfig
) -> dict[str, int]:
    """Assign left-to-right ELK partition indices for pipeline-structured cores."""
    if config.layout.pipeline_mode == "off" or config.layout.pin:
        return {}

    node_by_id = {n.id: n for n in scope_nodes}
    assigned: dict[str, int] = {}

    if config.layout.pipeline_stages:
        for stage_idx, members in enumerate(config.layout.pipeline_stages, start=1):
            for m in members:
                for n in scope_nodes:
                    if n.id == m or n.definition == m:
                        assigned[n.id] = stage_idx
    else:
        for n in scope_nodes:
            if n.kind in ("io", "glue"):
                continue
            text = f"{n.id}_{n.definition}"
            for stage_idx, pat in _STAGE_PATTERNS:
                if pat.search(text):
                    assigned[n.id] = stage_idx
                    break

    distinct_stages = set(assigned.values())
    if len(distinct_stages) < 2:
        return {}

    max_stage = max(distinct_stages)
    for n in scope_nodes:
        if n.kind == "io" and n.definition == "IO_IN":
            assigned[n.id] = 0
        elif n.kind == "io" and n.definition == "IO_OUT":
            assigned[n.id] = max_stage + 1

    # Place auxiliary/control blocks (CSR, controller, PMP, glue) in the same
    # column as their most strongly connected pipeline stage so they stack
    # vertically above/below the main datapath instead of adding extra columns.
    adj: dict[str, list[str]] = {n.id: [] for n in scope_nodes}
    for b in ir.bundles:
        if b.src not in node_by_id:
            continue
        for d in b.dsts if b.dsts else [b.dst]:
            if d in node_by_id and d != b.src:
                adj[b.src].append(d)
                adj[d].append(b.src)

    for n in scope_nodes:
        if n.id in assigned:
            continue
        nbr_stages = [
            assigned[nb]
            for nb in adj.get(n.id, [])
            if nb in assigned and 1 <= assigned[nb] <= max_stage
        ]
        if nbr_stages:
            nbr_stages.sort()
            assigned[n.id] = nbr_stages[len(nbr_stages) // 2]
        else:
            assigned[n.id] = max(1, (max_stage + 1) // 2)

    return assigned


def _estimate_text_width(text: str, font_size: float, bold: bool = False) -> float:
    """Estimate rendered pixel width for sans-serif text (Inter/DejaVu Sans/Helvetica)."""
    if not text:
        return 0.0
    units = 0.0
    for ch in text:
        if ch == " ":
            units += 0.32
        elif ch in _NARROW_CHARS:
            units += 0.38
        elif ch in _WIDE_CHARS:
            units += 0.90
        elif ch.isupper():
            units += 0.72
        else:
            units += 0.60
    return units * font_size * (1.08 if bold else 1.0)


def format_node_subtitle(
    definition: str,
    params: dict[str, Any],
    kind: str,
    include_params: bool = True,
) -> str:
    """Format concise block subtitle; omit verbose multi-parameter lists (>2 params)."""
    sub = definition
    if include_params and params and len(params) <= 2:
        p_str = ", ".join(f"{k}={v}" for k, v in sorted(params.items()))
        if len(p_str) <= 24:
            sub = f"{sub} #({p_str})"
    if kind == "blackbox":
        sub = f"{sub} [blackbox]"
    return sub


def _node_title_lines(node: IRNode, include_params: bool = True) -> tuple[str, str]:
    title = node.id
    if node.array and node.array.get("count", 1) > 1:
        title = f"{title} ×{node.array['count']}"
    subtitle = format_node_subtitle(
        node.definition, node.params, node.kind, include_params=include_params
    )
    return title, subtitle


def _compute_node_size(
    node: IRNode,
    west_ports: int,
    east_ports: int,
    compact_child: bool = False,
    ports_raw: list[dict[str, Any]] | None = None,
) -> tuple[float, float]:
    title, subtitle = _node_title_lines(node, include_params=not compact_child)
    title_w = _estimate_text_width(title, font_size=12.0, bold=True)
    sub_w = _estimate_text_width(subtitle, font_size=10.0, bold=False)
    text_w = max(title_w, sub_w)

    ports_req_w = 0.0
    if ports_raw:
        west_lbl_w = max(
            (
                _estimate_text_width(str(p.get("name", "")), font_size=9.0)
                for p in ports_raw
                if p.get("side") == "WEST" and p.get("name")
            ),
            default=0.0,
        )
        east_lbl_w = max(
            (
                _estimate_text_width(str(p.get("name", "")), font_size=9.0)
                for p in ports_raw
                if p.get("side") == "EAST" and p.get("name")
            ),
            default=0.0,
        )
        if west_lbl_w > 0.0 and east_lbl_w > 0.0:
            ports_req_w = west_lbl_w + east_lbl_w + 24.0
        elif west_lbl_w > 0.0 or east_lbl_w > 0.0:
            ports_req_w = max(west_lbl_w, east_lbl_w) + 18.0

    if node.kind == "io":
        width = round(max(56.0, text_w + 20.0, ports_req_w), 1)
        port_rows = max(west_ports, east_ports, 1)
        height = max(54.0, 36.0 + port_rows * 22.0)
        return width, height
    if node.kind == "glue":
        width = round(max(56.0, text_w + 20.0, ports_req_w), 1)
        port_rows = max(west_ports, east_ports, 1)
        height = max(46.0, 28.0 + port_rows * 20.0)
        return width, height

    if compact_child:
        width = round(max(64.0, text_w + 20.0, ports_req_w), 1)
        port_rows = max(west_ports, east_ports, 1)
        height = max(54.0, 36.0 + port_rows * 18.0)
        return width, height

    width = round(max(72.0, text_w + 24.0, ports_req_w), 1)
    port_rows = max(west_ports, east_ports, 1)
    height = max(72.0, 44.0 + port_rows * 24.0)
    return width, height


def _resolve_bundle_color(bundle: IRBundle, config: Rtl2ArchConfig) -> str:
    if bundle.crossing:
        if bundle.crossing.get("cdc"):
            return config.styles.bus_colors.get("cdc", "#dc2626")
        if bundle.crossing.get("rdc"):
            return config.styles.bus_colors.get("rdc", "#d97706")
    if bundle.color:
        return bundle.color
    if bundle.bus_type and bundle.bus_type in config.styles.bus_colors:
        return config.styles.bus_colors[bundle.bus_type]
    return config.styles.bus_colors.get("default", "#334155")


def _find_node_binary() -> str:
    node_bin = shutil.which("node")
    if node_bin:
        return node_bin
    raise RuntimeError("Node.js binary ('node') not found in PATH; required for ELK layout.")


def _has_embeddable_children(child_ir: ModuleIR | None) -> bool:
    if child_ir is None:
        return False
    return any(n.kind in ("instance", "blackbox") for n in child_ir.nodes)


def _emit_detail_edges(
    ir: ModuleIR,
    scoped_id: dict[str, str],
    config: Rtl2ArchConfig,
    use_compact: bool,
    is_root: bool,
    parent_prefix: str,
    container_id: str | None,
    _ensure_port: Any,
    elk_edges: list[dict[str, Any]],
    edge_meta: dict[str, dict[str, Any]],
    src_side: str = "EAST",
    dst_side: str = "WEST",
) -> None:
    """One ELK edge per (bundle, destination): every signal cluster drawn separately."""
    for b in ir.bundles:
        if b.src not in scoped_id:
            continue
        dsts = [d for d in (b.dsts if b.dsts else [b.dst]) if d in scoped_id]
        if not dsts:
            continue

        src_gid = scoped_id[b.src]
        src_port_name = b.label
        if len(b.signals) == 1 and b.signals[0].src_port:
            src_port_name = b.signals[0].src_port
        src_port_id = _ensure_port(src_gid, src_port_name, src_side)

        lbl_text = format_bundle_label(b, compact=use_compact)
        if b.crossing:
            tags = []
            if b.crossing.get("cdc"):
                tags.append("CDC")
            if b.crossing.get("rdc"):
                tags.append("RDC")
            if tags:
                lbl_text = f"{lbl_text} [{'/'.join(tags)}]"

        color = _resolve_bundle_color(b, config)
        cdc_flag = bool(b.crossing and b.crossing.get("cdc"))
        rdc_flag = bool(b.crossing and b.crossing.get("rdc"))

        for d_idx, dst_local_id in enumerate(dsts):
            dst_gid = scoped_id[dst_local_id]
            dst_port_name = b.label
            if len(b.signals) == 1 and b.signals[0].dst_port:
                dst_port_name = b.signals[0].dst_port
            dst_port_id = _ensure_port(dst_gid, dst_port_name, dst_side)

            eid = f"{parent_prefix}{b.id}_e{d_idx}"
            e_dict: dict[str, Any] = {
                "id": eid,
                "sources": [src_port_id],
                "targets": [dst_port_id],
            }
            if d_idx == 0:
                est_w = round(
                    max(32.0, _estimate_text_width(lbl_text, 9.5 if not is_root else 10.0, bold=True) + 8.0),
                    1,
                )
                e_dict["labels"] = [
                    {
                        "id": f"{eid}_lbl",
                        "text": lbl_text,
                        "width": est_w,
                        "height": 14.0 if not is_root else 16.0,
                    }
                ]
            elk_edges.append(e_dict)
            edge_meta[eid] = {
                "bundle_id": b.id,
                "src_node": src_gid,
                "dst_node": dst_gid,
                "src_port_id": src_port_id,
                "dst_port_id": dst_port_id,
                "source_kind": b.source_kind,
                "label_text": lbl_text if d_idx == 0 else "",
                "width_fwd": b.width_fwd,
                "width_bwd": b.width_bwd,
                "bidirectional": b.width_bwd > 0,
                "color": color,
                "cdc": cdc_flag,
                "rdc": rdc_flag,
                "container_id": container_id,
            }



def _cluster_label(
    names: list[tuple[str, int]],
    total_w: int,
    max_tags: int = 2,
    compact: bool = False,
) -> str:
    # Split any pre-concatenated bundle labels ("a, b +2") into clean primary tokens
    clean_w: dict[str, int] = {}
    for raw_n, w in names:
        primary = re.split(r"[,+]", raw_n)[0].strip()
        if primary:
            clean_w[primary] = clean_w.get(primary, 0) + w
    ordered = [n for n, _w in sorted(clean_w.items(), key=lambda kv: (-kv[1], kv[0]))]
    limit = 1 if compact else max_tags
    shown = [t[:14] + "…" if compact and len(t) > 15 else t for t in ordered[:limit]]
    lbl = ", ".join(shown)
    if not compact and len(ordered) > limit:
        lbl += f" +{len(ordered) - limit}"
    if total_w > 0:
        return f"{lbl} [{total_w}b]" if lbl else f"[{total_w}b]"
    return lbl


def _emit_aggregated_edges(
    ir: ModuleIR,
    scoped_id: dict[str, str],
    config: Rtl2ArchConfig,
    is_root: bool,
    parent_prefix: str,
    container_id: str | None,
    _ensure_port: Any,
    elk_edges: list[dict[str, Any]],
    edge_meta: dict[str, dict[str, Any]],
    src_side: str = "EAST",
    dst_side: str = "WEST",
    partitions: dict[str, int] | None = None,
) -> None:
    """Merge bundles between the same node pair (including bidirectional A<->B) into one edge."""
    directed: dict[tuple[str, str], list[IRBundle]] = {}
    for b in ir.bundles:
        if b.src not in scoped_id:
            continue
        for d in b.dsts if b.dsts else [b.dst]:
            if d in scoped_id and d != b.src:
                directed.setdefault((b.src, d), []).append(b)

    part_map = partitions or {}
    # Collapse opposite-direction pairs (A->B and B->A) into one bidirectional edge,
    # oriented along the pipeline flow (lower partition -> higher partition) so
    # feedback wires don't duplicate tracks or fight ELK's layering.
    merged_pairs: dict[tuple[str, str], tuple[list[IRBundle], list[IRBundle]]] = {}
    visited_unordered: set[tuple[str, str]] = set()
    for (u, v) in sorted(directed.keys()):
        ukey = (u, v) if u < v else (v, u)
        if ukey in visited_unordered:
            continue
        visited_unordered.add(ukey)
        fwd_list = directed.get((u, v), [])
        rev_list = directed.get((v, u), [])
        if rev_list:
            # Choose canonical forward orientation: lower partition first, else heavier width
            pu = part_map.get(u)
            pv = part_map.get(v)
            if pu is not None and pv is not None and pu != pv:
                if pu < pv:
                    merged_pairs[(u, v)] = (fwd_list, rev_list)
                else:
                    merged_pairs[(v, u)] = (rev_list, fwd_list)
            else:
                w_uv = sum(b.width_fwd + b.width_bwd for b in fwd_list)
                w_vu = sum(b.width_fwd + b.width_bwd for b in rev_list)
                if w_uv >= w_vu:
                    merged_pairs[(u, v)] = (fwd_list, rev_list)
                else:
                    merged_pairs[(v, u)] = (rev_list, fwd_list)
        else:
            merged_pairs[(u, v)] = (fwd_list, [])

    # Architecture-level abstraction on dense diagrams: omit tiny sideband
    # control wires (<= 4b) between blocks that already have other connections
    # so the diagram highlights the primary architectural dataflow cleanly.
    if config.layout.page == "a4_portrait" and is_root and len(merged_pairs) > 10:
        deg: dict[str, int] = {}
        for u, v in merged_pairs:
            deg[u] = deg.get(u, 0) + 1
            deg[v] = deg.get(v, 0) + 1
        filtered_pairs: dict[tuple[str, str], tuple[list[IRBundle], list[IRBundle]]] = {}
        for (u, v), (fwd_b, rev_b) in merged_pairs.items():
            tot_w = sum(b.width_fwd + b.width_bwd for b in fwd_b + rev_b)
            if tot_w <= 4 and deg.get(u, 0) > 1 and deg.get(v, 0) > 1:
                deg[u] -= 1
                deg[v] -= 1
                continue
            filtered_pairs[(u, v)] = (fwd_b, rev_b)
        merged_pairs = filtered_pairs

    for idx, ((src, dst), (fwd_blist, rev_blist)) in enumerate(sorted(merged_pairs.items())):
        blist = fwd_blist + rev_blist
        src_gid = scoped_id[src]
        dst_gid = scoped_id[dst]
        # Share a source port only for true multi-destination fanout bundles
        # (so ELK creates a T-junction); otherwise give each destination its
        # own port so ELK can order ports on the outgoing side to avoid crossings.
        fanout_ids = sorted(b.id for b in fwd_blist if len(b.dsts) > 1)
        src_port_key = f"fanout:{','.join(fanout_ids)}" if fanout_ids else f"to:{dst}"
        src_port_id = _ensure_port(src_gid, "", src_side, key=src_port_key)
        dst_port_id = _ensure_port(dst_gid, "", dst_side, key=f"from:{src}")

        w_fwd = sum(b.width_fwd for b in fwd_blist) + sum(b.width_bwd for b in rev_blist)
        w_bwd = sum(b.width_bwd for b in fwd_blist) + sum(b.width_fwd for b in rev_blist)
        tag_w: dict[str, int] = {}
        label_mode = config.layout.edge_labels
        for b in blist:
            auto = b.source_kind == "pair" or "_to_" in b.label
            if label_mode == "width" or (auto and label_mode == "named"):
                # Architecture view: unnamed point-to-point wires only contribute width.
                continue
            if auto and b.signals:
                for sig in b.signals:
                    nm = re.sub(r"_[io]$|_[nq]?[io]$", "", sig.name)
                    tag_w[nm] = tag_w.get(nm, 0) + sig.width
            else:
                tag_w[b.label] = tag_w.get(b.label, 0) + b.width_fwd + b.width_bwd
        lbl_text = (
            "" if label_mode == "none"
            else _cluster_label(
                list(tag_w.items()),
                w_fwd + w_bwd,
                compact=(config.layout.page == "a4_portrait"),
            )
        )

        cdc_flag = any(b.crossing and b.crossing.get("cdc") for b in blist)
        rdc_flag = any(b.crossing and b.crossing.get("rdc") for b in blist)
        if cdc_flag or rdc_flag:
            tags = [t for t, f in (("CDC", cdc_flag), ("RDC", rdc_flag)) if f]
            lbl_text = f"{lbl_text} [{'/'.join(tags)}]"
        colors = {_resolve_bundle_color(b, config) for b in blist}
        color = (
            next(iter(colors)) if len(colors) == 1
            else config.styles.bus_colors.get("default", "#334155")
        )
        if cdc_flag:
            color = config.styles.bus_colors.get("cdc", "#dc2626")

        eid = f"{parent_prefix}agg{idx}"
        e_dict: dict[str, Any] = {
            "id": eid,
            "sources": [src_port_id],
            "targets": [dst_port_id],
        }
        if is_root and lbl_text and config.layout.page != "a4_portrait":
            # In a4_portrait mode, place compact labels post-layout on the longest
            # straight segment so rigid label boxes don't bloat horizontal stage gaps.
            e_dict["labels"] = [
                {
                    "id": f"{eid}_lbl",
                    "text": lbl_text,
                    "width": round(
                        max(32.0, _estimate_text_width(lbl_text, 10.0, bold=True) + 8.0),
                        1,
                    ),
                    "height": 16.0,
                }
            ]
        elk_edges.append(e_dict)
        edge_meta[eid] = {
            "bundle_id": ",".join(b.id for b in blist),
            "src_node": src_gid,
            "dst_node": dst_gid,
            "src_port_id": src_port_id,
            "dst_port_id": dst_port_id,
            "source_kind": "cluster",
            "label_text": lbl_text if is_root else "",
            "width_fwd": w_fwd,
            "width_bwd": w_bwd,
            "bidirectional": w_bwd > 0,
            "color": color,
            "cdc": cdc_flag,
            "rdc": rdc_flag,
            "container_id": container_id,
        }


def _extract_hub_io_stubs(
    ir: ModuleIR, config: Rtl2ArchConfig
) -> tuple[set[str], list[IOStub]]:
    """Convert spider-web IO_IN/IO_OUT hubs (degree >= 3) into local per-block IO stubs.

    This mirrors paper-grade architecture diagrams (CVA6, PULP AXI LLC) where external
    interfaces appear as short local arrows next to each block rather than giant hubs
    with wires crossing the entire core.
    """
    if config.layout.page != "a4_portrait" or config.layout.edge_mode != "aggregate":
        return set(), []

    io_nodes = {n.id: n for n in ir.nodes if n.kind == "io"}
    if not io_nodes:
        return set(), []

    # Map io_id -> {peer_node_id -> [(label, width), ...]}
    io_peers: dict[str, dict[str, list[tuple[str, int]]]] = {nid: {} for nid in io_nodes}
    for b in ir.bundles:
        w = b.width_fwd + b.width_bwd
        dsts = b.dsts if b.dsts else [b.dst]
        if b.src in io_nodes:
            for d in dsts:
                if d not in io_nodes:
                    io_peers[b.src].setdefault(d, []).append((b.label, w))
        for d in dsts:
            if d in io_nodes and b.src not in io_nodes:
                io_peers[d].setdefault(b.src, []).append((b.label, w))

    hub_ids: set[str] = set()
    # Collect per-peer incoming and outgoing items so a block with both in & out
    # gets ONE clean bidirectional external interface arrow (like Instruction/Data
    # Memory Interface in refs/ibex_diagram.svg).
    peer_in: dict[str, list[tuple[str, int]]] = {}
    peer_out: dict[str, list[tuple[str, int]]] = {}
    for io_id, peers in io_peers.items():
        if len(peers) < 3:
            continue
        hub_ids.add(io_id)
        is_in = io_nodes[io_id].definition == "IO_IN"
        for peer_id, items in peers.items():
            target = peer_in if is_in else peer_out
            target.setdefault(peer_id, []).extend(items)

    stubs: list[IOStub] = []
    for peer_id in sorted(set(peer_in.keys()) | set(peer_out.keys())):
        in_items = peer_in.get(peer_id, [])
        out_items = peer_out.get(peer_id, [])
        all_items = in_items + out_items
        total_w = sum(w for _, w in all_items)
        if in_items and out_items:
            direction = "inout"
            lbl = _cluster_label(all_items, total_w, compact=True)
        elif in_items:
            direction = "in"
            lbl = _cluster_label(in_items, total_w, compact=True)
        else:
            direction = "out"
            lbl = _cluster_label(out_items, total_w, compact=True)
        stubs.append(
            IOStub(
                node_id=peer_id,
                direction=direction,
                label=lbl,
                width_bits=total_w,
            )
        )
    return hub_ids, stubs


def _rect_overlaps(
    ax: float, ay: float, aw: float, ah: float,
    bx: float, by: float, bw: float, bh: float,
    pad: float = 0.0,
) -> bool:
    return not (
        ax + aw + pad <= bx
        or bx + bw + pad <= ax
        or ay + ah + pad <= by
        or by + bh + pad <= ay
    )


def _segment_hits_rect(
    p0: Point, p1: Point, rx: float, ry: float, rw: float, rh: float, pad: float = 2.5
) -> bool:
    """Return True if an orthogonal segment p0->p1 intersects the padded rectangle."""
    x1, x2 = min(p0.x, p1.x), max(p0.x, p1.x)
    y1, y2 = min(p0.y, p1.y), max(p0.y, p1.y)
    return not (
        x2 < rx - pad
        or x1 > rx + rw + pad
        or y2 < ry - pad
        or y1 > ry + rh + pad
    )


def _place_label_on_edge(
    points: list[Point],
    text: str,
    laid_nodes: dict[str, LaidOutNode],
    placed_labels: list[LaidOutLabel],
    other_segments: list[tuple[Point, Point]] | None = None,
    reserved_boxes: list[tuple[float, float, float, float]] | None = None,
) -> LaidOutLabel | None:
    """Place a compact edge label only where it avoids all blocks, labels, headers, and other wires."""
    if not text or len(points) < 2:
        return None

    lbl_w = round(max(28.0, _estimate_text_width(text, 9.5, bold=True) + 10.0), 1)
    lbl_h = 14.0

    segs: list[tuple[float, Point, Point]] = []
    for p0, p1 in zip(points, points[1:], strict=False):
        seg_len = abs(p1.x - p0.x) + abs(p1.y - p0.y)
        segs.append((seg_len, p0, p1))
    segs.sort(key=lambda item: item[0], reverse=True)

    other_segs = other_segments or []
    res_boxes = reserved_boxes or []

    for seg_len, p0, p1 in segs:
        is_horiz = abs(p0.y - p1.y) < 1e-3
        min_req = (lbl_w + 8.0) if is_horiz else (lbl_h + 10.0)
        if seg_len < min_req:
            continue

        for frac in (0.5, 0.3, 0.7):
            mx = p0.x + (p1.x - p0.x) * frac
            my = p0.y + (p1.y - p0.y) * frac
            if is_horiz:
                candidates = [
                    (mx - lbl_w / 2.0, my - lbl_h - 2.5),
                    (mx - lbl_w / 2.0, my + 2.5),
                ]
            else:
                candidates = [
                    (mx + 3.5, my - lbl_h / 2.0),
                    (mx - lbl_w - 3.5, my - lbl_h / 2.0),
                ]

            for cx, cy in candidates:
                if any(
                    _rect_overlaps(cx, cy, lbl_w, lbl_h, n.x, n.y, n.width, n.height, pad=4.0)
                    for n in laid_nodes.values()
                    if not n.is_container
                ):
                    continue
                if any(
                    _rect_overlaps(cx, cy, lbl_w, lbl_h, lb.x, lb.y, lb.width, lb.height, pad=2.0)
                    for lb in placed_labels
                ):
                    continue
                if any(
                    _rect_overlaps(cx, cy, lbl_w, lbl_h, rx, ry, rw, rh, pad=2.0)
                    for rx, ry, rw, rh in res_boxes
                ):
                    continue
                if any(
                    _segment_hits_rect(sp0, sp1, cx, cy, lbl_w, lbl_h, pad=2.5)
                    for sp0, sp1 in other_segs
                ):
                    continue
                lbl = LaidOutLabel(
                    text=text,
                    x=round(cx, 1),
                    y=round(cy, 1),
                    width=lbl_w,
                    height=lbl_h,
                )
                placed_labels.append(lbl)
                return lbl

    return None


def _build_elk_scope(
    ir: ModuleIR,
    config: Rtl2ArchConfig,
    use_compact: bool,
    all_irs: dict[str, ModuleIR],
    embed_depth: int,
    parent_prefix: str = "",
    parent_ir_node_map: dict[str, tuple[IRNode, str, str | None]] | None = None,
    port_meta_map: dict[str, dict[tuple[str, str], dict[str, Any]]] | None = None,
    edge_meta: dict[str, dict[str, Any]] | None = None,
    is_root: bool = True,
    edge_mode: str = "aggregate",
    direction: str = "RIGHT",
    exclude_node_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Recursively build ELK children and edges for a module scope."""
    if parent_ir_node_map is None:
        parent_ir_node_map = {}
    if port_meta_map is None:
        port_meta_map = {}
    if edge_meta is None:
        edge_meta = {}

    excluded = exclude_node_ids or set()
    scope_nodes = [
        n
        for n in ir.nodes
        if n.id not in excluded
        and (is_root or n.kind in ("instance", "blackbox"))
    ]
    scoped_id: dict[str, str] = {}
    for n in scope_nodes:
        gid = f"{parent_prefix}{n.id}"
        scoped_id[n.id] = gid
        port_meta_map[gid] = {}
        parent_ir_node_map[gid] = (
            n,
            n.id,
            parent_prefix[:-2] if parent_prefix.endswith("::") else None,
        )

    def _ensure_port(gid: str, port_name: str, side: str, key: str | None = None) -> str:
        pmap = port_meta_map[gid]
        pkey = (key if key is not None else port_name, side)
        if pkey not in pmap:
            pid = f"{gid}__port__{side}__{len(pmap)}_{port_name}"
            pmap[pkey] = {
                "id": pid,
                "name": port_name,
                "side": side,
                "width": 0,
                "height": 0,
                "layoutOptions": {"elk.port.side": side},
            }
        return str(pmap[pkey]["id"])

    elk_edges: list[dict[str, Any]] = []
    container_id = parent_prefix[:-2] if parent_prefix.endswith("::") else None
    partitions = _compute_pipeline_partitions(scope_nodes, ir, config)

    src_side = "SOUTH" if direction == "DOWN" else "EAST"
    dst_side = "NORTH" if direction == "DOWN" else "WEST"
    if edge_mode == "detail":
        _emit_detail_edges(
            ir, scoped_id, config, use_compact, is_root, parent_prefix,
            container_id, _ensure_port, elk_edges, edge_meta,
            src_side=src_side, dst_side=dst_side,
        )
    else:
        _emit_aggregated_edges(
            ir, scoped_id, config, is_root, parent_prefix,
            container_id, _ensure_port, elk_edges, edge_meta,
            src_side=src_side, dst_side=dst_side,
            partitions=partitions,
        )

    elk_children: list[dict[str, Any]] = []
    a4_mode = config.layout.page == "a4_portrait"

    for n in scope_nodes:
        gid = scoped_id[n.id]
        child_ir = (
            all_irs.get(n.definition)
            if (embed_depth > 0 and n.kind == "instance" and n.definition != ir.module)
            else None
        )
        embed_here = _has_embeddable_children(child_ir)

        nested_children: list[dict[str, Any]] = []
        nested_edges: list[dict[str, Any]] = []
        nested_partitioned = False
        nested_dir = "DOWN" if a4_mode else direction
        if embed_here and child_ir is not None:
            nested_children, nested_edges, nested_partitioned = _build_elk_scope(
                ir=child_ir,
                config=config,
                use_compact=use_compact,
                all_irs=all_irs,
                embed_depth=embed_depth - 1,
                parent_prefix=f"{gid}::",
                parent_ir_node_map=parent_ir_node_map,
                port_meta_map=port_meta_map,
                edge_meta=edge_meta,
                is_root=False,
                edge_mode=edge_mode,
                direction=nested_dir,
            )

        ports_raw = list(port_meta_map[gid].values())
        west_cnt = sum(1 for p in ports_raw if p["side"] == "WEST")
        east_cnt = sum(1 for p in ports_raw if p["side"] == "EAST")
        nw, nh = _compute_node_size(
            n, west_cnt, east_cnt, compact_child=not is_root, ports_raw=ports_raw
        )

        elk_ports = [
            {
                "id": p["id"],
                "width": p["width"],
                "height": p["height"],
                "layoutOptions": p["layoutOptions"],
            }
            for p in ports_raw
        ]

        child_opts: dict[str, Any] = {
            "elk.portConstraints": "FIXED_SIDE",
            "elk.spacing.portPort": "10" if a4_mode else "12",
        }
        if n.id in partitions:
            child_opts["elk.partitioning.partition"] = str(partitions[n.id])
        elif is_root:
            if n.kind == "io" and n.definition == "IO_IN":
                child_opts["elk.layered.layering.layerConstraint"] = "FIRST"
            elif n.kind == "io" and n.definition == "IO_OUT":
                child_opts["elk.layered.layering.layerConstraint"] = "LAST"

        child_dict: dict[str, Any] = {
            "id": gid,
            "layoutOptions": child_opts,
            "ports": elk_ports,
        }

        if nested_children:
            child_opts["elk.algorithm"] = "layered"
            child_opts["elk.direction"] = nested_dir
            child_opts["elk.edgeRouting"] = "ORTHOGONAL"
            child_opts["elk.padding"] = (
                "[top=38,left=10,bottom=10,right=10]"
                if a4_mode
                else "[top=48,left=20,bottom=20,right=20]"
            )
            child_opts["elk.spacing.nodeNode"] = "12" if a4_mode else "28"
            child_opts["elk.spacing.edgeEdge"] = "8" if a4_mode else "14"
            child_opts["elk.spacing.edgeNode"] = "10" if a4_mode else "20"
            child_opts["elk.layered.spacing.nodeNodeBetweenLayers"] = (
                "22" if a4_mode else "64"
            )
            child_opts["elk.layered.layering.strategy"] = "NETWORK_SIMPLEX"
            child_opts["elk.layered.nodePlacement.strategy"] = "NETWORK_SIMPLEX"
            child_opts["elk.layered.thoroughness"] = "50"
            child_opts["elk.layered.crossingMinimization.greedySwitch.type"] = "TWO_SIDED"
            if nested_partitioned:
                child_opts["elk.partitioning.activate"] = "true"
            child_opts["elk.nodeSize.constraints"] = "MINIMUM_SIZE"
            child_opts["elk.nodeSize.minimum"] = f"({int(nw)}, {int(nh)})"
            child_dict["children"] = nested_children
            child_dict["edges"] = nested_edges
        else:
            child_dict["width"] = nw
            child_dict["height"] = nh

        if is_root and n.id in config.layout.pin:
            px, py = config.layout.pin[n.id]
            child_dict["x"] = px
            child_dict["y"] = py

        elk_children.append(child_dict)

    return elk_children, elk_edges, bool(partitions)


def _collect_laid_out_scope(
    scope_dict: dict[str, Any],
    offset_x: float,
    offset_y: float,
    ir_node_map: dict[str, tuple[IRNode, str, str | None]],
    port_meta_map: dict[str, dict[tuple[str, str], dict[str, Any]]],
    edge_meta: dict[str, dict[str, Any]],
    laid_nodes: dict[str, LaidOutNode],
    laid_edges: list[LaidOutEdge],
    all_clks: set[str],
    config: Rtl2ArchConfig,
) -> None:
    for ch in scope_dict.get("children", []):
        gid = ch["id"]
        ir_n, disp_name, parent_id = ir_node_map[gid]
        rel_x = float(ch.get("x", 0.0))
        rel_y = float(ch.get("y", 0.0))
        abs_x = offset_x + rel_x
        abs_y = offset_y + rel_y
        nw = float(ch.get("width", 160.0))
        nh = float(ch.get("height", 72.0))
        has_nested = bool(ch.get("children"))

        pmap_by_id = {p["id"]: p for p in port_meta_map.get(gid, {}).values()}
        laid_ports: list[LaidOutPort] = []
        for ep in ch.get("ports", []):
            pid = ep["id"]
            pinfo = pmap_by_id.get(pid, {})
            px_rel = float(ep.get("x", 0.0))
            py_rel = float(ep.get("y", 0.0))
            pw = float(ep.get("width", 0.0))
            ph = float(ep.get("height", 0.0))
            laid_ports.append(
                LaidOutPort(
                    id=pid,
                    name=str(pinfo.get("name", pid)),
                    side=str(pinfo.get("side", "WEST")),
                    x=abs_x + px_rel + pw / 2.0,
                    y=abs_y + py_rel + ph / 2.0,
                    width=pw,
                    height=ph,
                    rel_x=(px_rel + pw / 2.0) / nw if nw > 0 else 0.0,
                    rel_y=(py_rel + ph / 2.0) / nh if nh > 0 else 0.5,
                )
            )

        for c in ir_n.domains.clk:
            all_clks.add(c)

        laid_nodes[gid] = LaidOutNode(
            id=gid,
            definition=ir_n.definition,
            kind=ir_n.kind,
            params=dict(ir_n.params),
            array=ir_n.array,
            domains_clk=list(ir_n.domains.clk),
            domains_rst=list(ir_n.domains.rst),
            drill_down=ir_n.drill_down,
            x=abs_x,
            y=abs_y,
            width=nw,
            height=nh,
            rel_x=rel_x,
            rel_y=rel_y,
            parent_id=parent_id,
            is_container=has_nested,
            display_name=disp_name,
            shape=classify_node_shape(ir_n, config, is_container=has_nested),
            ports=laid_ports,
        )

        if has_nested:
            _collect_laid_out_scope(
                scope_dict=ch,
                offset_x=abs_x,
                offset_y=abs_y,
                ir_node_map=ir_node_map,
                port_meta_map=port_meta_map,
                edge_meta=edge_meta,
                laid_nodes=laid_nodes,
                laid_edges=laid_edges,
                all_clks=all_clks,
                config=config,
            )

    for ee in scope_dict.get("edges", []):
        eid = ee["id"]
        meta = edge_meta[eid]
        pts: list[Point] = []
        bends: list[Point] = []
        sections = ee.get("sections", [])
        if sections:
            sec = sections[0]
            sp = sec.get("startPoint")
            ep = sec.get("endPoint")
            bps = sec.get("bendPoints", [])
            if sp:
                pts.append(Point(offset_x + float(sp["x"]), offset_y + float(sp["y"])))
            for bp in bps:
                pt = Point(offset_x + float(bp["x"]), offset_y + float(bp["y"]))
                pts.append(pt)
                bends.append(pt)
            if ep:
                pts.append(Point(offset_x + float(ep["x"]), offset_y + float(ep["y"])))

        jpts = [
            Point(offset_x + float(j["x"]), offset_y + float(j["y"]))
            for j in ee.get("junctionPoints", [])
        ]

        lbl_obj: LaidOutLabel | None = None
        if ee.get("labels"):
            l0 = ee["labels"][0]
            lbl_obj = LaidOutLabel(
                text=str(l0.get("text", meta["label_text"])),
                x=offset_x + float(l0.get("x", 0.0)),
                y=offset_y + float(l0.get("y", 0.0)),
                width=float(l0.get("width", 60.0)),
                height=float(l0.get("height", 16.0)),
            )

        laid_edges.append(
            LaidOutEdge(
                id=eid,
                bundle_id=meta["bundle_id"],
                src_node=meta["src_node"],
                dst_node=meta["dst_node"],
                src_port_id=meta["src_port_id"],
                dst_port_id=meta["dst_port_id"],
                source_kind=meta["source_kind"],
                label_text=meta["label_text"],
                width_fwd=meta["width_fwd"],
                width_bwd=meta["width_bwd"],
                bidirectional=meta["bidirectional"],
                color=meta["color"],
                cdc=meta["cdc"],
                rdc=meta["rdc"],
                container_id=meta["container_id"],
                points=pts,
                bend_points=bends,
                junction_points=jpts,
                label=lbl_obj,
            )
        )


def _run_pipeline_grid_layout(
    ir: ModuleIR,
    config: Rtl2ArchConfig,
    all_irs: dict[str, ModuleIR],
    eff_embed: int,
    partitions: dict[str, int],
) -> LayoutResult:
    """Ibex/CVA6-style horizontal column pipeline layout for CPU cores.

    Places each pipeline stage into an aligned vertical column inside a crisp
    Core Frame, stacks same-stage blocks vertically with equal column width,
    embeds real submodules inside stage containers, and routes external
    interfaces to left/right vertical Interface Bars.
    """
    hub_io_ids, io_stubs = _extract_hub_io_stubs(ir, config)
    excluded = set(hub_io_ids)
    # Omit synthetic glue_logic hub in the clean architectural pipeline view
    for n in ir.nodes:
        if n.kind == "glue":
            excluded.add(n.id)

    visible_nodes = [n for n in ir.nodes if n.id not in excluded]
    vis_by_id = {n.id: n for n in visible_nodes}

    # Partition visible nodes into 3 architectural zones (like CVA6 microarchitecture):
    #   1. Top Zone: Memory / Cache Subsystem (spans horizontally above pipeline)
    #   2. Middle Zone: Main horizontal pipeline stages (Frontend -> ID -> Issue -> EX -> Commit/WB)
    #   3. Bottom Zone: Control / CSR / Debug / Tracer (laid out horizontally below pipeline)
    top_zone_nodes: list[IRNode] = []
    bot_zone_nodes: list[IRNode] = []
    col_map: dict[int, list[IRNode]] = {}
    node_zone: dict[str, str] = {}

    for n in visible_nodes:
        txt = f"{n.id}_{n.definition}"
        if n.kind != "io" and _TOP_ZONE_PAT.search(txt):
            top_zone_nodes.append(n)
            node_zone[n.id] = "top"
        elif n.kind != "io" and _BOT_ZONE_PAT.search(txt):
            bot_zone_nodes.append(n)
            node_zone[n.id] = "bot"
        else:
            col_idx = partitions.get(n.id, 2)
            col_map.setdefault(col_idx, []).append(n)
            node_zone[n.id] = "mid"

    def _node_row_priority(n: IRNode) -> tuple[int, str]:
        sh = classify_node_shape(n, config)
        if n.kind == "io":
            return (0, n.id)
        if sh == "stage":
            return (0, n.id)
        if sh == "alu":
            return (1, n.id)
        if sh == "memory":
            return (2, n.id)
        if sh == "control":
            return (3, n.id)
        return (2, n.id)

    sorted_cols = sorted(col_map.keys())
    for c in sorted_cols:
        col_map[c].sort(key=_node_row_priority)
    top_zone_nodes.sort(key=lambda n: (partitions.get(n.id, 2), n.id))
    bot_zone_nodes.sort(key=lambda n: (partitions.get(n.id, 2), n.id))

    # Pre-compute sizes for each block and any embedded submodules
    child_nodes_map: dict[str, list[IRNode]] = {}
    child_size_map: dict[str, list[tuple[float, float]]] = {}
    child_orient_map: dict[str, str] = {}
    raw_size: dict[str, tuple[float, float]] = {}

    child_pad_x = 10.0
    child_pad_top = 38.0
    child_pad_bot = 10.0
    child_gap_y = 8.0
    child_gap_x = 10.0

    def _resolve_child_orient(n: IRNode) -> str:
        ov = config.layout.container_layout
        if n.id in ov:
            return ov[n.id]
        if n.definition in ov:
            return ov[n.definition]
        if config.layout.child_layout in ("row", "column"):
            return config.layout.child_layout
        # 'auto': horizontal row in top/bottom bands, vertical column in middle pipeline stages
        return "row" if node_zone.get(n.id) in ("top", "bot") else "column"

    for n in visible_nodes:
        own_w, own_h = _compute_node_size(n, west_ports=1, east_ports=1, compact_child=False)
        own_h = max(56.0, min(own_h, 66.0))
        child_ir = (
            all_irs.get(n.definition)
            if (eff_embed > 0 and n.kind == "instance" and n.definition != ir.module)
            else None
        )
        real_children = (
            [c for c in child_ir.nodes if c.kind in ("instance", "blackbox")]
            if child_ir is not None
            else []
        )
        if real_children:
            csizes = [
                _compute_node_size(c, west_ports=1, east_ports=1, compact_child=True)
                for c in real_children
            ]
            csizes = [(cw, min(ch, 50.0)) for cw, ch in csizes]
            orient = _resolve_child_orient(n)
            child_orient_map[n.id] = orient
            if orient == "row":
                cont_w = max(
                    own_w,
                    sum(cw for cw, _ in csizes)
                    + child_gap_x * max(0, len(csizes) - 1)
                    + 2.0 * child_pad_x,
                )
                cont_h = child_pad_top + max(ch for _, ch in csizes) + child_pad_bot
            else:
                max_cw = max(cw for cw, _ in csizes)
                cont_w = max(own_w, max_cw + 2.0 * child_pad_x)
                cont_h = (
                    child_pad_top
                    + sum(ch for _, ch in csizes)
                    + child_gap_y * max(0, len(csizes) - 1)
                    + child_pad_bot
                )
            child_nodes_map[n.id] = real_children
            child_size_map[n.id] = csizes
            raw_size[n.id] = (round(cont_w, 1), round(cont_h, 1))
        else:
            raw_size[n.id] = (round(own_w, 1), round(own_h, 1))

    # Equalize widths within each column (razor-sharp column alignment like ibex_diagram.svg)
    col_widths: dict[int, float] = {}
    row_gap = 26.0
    col_heights: dict[int, float] = {}
    for c in sorted_cols:
        grp = col_map[c]
        col_widths[c] = max(raw_size[n.id][0] for n in grp)
        col_heights[c] = sum(raw_size[n.id][1] for n in grp) + row_gap * max(0, len(grp) - 1)

    # Collect merged architectural edges between visible nodes
    directed: dict[tuple[str, str], list[IRBundle]] = {}
    for b in ir.bundles:
        if b.src not in vis_by_id:
            continue
        for d in b.dsts if b.dsts else [b.dst]:
            if d in vis_by_id and d != b.src:
                directed.setdefault((b.src, d), []).append(b)

    merged_pairs: dict[tuple[str, str], tuple[list[IRBundle], list[IRBundle]]] = {}
    seen_u: set[tuple[str, str]] = set()
    for u, v in sorted(directed.keys()):
        ukey = (u, v) if u < v else (v, u)
        if ukey in seen_u:
            continue
        seen_u.add(ukey)
        fwd_l = directed.get((u, v), [])
        rev_l = directed.get((v, u), [])
        pu, pv = partitions.get(u, 2), partitions.get(v, 2)
        if rev_l:
            if pu < pv or (pu == pv and u < v):
                merged_pairs[(u, v)] = (fwd_l, rev_l)
            else:
                merged_pairs[(v, u)] = (rev_l, fwd_l)
        else:
            merged_pairs[(u, v)] = (fwd_l, [])

    # Filter tiny <= 4b sideband wires on dense cores
    if len(merged_pairs) > 8:
        deg: dict[str, int] = {}
        for u, v in merged_pairs:
            deg[u] = deg.get(u, 0) + 1
            deg[v] = deg.get(v, 0) + 1
        kept: dict[tuple[str, str], tuple[list[IRBundle], list[IRBundle]]] = {}
        for (u, v), (fl, rl) in merged_pairs.items():
            tw = sum(b.width_fwd + b.width_bwd for b in fl + rl)
            if tw <= 4 and deg.get(u, 0) > 1 and deg.get(v, 0) > 1:
                deg[u] -= 1
                deg[v] -= 1
                continue
            kept[(u, v)] = (fl, rl)
        merged_pairs = kept

    # Count skip/feedback edges that need top/bottom return bus tracks
    skip_edges: list[tuple[str, str]] = []
    for u, v in sorted(merged_pairs.keys()):
        if node_zone.get(u) == "mid" and node_zone.get(v) == "mid":
            cu, cv = partitions.get(u, 2), partitions.get(v, 2)
            if abs(cu - cv) > 1:
                skip_edges.append((u, v))

    track_step = 13.0
    n_top_tracks = len(skip_edges) // 2
    n_bot_tracks = len(skip_edges) - n_top_tracks
    # Reserve 22px dedicated strip above content_top for stage header labels
    stage_hdr_h = 22.0
    top_bus_h = max(24.0 if top_zone_nodes else 8.0, n_top_tracks * track_step + 16.0) + stage_hdr_h
    bot_bus_h = max(28.0 if bot_zone_nodes else 8.0, n_bot_tracks * track_step + 18.0)

    has_side_bars = bool(io_stubs)
    bar_w = 26.0
    bar_gap = 28.0
    outer_pad_x = 14.0
    frame_pad_x = 18.0
    frame_pad_top = 32.0
    frame_pad_bot = 16.0
    col_gap = 48.0
    zone_gap_x = 24.0

    top_zone_h = max((raw_size[n.id][1] for n in top_zone_nodes), default=0.0)
    bot_zone_h = max((raw_size[n.id][1] for n in bot_zone_nodes), default=0.0)
    top_zone_w = (
        sum(raw_size[n.id][0] for n in top_zone_nodes)
        + zone_gap_x * max(0, len(top_zone_nodes) - 1)
    )
    bot_zone_w = (
        sum(raw_size[n.id][0] for n in bot_zone_nodes)
        + zone_gap_x * max(0, len(bot_zone_nodes) - 1)
    )

    frame_x = (outer_pad_x + bar_w + bar_gap) if has_side_bars else outer_pad_x
    frame_y = 34.0 if has_side_bars else 30.0

    top_zone_y = frame_y + frame_pad_top
    content_top = top_zone_y + (top_zone_h + top_bus_h if top_zone_nodes else top_bus_h)
    max_col_h = max(col_heights.values()) if col_heights else 80.0
    content_bot = content_top + max_col_h
    bot_zone_y = content_bot + bot_bus_h
    frame_h = (bot_zone_y + bot_zone_h - frame_y) + frame_pad_bot

    col_x: dict[int, float] = {}
    cur_x = frame_x + frame_pad_x
    for c in sorted_cols:
        col_x[c] = cur_x
        cur_x += col_widths[c] + col_gap
    mid_w = (cur_x - col_gap) - (frame_x + frame_pad_x) if sorted_cols else 200.0
    inner_w_tot = max(mid_w, top_zone_w, bot_zone_w)
    frame_w = inner_w_tot + 2.0 * frame_pad_x

    total_w = frame_x + frame_w + ((bar_gap + bar_w + outer_pad_x) if has_side_bars else outer_pad_x)
    total_h = frame_y + frame_h + (36.0 if has_side_bars else 20.0)

    # Position nodes & embedded children across all 3 zones
    laid_nodes: dict[str, LaidOutNode] = {}
    all_clks: set[str] = set()

    def _place_node_with_children(n: IRNode, nx: float, ny: float, nw: float, nh: float) -> None:
        has_nested = n.id in child_nodes_map
        for clk in n.domains.clk:
            all_clks.add(clk)
        laid_nodes[n.id] = LaidOutNode(
            id=n.id,
            definition=n.definition,
            kind=n.kind,
            params=dict(n.params),
            array=n.array,
            domains_clk=list(n.domains.clk),
            domains_rst=list(n.domains.rst),
            drill_down=n.drill_down,
            x=round(nx, 1),
            y=round(ny, 1),
            width=round(nw, 1),
            height=round(nh, 1),
            rel_x=round(nx, 1),
            rel_y=round(ny, 1),
            parent_id=None,
            is_container=has_nested,
            display_name=n.id,
            shape=classify_node_shape(n, config, is_container=has_nested),
            ports=[],
        )
        if has_nested:
            orient = child_orient_map.get(n.id, "column")
            if orient == "row":
                cx = nx + child_pad_x
                cy = ny + child_pad_top
                row_h = max(ch_h for _, ch_h in child_size_map[n.id])
                for ch_n, (ch_w, _ch_h) in zip(
                    child_nodes_map[n.id], child_size_map[n.id], strict=False
                ):
                    gid = f"{n.id}::{ch_n.id}"
                    for clk in ch_n.domains.clk:
                        all_clks.add(clk)
                    laid_nodes[gid] = LaidOutNode(
                        id=gid,
                        definition=ch_n.definition,
                        kind=ch_n.kind,
                        params=dict(ch_n.params),
                        array=ch_n.array,
                        domains_clk=list(ch_n.domains.clk),
                        domains_rst=list(ch_n.domains.rst),
                        drill_down=ch_n.drill_down,
                        x=round(cx, 1),
                        y=round(cy, 1),
                        width=round(ch_w, 1),
                        height=round(row_h, 1),
                        rel_x=round(cx - nx, 1),
                        rel_y=round(cy - ny, 1),
                        parent_id=n.id,
                        is_container=False,
                        display_name=ch_n.id,
                        shape=classify_node_shape(ch_n, config, is_container=False),
                        ports=[],
                    )
                    cx += ch_w + child_gap_x
            else:
                cy = ny + child_pad_top
                inner_cw = nw - 2.0 * child_pad_x
                for ch_n, (_, ch_h) in zip(
                    child_nodes_map[n.id], child_size_map[n.id], strict=False
                ):
                    gid = f"{n.id}::{ch_n.id}"
                    for clk in ch_n.domains.clk:
                        all_clks.add(clk)
                    laid_nodes[gid] = LaidOutNode(
                        id=gid,
                        definition=ch_n.definition,
                        kind=ch_n.kind,
                        params=dict(ch_n.params),
                        array=ch_n.array,
                        domains_clk=list(ch_n.domains.clk),
                        domains_rst=list(ch_n.domains.rst),
                        drill_down=ch_n.drill_down,
                        x=round(nx + child_pad_x, 1),
                        y=round(cy, 1),
                        width=round(inner_cw, 1),
                        height=round(ch_h, 1),
                        rel_x=round(child_pad_x, 1),
                        rel_y=round(cy - ny, 1),
                        parent_id=n.id,
                        is_container=False,
                        display_name=ch_n.id,
                        shape=classify_node_shape(ch_n, config, is_container=False),
                        ports=[],
                    )
                    cy += ch_h + child_gap_y

    # 1) Place Middle Zone pipeline columns
    for c in sorted_cols:
        grp = col_map[c]
        cw = col_widths[c]
        ch_tot = col_heights[c]
        cur_y = content_top + (max_col_h - ch_tot) / 2.0
        for n in grp:
            _, nh = raw_size[n.id]
            _place_node_with_children(n, col_x[c], cur_y, cw, nh)
            cur_y += nh + row_gap

    # 2) Place Top Zone (Cache / Memory Subsystem) centered horizontally above pipeline
    if top_zone_nodes:
        tx = frame_x + frame_pad_x + (inner_w_tot - top_zone_w) / 2.0
        for n in top_zone_nodes:
            nw, nh = raw_size[n.id]
            _place_node_with_children(n, tx, top_zone_y + (top_zone_h - nh) / 2.0, nw, nh)
            tx += nw + zone_gap_x

    # 3) Place Bottom Zone (Control / CSR / Debug / Tracer) horizontally below pipeline
    if bot_zone_nodes:
        bx = frame_x + frame_pad_x + (inner_w_tot - bot_zone_w) / 2.0
        for n in bot_zone_nodes:
            nw, nh = raw_size[n.id]
            _place_node_with_children(n, bx, bot_zone_y, nw, nh)
            bx += nw + zone_gap_x

    if all_clks:
        total_h += 28.0
    # Reserve bottom strip for block-role color legend
    total_h += 28.0

    # Pre-assign evenly distributed EAST/WEST port Y positions for adjacent-column
    # middle-zone edges, sorted by the peer node's vertical center so arrows never overlap.
    east_peers: dict[str, list[tuple[float, tuple[str, str]]]] = {}
    west_peers: dict[str, list[tuple[float, tuple[str, str]]]] = {}
    for src, dst in sorted(merged_pairs.keys()):
        if node_zone.get(src) != "mid" or node_zone.get(dst) != "mid":
            continue
        cs, cd = partitions.get(src, 2), partitions.get(dst, 2)
        if abs(cd - cs) == 1:
            sn, dn = laid_nodes[src], laid_nodes[dst]
            left_id, right_id = (src, dst) if sn.x < dn.x else (dst, src)
            ln, rn = laid_nodes[left_id], laid_nodes[right_id]
            east_peers.setdefault(left_id, []).append((rn.y + rn.height / 2.0, (src, dst)))
            west_peers.setdefault(right_id, []).append((ln.y + ln.height / 2.0, (src, dst)))

    east_y_map: dict[tuple[str, tuple[str, str]], float] = {}
    for nid, items in east_peers.items():
        items.sort(key=lambda kv: (kv[0], kv[1]))
        nd = laid_nodes[nid]
        cnt = len(items)
        for k, (_py, ekey) in enumerate(items):
            east_y_map[(nid, ekey)] = round(nd.y + nd.height * (k + 1) / (cnt + 1), 1)

    west_y_map: dict[tuple[str, tuple[str, str]], float] = {}
    for nid, items in west_peers.items():
        items.sort(key=lambda kv: (kv[0], kv[1]))
        nd = laid_nodes[nid]
        cnt = len(items)
        for k, (_py, ekey) in enumerate(items):
            west_y_map[(nid, ekey)] = round(nd.y + nd.height * (k + 1) / (cnt + 1), 1)

    # Track row index within each column so non-adjacent same-column edges
    # route around intermediate blocks in a clean side lane instead of cutting through them.
    node_row_idx: dict[str, int] = {}
    for c in sorted_cols:
        for r_idx, n in enumerate(col_map[c]):
            node_row_idx[n.id] = r_idx
    same_col_lane: dict[int, int] = {}

    # Route orthogonal edges cleanly
    laid_edges: list[LaidOutEdge] = []
    # Track vertical lane index per adjacent-column channel so Z-bends don't overlap
    channel_lane: dict[int, int] = {}
    top_track_idx = 0
    bot_track_idx = 0

    for idx, ((src, dst), (fwd_blist, rev_blist)) in enumerate(sorted(merged_pairs.items())):
        blist = fwd_blist + rev_blist
        sn = laid_nodes[src]
        dn = laid_nodes[dst]
        cs, cd = partitions.get(src, 2), partitions.get(dst, 2)

        w_fwd = sum(b.width_fwd for b in fwd_blist) + sum(b.width_bwd for b in rev_blist)
        w_bwd = sum(b.width_bwd for b in fwd_blist) + sum(b.width_fwd for b in rev_blist)
        cdc_flag = any(b.crossing and b.crossing.get("cdc") for b in blist)
        rdc_flag = any(b.crossing and b.crossing.get("rdc") for b in blist)
        colors = {_resolve_bundle_color(b, config) for b in blist}
        color = (
            next(iter(colors))
            if len(colors) == 1
            else config.styles.bus_colors.get("default", "#334155")
        )
        if cdc_flag:
            color = config.styles.bus_colors.get("cdc", "#dc2626")

        tag_w: dict[str, int] = {}
        label_mode = config.layout.edge_labels
        for b in blist:
            auto = b.source_kind == "pair" or "_to_" in b.label
            if label_mode == "width" or (auto and label_mode == "named"):
                continue
            tag_w[b.label] = tag_w.get(b.label, 0) + b.width_fwd + b.width_bwd
        lbl_text = (
            ""
            if label_mode == "none"
            else _cluster_label(list(tag_w.items()), w_fwd + w_bwd, compact=True)
        )

        pts: list[Point] = []
        zs, zd = node_zone.get(src, "mid"), node_zone.get(dst, "mid")
        if zs != "mid" or zd != "mid":
            # Cross-zone or within Top/Bottom horizontal band: route cleanly through
            # the dedicated horizontal channel between zones.
            if zs == zd:
                # Same horizontal top/bottom band: adjacent blocks connect directly;
                # non-adjacent blocks route cleanly through the adjacent bus channel.
                left_n, right_n = (sn, dn) if sn.x < dn.x else (dn, sn)
                band_list = top_zone_nodes if zs == "top" else bot_zone_nodes
                band_ids = [bn.id for bn in band_list]
                i_l = band_ids.index(left_n.id) if left_n.id in band_ids else 0
                i_r = band_ids.index(right_n.id) if right_n.id in band_ids else 1
                if abs(i_r - i_l) <= 1:
                    ym = round(left_n.y + left_n.height * 0.5, 1)
                    p_list = [Point(left_n.x + left_n.width, ym), Point(right_n.x, ym)]
                elif zs == "bot":
                    ch_y = round(content_bot + 10.0 + (idx % 4) * 6.0, 1)
                    lx = round(left_n.x + left_n.width * 0.5, 1)
                    rx = round(right_n.x + right_n.width * 0.5, 1)
                    p_list = [Point(lx, left_n.y), Point(lx, ch_y), Point(rx, ch_y), Point(rx, right_n.y)]
                else:
                    ch_y = round(top_zone_y + top_zone_h + 10.0 + (idx % 3) * 6.0, 1)
                    lx = round(left_n.x + left_n.width * 0.5, 1)
                    rx = round(right_n.x + right_n.width * 0.5, 1)
                    p_list = [
                        Point(lx, left_n.y + left_n.height),
                        Point(lx, ch_y),
                        Point(rx, ch_y),
                        Point(rx, right_n.y + right_n.height),
                    ]
                pts = p_list if sn.x < dn.x else list(reversed(p_list))
            elif (zs == "top" and zd == "bot") or (zs == "bot" and zd == "top"):
                # Direct Top <-> Bottom edge: route vertically through the nearest
                # inter-column gap in the middle pipeline so it never cuts any block.
                top_n, bot_n = (sn, dn) if zs == "top" else (dn, sn)
                tx = round(top_n.x + top_n.width * 0.5, 1)
                bx = round(bot_n.x + bot_n.width * 0.5, 1)
                gap_xs = [
                    round(col_x[sorted_cols[i]] + col_widths[sorted_cols[i]] + col_gap / 2.0, 1)
                    for i in range(len(sorted_cols) - 1)
                ]
                if not gap_xs:
                    gap_xs = [round(frame_x + 10.0, 1)]
                mid_target = (tx + bx) / 2.0
                best_gx = min(gap_xs, key=lambda gx: abs(gx - mid_target))
                ch_top_y = round(top_zone_y + top_zone_h + 8.0 + (idx % 3) * 5.0, 1)
                ch_bot_y = round(content_bot + 8.0 + (idx % 3) * 5.0, 1)
                p_list = [
                    Point(tx, top_n.y + top_n.height),
                    Point(tx, ch_top_y),
                    Point(best_gx, ch_top_y),
                    Point(best_gx, ch_bot_y),
                    Point(bx, ch_bot_y),
                    Point(bx, bot_n.y),
                ]
                pts = p_list if zs == "top" else list(reversed(p_list))
            elif zs == "top" or zd == "top":
                top_n, mid_n = (sn, dn) if zs == "top" else (dn, sn)
                tx = round(top_n.x + top_n.width * 0.5, 1)
                mx = round(mid_n.x + mid_n.width * 0.5, 1)
                ch_y = round(top_zone_y + top_zone_h + 10.0 + (idx % 3) * 6.0, 1)
                p_list = [Point(tx, top_n.y + top_n.height), Point(tx, ch_y), Point(mx, ch_y), Point(mx, mid_n.y)]
                pts = p_list if zs == "top" else list(reversed(p_list))
            else:
                # Bottom zone <-> Middle zone
                bot_n, mid_n = (sn, dn) if zs == "bot" else (dn, sn)
                bx = round(bot_n.x + bot_n.width * 0.5, 1)
                mx = round(mid_n.x + mid_n.width * 0.5, 1)
                ch_y = round(content_bot + 10.0 + (idx % 4) * 6.0, 1)
                p_list = [Point(bx, bot_n.y), Point(bx, ch_y), Point(mx, ch_y), Point(mx, mid_n.y + mid_n.height)]
                pts = p_list if zs == "bot" else list(reversed(p_list))
        elif cs == cd:
            # Same column: adjacent rows connect directly; non-adjacent rows route
            # cleanly in a vertical side lane beside the column to avoid cutting through blocks.
            upper, lower = (sn, dn) if sn.y < dn.y else (dn, sn)
            if abs(node_row_idx.get(src, 0) - node_row_idx.get(dst, 0)) <= 1:
                mx = round(upper.x + upper.width / 2.0, 1)
                if sn.y < dn.y:
                    pts = [Point(mx, upper.y + upper.height), Point(mx, lower.y)]
                else:
                    pts = [Point(mx, lower.y), Point(mx, upper.y + upper.height)]
            else:
                slane = same_col_lane.get(cs, 0)
                same_col_lane[cs] = slane + 1
                side_x = round(upper.x + upper.width + 6.0 + (slane % 4) * 6.0, 1)
                ys = round(sn.y + sn.height / 2.0, 1)
                yd = round(dn.y + dn.height / 2.0, 1)
                pts = [
                    Point(sn.x + sn.width, ys),
                    Point(side_x, ys),
                    Point(side_x, yd),
                    Point(dn.x + dn.width, yd),
                ]
        elif abs(cd - cs) == 1:
            # Adjacent columns: clean horizontal arrow in the inter-column channel
            left_n, right_n = (sn, dn) if sn.x < dn.x else (dn, sn)
            lane = channel_lane.get(min(cs, cd), 0)
            channel_lane[min(cs, cd)] = lane + 1
            ys = east_y_map.get((left_n.id, (src, dst)), round(left_n.y + left_n.height * 0.5, 1))
            yd = west_y_map.get((right_n.id, (src, dst)), round(right_n.y + right_n.height * 0.5, 1))
            ch_left = left_n.x + left_n.width
            ch_right = right_n.x
            mid_x = round(ch_left + (ch_right - ch_left) * (0.35 + 0.15 * (lane % 4)), 1)
            if abs(ys - yd) < 2.0:
                p_list = [Point(ch_left, ys), Point(ch_right, ys)]
            else:
                p_list = [
                    Point(ch_left, ys),
                    Point(mid_x, ys),
                    Point(mid_x, yd),
                    Point(ch_right, yd),
                ]
            pts = p_list if sn.x < dn.x else list(reversed(p_list))
        else:
            # Non-adjacent / feedback: route cleanly along top or bottom return bus.
            # If src or dst is not at the top/bottom of its column, step out into
            # the inter-column side lane first so vertical runs never cut through siblings.
            use_top = top_track_idx < n_top_tracks and (
                (sn.y + sn.height / 2.0 + dn.y + dn.height / 2.0) / 2.0
                < (content_top + content_bot) / 2.0
            )
            if use_top:
                ty = round(content_top - stage_hdr_h - 10.0 - top_track_idx * track_step, 1)
                top_track_idx += 1
                s_blocked = node_row_idx.get(src, 0) > 0
                d_blocked = node_row_idx.get(dst, 0) > 0
                pts = []
                if s_blocked:
                    sl = same_col_lane.get(cs, 0)
                    same_col_lane[cs] = sl + 1
                    sx = round(sn.x + sn.width + 7.0 + (sl % 4) * 6.0, 1)
                    sy = round(sn.y + sn.height * 0.5, 1)
                    pts.extend([Point(sn.x + sn.width, sy), Point(sx, sy), Point(sx, ty)])
                else:
                    sx = round(sn.x + sn.width * (0.35 + 0.12 * (top_track_idx % 3)), 1)
                    pts.extend([Point(sx, sn.y), Point(sx, ty)])
                if d_blocked:
                    dl = same_col_lane.get(cd, 0)
                    same_col_lane[cd] = dl + 1
                    dx = round(dn.x + dn.width + 7.0 + (dl % 4) * 6.0, 1)
                    dy = round(dn.y + dn.height * 0.5, 1)
                    pts.extend([Point(dx, ty), Point(dx, dy), Point(dn.x + dn.width, dy)])
                else:
                    dx = round(dn.x + dn.width * (0.35 + 0.12 * (top_track_idx % 3)), 1)
                    pts.extend([Point(dx, ty), Point(dx, dn.y)])
            else:
                ty = round(content_bot + 10.0 + bot_track_idx * track_step, 1)
                bot_track_idx += 1
                s_blocked = node_row_idx.get(src, 0) < len(col_map.get(cs, [])) - 1
                d_blocked = node_row_idx.get(dst, 0) < len(col_map.get(cd, [])) - 1
                pts = []
                if s_blocked:
                    sl = same_col_lane.get(cs, 0)
                    same_col_lane[cs] = sl + 1
                    sx = round(sn.x + sn.width + 7.0 + (sl % 4) * 6.0, 1)
                    sy = round(sn.y + sn.height * 0.5, 1)
                    pts.extend([Point(sn.x + sn.width, sy), Point(sx, sy), Point(sx, ty)])
                else:
                    sx = round(sn.x + sn.width * (0.35 + 0.12 * (bot_track_idx % 3)), 1)
                    pts.extend([Point(sx, sn.y + sn.height), Point(sx, ty)])
                if d_blocked:
                    dl = same_col_lane.get(cd, 0)
                    same_col_lane[cd] = dl + 1
                    dx = round(dn.x + dn.width + 7.0 + (dl % 4) * 6.0, 1)
                    dy = round(dn.y + dn.height * 0.5, 1)
                    pts.extend([Point(dx, ty), Point(dx, dy), Point(dn.x + dn.width, dy)])
                else:
                    dx = round(dn.x + dn.width * (0.35 + 0.12 * (bot_track_idx % 3)), 1)
                    pts.extend([Point(dx, ty), Point(dx, dn.y + dn.height)])

        bends = pts[1:-1] if len(pts) > 2 else []
        laid_edges.append(
            LaidOutEdge(
                id=f"p_edge_{idx}",
                bundle_id=",".join(b.id for b in blist),
                src_node=src,
                dst_node=dst,
                src_port_id=f"{src}__p{idx}",
                dst_port_id=f"{dst}__p{idx}",
                source_kind="cluster",
                label_text=lbl_text,
                width_fwd=w_fwd,
                width_bwd=w_bwd,
                bidirectional=w_bwd > 0,
                color=color,
                cdc=cdc_flag,
                rdc=rdc_flag,
                container_id=None,
                points=pts,
                bend_points=bends,
                junction_points=[],
                label=None,
            )
        )

    # Build stage bands first so their header boxes are reserved during label placement
    stage_names = {
        1: "Frontend / IF",
        2: "ID (Decode)",
        3: "Issue",
        4: "EX (Execute)",
        5: "Commit / WB",
    }
    stage_colors = {
        1: "#f0fdf4",
        2: "#f8fafc",
        3: "#f1f5f9",
        4: "#f0f9ff",
        5: "#fdf2f8",
    }
    stage_bands: list[dict[str, Any]] = []
    reserved_hdrs: list[tuple[float, float, float, float]] = [
        (frame_x, frame_y, frame_w, 22.0)
    ]
    for c in sorted_cols:
        if not (1 <= c <= 5):
            continue
        pad = 8.0
        bx = round(col_x[c] - pad, 1)
        by = round(content_top - stage_hdr_h + 2.0, 1)
        bw = round(col_widths[c] + 2.0 * pad, 1)
        bh = round(max_col_h + stage_hdr_h + 6.0, 1)
        stage_bands.append(
            {
                "stage": c,
                "label": stage_names.get(c, f"Stage {c}"),
                "color": stage_colors.get(c, "#f8fafc"),
                "x": bx,
                "y": by,
                "width": bw,
                "height": bh,
            }
        )
        reserved_hdrs.append((bx, by, bw, 18.0))

    # Collision-free edge labels (avoiding blocks, other labels, headers, and all other wires)
    all_edge_segs: list[list[tuple[Point, Point]]] = [
        list(zip(e.points, e.points[1:], strict=False)) for e in laid_edges
    ]
    placed_labels: list[LaidOutLabel] = []
    for e_i, edge in enumerate(laid_edges):
        if edge.label_text and edge.points:
            other_segs = [
                seg for j, segs in enumerate(all_edge_segs) if j != e_i for seg in segs
            ]
            edge.label = _place_label_on_edge(
                edge.points,
                edge.label_text,
                laid_nodes,
                placed_labels,
                other_segments=other_segs,
                reserved_boxes=reserved_hdrs,
            )

    # Build Left & Right External Interface Bars (matching refs/ibex_diagram.svg)
    interface_bars: list[InterfaceBar] = []
    remaining_stubs: list[IOStub] = []
    if has_side_bars and sorted_cols:
        first_col = sorted_cols[0]
        last_col = sorted_cols[-1]
        left_bar = InterfaceBar(
            side="left",
            label="Instruction / Input Interface",
            x=round(outer_pad_x, 1),
            y=round(frame_y + 14.0, 1),
            width=round(bar_w, 1),
            height=round(frame_h - 28.0, 1),
        )
        right_bar = InterfaceBar(
            side="right",
            label="Data / Output Interface",
            x=round(frame_x + frame_w + bar_gap, 1),
            y=round(frame_y + 14.0, 1),
            width=round(bar_w, 1),
            height=round(frame_h - 28.0, 1),
        )
        for st in io_stubs:
            nd = laid_nodes.get(st.node_id)
            if nd is None:
                continue
            ncol = partitions.get(st.node_id, 2)
            cy = round(nd.y + nd.height / 2.0, 1)
            if ncol == first_col:
                left_bar.connections.append(
                    (left_bar.x + left_bar.width, cy, nd.x, cy, st.direction, st.label)
                )
            elif ncol == last_col:
                right_bar.connections.append(
                    (nd.x + nd.width, cy, right_bar.x, cy, st.direction, st.label)
                )
            else:
                remaining_stubs.append(st)
        if left_bar.connections:
            interface_bars.append(left_bar)
        if right_bar.connections:
            interface_bars.append(right_bar)

    return LayoutResult(
        module=ir.module,
        width=round(max(total_w, 320.0), 1),
        height=round(max(total_h, 200.0), 1),
        nodes=laid_nodes,
        edges=laid_edges,
        globals_summary=[g.to_dict() for g in ir.globals],
        all_clk_domains=sorted(all_clks),
        page_mode=config.layout.page,
        direction="RIGHT",
        stage_bands=stage_bands,
        io_stubs=remaining_stubs,
        core_frame=(round(frame_x, 1), round(frame_y, 1), round(frame_w, 1), round(frame_h, 1)),
        interface_bars=interface_bars,
    )


def run_elk_layout(
    ir: ModuleIR,
    config: Rtl2ArchConfig | None = None,
    compact_labels: bool | None = None,
    all_irs: dict[str, ModuleIR] | None = None,
    embed_depth: int | None = None,
) -> LayoutResult:
    """Build ELK graph from ModuleIR (and optional nested submodules) and run elkjs."""
    if config is None:
        from rtl2arch.config import load_config

        config = load_config()

    use_compact = (
        compact_labels if compact_labels is not None else config.layout.compact_labels
    )
    eff_embed = embed_depth if embed_depth is not None else config.layout.embed_depth
    ir_map = all_irs or {}

    # Dispatch to template-specific layout engines when requested
    tpl = getattr(config.layout, "template", "cpu_pipeline")
    if tpl in ("cpu_swimlane", "cpu_banded", "soc", "microarch"):
        from rtl2arch.layout.templates import (
            run_cpu_banded_layout,
            run_cpu_swimlane_layout,
            run_microarch_layout,
            run_soc_layout,
        )

        if tpl == "cpu_swimlane":
            return run_cpu_swimlane_layout(ir=ir, config=config, all_irs=ir_map, eff_embed=max(0, eff_embed))
        if tpl == "cpu_banded":
            return run_cpu_banded_layout(ir=ir, config=config, all_irs=ir_map, eff_embed=max(0, eff_embed))
        if tpl == "soc":
            return run_soc_layout(ir=ir, config=config, all_irs=ir_map, eff_embed=max(0, eff_embed))
        if tpl == "microarch":
            return run_microarch_layout(ir=ir, config=config, all_irs=ir_map, eff_embed=max(0, eff_embed))

    has_pins = bool(config.layout.pin)
    a4_mode = config.layout.page == "a4_portrait"
    if a4_mode and not has_pins and config.layout.edge_mode == "aggregate":
        pipe_parts = _compute_pipeline_partitions(ir.nodes, ir, config)
        if pipe_parts:
            return _run_pipeline_grid_layout(
                ir=ir,
                config=config,
                all_irs=ir_map,
                eff_embed=max(0, eff_embed),
                partitions=pipe_parts,
            )

    hub_io_ids, io_stubs = _extract_hub_io_stubs(ir, config)

    def _execute_direction(direction: str) -> tuple[
        dict[str, Any],
        dict[str, tuple[IRNode, str, str | None]],
        dict[str, dict[tuple[str, str], dict[str, Any]]],
        dict[str, dict[str, Any]],
    ]:
        ir_node_map: dict[str, tuple[IRNode, str, str | None]] = {}
        port_meta_map: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
        edge_meta: dict[str, dict[str, Any]] = {}

        elk_children, elk_edges, root_partitioned = _build_elk_scope(
            ir=ir,
            config=config,
            use_compact=use_compact,
            all_irs=ir_map,
            embed_depth=max(0, eff_embed),
            parent_prefix="",
            parent_ir_node_map=ir_node_map,
            port_meta_map=port_meta_map,
            edge_meta=edge_meta,
            is_root=True,
            edge_mode=config.layout.edge_mode,
            direction=direction,
            exclude_node_ids=hub_io_ids,
        )

        root_opts: dict[str, Any] = {
            "elk.algorithm": "layered",
            "elk.direction": direction,
            "elk.edgeRouting": "ORTHOGONAL",
            "elk.spacing.nodeNode": "28" if a4_mode else "42",
            "elk.spacing.edgeNode": "14" if a4_mode else "28",
            "elk.spacing.edgeEdge": "10" if a4_mode else "18",
            "elk.spacing.edgeLabel": "4" if a4_mode else "8",
            "elk.spacing.labelNode": "6" if a4_mode else "10",
            "elk.layered.spacing.nodeNodeBetweenLayers": "48" if a4_mode else "96",
            "elk.layered.spacing.edgeNodeBetweenLayers": "14" if a4_mode else "32",
            "elk.layered.spacing.edgeEdgeBetweenLayers": "10" if a4_mode else "18",
            "elk.layered.layering.strategy": "NETWORK_SIMPLEX",
            "elk.layered.nodePlacement.strategy": "NETWORK_SIMPLEX",
            "elk.layered.cycleBreaking.strategy": "GREEDY_MODEL_ORDER",
            "elk.layered.thoroughness": "60",
            "elk.layered.crossingMinimization.greedySwitch.type": "TWO_SIDED",
            "elk.layered.edgeLabels.sideSelection": "SMART_DOWN",
            "elk.layered.edgeLabels.centerLabelPlacementStrategy": "SPACE_EFFICIENT_LAYER",
            "elk.padding": (
                "[top=76,left=88,bottom=62,right=88]"
                if (a4_mode and io_stubs)
                else (
                    "[top=54,left=20,bottom=26,right=20]"
                    if a4_mode
                    else "[top=48,left=28,bottom=28,right=28]"
                )
            ),
        }
        if root_partitioned:
            root_opts["elk.partitioning.activate"] = "true"
        if any(ch.get("children") for ch in elk_children):
            root_opts["elk.hierarchyHandling"] = "INCLUDE_CHILDREN"
        if has_pins:
            root_opts["elk.layered.crossingMinimization.strategy"] = "INTERACTIVE"
            root_opts["elk.layered.layering.strategy"] = "INTERACTIVE"

        elk_graph = {
            "id": "root",
            "layoutOptions": root_opts,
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
            raise RuntimeError(f"ELK layout failed (exit {proc.returncode}): {proc.stderr}")

        return json.loads(proc.stdout), ir_node_map, port_meta_map, edge_meta

    # Always keep horizontal LEFT -> RIGHT pipeline flow (matching paper figures
    # like CVA6 Figure 1 that sit horizontally across a portrait A4 page width).
    chosen_dir = "RIGHT"
    laid_out, ir_node_map, port_meta_map, edge_meta = _execute_direction("RIGHT")

    laid_nodes: dict[str, LaidOutNode] = {}
    laid_edges: list[LaidOutEdge] = []
    all_clks: set[str] = set()

    _collect_laid_out_scope(
        scope_dict=laid_out,
        offset_x=0.0,
        offset_y=0.0,
        ir_node_map=ir_node_map,
        port_meta_map=port_meta_map,
        edge_meta=edge_meta,
        laid_nodes=laid_nodes,
        laid_edges=laid_edges,
        all_clks=all_clks,
        config=config,
    )

    # Collision-free post-layout label placement for edges whose labels were deferred
    all_edge_segs_elk: list[list[tuple[Point, Point]]] = [
        list(zip(e.points, e.points[1:], strict=False)) for e in laid_edges
    ]
    placed_labels: list[LaidOutLabel] = [e.label for e in laid_edges if e.label is not None]
    for e_i, edge in enumerate(laid_edges):
        if edge.label is None and edge.label_text and edge.points:
            other_segs = [
                seg for j, segs in enumerate(all_edge_segs_elk) if j != e_i for seg in segs
            ]
            edge.label = _place_label_on_edge(
                edge.points,
                edge.label_text,
                laid_nodes,
                placed_labels,
                other_segments=other_segs,
            )

    total_w = float(laid_out.get("width", 800.0))
    total_h = float(laid_out.get("height", 600.0))
    if all_clks:
        total_h = max(total_h, total_h + 28.0)
    # Reserve bottom strip for block-role color legend
    total_h += 28.0

    # Compute CVA6-style pastel stage bands when pipeline partitioning is active
    stage_bands: list[dict[str, Any]] = []
    root_partitions = _compute_pipeline_partitions(ir.nodes, ir, config)
    if root_partitions:
        stage_names = {1: "IF (Fetch)", 2: "ID (Decode)", 3: "EX (Execute)", 4: "WB (Writeback)"}
        stage_colors = {1: "#f0fdf4", 2: "#f8fafc", 3: "#f0f9ff", 4: "#fdf2f8"}
        by_stage: dict[int, list[LaidOutNode]] = {}
        for nid, p_idx in root_partitions.items():
            if 1 <= p_idx <= 4 and nid in laid_nodes and laid_nodes[nid].kind != "io":
                by_stage.setdefault(p_idx, []).append(laid_nodes[nid])
        for p_idx in sorted(by_stage.keys()):
            grp = by_stage[p_idx]
            pad = 10.0
            if chosen_dir == "RIGHT":
                bx = max(8.0, min(n.x for n in grp) - pad)
                bx2 = min(total_w - 8.0, max(n.x + n.width for n in grp) + pad)
                by = 46.0 if io_stubs else 30.0
                by2 = total_h - (54.0 if io_stubs else (40.0 if all_clks else 12.0))
            else:
                bx = 10.0
                bx2 = total_w - 10.0
                by = max(30.0, min(n.y for n in grp) - pad)
                by2 = min(total_h - 12.0, max(n.y + n.height for n in grp) + pad)
            stage_bands.append(
                {
                    "stage": p_idx,
                    "label": stage_names.get(p_idx, f"Stage {p_idx}"),
                    "color": stage_colors.get(p_idx, "#f8fafc"),
                    "x": round(bx, 1),
                    "y": round(by, 1),
                    "width": round(max(20.0, bx2 - bx), 1),
                    "height": round(max(20.0, by2 - by), 1),
                }
            )

    return LayoutResult(
        module=ir.module,
        width=max(total_w, 320.0),
        height=max(total_h, 200.0),
        nodes=laid_nodes,
        edges=laid_edges,
        globals_summary=[g.to_dict() for g in ir.globals],
        all_clk_domains=sorted(all_clks),
        page_mode=config.layout.page,
        direction=chosen_dir,
        stage_bands=stage_bands,
        io_stubs=io_stubs,
    )
