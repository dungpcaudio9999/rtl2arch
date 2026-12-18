"""Automatic RTL project discovery: Bender.yml, FuseSoC .core, .f filelists, and smart fallback scan.

Given only a project directory path, this module:
1. Detects RTL sources, include directories, and preprocessor defines from:
   - Bender.yml (PULP / CVA6 / Cheshire / Carfield)
   - FuseSoC *.core (Ibex / OpenTitan)
   - Existing *.f / flist* files
   - Fallback recursive RTL scan excluding verification/simulation directories
2. Orders files cleanly for compilation: packages (topologically sorted) -> interfaces -> modules.
3. Emits a standardized, reusable `<out>/auto.f` filelist.
4. Infers the best top-level module (via instantiation graph) and diagram template if not specified.
5. Emits a `<out>/run_commands.sh` runbook with ready-to-run commands and flags.
"""

from __future__ import annotations

import re
import shlex
import stat
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

# Directories excluded during fallback RTL scanning
_EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        "node_modules",
        "tb",
        "test",
        "tests",
        "testbench",
        "dv",
        "sim",
        "simulation",
        "verif",
        "verification",
        "formal",
        "fv",
        "fpga",
        "syn",
        "synth",
        "docs",
        "doc",
        "build",
        "out",
        "output",
        "sw",
        "software",
        "scripts",
        "ci",
        "spyglass",
        "lint",
    }
)

_RTL_SRC_EXTS = frozenset({".sv", ".v"})
_RTL_HDR_EXTS = frozenset({".svh", ".vh"})

_PKG_DEF_RE = re.compile(r"\bpackage\s+(?:automatic\s+|static\s+)?([A-Za-z_]\w*)\s*;")
_PKG_IMPORT_RE = re.compile(r"\bimport\s+([A-Za-z_]\w*)\s*::")
_IF_DEF_RE = re.compile(r"\binterface\s+(?:automatic\s+|static\s+)?([A-Za-z_]\w*)\b")
_MOD_DEF_RE = re.compile(r"\bmodule\s+(?:automatic\s+|static\s+)?([A-Za-z_]\w*)\b")
_INST_RE = re.compile(
    r"^\s*([A-Za-z_]\w*)\s*(?:#\s*\(.*?\)\s*)?([A-Za-z_]\w*)\s*\(",
    re.MULTILINE | re.DOTALL,
)
_SV_KEYWORDS = frozenset(
    {
        "module",
        "endmodule",
        "interface",
        "package",
        "function",
        "task",
        "begin",
        "end",
        "if",
        "else",
        "for",
        "while",
        "case",
        "casex",
        "casez",
        "generate",
        "endgenerate",
        "always",
        "always_ff",
        "always_comb",
        "always_latch",
        "assign",
        "wire",
        "reg",
        "logic",
        "input",
        "output",
        "inout",
        "parameter",
        "localparam",
        "typedef",
        "struct",
        "enum",
        "return",
        "assert",
        "assume",
        "cover",
        "property",
        "sequence",
        "clocking",
        "initial",
        "final",
        "forever",
        "repeat",
        "foreach",
    }
)

_SIM_TARGET_RE = re.compile(
    r"(?:^|[_\-\W])(test|tb|sim|simulation|verif|dv|formal|lint|fpga|bench)(?:$|[_\-\W])",
    re.IGNORECASE,
)


@dataclass
class ProjectDiscoveryResult:
    """Discovered RTL project metadata, ordered files, and inferred settings."""

    project_dir: Path
    source_kind: str  # "bender" | "fusesoc" | "filelist" | "scan"
    manifest_path: Path | None = None
    files: list[Path] = field(default_factory=list)
    incdirs: list[Path] = field(default_factory=list)
    defines: list[str] = field(default_factory=list)
    inferred_top: str | None = None
    top_candidates: list[str] = field(default_factory=list)
    inferred_template: str = "cpu_pipeline"
    auto_filelist_path: Path | None = None
    runbook_path: Path | None = None


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    text = re.sub(r"//[^\n]*", "", text)
    return text


def _dedup_paths(paths: list[Path]) -> list[Path]:
    seen: set[Path] = set()
    out: list[Path] = []
    for p in paths:
        rp = p.resolve()
        if rp not in seen:
            seen.add(rp)
            out.append(rp)
    return out


def _dedup_strs(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for s in items:
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


# ---------------------------------------------------------------------------
# 1. Manifest Parsers: Bender.yml, FuseSoC *.core, *.f filelist
# ---------------------------------------------------------------------------


def _parse_bender_target_expr(expr: str) -> bool:
    """Return False if a Bender target expression is clearly simulation/test-only."""
    if not expr:
        return True
    # Expressions like "not(simulation)" or "all(rtl, not(test))" are RTL targets
    cleaned = re.sub(r"not\s*\([^)]*\)", "", expr)
    if _SIM_TARGET_RE.search(cleaned):
        return False
    return True


def _collect_bender_entries(
    entries: Any,
    base_dir: Path,
    files: list[Path],
    incdirs: list[Path],
    defines: list[str],
) -> None:
    if not isinstance(entries, list):
        return
    for item in entries:
        if isinstance(item, str):
            p = (base_dir / item).resolve()
            if p.exists() and p.is_file() and p.suffix.lower() in _RTL_SRC_EXTS:
                files.append(p)
        elif isinstance(item, dict):
            target = str(item.get("target", ""))
            if target and not _parse_bender_target_expr(target):
                continue
            for inc in item.get("include_dirs", []) or []:
                ip = (base_dir / str(inc)).resolve()
                if ip.exists() and ip.is_dir():
                    incdirs.append(ip)
            raw_defs = item.get("defines", {}) or {}
            if isinstance(raw_defs, dict):
                for k, v in raw_defs.items():
                    defines.append(f"{k}={v}" if v is not None else str(k))
            elif isinstance(raw_defs, list):
                for d in raw_defs:
                    defines.append(str(d))
            _collect_bender_entries(item.get("files", []), base_dir, files, incdirs, defines)


def _discover_from_bender(project_dir: Path) -> ProjectDiscoveryResult | None:
    bender_yml = project_dir / "Bender.yml"
    if not bender_yml.is_file():
        return None
    try:
        data = yaml.safe_load(bender_yml.read_text(encoding="utf-8")) or {}
    except Exception:
        return None
    if not isinstance(data, dict):
        return None

    files: list[Path] = []
    incdirs: list[Path] = []
    defines: list[str] = []
    _collect_bender_entries(data.get("sources", []), project_dir, files, incdirs, defines)

    # Also collect any .svh/.vh directories under project_dir as fallback incdirs
    if not files:
        return None
    return ProjectDiscoveryResult(
        project_dir=project_dir,
        source_kind="bender",
        manifest_path=bender_yml.resolve(),
        files=_dedup_paths(files),
        incdirs=_dedup_paths(incdirs),
        defines=_dedup_strs(defines),
    )


def _discover_from_fusesoc(project_dir: Path) -> ProjectDiscoveryResult | None:
    # Prefer top-level *.core files (not in excluded dirs)
    core_files = sorted(
        p
        for p in project_dir.glob("*.core")
        if p.is_file()
    )
    if not core_files:
        core_files = sorted(
            p
            for p in project_dir.rglob("*.core")
            if p.is_file() and not any(part.lower() in _EXCLUDED_DIRS for part in p.relative_to(project_dir).parts[:-1])
        )
    if not core_files:
        return None

    files: list[Path] = []
    incdirs: list[Path] = []
    defines: list[str] = []
    primary_core = core_files[0]

    for cf in core_files:
        try:
            raw = cf.read_text(encoding="utf-8")
            # Strip CAPI=2: header line if present
            lines = [ln for ln in raw.splitlines() if not ln.strip().startswith("CAPI=")]
            data = yaml.safe_load("\n".join(lines)) or {}
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        filesets = data.get("filesets", {}) or {}
        if not isinstance(filesets, dict):
            continue
        base_dir = cf.parent
        for fs_name, fs_body in filesets.items():
            if not isinstance(fs_body, dict):
                continue
            if _SIM_TARGET_RE.search(str(fs_name)):
                continue
            fs_type = str(fs_body.get("file_type", ""))
            for entry in fs_body.get("files", []) or []:
                is_inc = False
                if isinstance(entry, str):
                    rel = entry
                    ftype = fs_type
                elif isinstance(entry, dict):
                    rel = next(iter(entry.keys()))
                    meta = entry[rel] if isinstance(entry[rel], dict) else {}
                    is_inc = bool(meta.get("is_include_file", False))
                    ftype = str(meta.get("file_type", fs_type))
                else:
                    continue
                p = (base_dir / rel).resolve()
                if not p.exists() or not p.is_file():
                    continue
                if is_inc or p.suffix.lower() in _RTL_HDR_EXTS:
                    incdirs.append(p.parent)
                elif p.suffix.lower() in _RTL_SRC_EXTS or "verilog" in ftype.lower():
                    files.append(p)

    if not files:
        return None
    return ProjectDiscoveryResult(
        project_dir=project_dir,
        source_kind="fusesoc",
        manifest_path=primary_core.resolve(),
        files=_dedup_paths(files),
        incdirs=_dedup_paths(incdirs),
        defines=_dedup_strs(defines),
    )


def _parse_filelist_file(
    flist: Path,
    files: list[Path],
    incdirs: list[Path],
    defines: list[str],
    visited: set[Path],
) -> None:
    rp = flist.resolve()
    if rp in visited or not rp.is_file():
        return
    visited.add(rp)
    base_dir = rp.parent
    for raw_line in rp.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.split("//", 1)[0].split("#", 1)[0].strip()
        if not line:
            continue
        tokens = shlex.split(line)
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok.startswith("+incdir+"):
                for inc in tok[len("+incdir+") :].split("+"):
                    if inc:
                        ip = (base_dir / inc).resolve()
                        if ip.exists():
                            incdirs.append(ip)
            elif tok in ("-I", "+incdir") and i + 1 < len(tokens):
                i += 1
                ip = (base_dir / tokens[i]).resolve()
                if ip.exists():
                    incdirs.append(ip)
            elif tok.startswith("+define+"):
                for d in tok[len("+define+") :].split("+"):
                    if d:
                        defines.append(d)
            elif tok == "-D" and i + 1 < len(tokens):
                i += 1
                defines.append(tokens[i])
            elif tok in ("-f", "-F") and i + 1 < len(tokens):
                i += 1
                _parse_filelist_file((base_dir / tokens[i]).resolve(), files, incdirs, defines, visited)
            elif not tok.startswith("-") and not tok.startswith("+"):
                p = (base_dir / tok).resolve()
                if p.is_file() and p.suffix.lower() in _RTL_SRC_EXTS:
                    files.append(p)
            i += 1


def _discover_from_filelist(project_dir: Path) -> ProjectDiscoveryResult | None:
    candidates: list[Path] = []
    for pat in ("*.f", "rtl/*.f", "src/*.f", "flist*", "rtl/flist*"):
        for p in sorted(project_dir.glob(pat)):
            if p.is_file() and not _SIM_TARGET_RE.search(p.stem):
                candidates.append(p)
    if not candidates:
        return None

    chosen = candidates[0]
    files: list[Path] = []
    incdirs: list[Path] = []
    defines: list[str] = []
    _parse_filelist_file(chosen, files, incdirs, defines, visited=set())
    if not files:
        return None
    return ProjectDiscoveryResult(
        project_dir=project_dir,
        source_kind="filelist",
        manifest_path=chosen.resolve(),
        files=_dedup_paths(files),
        incdirs=_dedup_paths(incdirs),
        defines=_dedup_strs(defines),
    )


def _discover_by_scan(project_dir: Path) -> ProjectDiscoveryResult:
    files: list[Path] = []
    incdirs: list[Path] = []
    for p in sorted(project_dir.rglob("*")):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(project_dir).parts[:-1]
        if any(part.lower() in _EXCLUDED_DIRS for part in rel_parts):
            continue
        ext = p.suffix.lower()
        if ext in _RTL_SRC_EXTS:
            files.append(p.resolve())
        elif ext in _RTL_HDR_EXTS:
            incdirs.append(p.parent.resolve())
    return ProjectDiscoveryResult(
        project_dir=project_dir,
        source_kind="scan",
        manifest_path=None,
        files=_dedup_paths(files),
        incdirs=_dedup_paths(incdirs),
        defines=[],
    )


# ---------------------------------------------------------------------------
# 2. Dependency-Aware File Ordering (Packages -> Interfaces -> Modules)
# ---------------------------------------------------------------------------


def _order_rtl_files(files: list[Path]) -> list[Path]:
    """Order RTL files so packages come first (topologically sorted), then interfaces, then modules."""
    pkg_files: list[Path] = []
    if_files: list[Path] = []
    mod_files: list[Path] = []

    pkg_to_file: dict[str, Path] = {}
    file_imports: dict[Path, set[str]] = defaultdict(set)

    for f in files:
        try:
            txt = _strip_comments(f.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            mod_files.append(f)
            continue
        pkgs = _PKG_DEF_RE.findall(txt)
        imports = set(_PKG_IMPORT_RE.findall(txt))
        file_imports[f] = imports
        if pkgs or f.stem.endswith("_pkg"):
            pkg_files.append(f)
            for pk in pkgs:
                pkg_to_file[pk] = f
        elif _IF_DEF_RE.search(txt) and not _MOD_DEF_RE.search(txt):
            if_files.append(f)
        else:
            mod_files.append(f)

    # Topological sort of package files by import dependencies
    ordered_pkgs: list[Path] = []
    visited: set[Path] = set()
    in_stack: set[Path] = set()

    def _visit(pf: Path) -> None:
        if pf in visited or pf in in_stack:
            return
        in_stack.add(pf)
        for imp in sorted(file_imports.get(pf, set())):
            dep = pkg_to_file.get(imp)
            if dep is not None and dep != pf:
                _visit(dep)
        in_stack.discard(pf)
        visited.add(pf)
        ordered_pkgs.append(pf)

    for pf in pkg_files:
        _visit(pf)

    return ordered_pkgs + if_files + mod_files


# ---------------------------------------------------------------------------
# 3. Auto Top-Module & Template Inference
# ---------------------------------------------------------------------------


def _infer_top_and_template(
    files: list[Path],
    project_dir: Path,
) -> tuple[str | None, list[str], str]:
    """Build lightweight instantiation graph to infer top module and best diagram template."""
    defined_mods: dict[str, Path] = {}
    instantiated_by: dict[str, set[str]] = defaultdict(set)
    children_of: dict[str, set[str]] = defaultdict(set)

    for f in files:
        try:
            txt = _strip_comments(f.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
        mods = _MOD_DEF_RE.findall(txt)
        for m in mods:
            defined_mods[m] = f
        if not mods:
            continue
        # Rough per-module body scan
        mod_blocks = re.split(r"\bendmodule\b", txt)
        for blk in mod_blocks:
            m_match = _MOD_DEF_RE.search(blk)
            if not m_match:
                continue
            cur_mod = m_match.group(1)
            body = blk[m_match.end() :]
            for inst_m in _INST_RE.finditer(body):
                callee = inst_m.group(1)
                if callee in _SV_KEYWORDS or callee == cur_mod:
                    continue
                children_of[cur_mod].add(callee)
                instantiated_by[callee].add(cur_mod)

    if not defined_mods:
        return None, [], "cpu_pipeline"

    roots = [m for m in defined_mods if not instantiated_by.get(m)]
    if not roots:
        roots = list(defined_mods.keys())

    proj_name = project_dir.name.lower()

    def _root_score(m: str) -> tuple[int, int, int, str]:
        ml = m.lower()
        exact_proj = 1 if ml == proj_name or ml == f"{proj_name}_top" else 0
        has_top_hint = 1 if any(k in ml for k in ("_top", "_soc", "_core", "soc", "top")) else 0
        n_children = len(children_of.get(m, set()))
        return (exact_proj, has_top_hint, n_children, ml)

    roots.sort(key=_root_score, reverse=True)
    top_mod = roots[0]

    # Infer template from top module's child module names
    sig = " ".join([top_mod] + sorted(children_of.get(top_mod, set()))).lower()
    if any(k in sig for k in ("xbar", "crossbar", "soc_domain", "pad_frame", "periph", "axi_bus", "apb_bus", "interconnect")):
        tpl = "soc"
    elif sum(1 for k in ("if_stage", "frontend", "id_stage", "issue", "ex_stage", "ex_block", "commit", "wb_stage") if k in sig) >= 3:
        tpl = "cpu_swimlane" if ("issue" in sig or "commit" in sig or "frontend" in sig) else "cpu_pipeline"
    elif len(children_of.get(top_mod, set())) <= 4 and any(k in top_mod.lower() for k in ("stage", "alu", "cache", "lsu")):
        tpl = "microarch"
    else:
        tpl = "cpu_pipeline"

    return top_mod, roots[:5], tpl


# ---------------------------------------------------------------------------
# 4. Emit auto.f and run_commands.sh
# ---------------------------------------------------------------------------


def write_auto_filelist(result: ProjectDiscoveryResult, out_path: Path) -> Path:
    """Write standardized auto.f filelist with +incdir+, +define+, and ordered RTL files."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = [
        f"// Auto-generated by rtl2arch --project ({result.source_kind})",
        f"// Project: {result.project_dir}",
    ]
    if result.manifest_path:
        lines.append(f"// Manifest: {result.manifest_path}")
    lines.append("")
    for inc in result.incdirs:
        lines.append(f"+incdir+{inc}")
    for d in result.defines:
        lines.append(f"+define+{d}")
    if result.incdirs or result.defines:
        lines.append("")
    for f in result.files:
        lines.append(str(f))
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    result.auto_filelist_path = out_path
    return out_path


def write_run_commands(
    result: ProjectDiscoveryResult,
    top_module: str,
    template: str,
    out_dir: Path,
) -> Path:
    """Write executable run_commands.sh with reproducible CLI commands and flags."""
    runbook = out_dir / "run_commands.sh"
    flist = result.auto_filelist_path or (out_dir / "auto.f")
    ir_file = out_dir / "ir" / f"{top_module}.json"
    out_q = shlex.quote(str(out_dir))
    flist_q = shlex.quote(str(flist))
    ir_q = shlex.quote(str(ir_file))
    top_q = shlex.quote(top_module)

    script = f"""#!/usr/bin/env bash
# Auto-generated by rtl2arch --project
# Project:  {result.project_dir}
# Source:   {result.source_kind}
# Top:      {top_module}
# Template: {template}
set -euo pipefail

# 1. Re-run full RTL -> IR -> SVG/Draw.io from generated filelist (auto.f):
python3 -m rtl2arch.cli \\
  -f {flist_q} \\
  --top {top_q} \\
  --template {template} \\
  --ignore-unknown-modules \\
  --out {out_q}

# 2. Fast re-render from IR JSON (skip RTL parsing) with different templates:
# python3 -m rtl2arch.cli --from-ir {ir_q} --template soc --out {out_q}
# python3 -m rtl2arch.cli --from-ir {ir_q} --template cpu_swimlane --out {out_q}
# python3 -m rtl2arch.cli --from-ir {ir_q} --template cpu_banded --out {out_q}
# python3 -m rtl2arch.cli --from-ir {ir_q} --template cpu_pipeline --out {out_q}
# python3 -m rtl2arch.cli --from-ir {ir_q} --template microarch --out {out_q}

# 3. Inspect instances in top module:
# python3 -m rtl2arch.cli -f {flist_q} --top {top_q} --ignore-unknown-modules --list-instances
"""
    runbook.write_text(script, encoding="utf-8")
    try:
        runbook.chmod(runbook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass
    result.runbook_path = runbook
    return runbook


def discover_project(project_dir: str | Path) -> ProjectDiscoveryResult:
    """Discover RTL sources, incdirs, defines, top module, and template from a project directory."""
    proj = Path(project_dir).resolve()
    if not proj.exists() or not proj.is_dir():
        raise FileNotFoundError(f"Project directory not found: {project_dir}")

    res = (
        _discover_from_bender(proj)
        or _discover_from_fusesoc(proj)
        or _discover_from_filelist(proj)
        or _discover_by_scan(proj)
    )

    if not res.files:
        raise ValueError(f"No Verilog/SystemVerilog RTL files found under: {proj}")

    # Always supplement incdirs with any .svh/.vh directories in the project if missing
    extra_incs = [
        p.parent.resolve()
        for p in proj.rglob("*")
        if p.is_file()
        and p.suffix.lower() in _RTL_HDR_EXTS
        and not any(part.lower() in _EXCLUDED_DIRS for part in p.relative_to(proj).parts[:-1])
    ]
    res.incdirs = _dedup_paths(res.incdirs + extra_incs)
    res.files = _order_rtl_files(res.files)

    top_mod, candidates, tpl = _infer_top_and_template(res.files, proj)
    res.inferred_top = top_mod
    res.top_candidates = candidates
    res.inferred_template = tpl
    return res
