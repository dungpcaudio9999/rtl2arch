"""Draw.io (.drawio mxGraphModel) renderer sharing exact coordinates with SVG."""

from __future__ import annotations

import html
from pathlib import Path

from lxml import etree

from rtl2arch.config import Rtl2ArchConfig, load_config
from rtl2arch.layout.elk_runner import LaidOutNode, LayoutResult, format_node_subtitle


def _domain_color_map(
    layout: LayoutResult, config: Rtl2ArchConfig
) -> dict[str, str]:
    palette = config.styles.domain_colors or ["#2563eb", "#059669", "#9333ea"]
    return {
        clk: palette[idx % len(palette)]
        for idx, clk in enumerate(layout.all_clk_domains)
    }


_ROLE_PALETTE: dict[str, tuple[str, str]] = {
    "stage": ("#ffffff", "#334155"),
    "alu": ("#ffffff", "#334155"),
    "memory": ("#f0f9ff", "#0369a1"),
    "control": ("#ffffff", "#334155"),
    "mux": ("#f1f5f9", "#475569"),
    "bus": ("#f1f5f9", "#0f172a"),
    "pipe_reg": ("#f8fafc", "#0f172a"),
    "io": ("#f1f5f9", "#475569"),
    "blackbox": ("#f8fafc", "#64748b"),
    "default": ("#ffffff", "#334155"),
}


_ROLE_LABELS: dict[str, str] = {
    "stage": "Pipeline Stage",
    "alu": "Compute / ALU",
    "memory": "Memory / Buffer",
    "control": "Control / CSR",
    "mux": "Mux / Glue",
    "bus": "System Bus / Xbar",
    "pipe_reg": "Pipeline Reg",
    "io": "I/O",
    "blackbox": "Blackbox",
    "default": "Submodule",
}


def _present_roles(layout: LayoutResult) -> list[str]:
    seen: set[str] = set()
    for node in layout.nodes.values():
        if node.is_container:
            continue
        role = node.shape
        if node.kind == "io":
            role = "io"
        elif node.kind == "glue":
            role = "mux"
        elif node.kind == "blackbox":
            role = "blackbox"
        if role in _ROLE_PALETTE:
            seen.add(role)
    order = ["stage", "alu", "memory", "control", "mux", "bus", "pipe_reg", "io", "blackbox", "default"]
    return [r for r in order if r in seen]


def _node_style(node: LaidOutNode, dom_colors: dict[str, str]) -> str:
    role = node.shape
    if node.kind == "io":
        role = "io"
    elif node.kind == "glue":
        role = "mux"
    elif node.kind == "blackbox":
        role = "blackbox"

    fill, role_stroke = _ROLE_PALETTE.get(role, _ROLE_PALETTE["default"])
    dashed = "1" if role == "blackbox" else "0"
    stroke = dom_colors.get(node.domains_clk[0], role_stroke) if node.domains_clk else role_stroke
    stroke_w = "2" if (node.domains_clk or role == "bus") else "1"
    shape_prefix = ""
    extra = ""
    if role == "mux" and not node.is_container and node.width <= 70.0:
        shape_prefix = "shape=trapezoid;perimeter=trapezoidPerimeter;direction=south;"
    elif role == "pipe_reg" and not node.is_container:
        extra = "horizontal=0;verticalAlign=middle;"
    return (
        f"{shape_prefix}rounded=0;whiteSpace=wrap;html=1;fillColor={fill};"
        f"strokeColor={stroke};strokeWidth={stroke_w};dashed={dashed};"
        f"{extra}verticalAlign=top;spacingTop=6;fontFamily=Helvetica;fontSize=11;"
    )


def _node_label_html(node: LaidOutNode) -> str:
    title = node.display_name or node.id
    if node.array and node.array.get("count", 1) > 1:
        title = f"{title} ×{node.array['count']}"
    sub = format_node_subtitle(
        node.definition,
        node.params,
        node.kind,
        include_params=node.parent_id is None,
    )
    return (
        f"<b>{html.escape(title)}</b><br/>"
        f"<font color='#475569' style='font-size:10px'>{html.escape(sub)}</font>"
    )


def render_drawio(
    layout: LayoutResult,
    config: Rtl2ArchConfig | None = None,
) -> str:
    """Render LayoutResult into a valid Draw.io mxfile XML string."""
    if config is None:
        config = load_config()

    mxfile = etree.Element("mxfile", host="rtl2arch", version="24.0.0")
    diagram = etree.SubElement(mxfile, "diagram", id=f"diag_{layout.module}", name=layout.module)
    page_w = 827 if layout.page_mode == "a4_portrait" else int(round(layout.width))
    page_h = 1169 if layout.page_mode == "a4_portrait" else int(round(layout.height))
    model = etree.SubElement(
        diagram,
        "mxGraphModel",
        dx="1200",
        dy="800",
        grid="1",
        gridSize="10",
        guides="1",
        tooltips="1",
        connect="1",
        arrows="1",
        fold="1",
        page="1",
        pageScale="1",
        pageWidth=str(page_w),
        pageHeight=str(page_h),
        math="0",
        shadow="0",
    )
    root = etree.SubElement(model, "root")
    etree.SubElement(root, "mxCell", id="0")
    etree.SubElement(root, "mxCell", id="1", parent="0")

    dom_colors = _domain_color_map(layout, config)
    port_lookup = {
        port.id: port
        for node in layout.nodes.values()
        for port in node.ports
    }

    # Core frame & Left/Right External Interface Bars (matching refs/ibex_diagram.svg)
    if layout.core_frame is not None:
        fx, fy, fw, fh = layout.core_frame
        fcell = etree.SubElement(
            root,
            "mxCell",
            id="module_frame",
            value=f"<b>{html.escape(layout.module)}</b>",
            style=(
                "rounded=0;whiteSpace=wrap;html=1;fillColor=#f8fafc;"
                "strokeColor=#334155;strokeWidth=1.5;verticalAlign=top;spacingTop=4;"
                "fontFamily=Helvetica;fontSize=12;"
            ),
            vertex="1",
            parent="1",
        )
        etree.SubElement(
            fcell,
            "mxGeometry",
            x=f"{fx:.1f}",
            y=f"{fy:.1f}",
            width=f"{fw:.1f}",
            height=f"{fh:.1f}",
            **{"as": "geometry"},
        )

    for b_idx, bar in enumerate(layout.interface_bars):
        bcell = etree.SubElement(
            root,
            "mxCell",
            id=f"ifbar_{b_idx}",
            value=html.escape(bar.label),
            style=(
                "rounded=0;whiteSpace=wrap;html=1;fillColor=#ffffff;"
                "strokeColor=#0f172a;strokeWidth=1.4;horizontal=0;"
                "fontFamily=Helvetica;fontSize=10;"
            ),
            vertex="1",
            parent="1",
        )
        etree.SubElement(
            bcell,
            "mxGeometry",
            x=f"{bar.x:.1f}",
            y=f"{bar.y:.1f}",
            width=f"{bar.width:.1f}",
            height=f"{bar.height:.1f}",
            **{"as": "geometry"},
        )

    # Vertices (exact same x, y, width, height as SVG)
    for nid, node in layout.nodes.items():
        cell_id = f"node_{nid}"
        label = _node_label_html(node)
        style = _node_style(node, dom_colors)
        if node.is_container:
            fill = "#f1f5f9" if node.id.count("::") == 0 else "#e2e8f0"
            style = style.replace("fillColor=#ffffff", f"fillColor={fill}")
            style = style.replace("fillColor=#eff6ff", f"fillColor={fill}")
            style += "align=left;spacingLeft=10;rounded=0;container=1;"

        if node.drill_down:
            uo = etree.SubElement(
                root,
                "UserObject",
                id=cell_id,
                label=label,
                link=f"{node.drill_down}.drawio",
            )
            cell = etree.SubElement(
                uo,
                "mxCell",
                style=style,
                vertex="1",
                parent="1",
            )
        else:
            cell = etree.SubElement(
                root,
                "mxCell",
                id=cell_id,
                value=label,
                style=style,
                vertex="1",
                parent="1",
            )

        etree.SubElement(
            cell,
            "mxGeometry",
            x=f"{node.x:.1f}",
            y=f"{node.y:.1f}",
            width=f"{node.width:.1f}",
            height=f"{node.height:.1f}",
            **{"as": "geometry"},
        )

    # Orthogonal edges with exact ELK waypoints & port anchors
    for edge in layout.edges:
        src_port = port_lookup.get(edge.src_port_id)
        dst_port = port_lookup.get(edge.dst_port_id)
        exit_x = src_port.rel_x if src_port else 1.0
        exit_y = src_port.rel_y if src_port else 0.5
        entry_x = dst_port.rel_x if dst_port else 0.0
        entry_y = dst_port.rel_y if dst_port else 0.5

        total_bits = edge.width_fwd + edge.width_bwd
        stroke_w = "1.2" if total_bits >= 16 else "0.8"
        dashed = "1" if (edge.cdc or edge.rdc) else "0"
        start_arrow = "classic" if edge.bidirectional else "none"
        style = (
            f"edgeStyle=orthogonalEdgeStyle;rounded=0;orthogonalLoop=1;jettySize=auto;html=1;"
            f"jumpStyle=arc;jumpSize=6;"
            f"exitX={exit_x:.4f};exitY={exit_y:.4f};exitDx=0;exitDy=0;"
            f"entryX={entry_x:.4f};entryY={entry_y:.4f};entryDx=0;entryDy=0;"
            f"strokeColor={edge.color};strokeWidth={stroke_w};dashed={dashed};"
            f"endArrow=classic;startArrow={start_arrow};endSize=4;startSize=4;"
            f"fontColor={edge.color};fontSize=9;"
        )
        ecell = etree.SubElement(
            root,
            "mxCell",
            id=f"edge_{edge.id}",
            value=edge.label.text if edge.label else "",
            style=style,
            edge="1",
            parent="1",
            source=f"node_{edge.src_node}",
            target=f"node_{edge.dst_node}",
        )
        geom = etree.SubElement(ecell, "mxGeometry", relative="1", **{"as": "geometry"})
        if edge.bend_points:
            arr = etree.SubElement(geom, "Array", **{"as": "points"})
            for bp in edge.bend_points:
                etree.SubElement(
                    arr,
                    "mxPoint",
                    x=f"{bp.x:.1f}",
                    y=f"{bp.y:.1f}",
                )

    # Local external I/O stubs (compact annotations matching SVG)
    if layout.io_stubs:
        for idx, st in enumerate(layout.io_stubs):
            node = layout.nodes.get(st.node_id)
            if node is None:
                continue
            is_in = st.direction == "in"
            sx = node.x + node.width / 2.0
            sy = (node.y - 24.0) if is_in else (node.y + node.height + 8.0)
            prefix = "↓ " if is_in else "↓ "
            scell = etree.SubElement(
                root,
                "mxCell",
                id=f"iostub_{idx}",
                value=f"{prefix}{st.label}",
                style=(
                    "text;html=1;align=center;verticalAlign=middle;resizable=0;"
                    "points=[];autosize=1;strokeColor=none;fillColor=none;"
                    "fontColor=#475569;fontSize=9;"
                ),
                vertex="1",
                parent="1",
            )
            etree.SubElement(
                scell,
                "mxGeometry",
                x=f"{sx - 36.0:.1f}",
                y=f"{sy:.1f}",
                width="72.0",
                height="16.0",
                **{"as": "geometry"},
            )

    # Block-role color legend at the bottom
    roles = _present_roles(layout)
    if roles:
        rleg_y = layout.height - 24.0
        lx = 16.0
        for idx, role in enumerate(roles):
            r_fill, r_stroke = _ROLE_PALETTE[role]
            r_label = _ROLE_LABELS.get(role, role)
            dashed = "1" if role == "blackbox" else "0"
            rcell = etree.SubElement(
                root,
                "mxCell",
                id=f"legend_role_{idx}",
                value=r_label,
                style=(
                    f"rounded=0;whiteSpace=wrap;html=1;fillColor={r_fill};"
                    f"strokeColor={r_stroke};strokeWidth=1.2;dashed={dashed};fontSize=9;"
                ),
                vertex="1",
                parent="1",
            )
            lw = max(64.0, len(r_label) * 6.0 + 14.0)
            etree.SubElement(
                rcell,
                "mxGeometry",
                x=f"{lx:.1f}",
                y=f"{rleg_y:.1f}",
                width=f"{lw:.1f}",
                height="18.0",
                **{"as": "geometry"},
            )
            lx += lw + 8.0

    # Legend cells for clock domains (M5)
    if layout.all_clk_domains:
        legend_y = (layout.height - 48.0) if roles else (layout.height - 28.0)
        lx = 16.0
        for idx, clk in enumerate(layout.all_clk_domains):
            c_col = dom_colors[clk]
            lcell = etree.SubElement(
                root,
                "mxCell",
                id=f"legend_clk_{idx}",
                value=clk,
                style=(
                    f"rounded=0;whiteSpace=wrap;html=1;fillColor=#ffffff;"
                    f"strokeColor={c_col};strokeWidth=2;fontSize=10;"
                ),
                vertex="1",
                parent="1",
            )
            lw = max(70.0, len(clk) * 7.0 + 18.0)
            etree.SubElement(
                lcell,
                "mxGeometry",
                x=f"{lx:.1f}",
                y=f"{legend_y:.1f}",
                width=f"{lw:.1f}",
                height="22.0",
                **{"as": "geometry"},
            )
            lx += lw + 10.0

    raw_bytes: bytes = etree.tostring(
        mxfile, pretty_print=True, xml_declaration=True, encoding="utf-8"
    )
    return raw_bytes.decode("utf-8")


def write_drawio(
    layout: LayoutResult,
    output_path: str | Path,
    config: Rtl2ArchConfig | None = None,
) -> Path:
    """Render and write .drawio file."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_drawio(layout, config=config), encoding="utf-8")
    return out
