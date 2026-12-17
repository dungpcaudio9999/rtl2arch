"""Global net filtering (clocks, resets, scan, high-fanout) and domain annotation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from rtl2arch.config import GlobalsConfig
from rtl2arch.ir.model import IRGlobal, NodeDomains
from rtl2arch.netgraph.builder import NetGraph, NetWire

# Token-boundary regex from spec M1: must NOT match e.g. latest_ptr or first_beat
DEFAULT_GLOBAL_RE = re.compile(
    r"(^|_)(clk|clock|rst|reset|scan|test_mode)(_n|_ni|_i|_o)?($|_)",
    re.IGNORECASE,
)
_CLOCK_RE = re.compile(r"(^|_)(clk|clock)(_n|_ni|_i|_o)?($|_)", re.IGNORECASE)
_RESET_RE = re.compile(r"(^|_)(rst|reset)(_n|_ni|_i|_o)?($|_)", re.IGNORECASE)
_SCAN_RE = re.compile(r"(^|_)(scan|test_mode|dft)(_n|_ni|_i|_o)?($|_)", re.IGNORECASE)


@dataclass
class GlobalFilterResult:
    """Output of global net filtering and domain extraction."""

    globals: list[IRGlobal] = field(default_factory=list)
    global_nets: set[str] = field(default_factory=set)
    kept_wires: list[NetWire] = field(default_factory=list)
    node_domains: dict[str, NodeDomains] = field(default_factory=dict)


def _is_kept(net_name: str, keep_patterns: list[str]) -> bool:
    for pat in keep_patterns:
        if pat == net_name:
            return True
        if any(ch in pat for ch in ("^", "$", "*", "[", "(")):
            try:
                if re.search(pat, net_name):
                    return True
            except re.error:
                pass
    return False


def classify_global_net(
    net_name: str,
    fanout: int,
    num_instances: int,
    config: GlobalsConfig,
    from_parent_input: bool = True,
) -> str | None:
    """Return global net kind ('clock'|'reset'|'scan'|'high_fanout') or None if not global.

    'high_fanout' only applies to broadcast nets entering from a parent input port
    (from_parent_input). Nets driven by an instance or by parent logic are datapath,
    however wide their fanout, and must stay visible.
    """
    if _is_kept(net_name, config.keep):
        return None

    if _CLOCK_RE.search(net_name):
        return "clock"
    if _RESET_RE.search(net_name):
        return "reset"
    if _SCAN_RE.search(net_name):
        return "scan"

    if DEFAULT_GLOBAL_RE.search(net_name):
        return "scan"

    for rx_str in config.extra_regex:
        try:
            if re.search(rx_str, net_name):
                if _CLOCK_RE.search(rx_str):
                    return "clock"
                if _RESET_RE.search(rx_str):
                    return "reset"
                return "scan"
        except re.error:
            continue

    if from_parent_input and fanout >= 4 and num_instances >= 5 and config.fanout_ratio > 0:
        if (fanout / num_instances) > config.fanout_ratio:
            return "high_fanout"

    return None


def filter_globals(
    graph: NetGraph,
    config: GlobalsConfig,
    keep_globals: bool = False,
) -> GlobalFilterResult:
    """Identify global nets, annotate clock/reset domains on nodes, and filter wires."""
    instance_ids = {
        nid for nid, node in graph.nodes.items() if node.kind in ("instance", "blackbox")
    }
    num_instances = len(instance_ids)

    node_domains: dict[str, NodeDomains] = {
        nid: NodeDomains() for nid in graph.nodes
    }

    global_nets: set[str] = set()
    ir_globals: list[IRGlobal] = []

    all_candidate_nets = sorted(
        set(graph.net_endpoints.keys()) | {w.net for w in graph.wires if not w.is_interface}
    )

    for net_name in all_candidate_nets:
        endpoints = graph.net_endpoints.get(net_name, set())
        inst_fanout = len(endpoints & instance_ids)
        total_fanout = len(endpoints)
        drivers = graph.net_drivers.get(net_name, [])
        from_parent_input = bool(drivers) and all(d.node_id == "io_in" for d in drivers)
        kind = classify_global_net(
            net_name, inst_fanout, num_instances, config, from_parent_input
        )
        if kind is None:
            continue

        global_nets.add(net_name)
        fanout_cnt = inst_fanout if inst_fanout > 0 else total_fanout
        ir_globals.append(IRGlobal(net=net_name, kind=kind, fanout=fanout_cnt))

        # Annotate clock/reset domains on connected nodes
        if kind == "clock":
            for nid in endpoints:
                if nid in node_domains and net_name not in node_domains[nid].clk:
                    node_domains[nid].clk.append(net_name)
        elif kind == "reset":
            for nid in endpoints:
                if nid in node_domains and net_name not in node_domains[nid].rst:
                    node_domains[nid].rst.append(net_name)

    for dom in node_domains.values():
        dom.clk.sort()
        dom.rst.sort()

    if keep_globals:
        kept_wires = list(graph.wires)
    else:
        kept_wires = [
            w for w in graph.wires if w.is_interface or w.net not in global_nets
        ]

    return GlobalFilterResult(
        globals=ir_globals,
        global_nets=global_nets,
        kept_wires=kept_wires,
        node_domains=node_domains,
    )
