"""Configuration loading and defaults for rtl2arch."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class BundleRule:
    """YAML bundle matching rule."""

    name: str
    match: str
    initiator_hint: str | None = None
    bus_type: str | None = None
    color: str | None = None


@dataclass
class GlobalsConfig:
    """Global net filtering configuration."""

    keep: list[str] = field(default_factory=list)
    extra_regex: list[str] = field(default_factory=list)
    fanout_ratio: float = 0.6


@dataclass
class StylesConfig:
    """Visual styling configuration for buses and clock domains."""

    bus_colors: dict[str, str] = field(
        default_factory=lambda: {
            "AXI": "#1f77b4",
            "APB": "#2ca02c",
            "AHB": "#9467bd",
            "default": "#334155",
            "cdc": "#dc2626",
            "rdc": "#d97706",
        }
    )
    domain_colors: list[str] = field(
        default_factory=lambda: [
            "#2563eb",
            "#059669",
            "#9333ea",
            "#db2777",
            "#ea580c",
            "#0891b2",
        ]
    )
    shapes: dict[str, str] = field(default_factory=dict)


AVAILABLE_TEMPLATES: tuple[str, ...] = (
    "cpu_pipeline",
    "cpu_swimlane",
    "cpu_banded",
    "soc",
    "microarch",
)


@dataclass
class LayoutConfig:
    """Layout configuration options."""

    template: str = "cpu_pipeline"  # cpu_pipeline | cpu_swimlane | cpu_banded | soc | microarch
    pin: dict[str, list[float]] = field(default_factory=dict)
    compact_labels: bool = False
    glue_mode: str = "merge"
    bundle_mode: str = "cluster"
    embed_depth: int = 1
    edge_mode: str = "aggregate"  # 'aggregate' (one edge per block pair) | 'detail'
    group_same_def: int = 4  # fold >= N sibling instances of one definition (0 = off)
    # Aggregate edge label: 'named' (bus names + width; unnamed wires add width only),
    # 'signals' (also list wire names), 'width' (width only), 'none'
    edge_labels: str = "named"
    page: str = "auto"  # 'auto' | 'a4_portrait'
    pipeline_mode: str = "auto"  # 'auto' | 'off'
    pipeline_stages: list[list[str]] = field(default_factory=list)
    child_layout: str = "auto"  # 'auto' (row in top/bot bands, column in stages) | 'row' | 'column'
    container_layout: dict[str, str] = field(default_factory=dict)
    min_edge_width: int = 0  # hide minor control edges narrower than N bits (0 = off)
    max_edges_per_node: int = 0  # cap displayed edges per node to top-K widest (0 = off)


@dataclass
class Rtl2ArchConfig:
    """Top-level rtl2arch configuration."""

    globals: GlobalsConfig = field(default_factory=GlobalsConfig)
    bundles: list[BundleRule] = field(default_factory=list)
    styles: StylesConfig = field(default_factory=StylesConfig)
    layout: LayoutConfig = field(default_factory=LayoutConfig)
    raw: dict[str, Any] = field(default_factory=dict)


def _default_config_path() -> Path:
    return Path(__file__).resolve().parent.parent / "configs" / "default.yaml"


def _template_config_path(template: str) -> Path:
    norm = template.strip().lower().replace("-", "_")
    return Path(__file__).resolve().parent.parent / "configs" / "templates" / f"{norm}.yaml"


def load_config(
    config_path: str | Path | None = None,
    template: str | None = None,
) -> Rtl2ArchConfig:
    """Load configuration from YAML, merged over default.yaml and optional template preset."""
    default_path = _default_config_path()
    base_data: dict[str, Any] = {}
    if default_path.exists():
        with default_path.open("r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh)
            if isinstance(loaded, dict):
                base_data = loaded

    if template is not None:
        norm_tpl = template.strip().lower().replace("-", "_")
        if norm_tpl not in AVAILABLE_TEMPLATES:
            raise ValueError(
                f"Unknown template '{template}'. Available: {', '.join(AVAILABLE_TEMPLATES)}"
            )
        tpl_path = _template_config_path(norm_tpl)
        if tpl_path.exists():
            with tpl_path.open("r", encoding="utf-8") as fh:
                tpl_data = yaml.safe_load(fh) or {}
            if isinstance(tpl_data, dict):
                base_data = _merge_dicts(base_data, tpl_data)
        base_data = _merge_dicts(base_data, {"layout": {"template": norm_tpl}})

    if config_path is not None:
        user_path = Path(config_path)
        with user_path.open("r", encoding="utf-8") as fh:
            user_data = yaml.safe_load(fh) or {}
        if not isinstance(user_data, dict):
            raise ValueError(f"Config file must be a YAML mapping: {config_path}")
        # If user YAML specifies a template and CLI didn't, apply template preset first
        if template is None:
            user_tpl = (user_data.get("layout") or {}).get("template")
            if user_tpl:
                norm_tpl = str(user_tpl).strip().lower().replace("-", "_")
                tpl_path = _template_config_path(norm_tpl)
                if tpl_path.exists():
                    with tpl_path.open("r", encoding="utf-8") as fh:
                        tpl_data = yaml.safe_load(fh) or {}
                    if isinstance(tpl_data, dict):
                        base_data = _merge_dicts(base_data, tpl_data)
        base_data = _merge_dicts(base_data, user_data)

    return _parse_config(base_data)


def _merge_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, val in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(val, dict):
            result[key] = _merge_dicts(result[key], val)
        else:
            result[key] = val
    return result


def _parse_config(data: dict[str, Any]) -> Rtl2ArchConfig:
    g_raw = data.get("globals") or {}
    globals_cfg = GlobalsConfig(
        keep=list(g_raw.get("keep") or []),
        extra_regex=list(g_raw.get("extra_regex") or []),
        fanout_ratio=float(g_raw.get("fanout_ratio", 0.6)),
    )

    bundle_rules: list[BundleRule] = []
    for item in data.get("bundles") or []:
        bundle_rules.append(
            BundleRule(
                name=str(item["name"]),
                match=str(item["match"]),
                initiator_hint=item.get("initiator_hint"),
                bus_type=item.get("bus_type"),
                color=item.get("color"),
            )
        )

    s_raw = data.get("styles") or {}
    default_styles = StylesConfig()
    bus_colors = dict(default_styles.bus_colors)
    bus_colors.update(s_raw.get("bus_colors") or {})
    domain_colors = list(s_raw.get("domain_colors") or default_styles.domain_colors)
    shapes_raw = s_raw.get("shapes") or {}
    shapes = {str(k): str(v) for k, v in shapes_raw.items()}
    styles_cfg = StylesConfig(
        bus_colors=bus_colors, domain_colors=domain_colors, shapes=shapes
    )

    l_raw = data.get("layout") or {}
    pin_raw = l_raw.get("pin") or {}
    pins = {str(k): [float(v[0]), float(v[1])] for k, v in pin_raw.items() if len(v) >= 2}
    stages_raw = l_raw.get("pipeline_stages") or []
    pipeline_stages = [[str(item) for item in grp] for grp in stages_raw if isinstance(grp, list)]
    page_val = str(l_raw.get("page", "auto")).replace("-", "_")
    tpl_val = str(l_raw.get("template", "cpu_pipeline")).strip().lower().replace("-", "_")
    layout_cfg = LayoutConfig(
        template=tpl_val,
        pin=pins,
        compact_labels=bool(l_raw.get("compact_labels", False)),
        glue_mode=str(l_raw.get("glue_mode", "merge")),
        bundle_mode=str(l_raw.get("bundle_mode", "cluster")),
        embed_depth=int(l_raw.get("embed_depth", 1)),
        edge_mode=str(l_raw.get("edge_mode", "aggregate")),
        group_same_def=int(l_raw.get("group_same_def", 4)),
        edge_labels=str(l_raw.get("edge_labels", "named")),
        page=page_val,
        pipeline_mode=str(l_raw.get("pipeline_mode", "auto")),
        pipeline_stages=pipeline_stages,
        child_layout=str(l_raw.get("child_layout", "auto")),
        container_layout={
            str(k): str(v) for k, v in (l_raw.get("container_layout") or {}).items()
        },
        min_edge_width=int(l_raw.get("min_edge_width", 0)),
        max_edges_per_node=int(l_raw.get("max_edges_per_node", 0)),
    )

    return Rtl2ArchConfig(
        globals=globals_cfg,
        bundles=bundle_rules,
        styles=styles_cfg,
        layout=layout_cfg,
        raw=data,
    )
