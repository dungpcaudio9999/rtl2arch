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
class LayoutResult:
    """Single source of truth for SVG and Draw.io backends."""

    module: str
    width: float
    height: float
    nodes: dict[str, LaidOutNode] = field(default_factory=dict)
    edges: list[LaidOutEdge] = field(default_factory=list)
    globals_summary: list[dict[str, Any]] = field(default_factory=list)
    all_clk_domains: list[str] = field(default_factory=list)


def format_bundle_label(bundle: IRBundle, compact: bool = False) -> str:
    """Format bundle label per M3 spec."""
    if compact:
        return bundle.label
    if bundle.width_bwd > 0:
        return f"{bundle.label} [fwd {bundle.width_fwd}b / bwd {bundle.width_bwd}b]"
    if bundle.width_fwd > 0:
        return f"{bundle.label} [{bundle.width_fwd}b]"
    return bundle.label


def _node_title_lines(node: IRNode) -> list[str]:
    title = node.id
    if node.array and node.array.get("count", 1) > 1:
        title = f"{title} ×{node.array['count']}"
    subtitle = node.definition
    if node.params:
        p_str = ", ".join(f"{k}={v}" for k, v in sorted(node.params.items()))
        if len(p_str) > 36:
            p_str = p_str[:33] + "..."
        subtitle = f"{subtitle} #({p_str})"
    return [title, subtitle]


def _compute_node_size(
    node: IRNode, west_ports: int, east_ports: int, compact_child: bool = False
) -> tuple[float, float]:
    lines = _node_title_lines(node)
    max_text_len = max(len(line) for line in lines)
    if node.kind == "io":
        width = max(120.0, max_text_len * 8.0 + 36.0)
        port_rows = max(west_ports, east_ports, 1)
        height = max(54.0, 36.0 + port_rows * 22.0)
        return width, height
    if node.kind == "glue":
        width = max(90.0, max_text_len * 8.0 + 28.0)
        port_rows = max(west_ports, east_ports, 1)
        height = max(46.0, 28.0 + port_rows * 20.0)
        return width, height

    if compact_child:
        width = max(145.0, min(260.0, max_text_len * 7.2 + 32.0))
        port_rows = max(west_ports, east_ports, 1)
        height = max(54.0, 36.0 + port_rows * 18.0)
        return width, height

    width = max(170.0, max_text_len * 7.8 + 44.0)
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
        src_port_id = _ensure_port(src_gid, src_port_name, "EAST")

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
            dst_port_id = _ensure_port(dst_gid, dst_port_name, "WEST")

            eid = f"{parent_prefix}{b.id}_e{d_idx}"
            e_dict: dict[str, Any] = {
                "id": eid,
                "sources": [src_port_id],
                "targets": [dst_port_id],
            }
            if d_idx == 0:
                est_w = max(44.0, len(lbl_text) * (6.2 if not is_root else 6.8) + 10.0)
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



def _cluster_label(names: list[tuple[str, int]], total_w: int, max_tags: int = 2) -> str:
    ordered = [n for n, _w in sorted(names, key=lambda kv: (-kv[1], kv[0]))]
    shown = ordered[:max_tags]
    lbl = ", ".join(shown)
    if len(ordered) > max_tags:
        lbl += f" +{len(ordered) - max_tags}"
    return f"{lbl} [{total_w}b]" if total_w > 0 else lbl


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
) -> None:
    """Merge every bundle between the same (src, dst) pair into a single cluster edge."""
    groups: dict[tuple[str, str], list[IRBundle]] = {}
    for b in ir.bundles:
        if b.src not in scoped_id:
            continue
        for d in b.dsts if b.dsts else [b.dst]:
            if d in scoped_id and d != b.src:
                groups.setdefault((b.src, d), []).append(b)

    for idx, ((src, dst), blist) in enumerate(sorted(groups.items())):
        src_gid = scoped_id[src]
        dst_gid = scoped_id[dst]
        src_port_id = _ensure_port(src_gid, "", "EAST", key="out")
        dst_port_id = _ensure_port(dst_gid, "", "WEST", key=f"from:{src}")

        w_fwd = sum(b.width_fwd for b in blist)
        w_bwd = sum(b.width_bwd for b in blist)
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
            else _cluster_label(list(tag_w.items()), w_fwd + w_bwd)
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
        if is_root and lbl_text:
            # Inner edges stay unlabeled: the container would explode in size otherwise.
            e_dict["labels"] = [
                {
                    "id": f"{eid}_lbl",
                    "text": lbl_text,
                    "width": max(44.0, len(lbl_text) * 6.8 + 10.0),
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
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Recursively build ELK children and edges for a module scope."""
    if parent_ir_node_map is None:
        parent_ir_node_map = {}
    if port_meta_map is None:
        port_meta_map = {}
    if edge_meta is None:
        edge_meta = {}

    scope_nodes = [
        n for n in ir.nodes if is_root or n.kind in ("instance", "blackbox", "glue")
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

    if edge_mode == "detail":
        _emit_detail_edges(
            ir, scoped_id, config, use_compact, is_root, parent_prefix,
            container_id, _ensure_port, elk_edges, edge_meta,
        )
    else:
        _emit_aggregated_edges(
            ir, scoped_id, config, is_root, parent_prefix,
            container_id, _ensure_port, elk_edges, edge_meta,
        )

    elk_children: list[dict[str, Any]] = []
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
        if embed_here and child_ir is not None:
            nested_children, nested_edges = _build_elk_scope(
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
            )

        ports_raw = list(port_meta_map[gid].values())
        west_cnt = sum(1 for p in ports_raw if p["side"] == "WEST")
        east_cnt = sum(1 for p in ports_raw if p["side"] == "EAST")
        nw, nh = _compute_node_size(n, west_cnt, east_cnt, compact_child=not is_root)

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
        }
        if is_root:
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
            child_opts["elk.direction"] = "RIGHT"
            child_opts["elk.edgeRouting"] = "ORTHOGONAL"
            child_opts["elk.padding"] = "[top=48,left=20,bottom=20,right=20]"
            child_opts["elk.spacing.nodeNode"] = "28"
            child_opts["elk.layered.spacing.nodeNodeBetweenLayers"] = "64"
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

    return elk_children, elk_edges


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

    ir_node_map: dict[str, tuple[IRNode, str, str | None]] = {}
    port_meta_map: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    edge_meta: dict[str, dict[str, Any]] = {}

    elk_children, elk_edges = _build_elk_scope(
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
    )

    has_pins = bool(config.layout.pin)
    root_opts: dict[str, Any] = {
        "elk.algorithm": "layered",
        "elk.direction": "RIGHT",
        "elk.edgeRouting": "ORTHOGONAL",
        "elk.spacing.nodeNode": "42",
        "elk.spacing.edgeNode": "28",
        "elk.spacing.edgeEdge": "18",
        "elk.layered.spacing.nodeNodeBetweenLayers": "100",
        "elk.layered.spacing.edgeNodeBetweenLayers": "35",
        "elk.layered.spacing.edgeEdgeBetweenLayers": "18",
        "elk.padding": "[top=48,left=28,bottom=28,right=28]",
    }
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

    laid_out = json.loads(proc.stdout)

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
    )

    total_w = float(laid_out.get("width", 800.0))
    total_h = float(laid_out.get("height", 600.0))
    if all_clks:
        total_h = max(total_h, total_h + 44.0)

    return LayoutResult(
        module=ir.module,
        width=max(total_w, 320.0),
        height=max(total_h, 200.0),
        nodes=laid_nodes,
        edges=laid_edges,
        globals_summary=[g.to_dict() for g in ir.globals],
        all_clk_domains=sorted(all_clks),
    )
