"""Build a net-level driver/load graph for a single hierarchy level."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from rtl2arch.frontend.slang_loader import (
    AssignInfo,
    ExprRef,
    InstanceInfo,
    ModuleExtraction,
    PortConnInfo,
)


@dataclass
class NetEndpoint:
    """One endpoint (instance port or boundary IO port) attached to a net."""

    node_id: str
    port_name: str
    direction: str  # "in" | "out" | "inout" | "interface"
    width: int
    type_kind: str = "logic"
    struct_type: str | None = None
    struct_fields: list[tuple[str, int]] = field(default_factory=list)
    iface_inst: str | None = None
    iface_def: str | None = None
    modport: str | None = None
    modport_signals: list[tuple[str, str, int]] = field(default_factory=list)
    net_msb: int | None = None
    net_lsb: int | None = None


@dataclass
class NetNode:
    """Node in the net graph (instance, blackbox, io, or glue)."""

    id: str
    definition: str
    params: dict[str, Any] = field(default_factory=dict)
    array: dict[str, Any] | None = None
    kind: str = "instance"  # "instance" | "io" | "glue" | "blackbox"
    drill_down: str | None = None


@dataclass
class NetWire:
    """Resolved logical connection (possibly multi-load fanout or interface) on a net."""

    net: str
    width: int
    driver: NetEndpoint
    loads: list[NetEndpoint] = field(default_factory=list)
    is_interface: bool = False
    iface_def: str | None = None
    modport_pair: tuple[str | None, str | None] = (None, None)
    signals: list[tuple[str, str, int]] = field(default_factory=list)


@dataclass
class NetGraph:
    """Complete net graph before global filtering and bundling."""

    module: str
    params: dict[str, Any]
    nodes: dict[str, NetNode] = field(default_factory=dict)
    wires: list[NetWire] = field(default_factory=list)
    net_endpoints: dict[str, set[str]] = field(default_factory=dict)  # net -> set of node_ids
    net_drivers: dict[str, list[NetEndpoint]] = field(default_factory=dict)
    net_loads: dict[str, list[NetEndpoint]] = field(default_factory=dict)
    warnings: list[tuple[str, str, str | None]] = field(default_factory=list)


def _iter_leaf_refs(expr: ExprRef) -> list[ExprRef]:
    """Flatten concat/compound expressions into leaf net references."""
    if expr.kind == "net" and expr.net:
        return [expr]
    if expr.kind in ("concat", "expr"):
        leaves: list[ExprRef] = []
        for s in expr.sources:
            leaves.extend(_iter_leaf_refs(s))
        return leaves
    return []


def _base_net(net_name: str) -> str:
    """Strip struct/interface member suffix if present (e.g. 'bus.valid' -> 'bus')."""
    if "." in net_name:
        return net_name.split(".", 1)[0]
    return net_name


def _ranges_overlap(
    a_msb: int | None, a_lsb: int | None, b_msb: int | None, b_lsb: int | None
) -> bool:
    if a_msb is None or a_lsb is None or b_msb is None or b_lsb is None:
        return True
    a_lo, a_hi = min(a_msb, a_lsb), max(a_msb, a_lsb)
    b_lo, b_hi = min(b_msb, b_lsb), max(b_msb, b_lsb)
    return not (a_hi < b_lo or b_hi < a_lo)


MERGED_GLUE_ID = "glue_logic"


def _glue_node_id(default_id: str, glue_mode: str) -> str:
    """'merge' folds all parent-level logic into one shared node; 'node' keeps one per site."""
    return MERGED_GLUE_ID if glue_mode == "merge" else default_id


def _add_unique(eps: list[NetEndpoint], ep: NetEndpoint) -> None:
    """Append ep unless an endpoint of the same node/slice is already present."""
    for e in eps:
        if (e.node_id, e.net_msb, e.net_lsb) == (ep.node_id, ep.net_msb, ep.net_lsb):
            return
    eps.append(ep)


def build_netgraph(mod: ModuleExtraction, glue_mode: str = "merge") -> NetGraph:
    """Build driver/load graph for a ModuleExtraction."""
    nodes: dict[str, NetNode] = {}
    warnings: list[tuple[str, str, str | None]] = list(mod.warnings)

    for inst in mod.instances:
        drill = inst.definition if (inst.has_children and inst.definition in mod.children) else None
        nodes[inst.id] = NetNode(
            id=inst.id,
            definition=inst.definition,
            params=dict(inst.params),
            array=inst.array,
            kind=inst.kind,
            drill_down=drill,
        )

    net_drivers: dict[str, list[NetEndpoint]] = defaultdict(list)
    net_loads: dict[str, list[NetEndpoint]] = defaultdict(list)
    net_bidirs: dict[str, list[NetEndpoint]] = defaultdict(list)
    iface_endpoints: dict[str, list[NetEndpoint]] = defaultdict(list)
    net_endpoints: dict[str, set[str]] = defaultdict(set)

    # Track top-level IO ports
    top_in_ports: set[str] = set()
    top_out_ports: set[str] = set()
    top_inout_ports: set[str] = set()
    for tp in mod.top_ports:
        if tp.direction == "in":
            top_in_ports.add(tp.name)
            ep = NetEndpoint(
                node_id="io_in",
                port_name=tp.name,
                direction="out",  # drives into module
                width=tp.width,
                type_kind=tp.type_kind,
                struct_type=tp.struct_type,
            )
            net_drivers[tp.name].append(ep)
            net_endpoints[tp.name].add("io_in")
        elif tp.direction == "out":
            top_out_ports.add(tp.name)
            ep = NetEndpoint(
                node_id="io_out",
                port_name=tp.name,
                direction="in",  # receives from module
                width=tp.width,
                type_kind=tp.type_kind,
                struct_type=tp.struct_type,
            )
            net_loads[tp.name].append(ep)
            net_endpoints[tp.name].add("io_out")
        elif tp.direction == "inout":
            top_inout_ports.add(tp.name)
            ep = NetEndpoint(
                node_id="io_inout",
                port_name=tp.name,
                direction="inout",
                width=tp.width,
                type_kind=tp.type_kind,
                struct_type=tp.struct_type,
            )
            net_bidirs[tp.name].append(ep)
            net_endpoints[tp.name].add("io_inout")
        elif tp.direction == "interface":
            ep = NetEndpoint(
                node_id="io_iface",
                port_name=tp.name,
                direction="interface",
                width=tp.width,
                type_kind="interface",
                iface_inst=tp.name,
                iface_def=tp.iface_def,
                modport=tp.modport,
            )
            iface_endpoints[tp.name].append(ep)
            net_endpoints[tp.name].add("io_iface")

    # Register instance port endpoints
    for inst in mod.instances:
        for pc in inst.ports:
            _register_port_conn(
                inst,
                pc,
                net_drivers,
                net_loads,
                net_bidirs,
                iface_endpoints,
                net_endpoints,
                warnings,
                nodes,
                glue_mode,
            )

    # Resolve blackbox 'inout' directions when parent context makes direction obvious
    for net_name, b_eps in list(net_bidirs.items()):
        remaining: list[NetEndpoint] = []
        for ep in b_eps:
            if ep.node_id in nodes and nodes[ep.node_id].kind == "blackbox":
                has_drv = bool(net_drivers.get(net_name))
                has_ld = bool(net_loads.get(net_name))
                if has_drv and not has_ld:
                    ep.direction = "in"
                    net_loads[net_name].append(ep)
                    continue
                if has_ld and not has_drv:
                    ep.direction = "out"
                    net_drivers[net_name].append(ep)
                    continue
            remaining.append(ep)
        net_bidirs[net_name] = remaining

    # Process continuous and procedural assignments
    # Simple aliases and (if glue_mode=='collapse') combinational/sequential expressions
    # map source_net -> target_net.
    alias_edges: list[tuple[ExprRef, ExprRef]] = []
    for idx, asgn in enumerate(mod.assigns):
        _process_assign(
            idx,
            asgn,
            glue_mode,
            nodes,
            net_drivers,
            net_loads,
            net_endpoints,
            alias_edges,
        )

    # Propagate drivers across alias/collapsed edges (with cycle protection)
    _propagate_aliases(alias_edges, net_drivers, net_loads, net_endpoints)

    # Materialize NetWire objects for all connected nets
    wires: list[NetWire] = []
    active_io_nodes: set[str] = set()

    # 1) Interface connections
    for if_name, eps in iface_endpoints.items():
        if len(eps) < 2:
            continue
        # Pair master/initiator-like endpoint with slave/target-like endpoints
        drv_ep = _pick_interface_primary(eps)
        load_eps = [e for e in eps if e is not drv_ep]
        sigs = drv_ep.modport_signals or (load_eps[0].modport_signals if load_eps else [])
        total_w = sum(s[2] for s in sigs) or drv_ep.width
        wires.append(
            NetWire(
                net=if_name,
                width=total_w,
                driver=drv_ep,
                loads=load_eps,
                is_interface=True,
                iface_def=drv_ep.iface_def,
                modport_pair=(drv_ep.modport, load_eps[0].modport if load_eps else None),
                signals=sigs,
            )
        )
        for ep in eps:
            if ep.node_id.startswith("io_"):
                active_io_nodes.add(ep.node_id)

    # 2) Regular signal nets
    all_nets = set(net_drivers.keys()) | set(net_loads.keys()) | set(net_bidirs.keys())
    for net_name in sorted(all_nets):
        drvs = net_drivers.get(net_name, [])
        lds = net_loads.get(net_name, [])
        bds = net_bidirs.get(net_name, [])

        # If bidirectional endpoints exist alongside drivers or loads, treat symmetrically
        if bds and not drvs and lds:
            drvs = bds
        elif bds and drvs and not lds:
            lds = bds
        elif len(bds) >= 2 and not drvs and not lds:
            drvs = [bds[0]]
            lds = bds[1:]

        if not drvs or not lds:
            continue

        for drv in drvs:
            matching_loads = [
                ld
                for ld in lds
                if ld.node_id != drv.node_id
                and _ranges_overlap(drv.net_msb, drv.net_lsb, ld.net_msb, ld.net_lsb)
            ]
            if not matching_loads:
                continue

            # Width of connection: min of driver slice width and max load slice width (or net width)
            w = min(drv.width, max(ld.width for ld in matching_loads))
            w = max(w, 1)

            wires.append(
                NetWire(
                    net=net_name,
                    width=w,
                    driver=drv,
                    loads=matching_loads,
                    is_interface=False,
                )
            )
            if drv.node_id.startswith("io_"):
                active_io_nodes.add(drv.node_id)
            for ld in matching_loads:
                if ld.node_id.startswith("io_"):
                    active_io_nodes.add(ld.node_id)

    # Add active IO boundary nodes
    io_defs = {
        "io_in": ("Inputs", "IO_IN"),
        "io_out": ("Outputs", "IO_OUT"),
        "io_inout": ("InOut", "IO_INOUT"),
        "io_iface": ("Interfaces", "IO_IFACE"),
    }
    for io_id in sorted(active_io_nodes):
        _label, io_def = io_defs.get(io_id, (io_id, "IO"))
        nodes[io_id] = NetNode(
            id=io_id,
            definition=io_def,
            params={},
            array=None,
            kind="io",
        )

    return NetGraph(
        module=mod.module,
        params=dict(mod.params),
        nodes=nodes,
        wires=wires,
        net_endpoints=dict(net_endpoints),
        net_drivers=dict(net_drivers),
        net_loads=dict(net_loads),
        warnings=warnings,
    )


def _register_port_conn(
    inst: InstanceInfo,
    pc: PortConnInfo,
    net_drivers: dict[str, list[NetEndpoint]],
    net_loads: dict[str, list[NetEndpoint]],
    net_bidirs: dict[str, list[NetEndpoint]],
    iface_endpoints: dict[str, list[NetEndpoint]],
    net_endpoints: dict[str, set[str]],
    warnings: list[tuple[str, str, str | None]],
    nodes: dict[str, NetNode],
    glue_mode: str,
) -> None:
    expr = pc.expr
    where = f"{inst.id}.{pc.port_name}"

    if pc.direction == "interface":
        if pc.iface_inst:
            ep = NetEndpoint(
                node_id=inst.id,
                port_name=pc.port_name,
                direction="interface",
                width=pc.width,
                type_kind="interface",
                iface_inst=pc.iface_inst,
                iface_def=pc.iface_def,
                modport=pc.modport,
                modport_signals=list(pc.modport_signals),
            )
            iface_endpoints[pc.iface_inst].append(ep)
            net_endpoints[pc.iface_inst].add(inst.id)
        else:
            warnings.append(("UNCONNECTED_PORT", where, "Unconnected interface port"))
        return

    if expr.kind == "empty":
        warnings.append(("UNCONNECTED_PORT", where, None))
        return

    if expr.kind == "const":
        warnings.append(("TIE_OFF", where, f"Tied to constant {expr.const_val}"))
        return

    # Compound expression directly inside port connection (e.g. .en(a & b))
    if expr.kind == "expr":
        leaves = _iter_leaf_refs(expr)
        if not leaves:
            warnings.append(("TIE_OFF", where, "Constant expression"))
            return
        if glue_mode in ("node", "merge"):
            glue_id = _glue_node_id(f"glue_port_{inst.id}_{pc.port_name}", glue_mode)
            nodes[glue_id] = NetNode(
                id=glue_id,
                definition="logic" if glue_mode == "merge" else (expr.op or "logic"),
                kind="glue",
            )
            for leaf in leaves:
                if leaf.net:
                    bnet = _base_net(leaf.net)
                    _add_unique(
                        net_loads[bnet],
                        NetEndpoint(
                            node_id=glue_id,
                            port_name=bnet,
                            direction="in",
                            width=leaf.width,
                            net_msb=leaf.msb,
                            net_lsb=leaf.lsb,
                        )
                    )
                    net_endpoints[bnet].add(glue_id)
            synth_net = f"__glue_{glue_id}__{inst.id}__{pc.port_name}"
            net_drivers[synth_net].append(
                NetEndpoint(
                    node_id=glue_id,
                    port_name="y",
                    direction="out",
                    width=pc.width,
                )
            )
            net_loads[synth_net].append(
                NetEndpoint(
                    node_id=inst.id,
                    port_name=pc.port_name,
                    direction="in",
                    width=pc.width,
                    type_kind=pc.type_kind,
                    struct_type=pc.struct_type,
                )
            )
            return
        # collapse mode: treat leaves directly as sources for this input port
        for leaf in leaves:
            _attach_leaf_endpoint(
                inst, pc, leaf, net_drivers, net_loads, net_bidirs, net_endpoints
            )
        return

    if expr.kind == "concat":
        leaves = _iter_leaf_refs(expr)
        if not leaves:
            warnings.append(("TIE_OFF", where, "Constant concatenation"))
            return
        for leaf in leaves:
            _attach_leaf_endpoint(
                inst, pc, leaf, net_drivers, net_loads, net_bidirs, net_endpoints
            )
        return

    if expr.kind == "net" and expr.net:
        _attach_leaf_endpoint(inst, pc, expr, net_drivers, net_loads, net_bidirs, net_endpoints)


def _attach_leaf_endpoint(
    inst: InstanceInfo,
    pc: PortConnInfo,
    leaf: ExprRef,
    net_drivers: dict[str, list[NetEndpoint]],
    net_loads: dict[str, list[NetEndpoint]],
    net_bidirs: dict[str, list[NetEndpoint]],
    net_endpoints: dict[str, set[str]],
) -> None:
    if not leaf.net:
        return
    bnet = _base_net(leaf.net)
    ep = NetEndpoint(
        node_id=inst.id,
        port_name=pc.port_name,
        direction=pc.direction,
        width=leaf.width if leaf.width > 0 else pc.width,
        type_kind=pc.type_kind,
        struct_type=pc.struct_type,
        struct_fields=list(pc.struct_fields),
        net_msb=leaf.msb,
        net_lsb=leaf.lsb,
    )
    net_endpoints[bnet].add(inst.id)
    if pc.direction == "out":
        net_drivers[bnet].append(ep)
    elif pc.direction == "in":
        net_loads[bnet].append(ep)
    else:
        net_bidirs[bnet].append(ep)


def _process_assign(
    idx: int,
    asgn: AssignInfo,
    glue_mode: str,
    nodes: dict[str, NetNode],
    net_drivers: dict[str, list[NetEndpoint]],
    net_loads: dict[str, list[NetEndpoint]],
    net_endpoints: dict[str, set[str]],
    alias_edges: list[tuple[ExprRef, ExprRef]],
) -> None:
    rhs_leaves = _iter_leaf_refs(asgn.rhs)
    if not rhs_leaves or not asgn.lhs:
        return

    # 'collapse' threads every expression through (legacy; creates false block-to-block
    # edges across decode/mux logic). 'node'/'merge' only thread simple aliases.
    if asgn.is_simple_alias or glue_mode == "collapse":
        for lhs_ref in asgn.lhs:
            if lhs_ref.kind != "net" or not lhs_ref.net:
                continue
            for r_leaf in rhs_leaves:
                if r_leaf.net:
                    alias_edges.append((r_leaf, lhs_ref))
        # Record clock nets from always_ff so domain tracking knows which clock drives LHS
        for clk in asgn.clk_nets:
            for lhs_ref in asgn.lhs:
                if lhs_ref.net:
                    for ep in net_loads.get(_base_net(lhs_ref.net), []):
                        net_endpoints[clk].add(ep.node_id)
        return

    # glue_mode in ("node", "merge") for non-alias logic
    glue_id = _glue_node_id(f"glue_{idx}", glue_mode)
    op_label = "logic" if glue_mode == "merge" else (asgn.op or "logic")
    nodes[glue_id] = NetNode(
        id=glue_id,
        definition=op_label,
        kind="glue",
    )
    for r_leaf in rhs_leaves:
        if not r_leaf.net:
            continue
        bnet = _base_net(r_leaf.net)
        _add_unique(
            net_loads[bnet],
            NetEndpoint(
                node_id=glue_id,
                port_name=bnet,
                direction="in",
                width=r_leaf.width,
                net_msb=r_leaf.msb,
                net_lsb=r_leaf.lsb,
            )
        )
        net_endpoints[bnet].add(glue_id)

    for lhs_ref in asgn.lhs:
        if not lhs_ref.net:
            continue
        bnet = _base_net(lhs_ref.net)
        _add_unique(
            net_drivers[bnet],
            NetEndpoint(
                node_id=glue_id,
                port_name=bnet,
                direction="out",
                width=lhs_ref.width,
                net_msb=lhs_ref.msb,
                net_lsb=lhs_ref.lsb,
            )
        )
        net_endpoints[bnet].add(glue_id)

    for clk in asgn.clk_nets:
        net_endpoints[clk].add(glue_id)


def _propagate_aliases(
    alias_edges: list[tuple[ExprRef, ExprRef]],
    net_drivers: dict[str, list[NetEndpoint]],
    net_loads: dict[str, list[NetEndpoint]],
    net_endpoints: dict[str, set[str]],
) -> None:
    """Propagate drivers forward and loads backward across alias/collapsed edges."""
    if not alias_edges:
        return

    # Fixed-point propagation (bounded iterations to stay safe on combinational loops)
    for _ in range(len(alias_edges) + 2):
        changed = False
        for src_ref, dst_ref in alias_edges:
            if not src_ref.net or not dst_ref.net:
                continue
            s_net = _base_net(src_ref.net)
            d_net = _base_net(dst_ref.net)
            if s_net == d_net:
                continue

            # Forward: drivers of s_net also drive d_net
            existing_drv_keys = {
                (e.node_id, e.port_name, e.net_msb, e.net_lsb) for e in net_drivers.get(d_net, [])
            }
            for drv in list(net_drivers.get(s_net, [])):
                if not _ranges_overlap(drv.net_msb, drv.net_lsb, src_ref.msb, src_ref.lsb):
                    continue
                key = (drv.node_id, drv.port_name, dst_ref.msb, dst_ref.lsb)
                if key not in existing_drv_keys:
                    cloned = NetEndpoint(
                        node_id=drv.node_id,
                        port_name=drv.port_name,
                        direction=drv.direction,
                        width=min(drv.width, dst_ref.width),
                        type_kind=drv.type_kind,
                        struct_type=drv.struct_type,
                        struct_fields=list(drv.struct_fields),
                        net_msb=dst_ref.msb,
                        net_lsb=dst_ref.lsb,
                    )
                    net_drivers[d_net].append(cloned)
                    existing_drv_keys.add(key)
                    net_endpoints[d_net].add(drv.node_id)
                    changed = True

            # Backward: loads of d_net also load s_net (needed if d_net is IO output)
            existing_ld_keys = {
                (e.node_id, e.port_name, e.net_msb, e.net_lsb) for e in net_loads.get(s_net, [])
            }
            for ld in list(net_loads.get(d_net, [])):
                if not _ranges_overlap(ld.net_msb, ld.net_lsb, dst_ref.msb, dst_ref.lsb):
                    continue
                # Avoid propagating if ld already matched via forward propagation
                if any(d.node_id != ld.node_id for d in net_drivers.get(d_net, [])):
                    continue
                key = (ld.node_id, ld.port_name, src_ref.msb, src_ref.lsb)
                if key not in existing_ld_keys:
                    cloned = NetEndpoint(
                        node_id=ld.node_id,
                        port_name=ld.port_name,
                        direction=ld.direction,
                        width=min(ld.width, src_ref.width),
                        type_kind=ld.type_kind,
                        struct_type=ld.struct_type,
                        struct_fields=list(ld.struct_fields),
                        net_msb=src_ref.msb,
                        net_lsb=src_ref.lsb,
                    )
                    net_loads[s_net].append(cloned)
                    existing_ld_keys.add(key)
                    net_endpoints[s_net].add(ld.node_id)
                    changed = True

        if not changed:
            break


def _pick_interface_primary(eps: list[NetEndpoint]) -> NetEndpoint:
    for ep in eps:
        mp = (ep.modport or "").lower()
        if any(k in mp for k in ("master", "init", "host", "req", "src", "tx")):
            return ep
    # Else pick the one driving *valid or *req signals
    for ep in eps:
        for sname, sdir, _sw in ep.modport_signals:
            if sdir == "out" and any(h in sname.lower() for h in ("valid", "req")):
                return ep
    return eps[0]
