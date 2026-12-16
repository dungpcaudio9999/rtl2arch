"""Rules engine for global filtering, bus bundling, directionality, and CDC/RDC."""

from .bundler import build_module_ir
from .direction import resolve_bundle_direction
from .globals import GlobalFilterResult, filter_globals

__all__ = [
    "GlobalFilterResult",
    "build_module_ir",
    "filter_globals",
    "resolve_bundle_direction",
]
