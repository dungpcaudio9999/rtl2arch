"""SVG diagram renderer driven by ELK LayoutResult."""

from __future__ import annotations

from pathlib import Path

from lxml import etree

from rtl2arch.config import Rtl2ArchConfig, load_config
from rtl2arch.layout.elk_runner import IOStub, LaidOutEdge, LaidOutNode, LayoutResult, format_node_subtitle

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


_ROLE_PALETTE: dict[str, tuple[str, str]] = {
    "stage": ("#ffffff", "#334155"),    # White / Logic & Stage
    "alu": ("#ffffff", "#334155"),      # White / Compute
    "memory": ("#f0f9ff", "#0369a1"),   # Soft Sky / Memory & Cache
    "control": ("#ffffff", "#334155"),  # White / Control & CSR
    "mux": ("#f1f5f9", "#475569"),      # Light Slate / Mux & Glue
    "bus": ("#f1f5f9", "#0f172a"),      # Slate / System Bus & Crossbar
    "pipe_reg": ("#f8fafc", "#0f172a"), # Crisp Light / Pipeline Register
    "io": ("#f1f5f9", "#475569"),       # Light Slate / IO
    "blackbox": ("#f8fafc", "#64748b"), # Neutral / Blackbox
    "default": ("#ffffff", "#334155"),  # White / Default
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
    """Return ordered list of distinct block color roles used in the diagram."""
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


def _node_colors(
    node: LaidOutNode, dom_colors: dict[str, str]
) -> tuple[str, str, str]:
    """Return (fill, stroke, dasharray) distinguishing architectural roles by color."""
    role = node.shape
    if node.kind == "io":
        role = "io"
    elif node.kind == "glue":
        role = "mux"
    elif node.kind == "blackbox":
        role = "blackbox"

    fill, role_stroke = _ROLE_PALETTE.get(role, _ROLE_PALETTE["default"])
    dash = "6,3" if role == "blackbox" else ""
    stroke = dom_colors.get(node.domains_clk[0], role_stroke) if node.domains_clk else role_stroke
    return fill, stroke, dash


def _draw_node_shape(
    g: etree._Element,
    node: LaidOutNode,
    fill: str,
    stroke: str,
    dash: str,
    stroke_w: str,
    container: bool,
) -> None:
    """Render block shape; supports trapezoid for narrow muxes, vertical pipe_reg, and bus bars."""
    x, y, w, h = node.x, node.y, node.width, node.height
    if node.shape == "mux" and not container and w <= 70.0:
        # Hardware MUX trapezoid (left tall side -> right narrow side)
        inset = min(12.0, h * 0.22)
        pts = (
            f"{x:.1f},{y:.1f} {x + w:.1f},{y + inset:.1f} "
            f"{x + w:.1f},{y + h - inset:.1f} {x:.1f},{y + h:.1f}"
        )
        attrs: dict[str, str] = {
            "points": pts,
            "fill": fill,
            "stroke": stroke,
            "stroke-width": stroke_w,
        }
        if dash:
            attrs["stroke-dasharray"] = dash
        etree.SubElement(g, "polygon", **attrs)
        return

    attrs = {
        "x": f"{x:.1f}",
        "y": f"{y:.1f}",
        "width": f"{w:.1f}",
        "height": f"{h:.1f}",
        "rx": "0",
        "fill": fill,
        "stroke": stroke,
        "stroke-width": "2" if node.shape == "bus" else stroke_w,
    }
    if dash:
        attrs["stroke-dasharray"] = dash
    etree.SubElement(g, "rect", **attrs)

    if node.shape == "pipe_reg" and not container:
        # Subtle vertical center line for pipeline stage register (e.g. ID|EX)
        etree.SubElement(
            g,
            "line",
            x1=f"{x + w / 2.0:.1f}",
            y1=f"{y:.1f}",
            x2=f"{x + w / 2.0:.1f}",
            y2=f"{y + h:.1f}",
            stroke="#94a3b8",
            **{"stroke-width": "1", "stroke-dasharray": "3,2"},
        )

    if container:
        hdr_h = min(36.0, h * 0.38)
        etree.SubElement(
            g,
            "rect",
            x=f"{x:.1f}",
            y=f"{y:.1f}",
            width=f"{w:.1f}",
            height=f"{hdr_h:.1f}",
            rx="0",
            fill="#bfdbfe",
            opacity="0.6",
            stroke="none",
        )


def _add_marker(defs: etree._Element, marker_id: str, color: str, reverse: bool = False) -> None:
    marker = etree.SubElement(
        defs,
        "marker",
        id=marker_id,
        viewBox="0 0 10 10",
        refX="1" if reverse else "9",
        refY="5",
        markerWidth="5.5",
        markerHeight="5.5",
        orient="auto",
    )
    d = "M 10 1.5 L 0 5 L 10 8.5 z" if reverse else "M 0 1.5 L 10 5 L 0 8.5 z"
    etree.SubElement(marker, "path", d=d, fill=color)


_NARROW_CHARS = frozenset("iljI.,:;!|'tfr()[]1")
_WIDE_CHARS = frozenset("mwMW@%#")


def _approx_px(text: str, char_w: float) -> float:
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
    return total


def _fit_text_to_width(text: str, max_px: float, char_w: float) -> str:
    """Truncate text with ellipsis if its estimated pixel width exceeds max_px."""
    if not text or max_px <= 12.0 or _approx_px(text, char_w) <= max_px:
        return text
    ell_w = char_w * 0.9
    acc = 0.0
    out: list[str] = []
    for ch in text:
        cw = (
            char_w * 0.62
            if ch in _NARROW_CHARS
            else (char_w * 1.28 if ch in _WIDE_CHARS else (char_w * 1.12 if ch.isupper() else char_w))
        )
        if acc + cw + ell_w > max_px:
            break
        out.append(ch)
        acc += cw
    return ("".join(out).rstrip() + "…") if out else text[:1] + "…"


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
    stroke_w = "2" if node.domains_clk else "1.5"
    _draw_node_shape(g, node, fill, stroke, dash, stroke_w, container=container)

    title_text = node.display_name or node.id
    if node.array and node.array.get("count", 1) > 1:
        title_text = f"{title_text} ×{node.array['count']}"

    if node.shape == "pipe_reg" and not container:
        cx = node.x + node.width / 2.0
        cy = node.y + node.height / 2.0
        fitted_pipe = _fit_text_to_width(title_text, max(24.0, node.height - 12.0), char_w=7.2)
        t_el = etree.SubElement(
            g,
            "text",
            x=f"{cx:.1f}",
            y=f"{cy:.1f}",
            transform=f"rotate(-90 {cx:.1f} {cy:.1f})",
            **{"text-anchor": "middle", "dominant-baseline": "central", "class": "node-title"},
        )
        t_el.text = fitted_pipe
    elif node.shape == "mux" and not container and node.width <= 70.0:
        t_el = etree.SubElement(
            g,
            "text",
            x=f"{node.x + node.width / 2.0:.1f}",
            y=f"{node.y + node.height / 2.0 + 3.5:.1f}",
            **{"text-anchor": "middle", "class": "node-title"},
        )
        t_el.text = "MUX"
    else:
        t_x = node.x + 10 if container else node.x + node.width / 2
        anchor = "start" if container else "middle"
        max_text_w = max(24.0, node.width - (18.0 if container else 12.0))
        fitted_title = _fit_text_to_width(title_text, max_text_w, char_w=7.2)
        t_el = etree.SubElement(
            g,
            "text",
            x=f"{t_x:.1f}",
            y=f"{node.y + 18:.1f}",
            **{"text-anchor": anchor, "class": "node-title"},
        )
        t_el.text = fitted_title
        if fitted_title != title_text:
            tip = etree.SubElement(g, "title")
            tip.text = title_text

        sub_text = format_node_subtitle(
            node.definition,
            node.params,
            node.kind,
            include_params=node.parent_id is None,
        )
        if sub_text:
            fitted_sub = _fit_text_to_width(sub_text, max_text_w, char_w=5.8)
            s_el = etree.SubElement(
                g,
                "text",
                x=f"{t_x:.1f}",
                y=f"{node.y + 33:.1f}",
                **{"text-anchor": anchor, "class": "node-sub"},
            )
            s_el.text = fitted_sub

    # Port labels (only drawn when port has a non-empty name, e.g. detail mode)
    for port in node.ports:
        if not port.name:
            continue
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


def _shares_electrical_net(e1: LaidOutEdge, e2: LaidOutEdge) -> bool:
    return (
        bool(e1.src_port_id and e1.src_port_id == e2.src_port_id)
        or bool(e1.dst_port_id and e1.dst_port_id == e2.dst_port_id)
    )


def _build_edge_paths_with_jumps(
    edges: list[LaidOutEdge], jump_radius: float = 4.5
) -> list[str]:
    """Build SVG path 'd' strings for orthogonal edges with arc jumps at crossings."""
    vertical_segs: list[tuple[int, float, float, float]] = []
    junctions: list[tuple[float, float]] = []

    for idx, edge in enumerate(edges):
        for jpt in edge.junction_points:
            junctions.append((jpt.x, jpt.y))
        for p0, p1 in zip(edge.points, edge.points[1:], strict=False):
            if abs(p0.x - p1.x) < 1e-3 and abs(p0.y - p1.y) > 1e-3:
                vertical_segs.append((idx, p0.x, min(p0.y, p1.y), max(p0.y, p1.y)))

    def _near_junction(x: float, y: float) -> bool:
        return any(abs(x - jx) <= 2.5 and abs(y - jy) <= 2.5 for jx, jy in junctions)

    paths: list[str] = []
    for idx, edge in enumerate(edges):
        pts = edge.points
        if len(pts) < 2:
            paths.append("")
            continue

        cmds: list[str] = [f"M {pts[0].x:.1f} {pts[0].y:.1f}"]
        for p0, p1 in zip(pts, pts[1:], strict=False):
            is_horiz = abs(p0.y - p1.y) < 1e-3 and abs(p0.x - p1.x) > 1e-3
            if not is_horiz:
                cmds.append(f"L {p1.x:.1f} {p1.y:.1f}")
                continue

            y = p0.y
            x_min, x_max = min(p0.x, p1.x), max(p0.x, p1.x)
            raw_crossings: list[float] = []
            for v_idx, vx, vy_min, vy_max in vertical_segs:
                if v_idx == idx:
                    continue
                if _shares_electrical_net(edge, edges[v_idx]):
                    continue
                if x_min + 2.0 < vx < x_max - 2.0 and vy_min + 1.0 < y < vy_max - 1.0:
                    if not _near_junction(vx, y):
                        raw_crossings.append(vx)

            if not raw_crossings:
                cmds.append(f"L {p1.x:.1f} {p1.y:.1f}")
                continue

            going_right = p1.x > p0.x
            dir_sign = 1.0 if going_right else -1.0
            sweep = 1 if going_right else 0
            raw_crossings.sort(reverse=not going_right)

            # Deduplicate nearly identical crossing x-coordinates
            crossings: list[float] = []
            for cx in raw_crossings:
                if not crossings or abs(cx - crossings[-1]) > 0.5:
                    crossings.append(cx)

            cur_x = p0.x
            for c_i, cx in enumerate(crossings):
                avail_before = abs(cx - cur_x) - 0.5
                avail_end = abs(p1.x - cx) - 0.5
                avail_next = (
                    abs(crossings[c_i + 1] - cx) / 2.0 - 0.25
                    if c_i + 1 < len(crossings)
                    else avail_end
                )
                r = min(jump_radius, avail_before, avail_end, avail_next)
                if r >= 1.5:
                    x_start = cx - dir_sign * r
                    x_end = cx + dir_sign * r
                    cmds.append(
                        f"L {x_start:.1f} {y:.1f} "
                        f"A {r:.1f} {r:.1f} 0 0 {sweep} {x_end:.1f} {y:.1f}"
                    )
                    cur_x = x_end

            cmds.append(f"L {p1.x:.1f} {p1.y:.1f}")

        paths.append(" ".join(cmds))
    return paths


def _wrap_legend_rows(
    items: list[tuple[str, float]],
    start_x: float,
    max_x: float,
) -> list[list[tuple[str, float, float]]]:
    """Pack legend items into wrapped horizontal rows that stay inside [start_x, max_x]."""
    rows: list[list[tuple[str, float, float]]] = []
    cur_row: list[tuple[str, float, float]] = []
    lx = start_x
    for key, item_w in items:
        if cur_row and lx + item_w > max_x:
            rows.append(cur_row)
            cur_row = []
            lx = start_x
        cur_row.append((key, lx, item_w))
        lx += item_w
    if cur_row:
        rows.append(cur_row)
    return rows


def render_svg(
    layout: LayoutResult,
    config: Rtl2ArchConfig | None = None,
) -> str:
    """Render LayoutResult to a well-formed SVG string."""
    if config is None:
        config = load_config()

    roles = _present_roles(layout)
    role_items = [
        (r, max(68.0, len(_ROLE_LABELS.get(r, r)) * 5.6 + 28.0)) for r in roles
    ]
    clk_items = [
        (c, max(70.0, len(c) * 6.5 + 32.0)) for c in layout.all_clk_domains
    ]
    max_leg_x = max(240.0, layout.width - 16.0)
    role_rows = _wrap_legend_rows(role_items, start_x=64.0, max_x=max_leg_x) if role_items else []
    clk_rows = _wrap_legend_rows(clk_items, start_x=108.0, max_x=max_leg_x) if clk_items else []

    row_step = 18.0
    legend_block_h = 0.0
    if clk_rows:
        legend_block_h += len(clk_rows) * row_step + 4.0
    if role_rows:
        legend_block_h += len(role_rows) * row_step + 4.0

    content_bottom = 0.0
    for n in layout.nodes.values():
        content_bottom = max(content_bottom, n.y + n.height)
    for b in layout.stage_bands:
        content_bottom = max(content_bottom, float(b["y"]) + float(b["height"]))
    canvas_h = max(layout.height, content_bottom + legend_block_h + 16.0)

    nsmap = {None: SVG_NS, "xlink": XLINK_NS}
    if layout.page_mode == "a4_portrait":
        # Fit nicely across the 170mm printable width of a portrait A4 page (210mm - 2x20mm margins)
        phys_w = "170mm"
        phys_h = f"{170.0 * canvas_h / max(layout.width, 1.0):.1f}mm"
    else:
        phys_w = f"{layout.width:.1f}"
        phys_h = f"{canvas_h:.1f}"
    svg = etree.Element(
        "svg",
        nsmap=nsmap,
        width=phys_w,
        height=phys_h,
        viewBox=f"0 0 {layout.width:.1f} {canvas_h:.1f}",
    )

    defs = etree.SubElement(svg, "defs")
    style = etree.SubElement(defs, "style")
    style.text = (
        "text { font-family: 'Inter', 'DejaVu Sans', Arial, sans-serif; } "
        ".node-title { font-size: 11.5px; font-weight: 700; fill: #0f172a; } "
        ".node-sub { font-size: 9.5px; fill: #475569; } "
        ".port-lbl { font-size: 8.5px; fill: #334155; } "
        ".edge-lbl { font-size: 9px; font-weight: 600; } "
        ".stage-lbl { font-size: 10px; font-weight: 700; fill: #64748b; } "
        ".title-txt { font-size: 13px; font-weight: 700; fill: #0f172a; }"
    )

    # Background
    etree.SubElement(
        svg,
        "rect",
        x="0",
        y="0",
        width=f"{layout.width:.1f}",
        height=f"{canvas_h:.1f}",
        fill="#fcfcfd",
    )

    # Module Boundary Frame (like refs/ibex_diagram.svg & refs/cheshire.svg)
    frame_box: tuple[float, float, float, float] | None = layout.core_frame
    if frame_box is None and layout.io_stubs and layout.nodes:
        min_nx = min(n.x for n in layout.nodes.values())
        max_nx2 = max(n.x + n.width for n in layout.nodes.values())
        fx = max(62.0, min_nx - 18.0)
        fx2 = min(layout.width - 62.0, max_nx2 + 18.0)
        fy = 36.0
        fy2 = layout.height - 46.0
        frame_box = (fx, fy, max(40.0, fx2 - fx), max(40.0, fy2 - fy))
    if frame_box is not None:
        etree.SubElement(
            svg,
            "rect",
            id="module_frame",
            x=f"{frame_box[0]:.1f}",
            y=f"{frame_box[1]:.1f}",
            width=f"{frame_box[2]:.1f}",
            height=f"{frame_box[3]:.1f}",
            rx="0",
            fill="#f8fafc" if layout.core_frame is not None else "none",
            stroke="#334155",
            **{"stroke-width": "1.6"},
        )
        if layout.core_frame is not None:
            f_lbl = etree.SubElement(
                svg,
                "text",
                x=f"{frame_box[0] + 8.0:.1f}",
                y=f"{frame_box[1] + 15.0:.1f}",
                **{"text-anchor": "start", "class": "title-txt"},
            )
            f_lbl.text = layout.module

    # CVA6/Ibex-style pastel pipeline stage bands inside the core frame (sharp angular corners)
    if layout.stage_bands:
        bands_grp = etree.SubElement(svg, "g", id="pipeline_stages")
        for band in layout.stage_bands:
            etree.SubElement(
                bands_grp,
                "rect",
                x=f"{band['x']:.1f}",
                y=f"{band['y']:.1f}",
                width=f"{band['width']:.1f}",
                height=f"{band['height']:.1f}",
                rx="0",
                fill=str(band["color"]),
                stroke="#cbd5e1",
                **{"stroke-width": "0.8", "stroke-dasharray": "4,3"},
            )
            lbl_x = band["x"] + 6.0
            b_txt = etree.SubElement(
                bands_grp,
                "text",
                x=f"{lbl_x:.1f}",
                y=f"{band['y'] + 13.0:.1f}",
                **{"text-anchor": "start", "class": "stage-lbl"},
            )
            b_txt.text = str(band["label"])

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

    # Edges next: draw ALL wire paths first, then ALL edge labels on top so no wire
    # can ever paint over another edge's label text.
    edges_grp = etree.SubElement(svg, "g", id="edges")
    edge_paths_grp = etree.SubElement(edges_grp, "g", id="edge_paths")
    edge_labels_grp = etree.SubElement(edges_grp, "g", id="edge_labels")
    edge_paths = _build_edge_paths_with_jumps(layout.edges)
    for edge, path_d in zip(layout.edges, edge_paths, strict=False):
        if len(edge.points) < 2 or not path_d:
            continue
        c_slug = colors_seen[edge.color]
        total_bits = edge.width_fwd + edge.width_bwd
        stroke_w = "1.3" if total_bits >= 16 else "0.9"
        attrs: dict[str, str] = {
            "id": f"edge_{edge.id}",
            "fill": "none",
            "stroke": edge.color,
            "stroke-width": stroke_w,
            "d": path_d,
            "marker-end": f"url(#arrow_{c_slug})",
        }
        if edge.bidirectional:
            attrs["marker-start"] = f"url(#arrow_rev_{c_slug})"
        if edge.cdc or edge.rdc:
            attrs["stroke-dasharray"] = "6,3"
        elif edge.source_kind == "ctrl":
            attrs["stroke-dasharray"] = "4,2"
        etree.SubElement(edge_paths_grp, "path", **attrs)

        for jpt in edge.junction_points:
            etree.SubElement(
                edge_paths_grp,
                "circle",
                cx=f"{jpt.x:.1f}",
                cy=f"{jpt.y:.1f}",
                r="2.4",
                fill=edge.color,
            )

        if edge.label and edge.label.text:
            lbl = edge.label
            etree.SubElement(
                edge_labels_grp,
                "rect",
                x=f"{lbl.x:.1f}",
                y=f"{lbl.y:.1f}",
                width=f"{lbl.width:.1f}",
                height=f"{lbl.height:.1f}",
                rx="0",
                fill="#ffffff",
                opacity="0.96",
                stroke="#cbd5e1",
                **{"stroke-width": "0.6"},
            )
            txt = etree.SubElement(
                edge_labels_grp,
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

    # Tall vertical Left/Right External Interface Bars (matching refs/ibex_diagram.svg)
    if layout.interface_bars:
        _add_marker(defs, "arrow_if_bar", "#0f172a", reverse=False)
        _add_marker(defs, "arrow_if_bar_rev", "#0f172a", reverse=True)
        bars_grp = etree.SubElement(svg, "g", id="interface_bars")
        for bar in layout.interface_bars:
            etree.SubElement(
                bars_grp,
                "rect",
                x=f"{bar.x:.1f}",
                y=f"{bar.y:.1f}",
                width=f"{bar.width:.1f}",
                height=f"{bar.height:.1f}",
                rx="0",
                fill="#ffffff",
                stroke="#0f172a",
                **{"stroke-width": "1.4"},
            )
            cx = bar.x + bar.width / 2.0 + 3.5
            cy = bar.y + bar.height / 2.0
            b_txt = etree.SubElement(
                bars_grp,
                "text",
                x=f"{cx:.1f}",
                y=f"{cy:.1f}",
                transform=f"rotate(-90 {cx:.1f} {cy:.1f})",
                **{"text-anchor": "middle", "class": "node-sub"},
            )
            b_txt.text = bar.label
            for x1, y1, x2, y2, direction, _lbl in bar.connections:
                l_attrs: dict[str, str] = {
                    "stroke": "#0f172a",
                    "stroke-width": "1.3",
                }
                if direction == "inout":
                    l_attrs["marker-start"] = "url(#arrow_if_bar_rev)"
                    l_attrs["marker-end"] = "url(#arrow_if_bar)"
                elif direction == "in":
                    l_attrs["marker-end"] = "url(#arrow_if_bar)"
                else:
                    l_attrs["marker-end"] = "url(#arrow_if_bar)"
                etree.SubElement(
                    bars_grp,
                    "line",
                    x1=f"{x1:.1f}",
                    y1=f"{y1:.1f}",
                    x2=f"{x2:.1f}",
                    y2=f"{y2:.1f}",
                    **l_attrs,
                )

    # External I/O boundary arrows (like refs/ibex_diagram.svg & refs/cheshire.svg)
    if layout.io_stubs and frame_box is not None:
        _add_marker(defs, "arrow_io_stub", "#0f172a", reverse=False)
        _add_marker(defs, "arrow_io_stub_rev", "#0f172a", reverse=True)
        stubs_grp = etree.SubElement(svg, "g", id="io_stubs")
        fx, fy, fw, fh = frame_box
        fx2, fy2 = fx + fw, fy + fh
        top_nodes = [n for n in layout.nodes.values() if n.parent_id is None]

        def _path_blocked_vert(cx: float, ya: float, yb: float, skip_id: str) -> bool:
            ymin, ymax = min(ya, yb), max(ya, yb)
            for other in top_nodes:
                if other.id == skip_id:
                    continue
                if other.x - 2.0 <= cx <= other.x + other.width + 2.0:
                    if ymin + 1.0 < other.y + other.height and ymax - 1.0 > other.y:
                        return True
            return False

        for st in layout.io_stubs:
            node = layout.nodes.get(st.node_id)
            if node is None:
                continue
            near_left = abs(node.x - fx) <= 28.0
            near_right = abs((node.x + node.width) - fx2) <= 28.0
            l_attrs: dict[str, str] = {
                "stroke": "#0f172a",
                "stroke-width": "1.2",
            }
            if st.direction == "inout":
                l_attrs["marker-start"] = "url(#arrow_io_stub_rev)"
                l_attrs["marker-end"] = "url(#arrow_io_stub)"
            else:
                l_attrs["marker-end"] = "url(#arrow_io_stub)"

            cx = node.x + node.width / 2.0
            y_top_out = max(14.0, fy - 14.0)
            y_bot_out = min(layout.height - 34.0, fy2 + 14.0)
            dist_top = node.y - fy
            dist_bot = fy2 - (node.y + node.height)
            can_go_top = not _path_blocked_vert(cx, y_top_out, node.y - 1.0, node.id)
            can_go_bot = not _path_blocked_vert(cx, node.y + node.height + 1.0, y_bot_out, node.id)

            if near_left:
                cy = node.y + node.height / 2.0
                x_out = max(6.0, fx - 24.0)
                x1, x2 = (node.x, x_out) if st.direction == "out" else (x_out, node.x - 1.0)
                etree.SubElement(
                    stubs_grp, "line", x1=f"{x1:.1f}", y1=f"{cy:.1f}", x2=f"{x2:.1f}", y2=f"{cy:.1f}", **l_attrs
                )
                t = etree.SubElement(
                    stubs_grp, "text", x=f"{x_out:.1f}", y=f"{cy - 5.0:.1f}",
                    fill="#0f172a", **{"text-anchor": "start", "class": "port-lbl"},
                )
                t.text = st.label
            elif near_right:
                cy = node.y + node.height / 2.0
                x_out = min(layout.width - 6.0, fx2 + 24.0)
                x1, x2 = (x_out, node.x + node.width + 1.0) if st.direction == "in" else (node.x + node.width + 1.0, x_out)
                etree.SubElement(
                    stubs_grp, "line", x1=f"{x1:.1f}", y1=f"{cy:.1f}", x2=f"{x2:.1f}", y2=f"{cy:.1f}", **l_attrs
                )
                t = etree.SubElement(
                    stubs_grp, "text", x=f"{x_out:.1f}", y=f"{cy - 5.0:.1f}",
                    fill="#0f172a", **{"text-anchor": "end", "class": "port-lbl"},
                )
                t.text = st.label
            elif can_go_top and (dist_top <= dist_bot or not can_go_bot):
                y1, y2 = (node.y - 1.0, y_top_out) if st.direction == "out" else (y_top_out, node.y - 1.0)
                etree.SubElement(
                    stubs_grp, "line", x1=f"{cx:.1f}", y1=f"{y1:.1f}", x2=f"{cx:.1f}", y2=f"{y2:.1f}", **l_attrs
                )
                t = etree.SubElement(
                    stubs_grp, "text", x=f"{cx:.1f}", y=f"{y_top_out - 3.0:.1f}",
                    fill="#0f172a", **{"text-anchor": "middle", "class": "port-lbl"},
                )
                t.text = st.label
            elif can_go_bot:
                y1, y2 = (y_bot_out, node.y + node.height + 1.0) if st.direction == "in" else (node.y + node.height + 1.0, y_bot_out)
                etree.SubElement(
                    stubs_grp, "line", x1=f"{cx:.1f}", y1=f"{y1:.1f}", x2=f"{cx:.1f}", y2=f"{y2:.1f}", **l_attrs
                )
                t = etree.SubElement(
                    stubs_grp, "text", x=f"{cx:.1f}", y=f"{y_bot_out + 10.0:.1f}",
                    fill="#0f172a", **{"text-anchor": "middle", "class": "port-lbl"},
                )
                t.text = st.label

    # Wrapped Block-role color legend & Clock domain legend at the bottom (never overflows canvas)
    bottom_cursor = canvas_h - 10.0
    if role_rows:
        rleg_grp = etree.SubElement(svg, "g", id="role_legend")
        first_role_y = bottom_cursor - (len(role_rows) - 1) * row_step
        lbl_r = etree.SubElement(
            rleg_grp, "text", x="16.0", y=f"{first_role_y:.1f}", **{"class": "node-sub"}
        )
        lbl_r.text = "Legend:"
        for r_idx, r_row in enumerate(role_rows):
            ry = first_role_y + r_idx * row_step
            for role, lx, _ in r_row:
                r_fill, r_stroke = _ROLE_PALETTE[role]
                r_attrs: dict[str, str] = {
                    "x": f"{lx:.1f}",
                    "y": f"{ry - 9.0:.1f}",
                    "width": "11",
                    "height": "11",
                    "rx": "0",
                    "fill": r_fill,
                    "stroke": r_stroke,
                    "stroke-width": "1.3",
                }
                if role == "blackbox":
                    r_attrs["stroke-dasharray"] = "3,2"
                etree.SubElement(rleg_grp, "rect", **r_attrs)
                r_txt = etree.SubElement(
                    rleg_grp,
                    "text",
                    x=f"{lx + 15.0:.1f}",
                    y=f"{ry:.1f}",
                    **{"class": "node-sub"},
                )
                r_txt.text = _ROLE_LABELS.get(role, role)
        bottom_cursor = first_role_y - row_step - 4.0

    # Clock domain legend (M5) placed cleanly above the role legend if both exist
    if clk_rows:
        leg_grp = etree.SubElement(svg, "g", id="legend")
        first_clk_y = bottom_cursor - (len(clk_rows) - 1) * row_step
        lbl_h = etree.SubElement(
            leg_grp, "text", x="16.0", y=f"{first_clk_y:.1f}", **{"class": "node-sub"}
        )
        lbl_h.text = "Clock domains:"
        for r_idx, c_row in enumerate(clk_rows):
            cy = first_clk_y + r_idx * row_step
            for clk, lx, _ in c_row:
                c_col = dom_colors[clk]
                etree.SubElement(
                    leg_grp,
                    "rect",
                    x=f"{lx:.1f}",
                    y=f"{cy - 10:.1f}",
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
                    y=f"{cy:.1f}",
                    **{"class": "node-sub"},
                )
                c_txt.text = clk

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
