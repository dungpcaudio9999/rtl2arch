"""Fold sibling instances of the same definition into one ×N block.

Architecture views care about *kinds* of blocks and the direction of traffic between
them, not about each of sixteen identical CSR registers. This pass runs on the IR,
after bundling, so the IR stays the single source of truth for every backend.
"""

from __future__ import annotations

from collections import defaultdict

from rtl2arch.ir.model import IRBundle, IRNode, ModuleIR, NodePort


def group_same_definition(ir: ModuleIR, threshold: int) -> ModuleIR:
    """Merge >= threshold scalar instances sharing a definition (threshold <= 1 disables)."""
    if threshold <= 1:
        return ir

    by_def: dict[str, list[IRNode]] = defaultdict(list)
    for n in ir.nodes:
        # Arrays and blackboxes keep their identity; only plain scalar instances fold.
        if n.kind == "instance" and n.array is None:
            by_def[n.definition].append(n)

    taken = {n.id for n in ir.nodes}
    remap: dict[str, str] = {}
    merged: dict[str, IRNode] = {}
    for definition, members in by_def.items():
        if len(members) < threshold:
            continue
        gid = definition if definition not in taken else f"{definition}_grp"
        taken.add(gid)
        node = IRNode(
            id=gid,
            definition=definition,
            params={},  # members may differ in parameters; do not pick one
            array={
                "count": len(members),
                "range": None,
                "kind": "group",
                "members": sorted(m.id for m in members),
            },
            kind="instance",
            drill_down=members[0].drill_down,
        )
        seen_ports: set[tuple[str, str, str | None]] = set()
        for m in members:
            remap[m.id] = gid
            for c in m.domains.clk:
                if c not in node.domains.clk:
                    node.domains.clk.append(c)
            for r in m.domains.rst:
                if r not in node.domains.rst:
                    node.domains.rst.append(r)
            for p in m.ports:
                key = (p.name, p.dir, p.bundle)
                if key not in seen_ports:
                    seen_ports.add(key)
                    node.ports.append(NodePort(name=p.name, dir=p.dir, bundle=p.bundle))
        node.domains.clk.sort()
        node.domains.rst.sort()
        merged[gid] = node

    if not remap:
        return ir

    # Keep node order stable: the group takes the place of its first member.
    new_nodes: list[IRNode] = []
    placed: set[str] = set()
    for n in ir.nodes:
        grp = remap.get(n.id)
        if grp is None:
            new_nodes.append(n)
        elif grp not in placed:
            placed.add(grp)
            new_nodes.append(merged[grp])

    new_bundles: list[IRBundle] = []
    for b in ir.bundles:
        src = remap.get(b.src, b.src)
        dsts_raw = b.dsts if b.dsts else [b.dst]
        dsts: list[str] = []
        for d in dsts_raw:
            d2 = remap.get(d, d)
            if d2 != src and d2 not in dsts:
                dsts.append(d2)
        if not dsts:
            continue  # traffic between members of the same group: internal to the block
        b.src = src
        b.dst = dsts[0]
        b.dsts = dsts if len(dsts) > 1 else []
        for s in b.signals:
            if s.dst_node is not None:
                s.dst_node = remap.get(s.dst_node, s.dst_node)
        if b.crossing is not None:
            for ckey in ("src", "dst"):
                val = b.crossing.get(ckey)
                if isinstance(val, str):
                    b.crossing[ckey] = remap.get(val, val)
        new_bundles.append(b)

    ir.nodes = new_nodes
    ir.bundles = new_bundles
    return ir
