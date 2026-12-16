"""Generate report.md summary for nodes, bundles, globals, CDC/RDC, and warnings."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from rtl2arch.ir.model import ModuleIR


def render_report(irs: dict[str, ModuleIR], top_module: str) -> str:
    """Render Markdown summary report across all generated hierarchy modules."""
    lines: list[str] = [
        f"# rtl2arch Report — `{top_module}`",
        "",
        f"Modules analyzed: **{len(irs)}**",
        "",
    ]

    for mod_name, ir in irs.items():
        node_kinds = Counter(n.kind for n in ir.nodes)
        bundle_kinds = Counter(b.source_kind for b in ir.bundles)
        cdc_bundles = [b for b in ir.bundles if b.crossing and b.crossing.get("cdc")]
        rdc_bundles = [b for b in ir.bundles if b.crossing and b.crossing.get("rdc")]

        lines.append(f"## Module `{mod_name}`")
        lines.append("")
        lines.append("### Summary")
        lines.append(f"- **Nodes ({len(ir.nodes)}):** {dict(sorted(node_kinds.items())) or '{}'}")
        lines.append(
            f"- **Bundles ({len(ir.bundles)}):** {dict(sorted(bundle_kinds.items())) or '{}'}"
        )
        lines.append(f"- **Filtered globals ({len(ir.globals)}):**")
        if ir.globals:
            for g in ir.globals:
                lines.append(f"  - `{g.net}` ({g.kind}, fanout={g.fanout})")
        else:
            lines.append("  - None")

        if cdc_bundles or rdc_bundles:
            lines.append("")
            lines.append("### Domain Crossings (CDC / RDC)")
            for b in cdc_bundles:
                cr = b.crossing or {}
                lines.append(
                    f"- **CDC** `{b.id}` (`{b.label}`): "
                    f"`{b.src}` {cr.get('src_clk')} → `{b.dst}` {cr.get('dst_clk')}"
                )
            for b in rdc_bundles:
                cr = b.crossing or {}
                lines.append(
                    f"- **RDC** `{b.id}` (`{b.label}`): "
                    f"`{b.src}` {cr.get('src_rst')} → `{b.dst}` {cr.get('dst_rst')}"
                )

        lines.append("")
        lines.append(f"### Warnings ({len(ir.warnings)})")
        if ir.warnings:
            for w in ir.warnings:
                detail = f" — {w.detail}" if w.detail else ""
                lines.append(f"- `[{w.code}]` `{w.where}`{detail}")
        else:
            lines.append("- None")
        lines.append("")

    return "\n".join(lines)


def write_report(irs: dict[str, ModuleIR], top_module: str, output_path: str | Path) -> Path:
    """Write report.md to disk."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_report(irs, top_module), encoding="utf-8")
    return out
