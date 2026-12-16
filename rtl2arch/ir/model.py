"""Intermediate Representation (IR) data model and JSON schema validator."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import jsonschema

IR_VERSION = "1.0"
_SCHEMA_PATH = Path(__file__).resolve().parent / "schema.json"


@dataclass
class NodePort:
    """Port attached to an IR node."""

    name: str
    dir: str  # "in" | "out" | "inout"
    bundle: str | None = None


@dataclass
class NodeDomains:
    """Clock and reset domains associated with a node."""

    clk: list[str] = field(default_factory=list)
    rst: list[str] = field(default_factory=list)


@dataclass
class IRNode:
    """Module instance, boundary IO, glue, or blackbox node."""

    id: str
    definition: str
    params: dict[str, Any] = field(default_factory=dict)
    array: dict[str, Any] | None = None
    kind: str = "instance"  # "instance" | "io" | "glue" | "blackbox"
    domains: NodeDomains = field(default_factory=NodeDomains)
    ports: list[NodePort] = field(default_factory=list)
    drill_down: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "def": self.definition,
            "params": self.params,
            "array": self.array,
            "kind": self.kind,
            "domains": {"clk": list(self.domains.clk), "rst": list(self.domains.rst)},
            "ports": [asdict(p) for p in self.ports],
        }
        if self.drill_down is not None:
            d["drill_down"] = self.drill_down
        return d


@dataclass
class BundleSignal:
    """Single signal inside a bundle."""

    name: str
    dir: str  # "fwd" | "bwd" | "bi"
    width: int
    src_port: str | None = None
    dst_port: str | None = None
    dst_node: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "name": self.name,
            "dir": self.dir,
            "width": self.width,
        }
        if self.src_port is not None:
            d["src_port"] = self.src_port
        if self.dst_port is not None:
            d["dst_port"] = self.dst_port
        if self.dst_node is not None:
            d["dst_node"] = self.dst_node
        return d


@dataclass
class IRBundle:
    """Grouped connection bundle between a source node and one or more target nodes."""

    id: str
    label: str
    src: str
    dst: str
    source_kind: str  # "interface" | "struct" | "rule" | "prefix" | "pair"
    signals: list[BundleSignal] = field(default_factory=list)
    width_fwd: int = 0
    width_bwd: int = 0
    dsts: list[str] = field(default_factory=list)
    bus_type: str | None = None
    color: str | None = None
    crossing: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "label": self.label,
            "src": self.src,
            "dst": self.dst,
            "source_kind": self.source_kind,
            "signals": [s.to_dict() for s in self.signals],
            "width_fwd": self.width_fwd,
            "width_bwd": self.width_bwd,
        }
        if len(self.dsts) > 1:
            d["dsts"] = list(self.dsts)
        if self.bus_type is not None:
            d["bus_type"] = self.bus_type
        if self.color is not None:
            d["color"] = self.color
        if self.crossing is not None:
            d["crossing"] = self.crossing
        return d


@dataclass
class IRGlobal:
    """Filtered global net entry."""

    net: str
    kind: str  # "clock" | "reset" | "scan" | "high_fanout"
    fanout: int

    def to_dict(self) -> dict[str, Any]:
        return {"net": self.net, "kind": self.kind, "fanout": self.fanout}


@dataclass
class IRWarning:
    """Diagnostic or connectivity warning."""

    code: str
    where: str
    detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"code": self.code, "where": self.where}
        if self.detail is not None:
            d["detail"] = self.detail
        return d


@dataclass
class ModuleIR:
    """Complete IR document for a single hierarchy level."""

    module: str
    params: dict[str, Any] = field(default_factory=dict)
    nodes: list[IRNode] = field(default_factory=list)
    bundles: list[IRBundle] = field(default_factory=list)
    globals: list[IRGlobal] = field(default_factory=list)
    warnings: list[IRWarning] = field(default_factory=list)
    ir_version: str = IR_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "ir_version": self.ir_version,
            "module": self.module,
            "params": self.params,
            "nodes": [n.to_dict() for n in self.nodes],
            "bundles": [b.to_dict() for b in self.bundles],
            "globals": [g.to_dict() for g in self.globals],
            "warnings": [w.to_dict() for w in self.warnings],
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent) + "\n"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ModuleIR:
        validate_ir(data)
        nodes = [
            IRNode(
                id=n["id"],
                definition=n["def"],
                params=dict(n.get("params") or {}),
                array=n.get("array"),
                kind=n["kind"],
                domains=NodeDomains(
                    clk=list((n.get("domains") or {}).get("clk") or []),
                    rst=list((n.get("domains") or {}).get("rst") or []),
                ),
                ports=[
                    NodePort(name=p["name"], dir=p["dir"], bundle=p.get("bundle"))
                    for p in (n.get("ports") or [])
                ],
                drill_down=n.get("drill_down"),
            )
            for n in data.get("nodes") or []
        ]
        bundles = [
            IRBundle(
                id=b["id"],
                label=b["label"],
                src=b["src"],
                dst=b["dst"],
                dsts=list(b.get("dsts") or [b["dst"]]),
                source_kind=b["source_kind"],
                signals=[
                    BundleSignal(
                        name=s["name"],
                        dir=s["dir"],
                        width=int(s["width"]),
                        src_port=s.get("src_port"),
                        dst_port=s.get("dst_port"),
                        dst_node=s.get("dst_node"),
                    )
                    for s in (b.get("signals") or [])
                ],
                width_fwd=int(b["width_fwd"]),
                width_bwd=int(b["width_bwd"]),
                bus_type=b.get("bus_type"),
                color=b.get("color"),
                crossing=b.get("crossing"),
            )
            for b in data.get("bundles") or []
        ]
        globals_list = [
            IRGlobal(net=g["net"], kind=g["kind"], fanout=int(g["fanout"]))
            for g in (data.get("globals") or [])
        ]
        warnings = [
            IRWarning(code=w["code"], where=w["where"], detail=w.get("detail"))
            for w in (data.get("warnings") or [])
        ]
        return cls(
            ir_version=data["ir_version"],
            module=data["module"],
            params=dict(data.get("params") or {}),
            nodes=nodes,
            bundles=bundles,
            globals=globals_list,
            warnings=warnings,
        )


def load_schema() -> dict[str, Any]:
    """Load the IR JSON schema."""
    with _SCHEMA_PATH.open("r", encoding="utf-8") as fh:
        data: dict[str, Any] = json.load(fh)
        return data


def validate_ir(ir_dict: dict[str, Any]) -> None:
    """Validate an IR dictionary against schema.json."""
    schema = load_schema()
    jsonschema.validate(instance=ir_dict, schema=schema)
