"""Behavioral Data Path & Control Path extractor for leaf RTL modules.

Converts pyslang-extracted AssignInfo records (continuous assigns, always_comb, always_ff)
inside a leaf ModuleExtraction into an architectural ModuleIR with:
- Datapath blocks: Adder/Subtractor, Multiplier, Divider, Shifter, Comparator, Bitwise, MUX, Registers
- Control blocks: FSM / State Register (`fsm_ctrl`), Control & Handshake Logic (`ctrl_decode`)
- Visually distinguished Data Path (solid) vs Control Path (dashed amber) bundles.
"""

from __future__ import annotations

import re
from collections import defaultdict

from rtl2arch.frontend.slang_loader import AssignInfo, ExprRef, ModuleExtraction
from rtl2arch.ir.model import (
    BundleSignal,
    IRBundle,
    IRNode,
    ModuleIR,
    NodeDomains,
    NodePort,
)

# Datapath operator heuristics
_OP_GROUPS: list[tuple[str, str, re.Pattern[str]]] = [
    ("mul_unit", "multiplier", re.compile(r"(mul|prod|mult)", re.IGNORECASE)),
    ("div_unit", "divider", re.compile(r"(div|rem|quot)", re.IGNORECASE)),
    ("add_sub", "adder_subtractor", re.compile(r"(add|sub|sum|inc|dec|cnt|count|addr)", re.IGNORECASE)),
    ("shifter", "shifter", re.compile(r"(shift|shl|shr|sll|srl|sra|rot|rol|ror)", re.IGNORECASE)),
    ("comparator", "comparator", re.compile(r"(cmp|comp|less|lt|gt|eq|neq|zero|sign)", re.IGNORECASE)),
    ("bitwise", "bitwise_logic", re.compile(r"(and|or|xor|inv|not|mask|bit|logic)", re.IGNORECASE)),
]

_AST_OP_MAP: dict[str, tuple[str, str]] = {
    "add": ("add_sub", "adder_subtractor"),
    "sub": ("add_sub", "adder_subtractor"),
    "mul": ("mul_unit", "multiplier"),
    "div": ("div_unit", "divider"),
    "mod": ("div_unit", "divider"),
    "shl": ("shifter", "shifter"),
    "shr": ("shifter", "shifter"),
    "ashr": ("shifter", "shifter"),
    "eq": ("comparator", "comparator"),
    "neq": ("comparator", "comparator"),
    "lt": ("comparator", "comparator"),
    "le": ("comparator", "comparator"),
    "gt": ("comparator", "comparator"),
    "ge": ("comparator", "comparator"),
    "and": ("bitwise", "bitwise_logic"),
    "or": ("bitwise", "bitwise_logic"),
    "xor": ("bitwise", "bitwise_logic"),
    "not": ("bitwise", "bitwise_logic"),
    "mux": ("result_mux", "mux"),
}

_CLK_RST_RE = re.compile(r"(^|_)(clk|clock|rst|reset|arst|srst)($|_|n|i|o)", re.IGNORECASE)
_FSM_RE = re.compile(r"(^|_)(state|fsm)($|_|d|q|n)", re.IGNORECASE)
_CTRL_SIG_RE = re.compile(
    r"(^|_)(valid|ready|flush|stall|kill|en|enable|we|wen|re|ren|sel|op|operator|operation|"
    r"mode|ctrl|control|req|gnt|ack|irq|exc|exception|branch|taken|miss|hit|busy|done|full|empty|"
    r"state|fsm|trans_id|fu)($|_|i|o|d|q)",
    re.IGNORECASE,
)

_CTRL_BLOCKS = frozenset({"fsm_ctrl", "ctrl_decode", "ctrl_mux"})
CTRL_EDGE_COLOR = "#d97706"  # Amber for Control Path


def _is_clk_rst(name: str) -> bool:
    return bool(_CLK_RST_RE.search(name))


def _is_ctrl_signal(name: str) -> bool:
    return bool(_CTRL_SIG_RE.search(name))


def _expr_nets(expr: ExprRef) -> set[str]:
    nets: set[str] = set()
    if expr.net:
        nets.add(expr.net)
    for src in expr.sources:
        nets.update(_expr_nets(src))
    return nets


def _base_net(name: str) -> str:
    """Extract base signal/port name from struct member or bit-select (e.g. fu_data_i.op -> fu_data_i)."""
    return name.split(".", 1)[0].split("[", 1)[0]


def _extract_data_and_ctrl_nets(expr: ExprRef) -> tuple[set[str], set[str]]:
    """Separate data RHS nets from if/case condition/selector control nets."""
    data_nets: set[str] = set()
    ctrl_nets: set[str] = set()
    if expr.op in ("mux", "case") and len(expr.sources) >= 2:
        # sources[0] is the value branch; sources[1:] are if-conditions / case-selectors
        d0, c0 = _extract_data_and_ctrl_nets(expr.sources[0])
        data_nets.update(d0)
        ctrl_nets.update(c0)
        for cond_src in expr.sources[1:]:
            ctrl_nets.update(_expr_nets(cond_src))
        return data_nets, ctrl_nets
    if expr.net:
        data_nets.add(expr.net)
    for src in expr.sources:
        d, c = _extract_data_and_ctrl_nets(src)
        data_nets.update(d)
        ctrl_nets.update(c)
    return data_nets, ctrl_nets


def _classify_assign(
    lhs_net: str,
    asgn: AssignInfo,
    lhs_assign_count: dict[str, int],
) -> tuple[str, str]:
    """Return (block_id, block_definition) separating Datapath vs Control Path blocks."""
    lhs_low = lhs_net.lower()

    # 1. Sequential elements (always_ff)
    if asgn.op == "ff":
        if _FSM_RE.search(lhs_low):
            return "fsm_ctrl", "fsm_controller"
        if _is_ctrl_signal(lhs_low):
            return "ctrl_decode", "control_logic"
        return "regs_ff", "register_ff"

    # 2. FSM next-state combinational logic
    if _FSM_RE.search(lhs_low):
        return "fsm_ctrl", "fsm_controller"

    # 3. Multiple combinational assignments to same LHS (case / if-else) -> MUX or Control
    rhs_op = (asgn.rhs.op or "").lower()
    if asgn.op == "mux" or rhs_op in ("mux", "case") or lhs_assign_count.get(lhs_net, 0) >= 2:
        if any(k in lhs_low for k in ("res", "out", "result", "rdata", "wdata", "data")):
            return "result_mux", "mux"
        if _is_ctrl_signal(lhs_low):
            return "ctrl_decode", "control_logic"
        if lhs_assign_count.get(lhs_net, 0) >= 2:
            return "result_mux", "mux"

    # 4. Pure control/handshake combinational signals
    op_low = (asgn.op or "").lower()
    if _is_ctrl_signal(lhs_low) and op_low not in ("add", "sub", "mul", "div", "shl", "shr", "ashr"):
        return "ctrl_decode", "control_logic"

    # 5. Datapath operators (from AST op or signal name)
    for cand_op in (op_low, rhs_op):
        if cand_op in _AST_OP_MAP:
            return _AST_OP_MAP[cand_op]

    for bid, bdef, pat in _OP_GROUPS:
        if pat.search(lhs_low):
            return bid, bdef

    return "comb_logic", "comb_datapath"


def build_data_control_path_ir(mod: ModuleExtraction) -> ModuleIR:
    """Extract both Datapath and Control Path blocks and bundles from a leaf ModuleExtraction."""
    in_ports = {p.name for p in mod.top_ports if p.direction in ("in", "inout") and not _is_clk_rst(p.name)}
    out_ports = {p.name for p in mod.top_ports if p.direction in ("out", "inout") and not _is_clk_rst(p.name)}
    clk_ports = sorted(p.name for p in mod.top_ports if "clk" in p.name.lower() or "clock" in p.name.lower())
    rst_ports = sorted(p.name for p in mod.top_ports if "rst" in p.name.lower() or "reset" in p.name.lower())

    # Count combinational assignments per LHS net (detects case/if muxes)
    lhs_assign_count: dict[str, int] = defaultdict(int)
    for a in mod.assigns:
        if a.op == "ff":
            continue
        for ref in a.lhs:
            if ref.net and not _is_clk_rst(ref.net):
                lhs_assign_count[ref.net] += 1

    block_defs: dict[str, str] = {}
    block_is_ff: dict[str, bool] = {}
    block_data_inputs: dict[str, set[str]] = defaultdict(set)
    block_ctrl_inputs: dict[str, set[str]] = defaultdict(set)
    net_driver: dict[str, str] = {p: "io_in" for p in in_ports}
    out_port_drivers: dict[str, set[str]] = defaultdict(set)

    for a in mod.assigns:
        d_nets, c_nets = _extract_data_and_ctrl_nets(a.rhs)
        for ref in a.lhs:
            lhs_net = ref.net
            if not lhs_net or _is_clk_rst(lhs_net):
                continue
            bid, bdef = _classify_assign(lhs_net, a, lhs_assign_count)
            block_defs[bid] = bdef
            if a.op == "ff":
                block_is_ff[bid] = True
            base_lhs = _base_net(lhs_net)
            if base_lhs not in in_ports:
                net_driver[lhs_net] = bid
                net_driver[base_lhs] = bid
            if base_lhs in out_ports:
                out_port_drivers[base_lhs].add(bid)
            for src_net in d_nets:
                if src_net and src_net != lhs_net and not _is_clk_rst(src_net):
                    block_data_inputs[bid].add(src_net)
            for src_net in c_nets:
                if src_net and src_net != lhs_net and not _is_clk_rst(src_net):
                    block_ctrl_inputs[bid].add(src_net)

    nodes: list[IRNode] = []
    if in_ports:
        nodes.append(IRNode(id="io_in", definition="IO_IN", kind="io"))
    for bid in sorted(block_defs.keys()):
        dom = NodeDomains(clk=clk_ports, rst=rst_ports) if block_is_ff.get(bid) else NodeDomains()
        nodes.append(
            IRNode(
                id=bid,
                definition=block_defs[bid],
                kind="instance",
                domains=dom,
            )
        )
    if out_ports:
        nodes.append(IRNode(id="io_out", definition="IO_OUT", kind="io"))

    # Build pairwise dataflow & control-flow bundles
    data_pairs: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)
    ctrl_pairs: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)

    def _resolve_driver(net: str) -> str | None:
        return net_driver.get(net) or net_driver.get(_base_net(net))

    for dst_bid, in_nets in block_data_inputs.items():
        for net in in_nets:
            src_bid = _resolve_driver(net)
            if src_bid and src_bid != dst_bid:
                w = max(1, mod.net_widths.get(net, mod.net_widths.get(_base_net(net), 1)))
                if src_bid in _CTRL_BLOCKS or dst_bid in _CTRL_BLOCKS or _is_ctrl_signal(net):
                    ctrl_pairs[(src_bid, dst_bid)][net] = w
                else:
                    data_pairs[(src_bid, dst_bid)][net] = w

    for dst_bid, c_nets in block_ctrl_inputs.items():
        for net in c_nets:
            src_bid = _resolve_driver(net)
            if src_bid and src_bid != dst_bid:
                w = max(1, mod.net_widths.get(net, mod.net_widths.get(_base_net(net), 1)))
                ctrl_pairs[(src_bid, dst_bid)][net] = w

    for p_name in out_ports:
        drivers = set(out_port_drivers.get(p_name, set()))
        d_single = _resolve_driver(p_name)
        if d_single and d_single != "io_out":
            drivers.add(d_single)
        for src_bid in drivers:
            if src_bid == "io_out":
                continue
            w = max(1, mod.net_widths.get(p_name, 1))
            if src_bid in _CTRL_BLOCKS or _is_ctrl_signal(p_name):
                ctrl_pairs[(src_bid, "io_out")][p_name] = w
            else:
                data_pairs[(src_bid, "io_out")][p_name] = w

    bundles: list[IRBundle] = []
    node_ports: dict[str, list[NodePort]] = defaultdict(list)

    all_pair_entries: list[tuple[str, str, dict[str, int], bool]] = []
    for (src, dst), smap in sorted(data_pairs.items()):
        all_pair_entries.append((src, dst, smap, False))
    for (src, dst), smap in sorted(ctrl_pairs.items()):
        all_pair_entries.append((src, dst, smap, True))

    for b_idx, (src, dst, sig_map, is_ctrl) in enumerate(all_pair_entries):
        bid_str = f"b{b_idx}"
        sigs = [
            BundleSignal(name=s_name, dir="fwd", width=s_w, src_port=s_name, dst_port=s_name)
            for s_name, s_w in sorted(sig_map.items())
        ]
        tot_w = sum(s.width for s in sigs)
        top_sig = max(sigs, key=lambda s: s.width).name
        label = top_sig if len(sigs) == 1 else f"{top_sig} +{len(sigs) - 1}"
        bundles.append(
            IRBundle(
                id=bid_str,
                label=label,
                src=src,
                dst=dst,
                dsts=[dst],
                source_kind="ctrl" if is_ctrl else "pair",
                signals=sigs,
                width_fwd=tot_w,
                width_bwd=0,
                bus_type="CTRL" if is_ctrl else None,
                color=CTRL_EDGE_COLOR if is_ctrl else None,
            )
        )
        node_ports[src].append(NodePort(name=label, dir="out", bundle=bid_str))
        node_ports[dst].append(NodePort(name=label, dir="in", bundle=bid_str))

    for n in nodes:
        n.ports = node_ports.get(n.id, [])

    return ModuleIR(
        module=mod.module,
        params=dict(mod.params),
        nodes=nodes,
        bundles=bundles,
    )


# Backward-compatible alias
build_datapath_ir = build_data_control_path_ir
