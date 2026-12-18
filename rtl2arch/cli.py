"""Command-line interface for rtl2arch."""

from __future__ import annotations

import argparse
import sys

from rtl2arch.config import AVAILABLE_TEMPLATES
from rtl2arch.pipeline import run_from_ir, run_pipeline, run_project_pipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rtl2arch",
        description=(
            "Generate architecture block diagrams (SVG + Draw.io) from Verilog/SystemVerilog RTL."
        ),
    )
    parser.add_argument("files", nargs="*", help="RTL source files (.v, .sv)")
    parser.add_argument(
        "--project",
        help=(
            "Auto-discover RTL project directory (supports Bender.yml, FuseSoC *.core, "
            "*.f filelists, and fallback RTL scan; generates auto.f, IR JSON, diagrams, "
            "and run_commands.sh)"
        ),
    )
    parser.add_argument("-f", "--filelist", help="Path to filelist.f")
    parser.add_argument("--top", help="Top module name")
    parser.add_argument("--out", default="out", help="Output directory (default: out/)")
    parser.add_argument("--ir-dir", help="Optional separate directory for IR JSON files")
    parser.add_argument("--config", help="Optional rtl2arch.yaml configuration file")
    parser.add_argument(
        "--template",
        choices=list(AVAILABLE_TEMPLATES),
        default=None,
        help=(
            "Diagram template preset: cpu_pipeline (default), cpu_swimlane (Ariane/CVA6), "
            "cpu_banded (BOOM), soc (Cheshire/Carfield), microarch (stage datapath)"
        ),
    )
    parser.add_argument(
        "--depth", type=int, default=1, help="Hierarchy depth to render (default: 1)"
    )
    parser.add_argument("-I", "--incdir", action="append", default=[], help="Include directory")
    parser.add_argument("-D", "--define", action="append", default=[], help="Preprocessor macro")
    parser.add_argument(
        "--ignore-unknown-modules",
        action="store_true",
        help="Treat unresolved modules as blackbox nodes",
    )
    parser.add_argument(
        "--expand-arrays",
        action="store_true",
        help=(
            "Expand generate/instance arrays and same-definition groups "
            "instead of collapsing into ×N"
        ),
    )
    parser.add_argument(
        "--glue-mode",
        choices=["merge", "node", "collapse"],
        default=None,
        help=(
            "How to handle parent-level glue logic "
            "(default: merge = one shared logic block)"
        ),
    )
    parser.add_argument(
        "--keep-globals",
        action="store_true",
        help="Keep clock/reset/scan global nets in diagram instead of filtering",
    )
    parser.add_argument(
        "--compact-labels",
        action="store_true",
        help="Show concise bus labels without bit-width breakdown",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Disable IR caching",
    )
    parser.add_argument(
        "--netlistsvg",
        action="store_true",
        help="Also emit Yosys-compatible JSON for netlistsvg comparison",
    )
    parser.add_argument(
        "--from-ir",
        help="Render diagrams directly from an existing IR JSON file",
    )
    parser.add_argument(
        "--list-instances",
        action="store_true",
        help="Print instances found in the top module",
    )
    parser.add_argument(
        "--page",
        choices=["auto", "a4-portrait", "a4_portrait"],
        default=None,
        help="Page format target (default from config: a4_portrait)",
    )
    parser.add_argument(
        "--no-pipeline",
        action="store_true",
        help="Disable automatic pipeline stage partitioning",
    )
    parser.add_argument(
        "--child-layout",
        choices=["auto", "row", "column"],
        default=None,
        help="How submodules inside containers are arranged (default: auto)",
    )
    parser.add_argument(
        "--datapath",
        "--data-control-path",
        dest="datapath",
        action="store_true",
        help=(
            "Extract internal behavioral Data Path & Control Path blocks (Adder, Multiplier, "
            "Shifter, Comparator, MUX, FSM/Control, Registers) for leaf RTL modules"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    page_opt = args.page.replace("-", "_") if args.page else None
    pipeline_mode = "off" if args.no_pipeline else None

    if args.from_ir:
        outputs = run_from_ir(
            ir_file=args.from_ir,
            out_dir=args.out,
            config_path=args.config,
            template=args.template,
            compact_labels=True if args.compact_labels else None,
            emit_netlistsvg=args.netlistsvg,
            page=page_opt,
            pipeline_mode=pipeline_mode,
            child_layout=args.child_layout,
        )
    elif args.project:
        outputs = run_project_pipeline(
            project_dir=args.project,
            top=args.top,
            out_dir=args.out,
            ir_dir=args.ir_dir,
            config_path=args.config,
            template=args.template,
            incdirs=args.incdir,
            defines=args.define,
            depth=args.depth,
            ignore_unknown_modules=True,
            expand_arrays=args.expand_arrays,
            glue_mode=args.glue_mode,
            keep_globals=args.keep_globals,
            compact_labels=True if args.compact_labels else None,
            use_cache=not args.no_cache,
            emit_netlistsvg=args.netlistsvg,
            page=page_opt,
            pipeline_mode=pipeline_mode,
            child_layout=args.child_layout,
            datapath=args.datapath,
        )
    else:
        if not args.filelist and not args.files:
            parser.error(
                "Provide --project <dir>, -f <filelist.f>, RTL source files, or --from-ir."
            )
        outputs = run_pipeline(
            files=args.files,
            filelist=args.filelist,
            top=args.top,
            out_dir=args.out,
            ir_dir=args.ir_dir,
            config_path=args.config,
            template=args.template,
            incdirs=args.incdir,
            defines=args.define,
            depth=args.depth,
            ignore_unknown_modules=args.ignore_unknown_modules,
            expand_arrays=args.expand_arrays,
            glue_mode=args.glue_mode,
            keep_globals=args.keep_globals,
            compact_labels=True if args.compact_labels else None,
            use_cache=not args.no_cache,
            emit_netlistsvg=args.netlistsvg,
            page=page_opt,
            pipeline_mode=pipeline_mode,
            child_layout=args.child_layout,
            datapath=args.datapath,
        )

    top_ir = outputs.irs[outputs.top_module]
    if args.list_instances:
        for n in top_ir.nodes:
            if n.kind in ("instance", "blackbox"):
                print(f"{n.id}: {n.definition} ({n.kind})")

    if outputs.auto_filelist and outputs.runbook_file:
        print(
            f"rtl2arch: discovered project ({outputs.discovery_source}) -> "
            f"top={outputs.top_module}, template={outputs.inferred_template}"
        )
        print(f"rtl2arch: filelist={outputs.auto_filelist}")
        print(f"rtl2arch: runbook={outputs.runbook_file}")

    print(
        f"rtl2arch: rendered {len(outputs.irs)} module(s) -> "
        f"{len(outputs.svg_files)} SVG, {len(outputs.drawio_files)} Draw.io "
        f"(cache={'hit' if outputs.cache_hit else 'miss'})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
