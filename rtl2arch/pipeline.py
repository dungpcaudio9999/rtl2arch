"""End-to-end rtl2arch pipeline orchestrator."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from rtl2arch.backend.drawio import write_drawio
from rtl2arch.backend.netlistsvg import write_netlistsvg_json
from rtl2arch.backend.svg import write_svg
from rtl2arch.cache import compute_cache_key, load_cached_irs, save_cached_irs
from rtl2arch.config import Rtl2ArchConfig, load_config
from rtl2arch.frontend.project_discovery import (
    discover_project,
    write_auto_filelist,
    write_run_commands,
)
from rtl2arch.frontend.slang_loader import ModuleExtraction, load_design
from rtl2arch.ir.model import ModuleIR
from rtl2arch.layout.elk_runner import LayoutResult, run_elk_layout
from rtl2arch.netgraph.builder import build_netgraph
from rtl2arch.netgraph.data_control_path import build_data_control_path_ir
from rtl2arch.report import write_report
from rtl2arch.rules.bundler import build_module_ir
from rtl2arch.rules.grouping import group_same_definition


@dataclass
class PipelineOutputs:
    """Artifacts produced by running rtl2arch."""

    top_module: str
    irs: dict[str, ModuleIR] = field(default_factory=dict)
    layouts: dict[str, LayoutResult] = field(default_factory=dict)
    ir_files: list[Path] = field(default_factory=list)
    svg_files: list[Path] = field(default_factory=list)
    drawio_files: list[Path] = field(default_factory=list)
    netlistsvg_files: list[Path] = field(default_factory=list)
    report_file: Path | None = None
    cache_hit: bool = False
    auto_filelist: Path | None = None
    runbook_file: Path | None = None
    discovery_source: str | None = None
    inferred_template: str | None = None


def _build_irs_recursive(
    mod: ModuleExtraction,
    config: Rtl2ArchConfig,
    glue_mode: str,
    keep_globals: bool,
    out_irs: dict[str, ModuleIR],
    datapath: bool = False,
) -> None:
    if mod.module not in out_irs:
        if datapath and len(mod.instances) <= 2 and mod.assigns:
            out_irs[mod.module] = build_data_control_path_ir(mod)
        else:
            ng = build_netgraph(mod, glue_mode=glue_mode)
            ir = build_module_ir(ng, config=config, keep_globals=keep_globals)
            out_irs[mod.module] = group_same_definition(ir, config.layout.group_same_def)
    for child_mod in mod.children.values():
        _build_irs_recursive(
            child_mod, config, glue_mode, keep_globals, out_irs, datapath=datapath
        )


def render_irs(
    irs: dict[str, ModuleIR],
    top_module: str,
    out_dir: str | Path,
    ir_dir: str | Path | None = None,
    config: Rtl2ArchConfig | None = None,
    compact_labels: bool | None = None,
    emit_netlistsvg: bool = False,
) -> PipelineOutputs:
    """Write IRs, run ELK layout, and emit SVG, Draw.io, report, and optional NetlistSVG JSON."""
    if config is None:
        config = load_config()

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    ir_path = Path(ir_dir) if ir_dir is not None else out_path / "ir"
    ir_path.mkdir(parents=True, exist_ok=True)

    result = PipelineOutputs(top_module=top_module, irs=irs)
    for mod_name, ir_doc in irs.items():
        ir_file = ir_path / f"{mod_name}.json"
        ir_file.write_text(ir_doc.to_json(), encoding="utf-8")
        result.ir_files.append(ir_file)

        layout = run_elk_layout(
            ir_doc, config=config, compact_labels=compact_labels, all_irs=irs
        )
        result.layouts[mod_name] = layout

        svg_file = write_svg(layout, out_path / f"{mod_name}.svg", config=config)
        drawio_file = write_drawio(layout, out_path / f"{mod_name}.drawio", config=config)
        result.svg_files.append(svg_file)
        result.drawio_files.append(drawio_file)

        if emit_netlistsvg:
            ns_file = write_netlistsvg_json(ir_doc, out_path / f"{mod_name}.netlistsvg.json")
            result.netlistsvg_files.append(ns_file)

    result.report_file = write_report(irs, top_module, out_path / "report.md")
    return result


def run_pipeline(
    files: list[str] | None = None,
    filelist: str | Path | None = None,
    top: str | None = None,
    out_dir: str | Path = "out",
    ir_dir: str | Path | None = None,
    config_path: str | Path | None = None,
    template: str | None = None,
    incdirs: list[str] | None = None,
    defines: list[str] | None = None,
    depth: int = 1,
    ignore_unknown_modules: bool = False,
    expand_arrays: bool = False,
    glue_mode: str | None = None,
    keep_globals: bool = False,
    compact_labels: bool | None = None,
    use_cache: bool = True,
    emit_netlistsvg: bool = False,
    page: str | None = None,
    pipeline_mode: str | None = None,
    child_layout: str | None = None,
    datapath: bool = False,
) -> PipelineOutputs:
    """Run full RTL -> NetGraph -> Rules -> IR -> ELK Layout -> SVG/Draw.io pipeline."""
    config = load_config(config_path, template=template)
    if page is not None:
        config.layout.page = page.replace("-", "_")
    if pipeline_mode is not None:
        config.layout.pipeline_mode = pipeline_mode
    if child_layout is not None:
        config.layout.child_layout = child_layout
    if expand_arrays:
        # Asking for every array element also means not folding sibling instances.
        config.layout.group_same_def = 0
    eff_glue = glue_mode if glue_mode is not None else config.layout.glue_mode
    eff_depth = max(depth, 1 + max(0, config.layout.embed_depth))
    file_list = list(files or [])

    out_path = Path(out_dir)
    cache_dir = out_path / ".rtl2arch_cache"
    flags = {
        "depth": eff_depth,
        "ignore_unknown_modules": ignore_unknown_modules,
        "expand_arrays": expand_arrays,
        "glue_mode": eff_glue,
        "keep_globals": keep_globals,
        "incdirs": list(incdirs or []),
        "defines": list(defines or []),
        "datapath": datapath,
    }
    cache_key = compute_cache_key(file_list, filelist, top, config, flags)

    irs: dict[str, ModuleIR] | None = None
    cache_hit = False
    if use_cache:
        irs = load_cached_irs(cache_dir, cache_key)
        if irs is not None:
            cache_hit = True

    if irs is None:
        design = load_design(
            files=file_list,
            filelist=filelist,
            top=top,
            incdirs=incdirs,
            defines=defines,
            ignore_unknown_modules=ignore_unknown_modules,
            expand_arrays=expand_arrays,
            depth=eff_depth,
        )
        irs = {}
        _build_irs_recursive(
            design.top_module,
            config=config,
            glue_mode=eff_glue,
            keep_globals=keep_globals,
            out_irs=irs,
            datapath=datapath,
        )
        if use_cache:
            save_cached_irs(cache_dir, cache_key, irs)

    top_name = top if top and top in irs else next(iter(irs.keys()))
    outputs = render_irs(
        irs=irs,
        top_module=top_name,
        out_dir=out_path,
        ir_dir=ir_dir,
        config=config,
        compact_labels=compact_labels,
        emit_netlistsvg=emit_netlistsvg,
    )
    outputs.cache_hit = cache_hit
    return outputs


def run_from_ir(
    ir_file: str | Path,
    out_dir: str | Path = "out",
    config_path: str | Path | None = None,
    template: str | None = None,
    compact_labels: bool | None = None,
    emit_netlistsvg: bool = False,
    page: str | None = None,
    pipeline_mode: str | None = None,
    child_layout: str | None = None,
) -> PipelineOutputs:
    """Render SVG/Draw.io/report directly from an existing IR JSON file."""
    config = load_config(config_path, template=template)
    if page is not None:
        config.layout.page = page.replace("-", "_")
    if pipeline_mode is not None:
        config.layout.pipeline_mode = pipeline_mode
    if child_layout is not None:
        config.layout.child_layout = child_layout
    ir_path = Path(ir_file)
    data = json.loads(ir_path.read_text(encoding="utf-8"))
    ir_doc = ModuleIR.from_dict(data)
    irs: dict[str, ModuleIR] = {ir_doc.module: ir_doc}
    if config.layout.embed_depth > 0:
        for sib in sorted(ir_path.parent.glob("*.json")):
            if sib.resolve() == ir_path.resolve():
                continue
            try:
                sib_doc = ModuleIR.from_dict(json.loads(sib.read_text(encoding="utf-8")))
                irs.setdefault(sib_doc.module, sib_doc)
            except Exception:
                continue
    return render_irs(
        irs=irs,
        top_module=ir_doc.module,
        out_dir=out_dir,
        config=config,
        compact_labels=compact_labels,
        emit_netlistsvg=emit_netlistsvg,
    )


def run_project_pipeline(
    project_dir: str | Path,
    top: str | None = None,
    out_dir: str | Path = "out",
    ir_dir: str | Path | None = None,
    config_path: str | Path | None = None,
    template: str | None = None,
    incdirs: list[str] | None = None,
    defines: list[str] | None = None,
    depth: int = 1,
    ignore_unknown_modules: bool = True,
    expand_arrays: bool = False,
    glue_mode: str | None = None,
    keep_globals: bool = False,
    compact_labels: bool | None = None,
    use_cache: bool = True,
    emit_netlistsvg: bool = False,
    page: str | None = None,
    pipeline_mode: str | None = None,
    child_layout: str | None = None,
    datapath: bool = False,
) -> PipelineOutputs:
    """Auto-discover an RTL project directory, emit auto.f + IR + diagrams + run_commands.sh."""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    disc = discover_project(project_dir)
    if incdirs:
        disc.incdirs.extend(Path(p).resolve() for p in incdirs)
    if defines:
        disc.defines.extend(defines)

    auto_f = write_auto_filelist(disc, out_path / "auto.f")
    eff_top = top or disc.inferred_top
    eff_template = template or disc.inferred_template

    outputs = run_pipeline(
        files=[],
        filelist=auto_f,
        top=eff_top,
        out_dir=out_path,
        ir_dir=ir_dir,
        config_path=config_path,
        template=eff_template,
        incdirs=[],
        defines=[],
        depth=depth,
        ignore_unknown_modules=ignore_unknown_modules,
        expand_arrays=expand_arrays,
        glue_mode=glue_mode,
        keep_globals=keep_globals,
        compact_labels=compact_labels,
        use_cache=use_cache,
        emit_netlistsvg=emit_netlistsvg,
        page=page,
        pipeline_mode=pipeline_mode,
        child_layout=child_layout,
        datapath=datapath,
    )
    runbook = write_run_commands(disc, outputs.top_module, eff_template, out_path)
    outputs.auto_filelist = auto_f
    outputs.runbook_file = runbook
    outputs.discovery_source = disc.source_kind
    outputs.inferred_template = eff_template
    return outputs
