"""Optional Yosys-JSON exporter compatible with netlistsvg."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from rtl2arch.ir.model import ModuleIR


def ir_to_yosys_json(ir: ModuleIR) -> dict[str, Any]:
    """Convert ModuleIR into a simplified Yosys JSON netlist for netlistsvg comparison."""
    bit_counter = 2
    bundle_bits: dict[str, list[int]] = {}
    netnames: dict[str, Any] = {}

    for b in ir.bundles:
        # Allocate 1 bit per bundle (or grouped bus bits) so netlistsvg draws clean buses
        bits = [bit_counter]
        bit_counter += 1
        bundle_bits[b.id] = bits
        netnames[b.label] = {
            "hide_name": 0,
            "bits": bits,
            "attributes": {"bundle_id": b.id},
        }

    ports: dict[str, Any] = {}
    cells: dict[str, Any] = {}

    for node in ir.nodes:
        if node.kind == "io":
            direction = "input" if node.definition == "IO_IN" else "output"
            for p in node.ports:
                bits = bundle_bits.get(p.bundle or "", [bit_counter])
                if p.bundle not in bundle_bits:
                    bit_counter += 1
                ports[p.name] = {"direction": direction, "bits": bits}
            continue

        port_dirs: dict[str, str] = {}
        conns: dict[str, list[int]] = {}
        for p in node.ports:
            pdir = "input" if p.dir == "in" else ("output" if p.dir == "out" else "inout")
            port_dirs[p.name] = pdir
            conns[p.name] = bundle_bits.get(p.bundle or "", [])

        cells[node.id] = {
            "hide_name": 0,
            "type": node.definition,
            "parameters": {k: str(v) for k, v in node.params.items()},
            "attributes": {"kind": node.kind},
            "port_directions": port_dirs,
            "connections": conns,
        }

    return {
        "creator": "rtl2arch",
        "modules": {
            ir.module: {
                "attributes": {"top": 1},
                "ports": ports,
                "cells": cells,
                "netnames": netnames,
            }
        },
    }


def write_netlistsvg_json(ir: ModuleIR, output_path: str | Path) -> Path:
    """Write Yosys-compatible JSON for netlistsvg."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(ir_to_yosys_json(ir), indent=2) + "\n", encoding="utf-8")
    return out
