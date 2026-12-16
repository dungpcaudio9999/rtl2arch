"""Determine bundle initiator/target directionality and forward/backward widths."""

from __future__ import annotations

import re
from dataclasses import dataclass

from rtl2arch.ir.model import BundleSignal
from rtl2arch.netgraph.builder import NetNode, NetWire

_MASTER_MODPORT_RE = re.compile(r"(master|init|initiator|host|req|src|tx)", re.IGNORECASE)
_SLAVE_MODPORT_RE = re.compile(r"(slave|target|device|rsp|resp|dst|rx)", re.IGNORECASE)
_INITIATOR_SIG_RE = re.compile(
    r"(valid|req|awvalid|arvalid|wvalid|psel|penable|htrans|hsel)(_|$)",
    re.IGNORECASE,
)


@dataclass
class DirectedSignalItem:
    """Normalized signal candidate before assigning fwd/bwd relative to bundle src."""

    name: str
    driver_node: str
    load_nodes: tuple[str, ...]
    width: int
    src_port: str
    dst_port: str
    modport_driver_hint: str | None = None
    struct_type: str | None = None


def _is_io_in(node_id: str, nodes: dict[str, NetNode]) -> bool:
    return node_id == "io_in" or (
        node_id in nodes and nodes[node_id].kind == "io" and nodes[node_id].definition == "IO_IN"
    )


def _is_io_out(node_id: str, nodes: dict[str, NetNode]) -> bool:
    return node_id == "io_out" or (
        node_id in nodes and nodes[node_id].kind == "io" and nodes[node_id].definition == "IO_OUT"
    )


def _pick_initiator(
    node_a: str,
    node_b: str,
    items: list[DirectedSignalItem],
    nodes: dict[str, NetNode],
    source_kind: str,
    wire_ref: NetWire | None = None,
    initiator_hint: str | None = None,
) -> tuple[str, str]:
    """Return (src_initiator, dst_target) between two nodes."""
    # Boundary IO precedence: IO_IN always initiates, IO_OUT is always target
    if _is_io_in(node_a, nodes) and not _is_io_in(node_b, nodes):
        return node_a, node_b
    if _is_io_in(node_b, nodes) and not _is_io_in(node_a, nodes):
        return node_b, node_a
    if _is_io_out(node_a, nodes) and not _is_io_out(node_b, nodes):
        return node_b, node_a
    if _is_io_out(node_b, nodes) and not _is_io_out(node_a, nodes):
        return node_a, node_b

    # 1) Interface modport name hint
    if source_kind == "interface" and wire_ref is not None:
        mp_a, mp_b = wire_ref.modport_pair
        a_master = bool(mp_a and _MASTER_MODPORT_RE.search(mp_a))
        b_master = bool(mp_b and _MASTER_MODPORT_RE.search(mp_b))
        a_slave = bool(mp_a and _SLAVE_MODPORT_RE.search(mp_a))
        b_slave = bool(mp_b and _SLAVE_MODPORT_RE.search(mp_b))
        if (a_master or b_slave) and not (b_master or a_slave):
            return node_a, node_b
        if (b_master or a_slave) and not (a_master or b_slave):
            return node_b, node_a

    # 2) Struct *_req_t / *_rsp_t hint
    if source_kind == "struct":
        req_a = any(
            it.driver_node == node_a
            and it.struct_type
            and ("req" in it.struct_type.lower())
            for it in items
        )
        req_b = any(
            it.driver_node == node_b
            and it.struct_type
            and ("req" in it.struct_type.lower())
            for it in items
        )
        if req_a and not req_b:
            return node_a, node_b
        if req_b and not req_a:
            return node_b, node_a

    # 3) Explicit YAML initiator_hint
    if initiator_hint:
        hint_low = initiator_hint.lower()
        hint_a = sum(
            1
            for it in items
            if it.driver_node == node_a
            and (hint_low in it.name.lower() or hint_low in it.src_port.lower())
        )
        hint_b = sum(
            1
            for it in items
            if it.driver_node == node_b
            and (hint_low in it.name.lower() or hint_low in it.src_port.lower())
        )
        if hint_a != hint_b:
            return (node_a, node_b) if hint_a > hint_b else (node_b, node_a)

    # 4) Built-in *valid / *req heuristic
    sig_a = sum(
        1
        for it in items
        if it.driver_node == node_a
        and (_INITIATOR_SIG_RE.search(it.name) or _INITIATOR_SIG_RE.search(it.src_port))
    )
    sig_b = sum(
        1
        for it in items
        if it.driver_node == node_b
        and (_INITIATOR_SIG_RE.search(it.name) or _INITIATOR_SIG_RE.search(it.src_port))
    )
    if sig_a != sig_b:
        return (node_a, node_b) if sig_a > sig_b else (node_b, node_a)

    # 5) Total driven bit-width tie-breaker
    bits_a = sum(it.width for it in items if it.driver_node == node_a)
    bits_b = sum(it.width for it in items if it.driver_node == node_b)
    if bits_a != bits_b:
        return (node_a, node_b) if bits_a > bits_b else (node_b, node_a)

    return (node_a, node_b) if node_a <= node_b else (node_b, node_a)


def resolve_bundle_direction(
    items: list[DirectedSignalItem],
    nodes: dict[str, NetNode],
    source_kind: str,
    wire_ref: NetWire | None = None,
    initiator_hint: str | None = None,
) -> tuple[str, list[str], list[BundleSignal], int, int]:
    """Resolve (src, dsts, signals, width_fwd, width_bwd) for a bundle's items."""
    # Check if hyperedge (fanout > 1 from single driver)
    drivers = {it.driver_node for it in items}
    all_loads = sorted({ld for it in items for ld in it.load_nodes})

    if len(drivers) == 1 and len(all_loads) > 1:
        src = next(iter(drivers))
        dsts = [d for d in all_loads if d != src] or all_loads
        sigs: list[BundleSignal] = []
        width_fwd = 0
        for it in items:
            sigs.append(
                BundleSignal(
                    name=it.name,
                    dir="fwd",
                    width=it.width,
                    src_port=it.src_port,
                    dst_port=it.dst_port,
                )
            )
            width_fwd += it.width
        return src, dsts, sigs, width_fwd, 0

    # Two-node bundle
    endpoints = sorted(drivers | set(all_loads))
    if len(endpoints) == 1:
        src = endpoints[0]
        dsts = [endpoints[0]]
    elif len(endpoints) == 2:
        node_a, node_b = endpoints[0], endpoints[1]
        src, dst = _pick_initiator(
            node_a,
            node_b,
            items,
            nodes,
            source_kind=source_kind,
            wire_ref=wire_ref,
            initiator_hint=initiator_hint,
        )
        dsts = [dst]
    else:
        # Fallback: pick driver with most items
        src = items[0].driver_node
        dsts = [d for d in endpoints if d != src] or [src]

    sigs = []
    width_fwd = 0
    width_bwd = 0
    for it in items:
        if it.driver_node == src:
            sdir = "fwd"
            width_fwd += it.width
        else:
            sdir = "bwd"
            width_bwd += it.width
        sigs.append(
            BundleSignal(
                name=it.name,
                dir=sdir,
                width=it.width,
                src_port=it.src_port,
                dst_port=it.dst_port,
            )
        )

    return src, dsts, sigs, width_fwd, width_bwd
