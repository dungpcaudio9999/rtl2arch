"""Smart bus bundling (interface > struct > YAML rule > prefix > pair) and IR assembly."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from rtl2arch.config import BundleRule, Rtl2ArchConfig
from rtl2arch.ir.model import (
    IRBundle,
    IRNode,
    IRWarning,
    ModuleIR,
    NodeDomains,
    NodePort,
    validate_ir,
)
from rtl2arch.netgraph.builder import NetGraph, NetNode, NetWire
from rtl2arch.rules.direction import DirectedSignalItem, resolve_bundle_direction
from rtl2arch.rules.globals import GlobalFilterResult, filter_globals

_STRUCT_SUFFIX_RE = re.compile(r"_(req|rsp|resp|cmd|data)_t$|_t$", re.IGNORECASE)
_GENERIC_PREFIX_TOKENS = {"w", "r", "s", "m", "n", "sig", "wire", "bus", "reg"}


def _pair_key(src_node: str, load_nodes: tuple[str, ...]) -> tuple[str, ...]:
    """Canonical grouping key: unordered pair for 1-to-1, (src, sorted dsts) for fanout > 1."""
    unique_loads = tuple(sorted(set(load_nodes)))
    if len(unique_loads) == 1:
        return tuple(sorted((src_node, unique_loads[0])))
    return (src_node, *unique_loads)


def _match_yaml_rule(wire: NetWire, rules: list[BundleRule]) -> BundleRule | None:
    candidates = [wire.net, wire.driver.port_name, *(ld.port_name for ld in wire.loads)]
    for rule in rules:
        try:
            rx = re.compile(rule.match, re.IGNORECASE)
        except re.error:
            continue
        for c in candidates:
            if rx.search(c):
                return rule
    return None


def _struct_group_key(wire: NetWire) -> str | None:
    for ep in (wire.driver, *wire.loads):
        if ep.type_kind == "struct" and ep.struct_type:
            base = _STRUCT_SUFFIX_RE.sub("", ep.struct_type)
            return base or ep.struct_type
    return None


def _token_prefix(names: list[str]) -> str | None:
    if len(names) < 2:
        return None
    split_names = [[t for t in n.split("_") if t] for n in names]
    if any(not toks for toks in split_names):
        return None
    min_len = min(len(t) for t in split_names)
    common: list[str] = []
    for idx in range(min_len):
        cand = split_names[0][idx]
        if all(toks[idx].lower() == cand.lower() for toks in split_names[1:]):
            common.append(cand)
        else:
            break
    if not common:
        return None
    # If common is only 1 generic token like 'w' or 'sig', skip unless > 1 token
    if len(common) == 1 and common[0].lower() in _GENERIC_PREFIX_TOKENS:
        return None
    # Strip trailing generic direction token if more tokens exist
    prefix = "_".join(common)
    if len(prefix) < 2:
        return None
    return prefix


def _cluster_by_prefix(wires: list[NetWire]) -> list[tuple[str | None, list[NetWire]]]:
    """Group wires sharing a meaningful longest common token prefix (>= 2 wires)."""
    if not wires:
        return []
    if len(wires) < 2:
        return [(None, wires)]

    by_first_tok: dict[str, list[NetWire]] = defaultdict(list)
    for w in wires:
        toks = [t for t in w.net.split("_") if t]
        first = toks[0].lower() if toks else ""
        by_first_tok[first].append(w)

    groups: list[tuple[str | None, list[NetWire]]] = []
    leftovers: list[NetWire] = []
    for first, grp in by_first_tok.items():
        if len(grp) >= 2 and first and first not in _GENERIC_PREFIX_TOKENS and len(first) >= 2:
            pref = _token_prefix([w.net for w in grp])
            if pref:
                groups.append((pref, grp))
            else:
                leftovers.extend(grp)
        else:
            leftovers.extend(grp)

    if leftovers:
        groups.append((None, leftovers))
    return groups


def _compute_crossing(
    src: str,
    dsts: list[str],
    nodes: dict[str, NetNode],
    domains: dict[str, NodeDomains],
) -> dict[str, Any] | None:
    src_node = nodes.get(src)
    if not src_node or src_node.kind not in ("instance", "blackbox"):
        return None
    src_dom = domains.get(src, NodeDomains())
    src_clk = list(src_dom.clk)
    src_rst = list(src_dom.rst)

    cdc = False
    rdc = False
    dst_clk_all: list[str] = []
    dst_rst_all: list[str] = []

    for d in dsts:
        d_node = nodes.get(d)
        if not d_node or d_node.kind not in ("instance", "blackbox"):
            continue
        d_dom = domains.get(d, NodeDomains())
        if src_clk and d_dom.clk and set(src_clk).isdisjoint(set(d_dom.clk)):
            cdc = True
            for c in d_dom.clk:
                if c not in dst_clk_all:
                    dst_clk_all.append(c)
        if src_rst and d_dom.rst and set(src_rst).isdisjoint(set(d_dom.rst)):
            rdc = True
            for r in d_dom.rst:
                if r not in dst_rst_all:
                    dst_rst_all.append(r)

    if not cdc and not rdc:
        return None
    return {
        "cdc": cdc,
        "rdc": rdc,
        "src_clk": src_clk,
        "dst_clk": dst_clk_all,
        "src_rst": src_rst,
        "dst_rst": dst_rst_all,
    }


def _wire_to_items(wire: NetWire) -> list[DirectedSignalItem]:
    load_tuple = tuple(sorted({ld.node_id for ld in wire.loads}))
    if wire.is_interface and wire.signals:
        items: list[DirectedSignalItem] = []
        primary_load = wire.loads[0] if wire.loads else wire.driver
        for sname, sdir, sw in wire.signals:
            if sdir == "in":
                drv_node = primary_load.node_id
                ld_nodes: tuple[str, ...] = (wire.driver.node_id,)
                s_port = primary_load.port_name
                d_port = wire.driver.port_name
            else:
                drv_node = wire.driver.node_id
                ld_nodes = load_tuple
                s_port = wire.driver.port_name
                d_port = primary_load.port_name
            items.append(
                DirectedSignalItem(
                    name=sname,
                    driver_node=drv_node,
                    load_nodes=ld_nodes,
                    width=max(sw, 1),
                    src_port=s_port,
                    dst_port=d_port,
                )
            )
        return items

    st = wire.driver.struct_type
    if not st:
        for ld in wire.loads:
            if ld.struct_type:
                st = ld.struct_type
                break

    dst_port = wire.loads[0].port_name if wire.loads else ""
    return [
        DirectedSignalItem(
            name=wire.net,
            driver_node=wire.driver.node_id,
            load_nodes=load_tuple,
            width=max(wire.width, 1),
            src_port=wire.driver.port_name,
            dst_port=dst_port,
            struct_type=st,
        )
    ]


def build_module_ir(
    graph: NetGraph,
    config: Rtl2ArchConfig,
    keep_globals: bool = False,
    bundle_mode: str | None = None,
) -> ModuleIR:
    """Filter globals, bundle wires by priority rules, resolve direction, and validate IR."""
    eff_bundle_mode = bundle_mode or config.layout.bundle_mode
    g_res: GlobalFilterResult = filter_globals(
        graph, config.globals, keep_globals=keep_globals
    )

    bundles: list[IRBundle] = []
    bundle_idx = 0

    def _next_bid() -> str:
        nonlocal bundle_idx
        bid = f"b{bundle_idx}"
        bundle_idx += 1
        return bid

    # Separate interface wires (priority 1) from scalar/vector/struct wires
    iface_wires: list[NetWire] = []
    regular_wires: list[NetWire] = []
    for w in g_res.kept_wires:
        if w.is_interface:
            iface_wires.append(w)
        else:
            regular_wires.append(w)

    # Priority 1: SV interface / modport
    for iw in iface_wires:
        items = _wire_to_items(iw)
        src, dsts, sigs, w_fwd, w_bwd = resolve_bundle_direction(
            items, graph.nodes, source_kind="interface", wire_ref=iw
        )
        label = iw.iface_def or iw.net
        bus_type = None
        color = None
        for rule in config.bundles:
            if re.search(rule.match, label, re.IGNORECASE) or re.search(
                rule.match, iw.net, re.IGNORECASE
            ):
                bus_type = rule.bus_type
                color = rule.color
                break
        if bus_type is None:
            up = label.upper()
            for bt in ("AXI", "APB", "AHB"):
                if bt in up:
                    bus_type = bt
                    color = config.styles.bus_colors.get(bt)
                    break

        crossing = _compute_crossing(src, dsts, graph.nodes, g_res.node_domains)
        bundles.append(
            IRBundle(
                id=_next_bid(),
                label=label,
                src=src,
                dst=dsts[0],
                dsts=dsts,
                source_kind="interface",
                signals=sigs,
                width_fwd=w_fwd,
                width_bwd=w_bwd,
                bus_type=bus_type,
                color=color,
                crossing=crossing,
            )
        )

    # Group regular wires by canonical endpoint pair/fanout key
    by_pair: dict[tuple[str, ...], list[NetWire]] = defaultdict(list)
    for w in regular_wires:
        load_tuple = tuple(sorted({ld.node_id for ld in w.loads}))
        if not load_tuple:
            continue
        by_pair[_pair_key(w.driver.node_id, load_tuple)].append(w)

    for _pkey in sorted(by_pair.keys()):
        pair_wires = by_pair[_pkey]
        remaining: list[NetWire] = []

        # Priority 2: Struct ports (*_req_t / *_rsp_t paired, or single struct)
        struct_groups: dict[str, list[NetWire]] = defaultdict(list)
        for w in pair_wires:
            skey = _struct_group_key(w)
            if skey is not None:
                struct_groups[skey].append(w)
            else:
                remaining.append(w)

        # Priority 3: YAML bundle rules (apply across remaining + struct if not matched?
        # Keep struct higher priority than YAML rule, then cluster or detail the rest)
        rule_groups: dict[str, tuple[BundleRule, list[NetWire]]] = {}
        after_rules: list[NetWire] = []
        for w in remaining:
            matched_rule = _match_yaml_rule(w, config.bundles)
            if matched_rule is not None:
                if matched_rule.name not in rule_groups:
                    rule_groups[matched_rule.name] = (matched_rule, [])
                rule_groups[matched_rule.name][1].append(w)
            else:
                after_rules.append(w)

        for rname in sorted(rule_groups.keys()):
            rule, rwires = rule_groups[rname]
            items = [it for w in rwires for it in _wire_to_items(w)]
            src, dsts, sigs, w_fwd, w_bwd = resolve_bundle_direction(
                items,
                graph.nodes,
                source_kind="rule",
                initiator_hint=rule.initiator_hint,
            )
            crossing = _compute_crossing(src, dsts, graph.nodes, g_res.node_domains)
            bundles.append(
                IRBundle(
                    id=_next_bid(),
                    label=rule.name,
                    src=src,
                    dst=dsts[0],
                    dsts=dsts,
                    source_kind="rule",
                    signals=sigs,
                    width_fwd=w_fwd,
                    width_bwd=w_bwd,
                    bus_type=rule.bus_type,
                    color=rule.color,
                    crossing=crossing,
                )
            )

        if eff_bundle_mode == "cluster":
            cluster_wires = [w for sw in struct_groups.values() for w in sw] + after_rules
            if cluster_wires:
                items = [it for w in cluster_wires for it in _wire_to_items(w)]
                # Determine cluster label & highest-priority source_kind present
                tag_weights: dict[str, int] = defaultdict(int)
                has_struct = bool(struct_groups)
                has_prefix = False

                for skey, swires in struct_groups.items():
                    st_names = {
                        ep.struct_type
                        for w in swires
                        for ep in (w.driver, *w.loads)
                        if ep.struct_type
                    }
                    lbl = next(iter(st_names)) if len(st_names) == 1 else skey
                    tag_weights[lbl] += sum(w.width for w in swires)

                for pref, pwires in _cluster_by_prefix(after_rules):
                    if pref is not None:
                        has_prefix = True
                        tag_weights[pref] += sum(w.width for w in pwires)

                skind = "struct" if has_struct else ("prefix" if has_prefix else "pair")
                src, dsts, sigs, w_fwd, w_bwd = resolve_bundle_direction(
                    items, graph.nodes, source_kind=skind
                )
                if tag_weights:
                    ordered_tags = [
                        t for t, _w in sorted(tag_weights.items(), key=lambda kv: (-kv[1], kv[0]))
                    ]
                    if len(ordered_tags) <= 2:
                        label = ", ".join(ordered_tags)
                    else:
                        label = f"{ordered_tags[0]}, {ordered_tags[1]} +{len(ordered_tags) - 2}"
                elif len(dsts) > 1:
                    label = f"{src}_to_{len(dsts)}targets"
                else:
                    label = f"{src}_to_{dsts[0]}"

                crossing = _compute_crossing(src, dsts, graph.nodes, g_res.node_domains)
                bundles.append(
                    IRBundle(
                        id=_next_bid(),
                        label=label,
                        src=src,
                        dst=dsts[0],
                        dsts=dsts,
                        source_kind=skind,
                        signals=sigs,
                        width_fwd=w_fwd,
                        width_bwd=w_bwd,
                        crossing=crossing,
                    )
                )
        else:
            for skey in sorted(struct_groups.keys()):
                swires = struct_groups[skey]
                items = [it for w in swires for it in _wire_to_items(w)]
                src, dsts, sigs, w_fwd, w_bwd = resolve_bundle_direction(
                    items, graph.nodes, source_kind="struct"
                )
                st_names = {
                    ep.struct_type
                    for w in swires
                    for ep in (w.driver, *w.loads)
                    if ep.struct_type
                }
                label = next(iter(st_names)) if len(st_names) == 1 else skey
                crossing = _compute_crossing(src, dsts, graph.nodes, g_res.node_domains)
                bundles.append(
                    IRBundle(
                        id=_next_bid(),
                        label=label,
                        src=src,
                        dst=dsts[0],
                        dsts=dsts,
                        source_kind="struct",
                        signals=sigs,
                        width_fwd=w_fwd,
                        width_bwd=w_bwd,
                        crossing=crossing,
                    )
                )

            # Priority 4: Longest common token prefix; Priority 5: Pair fallback
            for pref, pwires in _cluster_by_prefix(after_rules):
                items = [it for w in pwires for it in _wire_to_items(w)]
                skind = "prefix" if pref is not None else "pair"
                src, dsts, sigs, w_fwd, w_bwd = resolve_bundle_direction(
                    items, graph.nodes, source_kind=skind
                )
                if pref is not None:
                    label = pref
                elif len(dsts) > 1:
                    label = f"{src}_to_{len(dsts)}targets"
                else:
                    label = f"{src}_to_{dsts[0]}"
                crossing = _compute_crossing(src, dsts, graph.nodes, g_res.node_domains)
                bundles.append(
                    IRBundle(
                        id=_next_bid(),
                        label=label,
                        src=src,
                        dst=dsts[0],
                        dsts=dsts,
                        source_kind=skind,
                        signals=sigs,
                        width_fwd=w_fwd,
                        width_bwd=w_bwd,
                        crossing=crossing,
                    )
                )

    # Build node ports from resolved bundles so node.ports and bundle.src/dst match 100%
    node_ports: dict[str, list[NodePort]] = defaultdict(list)
    for b in bundles:
        src_port_name = _pick_bundle_port_name(b, is_src=True)
        node_ports[b.src].append(
            NodePort(name=src_port_name, dir="out" if b.width_bwd == 0 else "inout", bundle=b.id)
        )
        for d in b.dsts:
            dst_port_name = _pick_bundle_port_name(b, is_src=False, dst_id=d)
            node_ports[d].append(
                NodePort(name=dst_port_name, dir="in" if b.width_bwd == 0 else "inout", bundle=b.id)
            )

    ir_nodes: list[IRNode] = []
    for nid in sorted(graph.nodes.keys()):
        nn = graph.nodes[nid]
        ports_for_node = node_ports.get(nid, [])
        # Drop IO boundary nodes that only carried filtered global signals (e.g. clk/rst)
        if nn.kind == "io" and not ports_for_node:
            continue
        ir_nodes.append(
            IRNode(
                id=nn.id,
                definition=nn.definition,
                params=dict(nn.params),
                array=nn.array,
                kind=nn.kind,
                domains=g_res.node_domains.get(nid, NodeDomains()),
                ports=ports_for_node,
                drill_down=nn.drill_down,
            )
        )

    ir_warnings = [
        IRWarning(code=c, where=w, detail=d) for (c, w, d) in graph.warnings
    ]

    ir_doc = ModuleIR(
        module=graph.module,
        params=dict(graph.params),
        nodes=ir_nodes,
        bundles=bundles,
        globals=g_res.globals,
        warnings=ir_warnings,
    )
    validate_ir(ir_doc.to_dict())
    return ir_doc


def _pick_bundle_port_name(
    bundle: IRBundle, is_src: bool, dst_id: str | None = None
) -> str:
    if len(bundle.signals) == 1:
        sig = bundle.signals[0]
        if is_src and sig.src_port:
            return sig.src_port
        if not is_src and sig.dst_port:
            return sig.dst_port
    if is_src:
        return bundle.label
    if dst_id and len(bundle.dsts) > 1:
        return f"{bundle.label}_{dst_id}"
    return bundle.label
