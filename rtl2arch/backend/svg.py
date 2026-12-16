"""SVG diagram renderer driven by ELK LayoutResult."""

from __future__ import annotations

from pathlib import Path

from lxml import etree

from rtl2arch.config import Rtl2ArchConfig, load_config
from rtl2arch.layout.elk_runner import LaidOutNode, LayoutResult

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"


def _domain_color_map(
    layout: LayoutResult, config: Rtl2ArchConfig
) -> dict[str, str]:
    palette = config.styles.domain_colors or ["#2563eb", "#059669", "#9333ea"]
    return {
        clk: palette[idx % len(palette)]
        for idx, clk in enumerate(layout.all_clk_domains)
    }


def _node_colors(
    node: LaidOutNode, dom_colors: dict[str, str]
) -> tuple[str, str, str]:
    """Return (fill, stroke, dasharray) for a node."""
    if node.kind == "io":
        return "#f1f5f9", "#475569", ""
    if node.kind == "glue":
        return "#fef9c3", "#ca8a04", ""
    if node.kind == "blackbox":
        stroke = dom_colors.get(node.domains_clk[0], "#64748b") if node.domains_clk else "#64748b"
        return "#f8fafc", stroke, "6,3"
    stroke = dom_colors.get(node.domains_clk[0], "#1e293b") if node.domains_clk else "#1e293b"
    return "#ffffff", stroke, ""


def _add_marker(defs: etree._Element, marker_id: str, color: str, reverse: bool = False) -> None:
    marker = etree.SubElement(
        defs,
        "marker",
        id=marker_id,
        viewBox="0 0 10 10",
        refX="1" if reverse else "9",
        refY="5",
        markerWidth="7",
        markerHeight="7",
        orient="auto",
    )
    d = "M 10 1 L 0 5 L 10 9 z" if reverse else "M 0 1 L 10 5 L 0 9 z"
    etree.SubElement(marker, "path", d=d, fill=color)


def _draw_node(
    nodes_grp: etree._Element,
    node: LaidOutNode,
    dom_colors: dict[str, str],
    container: bool = False,
) -> None:
    parent_el: etree._Element = nodes_grp
    if node.drill_down:
        parent_el = etree.SubElement(
            nodes_grp,
            "a",
            {f"{{{XLINK_NS}}}href": f"{node.drill_down}.svg"},
        )

    g = etree.SubElement(
        parent_el,
        "g",
        id=f"node_{node.id}",
        **{"data-x": f"{node.x:.1f}", "data-y": f"{node.y:.1f}"},
    )
    fill, stroke, dash = _node_colors(node, dom_colors)
    if container:
        fill = "#f1f5f9" if node.id.count("::") == 0 else "#e2e8f0"
    rect_attrs: dict[str, str] = {
        "x": f"{node.x:.1f}",
        "y": f"{node.y:.1f}",
        "width": f"{node.width:.1f}",
        "height": f"{node.height:.1f}",
        "rx": "8" if container else ("4" if node.kind != "glue" else "2"),
        "fill": fill,
        "stroke": stroke,
        "stroke-width": "2" if node.domains_clk else "1.5",
    }
    if dash:
        rect_attrs["stroke-dasharray"] = dash
    etree.SubElement(g, "rect", **rect_attrs)

    title_text = node.display_name or node.id
    if node.array and node.array.get("count", 1) > 1:
        title_text = f"{title_text} ×{node.array['count']}"
    t_x = node.x + 10 if container else node.x + node.width / 2
    anchor = "start" if container else "middle"
    t_el = etree.SubElement(
        g,
        "text",
        x=f"{t_x:.1f}",
        y=f"{node.y + 18:.1f}",
        **{"text-anchor": anchor, "class": "node-title"},
    )
    t_el.text = title_text

    sub_text = node.definition
    if node.params and node.parent_id is None:
        p_str = ", ".join(f"{k}={v}" for k, v in sorted(node.params.items()))
        if len(p_str) > 36:
            p_str = p_str[:33] + "..."
        sub_text = f"{sub_text} #({p_str})"
    if node.kind == "blackbox":
        sub_text = f"{sub_text} [blackbox]"
    s_el = etree.SubElement(
        g,
        "text",
        x=f"{t_x:.1f}",
        y=f"{node.y + 33:.1f}",
        **{"text-anchor": anchor, "class": "node-sub"},
    )
    s_el.text = sub_text

    # Ports
    for port in node.ports:
        etree.SubElement(
            g,
            "circle",
            cx=f"{port.x:.1f}",
            cy=f"{port.y:.1f}",
            r="2.8",
            fill="#334155",
        )
        px = port.x + 6 if port.side == "WEST" else port.x - 6
        anchor = "start" if port.side == "WEST" else "end"
        p_lbl = etree.SubElement(
            g,
            "text",
            x=f"{px:.1f}",
            y=f"{port.y + 3:.1f}",
            **{"text-anchor": anchor, "class": "port-lbl"},
        )
        p_lbl.text = port.name
        if not port.name:
            g.remove(p_lbl)


def render_svg(
    layout: LayoutResult,
    config: Rtl2ArchConfig | None = None,
) -> str:
    """Render LayoutResult to a well-formed SVG string."""
    if config is None:
        config = load_config()

    nsmap = {None: SVG_NS, "xlink": XLINK_NS}
    svg = etree.Element(
        "svg",
        nsmap=nsmap,
        width=f"{layout.width:.1f}",
        height=f"{layout.height:.1f}",
        viewBox=f"0 0 {layout.width:.1f} {layout.height:.1f}",
    )

    defs = etree.SubElement(svg, "defs")
    style = etree.SubElement(defs, "style")
    style.text = (
        "text { font-family: 'Inter', 'DejaVu Sans', Arial, sans-serif; } "
        ".node-title { font-size: 12px; font-weight: 700; fill: #0f172a; } "
        ".node-sub { font-size: 10px; fill: #475569; } "
        ".port-lbl { font-size: 9px; fill: #334155; } "
        ".edge-lbl { font-size: 10px; font-weight: 600; } "
        ".title-txt { font-size: 14px; font-weight: 700; fill: #0f172a; }"
    )

    # Background
    etree.SubElement(
        svg,
        "rect",
        x="0",
        y="0",
        width=f"{layout.width:.1f}",
        height=f"{layout.height:.1f}",
        fill="#fcfcfd",
    )

    # Header title
    title_el = etree.SubElement(svg, "text", x="16", y="24", **{"class": "title-txt"})
    title_el.text = f"Module: {layout.module}"

    # Create arrowhead markers per distinct edge color
    colors_seen: dict[str, str] = {}
    for edge in layout.edges:
        if edge.color not in colors_seen:
            slug = f"c{len(colors_seen)}"
            colors_seen[edge.color] = slug
            _add_marker(defs, f"arrow_{slug}", edge.color, reverse=False)
            _add_marker(defs, f"arrow_rev_{slug}", edge.color, reverse=True)

    dom_colors = _domain_color_map(layout, config)

    # Containers (instances drawn with their sub-modules inside) go first, outermost
    # first, so internal edges and child blocks are painted on top of them.
    cont_grp = etree.SubElement(svg, "g", id="containers")
    containers = [n for n in layout.nodes.values() if n.is_container]
    containers.sort(key=lambda n: n.id.count("::"))
    for node in containers:
        _draw_node(cont_grp, node, dom_colors, container=True)

    # Edges next (behind leaf nodes' borders)
    edges_grp = etree.SubElement(svg, "g", id="edges")
    for edge in layout.edges:
        if len(edge.points) < 2:
            continue
        pts_str = " ".join(f"{p.x:.1f},{p.y:.1f}" for p in edge.points)
        c_slug = colors_seen[edge.color]
        stroke_w = "2.2" if (edge.width_fwd + edge.width_bwd) > 1 else "1.4"
        attrs: dict[str, str] = {
            "id": f"edge_{edge.id}",
            "fill": "none",
            "stroke": edge.color,
            "stroke-width": stroke_w,
            "points": pts_str,
            "marker-end": f"url(#arrow_{c_slug})",
        }
        if edge.bidirectional:
            attrs["marker-start"] = f"url(#arrow_rev_{c_slug})"
        if edge.cdc or edge.rdc:
            attrs["stroke-dasharray"] = "6,3"
        etree.SubElement(edges_grp, "polyline", **attrs)

        for jpt in edge.junction_points:
            etree.SubElement(
                edges_grp,
                "circle",
                cx=f"{jpt.x:.1f}",
                cy=f"{jpt.y:.1f}",
                r="3.2",
                fill=edge.color,
            )

        if edge.label and edge.label.text:
            lbl = edge.label
            etree.SubElement(
                edges_grp,
                "rect",
                x=f"{lbl.x:.1f}",
                y=f"{lbl.y:.1f}",
                width=f"{lbl.width:.1f}",
                height=f"{lbl.height:.1f}",
                rx="3",
                fill="#ffffff",
                opacity="0.9",
                stroke="#e2e8f0",
                **{"stroke-width": "0.8"},
            )
            txt = etree.SubElement(
                edges_grp,
                "text",
                x=f"{lbl.x + lbl.width / 2:.1f}",
                y=f"{lbl.y + lbl.height * 0.72:.1f}",
                fill=edge.color,
                **{"text-anchor": "middle", "class": "edge-lbl"},
            )
            txt.text = edge.label.text

    nodes_grp = etree.SubElement(svg, "g", id="nodes")
    for node in layout.nodes.values():
        if not node.is_container:
            _draw_node(nodes_grp, node, dom_colors, container=False)

    # Clock domain legend (M5)
    if layout.all_clk_domains:
        legend_y = layout.height - 26.0
        lx = 16.0
        leg_grp = etree.SubElement(svg, "g", id="legend")
        lbl_h = etree.SubElement(
            leg_grp, "text", x=f"{lx:.1f}", y=f"{legend_y:.1f}", **{"class": "node-sub"}
        )
        lbl_h.text = "Clock domains:"
        lx += 92.0
        for clk in layout.all_clk_domains:
            c_col = dom_colors[clk]
            etree.SubElement(
                leg_grp,
                "rect",
                x=f"{lx:.1f}",
                y=f"{legend_y - 10:.1f}",
                width="12",
                height="12",
                fill="#ffffff",
                stroke=c_col,
                **{"stroke-width": "2"},
            )
            c_txt = etree.SubElement(
                leg_grp,
                "text",
                x=f"{lx + 17:.1f}",
                y=f"{legend_y:.1f}",
                **{"class": "node-sub"},
            )
            c_txt.text = clk
            lx += max(70.0, len(clk) * 6.5 + 32.0)

    raw_bytes: bytes = etree.tostring(
        svg, pretty_print=True, xml_declaration=True, encoding="utf-8"
    )
    return raw_bytes.decode("utf-8")


def write_svg(
    layout: LayoutResult,
    output_path: str | Path,
    config: Rtl2ArchConfig | None = None,
) -> Path:
    """Render and write SVG file."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_svg(layout, config=config), encoding="utf-8")
    return out
