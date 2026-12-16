"""Content-addressed IR caching by filelist, RTL sources, and config hash."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from rtl2arch.config import Rtl2ArchConfig
from rtl2arch.ir.model import ModuleIR


def compute_cache_key(
    files: list[str],
    filelist: str | Path | None,
    top: str | None,
    config: Rtl2ArchConfig,
    flags: dict[str, Any],
) -> str:
    """Compute SHA-256 key over input files, filelist, config, and elaboration flags."""
    h = hashlib.sha256()
    payload = json.dumps({"top": top, "flags": flags, "config": config.raw}, sort_keys=True)
    h.update(payload.encode())

    paths_to_hash: list[Path] = []
    if filelist is not None:
        fl_path = Path(filelist)
        paths_to_hash.append(fl_path)
        if fl_path.exists():
            fl_dir = fl_path.parent
            for raw in fl_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw.strip()
                if not line or line.startswith(("#", "//", "+", "-")):
                    continue
                cand = Path(line)
                if cand.exists():
                    paths_to_hash.append(cand)
                elif (fl_dir / cand).exists():
                    paths_to_hash.append(fl_dir / cand)

    for f in files:
        paths_to_hash.append(Path(f))

    seen: set[str] = set()
    for p in sorted(paths_to_hash, key=lambda x: str(x)):
        rp = str(p.resolve()) if p.exists() else str(p)
        if rp in seen:
            continue
        seen.add(rp)
        h.update(rp.encode("utf-8"))
        if p.is_file():
            h.update(p.read_bytes())

    return h.hexdigest()


def load_cached_irs(cache_dir: Path, key: str) -> dict[str, ModuleIR] | None:
    """Load cached ModuleIR map if present and valid."""
    cache_file = cache_dir / f"{key}.json"
    if not cache_file.is_file():
        return None
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        return {name: ModuleIR.from_dict(ir_dict) for name, ir_dict in data.items()}
    except Exception:
        return None


def save_cached_irs(cache_dir: Path, key: str, irs: dict[str, ModuleIR]) -> None:
    """Persist compiled ModuleIR map to cache."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"{key}.json"
    payload = {name: ir.to_dict() for name, ir in irs.items()}
    cache_file.write_text(json.dumps(payload), encoding="utf-8")
