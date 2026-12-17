"""Adapter over pyslang to compile RTL and extract hierarchy, ports, and nets."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pyslang
from pyslang import ast, driver


@dataclass
class ExprRef:
    """Normalized representation of a connection or assignment expression."""

    kind: str  # "net" | "const" | "empty" | "concat" | "expr"
    net: str | None = None
    msb: int | None = None
    lsb: int | None = None
    width: int = 1
    const_val: str | None = None
    op: str | None = None
    sources: list[ExprRef] = field(default_factory=list)


@dataclass
class PortConnInfo:
    """Extracted connection on a child instance port."""

    port_name: str
    direction: str  # "in" | "out" | "inout" | "interface" | "unknown"
    width: int = 1
    type_kind: str = "logic"  # "logic" | "struct" | "interface" | "unknown"
    struct_type: str | None = None
    struct_fields: list[tuple[str, int]] = field(default_factory=list)
    iface_inst: str | None = None
    iface_def: str | None = None
    modport: str | None = None
    modport_signals: list[tuple[str, str, int]] = field(default_factory=list)
    expr: ExprRef = field(default_factory=lambda: ExprRef(kind="empty", width=0))


@dataclass
class InstanceInfo:
    """Extracted child module or blackbox instance."""

    id: str
    definition: str
    params: dict[str, Any] = field(default_factory=dict)
    kind: str = "instance"  # "instance" | "blackbox"
    array: dict[str, Any] | None = None
    ports: list[PortConnInfo] = field(default_factory=list)
    has_children: bool = False


@dataclass
class AssignInfo:
    """Extracted continuous assignment or procedural block driver/load relation."""

    lhs: list[ExprRef] = field(default_factory=list)
    rhs: ExprRef = field(default_factory=lambda: ExprRef(kind="empty", width=0))
    is_simple_alias: bool = False
    op: str | None = None
    clk_nets: list[str] = field(default_factory=list)


@dataclass
class TopPortInfo:
    """Extracted port of the module being analyzed."""

    name: str
    direction: str  # "in" | "out" | "inout" | "interface"
    width: int = 1
    type_kind: str = "logic"
    struct_type: str | None = None
    iface_def: str | None = None
    modport: str | None = None


@dataclass
class ModuleExtraction:
    """Raw extracted structural information for one module level."""

    module: str
    params: dict[str, Any] = field(default_factory=dict)
    top_ports: list[TopPortInfo] = field(default_factory=list)
    instances: list[InstanceInfo] = field(default_factory=list)
    assigns: list[AssignInfo] = field(default_factory=list)
    net_widths: dict[str, int] = field(default_factory=dict)
    warnings: list[tuple[str, str, str | None]] = field(default_factory=list)
    children: dict[str, ModuleExtraction] = field(default_factory=dict)


@dataclass
class LoadedDesign:
    """Result of compiling RTL with pyslang."""

    top_module: ModuleExtraction
    source_files: list[str] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)


_SLICE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_$]*)(?:\[(\d+)(?::(\d+))?\])?$")
_CONST_LIT_RE = re.compile(r"^(\d*'[bBdDhHoO][0-9a-fA-F_xXzZ?]+|\d+|'[01xXzZ])$")


def _dir_to_str(direction: Any) -> str:
    if direction is None:
        return "inout"
    name = getattr(direction, "name", str(direction)).lower()
    if "inout" in name:
        return "inout"
    if "out" in name:
        return "out"
    if "in" in name:
        return "in"
    if "ref" in name:
        return "inout"
    return "inout"


def _const_to_int(val: Any) -> int | None:
    if val is None:
        return None
    try:
        return int(val.value)
    except Exception:
        try:
            return int(str(val), 0)
        except Exception:
            return None


def _param_value_to_py(val: Any) -> int | float | str | bool:
    if val is None:
        return ""
    if isinstance(val, (bool, int, float)):
        return val
    # pyslang ConstantValue
    s = str(val).strip()
    if s in ("1'b1", "1'h1", "true"):
        return 1
    if s in ("1'b0", "1'h0", "false"):
        return 0
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        pass
    # Strip quotes if string literal
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1]
    return s


def _type_bit_width(tp: Any) -> int:
    if tp is None:
        return 1
    try:
        w = int(tp.bitWidth)
        return max(w, 1)
    except Exception:
        return 1


def _extract_struct_info(tp: Any) -> tuple[str, str | None, list[tuple[str, int]]]:
    if tp is None:
        return "logic", None, []
    try:
        canon = tp.canonicalType
    except Exception:
        canon = tp
    if isinstance(canon, (ast.PackedStructType, ast.UnpackedStructType)):
        fields: list[tuple[str, int]] = []
        try:
            for f in canon:
                fname = getattr(f, "name", None)
                ftype = getattr(f, "type", None)
                if fname:
                    fields.append((str(fname), _type_bit_width(ftype)))
        except Exception:
            pass
        type_name = str(tp) if tp is not None else None
        if type_name and "::" in type_name:
            type_name = type_name.split("::")[-1]
        return "struct", type_name, fields
    return "logic", None, []


def _extract_expr(expr: Any) -> ExprRef:
    """Convert a pyslang AST expression into a normalized ExprRef."""
    if expr is None:
        return ExprRef(kind="empty", width=0)

    if isinstance(expr, ast.EmptyArgumentExpression):
        return ExprRef(kind="empty", width=0)

    if isinstance(expr, ast.InvalidExpression):
        return ExprRef(kind="empty", width=0)

    width = _type_bit_width(getattr(expr, "type", None))

    if isinstance(expr, ast.ConversionExpression):
        # If it converts a constant literal, preserve const
        inner = _extract_expr(expr.operand)
        inner.width = width
        return inner

    if isinstance(expr, (ast.IntegerLiteral, ast.UnbasedUnsizedIntegerLiteral, ast.RealLiteral)):
        return ExprRef(kind="const", width=width, const_val=str(expr.value))

    # Check if expression folds to a pure literal constant (not a parameter/net ref)
    if isinstance(expr, ast.NamedValueExpression):
        sym = expr.symbol
        if isinstance(sym, ast.ParameterSymbol):
            return ExprRef(kind="const", width=width, const_val=str(sym.value))
        return ExprRef(kind="net", net=str(sym.name), width=width)

    if isinstance(expr, ast.HierarchicalValueExpression):
        sym = expr.symbol
        return ExprRef(kind="net", net=str(sym.name), width=width)

    if isinstance(expr, ast.RangeSelectExpression):
        inner = _extract_expr(expr.value)
        msb = _const_to_int(getattr(expr.left, "constant", None))
        lsb = _const_to_int(getattr(expr.right, "constant", None))
        if inner.kind == "net":
            return ExprRef(kind="net", net=inner.net, msb=msb, lsb=lsb, width=width)
        return ExprRef(kind="expr", op="slice", width=width, sources=[inner])

    if isinstance(expr, ast.ElementSelectExpression):
        inner = _extract_expr(expr.value)
        idx = _const_to_int(getattr(expr.selector, "constant", None))
        if inner.kind == "net":
            return ExprRef(kind="net", net=inner.net, msb=idx, lsb=idx, width=width)
        return ExprRef(kind="expr", op="index", width=width, sources=[inner])

    if isinstance(expr, ast.MemberAccessExpression):
        base = _extract_expr(expr.value)
        member_name = str(expr.member.name)
        if base.kind == "net" and base.net:
            # Preserve base net so parent net connectivity still resolves, or dot name
            return ExprRef(kind="net", net=f"{base.net}.{member_name}", width=width)
        return ExprRef(kind="expr", op="member", width=width, sources=[base])

    if isinstance(expr, ast.ConcatenationExpression):
        ops = [_extract_expr(o) for o in expr.operands]
        non_empty = [o for o in ops if o.kind != "empty"]
        return ExprRef(kind="concat", width=width, sources=non_empty)

    if isinstance(expr, ast.ReplicationExpression):
        inner = _extract_expr(expr.concat)
        return ExprRef(kind="concat", width=width, sources=[inner])

    if isinstance(expr, ast.AssignmentExpression):
        # On Output/InOut PortConnection, AssignmentExpression(left=ext, right=Empty)
        return _extract_expr(expr.left)

    if isinstance(expr, ast.ArbitrarySymbolExpression):
        sym = expr.symbol
        return ExprRef(kind="net", net=str(sym.name), width=width)

    if isinstance(expr, ast.UnaryExpression):
        sub = _extract_expr(expr.operand)
        op_name = getattr(getattr(expr, "op", None), "name", "unary")
        return ExprRef(kind="expr", op=str(op_name), width=width, sources=[sub])

    if isinstance(expr, ast.BinaryExpression):
        left = _extract_expr(expr.left)
        right = _extract_expr(expr.right)
        op_name = getattr(getattr(expr, "op", None), "name", "binop")
        return ExprRef(
            kind="expr",
            op=str(op_name),
            width=width,
            sources=[s for s in (left, right) if s.kind != "empty"],
        )

    if isinstance(expr, ast.ConditionalExpression):
        srcs: list[ExprRef] = []
        for cond in getattr(expr, "conditions", []) or []:
            ce = getattr(cond, "expr", None)
            if ce is not None:
                srcs.append(_extract_expr(ce))
        srcs.append(_extract_expr(expr.left))
        srcs.append(_extract_expr(expr.right))
        return ExprRef(
            kind="expr",
            op="mux",
            width=width,
            sources=[s for s in srcs if s.kind != "empty"],
        )

    # Generic fallback: collect any referenced sub-expressions if attributes exist
    fallback_srcs: list[ExprRef] = []
    for attr in ("operand", "left", "right", "value", "expr"):
        child = getattr(expr, attr, None)
        if child is not None and child is not expr:
            sub = _extract_expr(child)
            if sub.kind != "empty":
                fallback_srcs.append(sub)
    if fallback_srcs:
        return ExprRef(kind="expr", op=type(expr).__name__, width=width, sources=fallback_srcs)

    return ExprRef(kind="empty", width=0)


def _extract_lvalue(expr: Any) -> list[ExprRef]:
    if expr is None:
        return []
    if isinstance(expr, ast.ConcatenationExpression):
        res: list[ExprRef] = []
        for op in expr.operands:
            res.extend(_extract_lvalue(op))
        return res
    ref = _extract_expr(expr)
    return [ref] if ref.kind != "empty" else []


def _collect_procedural_assigns(
    stmt: Any,
    proc_op: str,
    clk_nets: list[str],
    out: list[AssignInfo],
) -> None:
    if stmt is None:
        return

    if isinstance(stmt, ast.TimedStatement):
        timing = stmt.timing
        clks = list(clk_nets)
        if isinstance(timing, ast.SignalEventControl):
            ref = _extract_expr(timing.expr)
            if ref.kind == "net" and ref.net:
                clks.append(ref.net)
        elif hasattr(timing, "events"):
            for ev in timing.events:
                if hasattr(ev, "expr"):
                    ref = _extract_expr(ev.expr)
                    if ref.kind == "net" and ref.net:
                        clks.append(ref.net)
        _collect_procedural_assigns(stmt.stmt, proc_op, clks, out)
        return

    if isinstance(stmt, ast.BlockStatement):
        body = stmt.body
        if isinstance(body, (list, tuple)):
            for item in body:
                _collect_procedural_assigns(item, proc_op, clk_nets, out)
        else:
            _collect_procedural_assigns(body, proc_op, clk_nets, out)
        return

    if isinstance(stmt, ast.StatementList):
        for item in stmt.list:
            _collect_procedural_assigns(item, proc_op, clk_nets, out)
        return

    if isinstance(stmt, ast.ExpressionStatement):
        expr = stmt.expr
        if isinstance(expr, ast.AssignmentExpression):
            lhs = _extract_lvalue(expr.left)
            rhs = _extract_expr(expr.right)
            is_alias = proc_op == "comb" and rhs.kind in ("net", "concat")
            if lhs and rhs.kind != "empty":
                out.append(
                    AssignInfo(
                        lhs=lhs,
                        rhs=rhs,
                        is_simple_alias=is_alias,
                        op=None if is_alias else proc_op,
                        clk_nets=list(clk_nets),
                    )
                )
        return

    if isinstance(stmt, ast.ConditionalStatement):
        cond_srcs: list[ExprRef] = []
        for cond in getattr(stmt, "conditions", []) or []:
            ce = getattr(cond, "expr", None)
            if ce is not None:
                cond_srcs.append(_extract_expr(ce))
        sub_assigns: list[AssignInfo] = []
        _collect_procedural_assigns(stmt.ifTrue, proc_op, clk_nets, sub_assigns)
        _collect_procedural_assigns(stmt.ifFalse, proc_op, clk_nets, sub_assigns)
        for a in sub_assigns:
            # Condition also drives LHS in mux/if
            if cond_srcs:
                all_srcs = [a.rhs, *cond_srcs]
                a.rhs = ExprRef(kind="expr", op="mux", width=a.rhs.width, sources=all_srcs)
                a.is_simple_alias = False
                a.op = proc_op
            out.append(a)
        return

    if isinstance(stmt, ast.CaseStatement):
        sel_ref = _extract_expr(stmt.expr)
        sub_assigns = []
        for item in getattr(stmt, "items", []) or []:
            _collect_procedural_assigns(
                getattr(item, "stmt", None), proc_op, clk_nets, sub_assigns
            )
        _collect_procedural_assigns(
            getattr(stmt, "defaultCase", None), proc_op, clk_nets, sub_assigns
        )
        for a in sub_assigns:
            if sel_ref.kind != "empty":
                a.rhs = ExprRef(
                    kind="expr", op="case", width=a.rhs.width, sources=[a.rhs, sel_ref]
                )
                a.is_simple_alias = False
                a.op = proc_op
            out.append(a)
        return

    # Fallback for loops / other compound statements
    for attr in ("body", "stmt", "ifTrue", "ifFalse"):
        child = getattr(stmt, attr, None)
        if child is not None:
            _collect_procedural_assigns(child, proc_op, clk_nets, out)


def _extract_modport_signals(mp_sym: Any) -> list[tuple[str, str, int]]:
    sigs: list[tuple[str, str, int]] = []
    if mp_sym is None:
        return sigs
    try:
        for member in mp_sym:
            if isinstance(member, ast.ModportPortSymbol):
                sigs.append(
                    (
                        str(member.name),
                        _dir_to_str(member.direction),
                        _type_bit_width(getattr(member, "type", None)),
                    )
                )
    except Exception:
        pass
    return sigs


def _extract_instance_ports(inst: ast.InstanceSymbol) -> list[PortConnInfo]:
    ports: list[PortConnInfo] = []
    for pc in inst.portConnections:
        port = pc.port
        pname = str(port.name)
        iface_sym, mp_sym = pc.ifaceConn
        if isinstance(port, ast.InterfacePortSymbol) or iface_sym is not None:
            iface_inst = str(iface_sym.name) if iface_sym is not None else None
            iface_def = None
            if iface_sym is not None and hasattr(iface_sym, "definition"):
                iface_def = str(iface_sym.definition.name)
            elif hasattr(port, "interfaceDef") and port.interfaceDef is not None:
                iface_def = str(port.interfaceDef.name)
            mp_name = str(mp_sym.name) if mp_sym is not None else None
            if mp_name is None and hasattr(port, "modport") and port.modport is not None:
                mp_name = str(port.modport.name)
            mp_sigs = _extract_modport_signals(mp_sym)
            if not mp_sigs and iface_sym is not None and hasattr(iface_sym, "body"):
                # Whole interface without modport: list internal nets/vars
                for m in iface_sym.body:
                    if isinstance(m, (ast.NetSymbol, ast.VariableSymbol)):
                        mp_sigs.append((str(m.name), "inout", _type_bit_width(m.type)))
            total_w = sum(s[2] for s in mp_sigs) or 1
            expr_ref = (
                ExprRef(kind="net", net=iface_inst, width=total_w)
                if iface_inst
                else ExprRef(kind="empty", width=0)
            )
            ports.append(
                PortConnInfo(
                    port_name=pname,
                    direction="interface",
                    width=total_w,
                    type_kind="interface",
                    iface_inst=iface_inst,
                    iface_def=iface_def,
                    modport=mp_name,
                    modport_signals=mp_sigs,
                    expr=expr_ref,
                )
            )
            continue

        # Standard PortSymbol
        pdir = _dir_to_str(getattr(port, "direction", None))
        ptype = getattr(port, "type", None)
        pwidth = _type_bit_width(ptype)
        tkind, stype, sfields = _extract_struct_info(ptype)
        expr_ref = _extract_expr(pc.expression)
        ports.append(
            PortConnInfo(
                port_name=pname,
                direction=pdir,
                width=pwidth,
                type_kind=tkind,
                struct_type=stype,
                struct_fields=sfields,
                expr=expr_ref,
            )
        )
    return ports


def _parse_syntax_expr_str(expr_text: str, net_widths: dict[str, int]) -> ExprRef:
    txt = expr_text.strip()
    if not txt:
        return ExprRef(kind="empty", width=0)
    if _CONST_LIT_RE.match(txt):
        return ExprRef(kind="const", width=1, const_val=txt)
    if txt.startswith("{") and txt.endswith("}"):
        inner = txt[1:-1]
        parts = [p.strip() for p in inner.split(",") if p.strip()]
        srcs = [_parse_syntax_expr_str(p, net_widths) for p in parts]
        total_w = sum(s.width for s in srcs) or 1
        return ExprRef(kind="concat", width=total_w, sources=srcs)
    m = _SLICE_RE.match(txt)
    if m:
        net = m.group(1)
        msb = int(m.group(2)) if m.group(2) is not None else None
        lsb = int(m.group(3)) if m.group(3) is not None else msb
        if msb is not None and lsb is not None:
            w = abs(msb - lsb) + 1
        else:
            w = net_widths.get(net, 1)
        return ExprRef(kind="net", net=net, msb=msb, lsb=lsb, width=w)
    # Fallback: extract identifiers
    ids = re.findall(r"\b([A-Za-z_][A-Za-z0-9_$]*)\b", txt)
    srcs = [ExprRef(kind="net", net=i, width=net_widths.get(i, 1)) for i in ids]
    if len(srcs) == 1:
        return srcs[0]
    if srcs:
        return ExprRef(kind="expr", op="syntax", width=1, sources=srcs)
    return ExprRef(kind="empty", width=0)


def _extract_blackbox_ports(
    sym: ast.UninstantiatedDefSymbol, net_widths: dict[str, int]
) -> list[PortConnInfo]:
    ports: list[PortConnInfo] = []
    port_names = [str(n) for n in sym.portNames]
    expr_strs: list[str] = []

    syn = getattr(sym, "syntax", None)
    if syn is not None and hasattr(syn, "connections"):
        named_map: dict[str, str] = {}
        ordered_list: list[str] = []
        for conn in syn.connections:
            cname = type(conn).__name__
            if "NamedPortConnection" in cname:
                pname = str(conn.name.valueText) if hasattr(conn, "name") else ""
                etext = str(conn.expr).strip() if getattr(conn, "expr", None) is not None else ""
                if pname:
                    named_map[pname] = etext
            elif "OrderedPortConnection" in cname:
                etext = str(conn.expr).strip() if getattr(conn, "expr", None) is not None else ""
                ordered_list.append(etext)
        if named_map:
            expr_strs = [named_map.get(pn, "") for pn in port_names]
        else:
            expr_strs = ordered_list

    for idx, pn in enumerate(port_names):
        etext = expr_strs[idx] if idx < len(expr_strs) else ""
        expr_ref = _parse_syntax_expr_str(etext, net_widths)
        # Heuristic direction for blackbox stub; refined later in netgraph
        low = pn.lower()
        if low.endswith(("_o", "_out")) or low.startswith(("out_", "o_", "dout")):
            pdir = "out"
        elif (
            low.endswith(("_i", "_in"))
            or low.startswith(("in_", "i_", "din"))
            or low in ("clk", "rst_n", "rst")
        ):
            pdir = "in"
        else:
            pdir = "inout"
        ports.append(
            PortConnInfo(
                port_name=pn,
                direction=pdir,
                width=max(expr_ref.width, 1),
                type_kind="unknown",
                expr=expr_ref,
            )
        )
    return ports


def _extract_params(body: ast.InstanceBodySymbol) -> dict[str, Any]:
    params: dict[str, Any] = {}
    for p in getattr(body, "parameters", []) or []:
        if isinstance(p, ast.ParameterSymbol):
            params[str(p.name)] = _param_value_to_py(p.value)
    return params


def _body_has_children(body: ast.InstanceBodySymbol) -> bool:
    for m in body:
        if isinstance(m, ast.InstanceSymbol) and not m.isInterface:
            return True
        if isinstance(m, (ast.InstanceArraySymbol, ast.UninstantiatedDefSymbol)):
            return True
        if isinstance(m, (ast.GenerateBlockSymbol, ast.GenerateBlockArraySymbol)):
            return True
    return False


def _merge_expr_refs(refs: list[ExprRef]) -> ExprRef:
    """Merge expressions from collapsed array elements."""
    non_empty = [r for r in refs if r.kind != "empty"]
    if not non_empty:
        return ExprRef(kind="empty", width=0)
    if len(non_empty) == 1:
        return non_empty[0]

    # Deduplicate identical references (e.g. broadcast wire to all array elements)
    seen: dict[tuple[Any, ...], ExprRef] = {}
    for r in non_empty:
        key = (r.kind, r.net, r.msb, r.lsb, r.const_val)
        if key not in seen:
            seen[key] = r
    unique = list(seen.values())
    if len(unique) == 1:
        return unique[0]

    # If all are slices of the same net, combine width cleanly
    if all(u.kind == "net" and u.net == unique[0].net for u in unique):
        msbs = [u.msb for u in unique if u.msb is not None]
        lsbs = [u.lsb for u in unique if u.lsb is not None]
        total_w = sum(u.width for u in unique)
        if msbs and lsbs:
            return ExprRef(
                kind="net",
                net=unique[0].net,
                msb=max(msbs),
                lsb=min(lsbs),
                width=total_w,
            )
    total_w = sum(u.width for u in unique)
    return ExprRef(kind="concat", width=total_w, sources=unique)


def _collapse_instances(
    insts: list[InstanceInfo],
    count: int,
    range_str: str | None,
    array_kind: str,
    inst_id: str,
) -> InstanceInfo:
    first = insts[0]
    merged_ports: list[PortConnInfo] = []
    for p_idx, p0 in enumerate(first.ports):
        exprs = [inst.ports[p_idx].expr for inst in insts if p_idx < len(inst.ports)]
        merged_expr = _merge_expr_refs(exprs)
        merged_ports.append(
            PortConnInfo(
                port_name=p0.port_name,
                direction=p0.direction,
                width=max(p0.width, merged_expr.width) if merged_expr.kind != "empty" else p0.width,
                type_kind=p0.type_kind,
                struct_type=p0.struct_type,
                struct_fields=p0.struct_fields,
                iface_inst=p0.iface_inst,
                iface_def=p0.iface_def,
                modport=p0.modport,
                modport_signals=p0.modport_signals,
                expr=merged_expr,
            )
        )
    return InstanceInfo(
        id=inst_id,
        definition=first.definition,
        params=dict(first.params),
        kind=first.kind,
        array={"count": count, "range": range_str, "kind": array_kind},
        ports=merged_ports,
        has_children=first.has_children,
    )


def _extract_scope_items(
    scope: Any,
    net_widths: dict[str, int],
    expand_arrays: bool,
    instances_out: list[InstanceInfo],
    assigns_out: list[AssignInfo],
    child_bodies: dict[str, tuple[ast.InstanceBodySymbol, InstanceInfo]],
    prefix: str = "",
) -> None:
    for m in scope:
        if isinstance(m, (ast.NetSymbol, ast.VariableSymbol)):
            net_widths[str(m.name)] = _type_bit_width(m.type)

        elif isinstance(m, ast.InstanceSymbol):
            if m.isInterface:
                continue
            inst_id = f"{prefix}{m.name}" if prefix else str(m.name)
            body = m.body
            has_kids = _body_has_children(body)
            info = InstanceInfo(
                id=inst_id,
                definition=str(m.definition.name),
                params=_extract_params(body),
                kind="instance",
                array=None,
                ports=_extract_instance_ports(m),
                has_children=has_kids,
            )
            instances_out.append(info)
            if has_kids:
                child_bodies[inst_id] = (body, info)

        elif isinstance(m, ast.UninstantiatedDefSymbol):
            inst_id = f"{prefix}{m.name}" if prefix else str(m.name)
            instances_out.append(
                InstanceInfo(
                    id=inst_id,
                    definition=str(m.definitionName),
                    params={},
                    kind="blackbox",
                    array=None,
                    ports=_extract_blackbox_ports(m, net_widths),
                    has_children=False,
                )
            )

        elif isinstance(m, ast.InstanceArraySymbol):
            elements = [el for el in m.elements if isinstance(el, ast.InstanceSymbol)]
            if not elements:
                continue
            arr_name = str(m.name)
            range_str = str(m.range) if getattr(m, "range", None) is not None else None
            if expand_arrays:
                for idx, el in enumerate(elements):
                    if el.isInterface:
                        continue
                    el_id = f"{prefix}{arr_name}[{idx}]"
                    body = el.body
                    has_kids = _body_has_children(body)
                    info = InstanceInfo(
                        id=el_id,
                        definition=str(el.definition.name),
                        params=_extract_params(body),
                        kind="instance",
                        array=None,
                        ports=_extract_instance_ports(el),
                        has_children=has_kids,
                    )
                    instances_out.append(info)
                    if has_kids:
                        child_bodies[el_id] = (body, info)
            else:
                el_infos = []
                for el in elements:
                    if el.isInterface:
                        continue
                    body = el.body
                    el_infos.append(
                        InstanceInfo(
                            id=arr_name,
                            definition=str(el.definition.name),
                            params=_extract_params(body),
                            kind="instance",
                            ports=_extract_instance_ports(el),
                            has_children=_body_has_children(body),
                        )
                    )
                if el_infos:
                    collapsed = _collapse_instances(
                        el_infos,
                        count=len(el_infos),
                        range_str=range_str,
                        array_kind="instance",
                        inst_id=f"{prefix}{arr_name}" if prefix else arr_name,
                    )
                    instances_out.append(collapsed)
                    if collapsed.has_children:
                        child_bodies[collapsed.id] = (elements[0].body, collapsed)

        elif isinstance(m, ast.GenerateBlockSymbol):
            if getattr(m, "isUninstantiated", False):
                continue
            blk_name = str(m.name) if getattr(m, "name", None) else ""
            sub_prefix = f"{prefix}{blk_name}." if blk_name else prefix
            _extract_scope_items(
                m,
                net_widths,
                expand_arrays,
                instances_out,
                assigns_out,
                child_bodies,
                prefix=sub_prefix,
            )

        elif isinstance(m, ast.GenerateBlockArraySymbol):
            entries = [e for e in m.entries if not getattr(e, "isUninstantiated", False)]
            if not entries:
                continue
            gen_name = str(m.name) if getattr(m, "name", None) else "gen"
            if expand_arrays:
                for idx, entry in enumerate(entries):
                    sub_prefix = f"{prefix}{gen_name}[{idx}]."
                    _extract_scope_items(
                        entry,
                        net_widths,
                        expand_arrays,
                        instances_out,
                        assigns_out,
                        child_bodies,
                        prefix=sub_prefix,
                    )
            else:
                # Extract instances per entry; if every entry creates same structure, collapse
                per_entry_insts: list[list[InstanceInfo]] = []
                per_entry_bodies: list[dict[str, tuple[ast.InstanceBodySymbol, InstanceInfo]]] = []
                for entry in entries:
                    e_insts: list[InstanceInfo] = []
                    e_bodies: dict[str, tuple[ast.InstanceBodySymbol, InstanceInfo]] = {}
                    _extract_scope_items(
                        entry,
                        net_widths,
                        expand_arrays,
                        e_insts,
                        assigns_out,
                        e_bodies,
                        prefix="",
                    )
                    per_entry_insts.append(e_insts)
                    per_entry_bodies.append(e_bodies)

                # Group by (instance path, definition) across entries rather than by slot,
                # so loops whose entries differ (e.g. an if-generate that instantiates only
                # for some indices) still collapse into one ×N block per instance kind.
                groups: dict[tuple[str, str], list[tuple[int, InstanceInfo]]] = {}
                for idx, entry_list in enumerate(per_entry_insts):
                    for inst in entry_list:
                        groups.setdefault((inst.id, inst.definition), []).append((idx, inst))
                existing_ids = {i.id for i in instances_out}
                for (base_name, _def), members in groups.items():
                    if len(members) < 2:
                        idx, inst = members[0]
                        orig_id = inst.id
                        inst.id = f"{prefix}{gen_name}[{idx}].{orig_id}"
                        instances_out.append(inst)
                        if orig_id in per_entry_bodies[idx]:
                            child_bodies[inst.id] = (per_entry_bodies[idx][orig_id][0], inst)
                        continue
                    idxs = [i for i, _ in members]
                    contiguous = idxs == list(range(idxs[0], idxs[-1] + 1))
                    candidate_id = f"{prefix}{base_name}" if prefix else base_name
                    if candidate_id in existing_ids:
                        candidate_id = f"{prefix}{gen_name}.{base_name}"
                    existing_ids.add(candidate_id)
                    group = [inst for _, inst in members]
                    collapsed = _collapse_instances(
                        group,
                        count=len(group),
                        range_str=f"[{idxs[0]}:{idxs[-1]}]" if contiguous else None,
                        array_kind="generate",
                        inst_id=candidate_id,
                    )
                    instances_out.append(collapsed)
                    first_idx = idxs[0]
                    if collapsed.has_children and base_name in per_entry_bodies[first_idx]:
                        child_bodies[collapsed.id] = (
                            per_entry_bodies[first_idx][base_name][0],
                            collapsed,
                        )

        elif isinstance(m, ast.ContinuousAssignSymbol):
            asgn = m.assignment
            if isinstance(asgn, ast.AssignmentExpression):
                lhs = _extract_lvalue(asgn.left)
                rhs = _extract_expr(asgn.right)
                is_alias = rhs.kind in ("net", "concat")
                if lhs and rhs.kind != "empty":
                    assigns_out.append(
                        AssignInfo(
                            lhs=lhs,
                            rhs=rhs,
                            is_simple_alias=is_alias,
                            op=None if is_alias else (rhs.op or "comb"),
                        )
                    )

        elif isinstance(m, ast.ProceduralBlockSymbol):
            pk = str(getattr(m, "procedureKind", "")).lower()
            proc_op = "ff" if "ff" in pk else "comb"
            _collect_procedural_assigns(m.body, proc_op, [], assigns_out)


def _extract_module_body(
    module_name: str,
    body: ast.InstanceBodySymbol,
    expand_arrays: bool,
    depth: int,
    visited_defs: set[str] | None = None,
) -> ModuleExtraction:
    if visited_defs is None:
        visited_defs = set()

    net_widths: dict[str, int] = {}
    top_ports: list[TopPortInfo] = []

    for m in body:
        if isinstance(m, (ast.NetSymbol, ast.VariableSymbol)):
            net_widths[str(m.name)] = _type_bit_width(m.type)

    for p in getattr(body, "portList", []) or []:
        if isinstance(p, ast.PortSymbol):
            ptype = getattr(p, "type", None)
            tkind, stype, _ = _extract_struct_info(ptype)
            pw = _type_bit_width(ptype)
            net_widths[str(p.name)] = pw
            top_ports.append(
                TopPortInfo(
                    name=str(p.name),
                    direction=_dir_to_str(p.direction),
                    width=pw,
                    type_kind=tkind,
                    struct_type=stype,
                )
            )
        elif isinstance(p, ast.InterfacePortSymbol):
            iface_def = (
                str(p.interfaceDef.name)
                if getattr(p, "interfaceDef", None) is not None
                else None
            )
            mp_name = str(p.modport.name) if getattr(p, "modport", None) is not None else None
            top_ports.append(
                TopPortInfo(
                    name=str(p.name),
                    direction="interface",
                    width=1,
                    type_kind="interface",
                    iface_def=iface_def,
                    modport=mp_name,
                )
            )

    instances: list[InstanceInfo] = []
    assigns: list[AssignInfo] = []
    child_bodies: dict[str, tuple[ast.InstanceBodySymbol, InstanceInfo]] = {}

    _extract_scope_items(
        body,
        net_widths,
        expand_arrays,
        instances,
        assigns,
        child_bodies,
    )

    warnings: list[tuple[str, str, str | None]] = []
    for inst in instances:
        if inst.kind == "blackbox":
            warnings.append(
                ("BLACKBOX_MODULE", inst.id, f"Unresolved module definition '{inst.definition}'")
            )

    children: dict[str, ModuleExtraction] = {}
    if depth > 1:
        for _inst_id, (c_body, c_info) in child_bodies.items():
            c_def = c_info.definition
            if c_def not in children and c_def not in visited_defs:
                children[c_def] = _extract_module_body(
                    c_def,
                    c_body,
                    expand_arrays=expand_arrays,
                    depth=depth - 1,
                    visited_defs=visited_defs | {module_name},
                )

    return ModuleExtraction(
        module=module_name,
        params=_extract_params(body),
        top_ports=top_ports,
        instances=instances,
        assigns=assigns,
        net_widths=net_widths,
        warnings=warnings,
        children=children,
    )


def _choose_filelist_flag(filelist: str | Path) -> str:
    """Use -F when paths inside filelist are relative to the filelist directory."""
    fl_path = Path(filelist)
    if not fl_path.exists():
        return "-f"
    fl_dir = fl_path.parent
    try:
        lines = fl_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return "-f"
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith(("#", "//", "+", "-")):
            continue
        cand = Path(line)
        if not cand.is_absolute() and not cand.exists() and (fl_dir / cand).exists():
            return "-F"
    return "-f"


def load_design(
    files: list[str] | None = None,
    filelist: str | Path | None = None,
    top: str | None = None,
    incdirs: list[str] | None = None,
    defines: list[str] | None = None,
    ignore_unknown_modules: bool = False,
    expand_arrays: bool = False,
    depth: int = 1,
) -> LoadedDesign:
    """Compile Verilog/SystemVerilog sources using pyslang and extract top module."""
    args: list[str] = ["rtl2arch"]
    if filelist is not None:
        args.extend([_choose_filelist_flag(filelist), str(filelist)])
    for inc in incdirs or []:
        args.extend(["-I", str(inc)])
    for d in defines or []:
        args.extend(["-D", str(d)])
    if top is not None:
        args.extend(["--top", top])
    if ignore_unknown_modules:
        args.append("--ignore-unknown-modules")
    for f in files or []:
        args.append(str(f))

    drv = driver.Driver()
    drv.addStandardArgs()
    if not drv.parseCommandLine(shlex.join(args)):
        raise RuntimeError(f"pyslang failed to parse command line options: {args}")

    drv.processOptions()
    drv.parseAllSources()
    comp = drv.createCompilation()

    diags = comp.getAllDiagnostics()
    diag_engine = drv.diagEngine
    diag_messages: list[str] = []
    has_fatal_error = False
    for diag in diags:
        try:
            sev = diag_engine.getSeverity(diag.code, diag.location)
            msg = pyslang.DiagnosticEngine.reportAll(drv.sourceManager, [diag])
        except Exception:
            sev = pyslang.DiagnosticSeverity.Warning
            msg = str(diag.code)
        msg_clean = msg.strip()
        if msg_clean:
            diag_messages.append(msg_clean)
        if sev in (pyslang.DiagnosticSeverity.Error, pyslang.DiagnosticSeverity.Fatal):
            # Missing module errors are reported when --ignore-unknown-modules is not set
            has_fatal_error = True

    root = comp.getRoot()
    top_instances = list(root.topInstances)
    if not top_instances:
        detail = "\n".join(diag_messages[:10])
        raise RuntimeError(f"No top module found (requested --top {top}).\n{detail}")

    target_inst = top_instances[0]
    if top is not None:
        for t in top_instances:
            if str(t.name) == top or str(t.definition.name) == top:
                target_inst = t
                break

    if has_fatal_error and not ignore_unknown_modules:
        # Proceed if top module body was elaborated, while keeping diagnostics as warnings
        pass

    source_files: list[str] = []
    sm = drv.sourceManager
    for tree in drv.syntaxTrees:
        try:
            fname = str(sm.getFileName(tree.root.sourceRange.start))
            if fname and fname not in source_files:
                source_files.append(fname)
        except Exception:
            pass

    top_mod = _extract_module_body(
        module_name=str(target_inst.definition.name),
        body=target_inst.body,
        expand_arrays=expand_arrays,
        depth=max(1, depth),
    )
    for dm in diag_messages:
        top_mod.warnings.append(("SLANG_DIAGNOSTIC", top_mod.module, dm))

    return LoadedDesign(
        top_module=top_mod,
        source_files=source_files,
        diagnostics=diag_messages,
    )
