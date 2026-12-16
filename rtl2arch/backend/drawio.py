"""Draw.io (.drawio mxGraphModel) renderer sharing exact coordinates with SVG."""

from __future__ import annotations

import html
from pathlib import Path

from lxml import etree

from rtl2arch.config import Rtl2ArchConfig, load_config
from rtl2arch.layout.elk_runner import LaidOutNode, LayoutResult


def _domain_color_map(
    layout: LayoutResult, config: Rtl2ArchConfig
) -> dict[str, str]:
    palette = config.styles.domain_colors or ["#2563eb", "#059669", "#9333ea"]
    return {
        clk: palette[idx % len(palette)]
        for idx, clk in enumerate(layout.all_clk_domains)
    }


def _node_style(node: LaidOutNode, dom_colors: dict[str, str]) -> str:
    if node.kind == "io":
        fill, stroke, dashed = "#f1f5f9", "#475569", "0"
    elif node.kind == "glue":
        fill, stroke, dashed = "#fef9c3", "#ca8a04", "0"
    elif node.kind == "blackbox":
        fill = "#f8fafc"
        stroke = dom_colors.get(node.domains_clk[0], "#64748b") if node.domains_clk else "#64748b"
        dashed = "1"
    else:
        fill = "#ffffff"
        stroke = dom_colors.get(node.domains_clk[0], "#1e293b") if node.domains_clk else "#1e293b"
        dashed = "0"

    stroke_w = "2" if node.domains_clk else "1"
    return (
        f"rounded=0;whiteSpace=wrap;html=1;fillColor={fill};"
        f"strokeColor={stroke};strokeWidth={stroke_w};dashed={dashed};"
        "verticalAlign=top;spacingTop=6;fontFamily=Helvetica;fontSize=11;"
    )


def _node_label_html(node: LaidOutNode) -> str:
    title = node.display_name or node.id
    if node.array and node.array.get("count", 1) > 1:
        title = f"{title} ×{node.array['count']}"
    sub = node.definition
    if node.params and node.parent_id is None:
        p_str = ", ".join(f"{k}={v}" for k, v in sorted(node.params.items()))
        if len(p_str) > 36:
            p_str = p_str[:33] + "..."
        sub = f"{sub} #({p_str})"
    if node.kind == "blackbox":
        sub = f"{sub} [blackbox]"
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
        pageWidth=f"{int(round(layout.width))}",
        pageHeight=f"{int(round(layout.height))}",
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

    # Vertices (exact same x, y, width, height as SVG)
    for nid, node in layout.nodes.items():
        cell_id = f"node_{nid}"
        label = _node_label_html(node)
        style = _node_style(node, dom_colors)
        if node.is_container:
            fill = "#f1f5f9" if node.id.count("::") == 0 else "#e2e8f0"
            style = style.replace("fillColor=#ffffff", f"fillColor={fill}")
            style += "align=left;spacingLeft=10;rounded=1;arcSize=4;container=1;"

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

        stroke_w = "2" if (edge.width_fwd + edge.width_bwd) > 1 else "1"
        dashed = "1" if (edge.cdc or edge.rdc) else "0"
        start_arrow = "classic" if edge.bidirectional else "none"
        style = (
            f"edgeStyle=orthogonalEdgeStyle;rounded=0;orthogonalLoop=1;jettySize=auto;html=1;"
            f"exitX={exit_x:.4f};exitY={exit_y:.4f};exitDx=0;exitDy=0;"
            f"entryX={entry_x:.4f};entryY={entry_y:.4f};entryDx=0;entryDy=0;"
            f"strokeColor={edge.color};strokeWidth={stroke_w};dashed={dashed};"
            f"endArrow=classic;startArrow={start_arrow};fontColor={edge.color};fontSize=10;"
        )
        ecell = etree.SubElement(
            root,
            "mxCell",
            id=f"edge_{edge.id}",
            value=edge.label_text,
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

    # Legend cells for clock domains (M5)
    if layout.all_clk_domains:
        legend_y = layout.height - 32.0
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
