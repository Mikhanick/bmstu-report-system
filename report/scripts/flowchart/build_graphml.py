#!/usr/bin/env python3
"""Validate a flowchart JSON document and render yEd-compatible GraphML."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import shlex
import shutil
import subprocess
import sys
import textwrap
import xml.etree.ElementTree as ET
from collections import defaultdict, deque
from itertools import pairwise
from pathlib import Path
from typing import Any

ALLOWED_NODE_TYPES = {
    "terminator",
    "process",
    "data",
    "predefinedProcess",
    "decision",
    "manualOperation",
    "preparation",
    "loopLimit",
    "loopLimitEnd",
    "start2",
    "annotation",
}
ALLOWED_EDGE_STYLES = {"solid", "dashed", "annotation_link"}
ANNOTATION_WIDTH = 320.0
ANNOTATION_HEIGHT = 144.0
MARGIN = 40.0
GRAPHVIZ_SCALE = 96.0
GRID_X = 260.0
GRID_Y = 110.0
MERGE_SIZE = 8.0
ROUTE_CLEARANCE = 12.0
COMMENT_WRAP_WIDTH = 42
ANNOTATION_ORIENTATION_LEFT = "2"
NODE_WRAP_WIDTH = 24
TEXT_LINE_HEIGHT = 15.0
TEXT_VERTICAL_PADDING = 20.0
TEXT_HORIZONTAL_PADDING = 12.0
NODE_BASE_SIZES = {
    "terminator": (200.0, 53.0),
    "process": (200.0, 53.0),
    "data": (200.0, 60.0),
    "predefinedProcess": (220.0, 53.0),
    "manualOperation": (200.0, 60.0),
    "preparation": (210.0, 60.0),
    "decision": (210.0, 76.0),
    "loopLimit": (220.0, 60.0),
    "loopLimitEnd": (220.0, 60.0),
    "start2": (40.0, 40.0),
}
PLACEMENT_KEYS = {"above", "below", "leftOf", "rightOf", "sameRow", "sameColumn"}


class DiagramError(ValueError):
    """Raised when the input does not satisfy the diagram contract."""


def fail(message: str) -> None:
    raise DiagramError(message)


def require_mapping(value: Any, location: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        fail(f"{location} must be an object")
    return value


def require_list(value: Any, location: str) -> list[Any]:
    if not isinstance(value, list):
        fail(f"{location} must be an array")
    return value


def require_text(value: Any, location: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        suffix = "a string" if allow_empty else "a non-empty string"
        fail(f"{location} must be {suffix}")
    return value


def is_annotation_edge(edge: dict[str, Any], node_by_id: dict[str, dict[str, Any]]) -> bool:
    return (
        edge.get("style") == "annotation_link"
        or node_by_id[edge["source"]]["type"] == "annotation"
        or node_by_id[edge["target"]]["type"] == "annotation"
    )


def validate_document(document: Any) -> dict[str, Any]:
    """Return the validated diagram mapping or raise DiagramError."""
    root = require_mapping(document, "document")
    diagram = require_mapping(root.get("diagram"), "diagram")
    nodes = require_list(diagram.get("nodes"), "diagram.nodes")
    edges = require_list(diagram.get("edges", []), "diagram.edges")
    if not nodes:
        fail("diagram.nodes must not be empty")

    comment = diagram.get("comment")
    if comment is not None:
        comment = require_mapping(comment, "diagram.comment")
        require_text(comment.get("text"), "diagram.comment.text")
        params = require_list(comment.get("params", []), "diagram.comment.params")
        for index, param in enumerate(params):
            require_text(param, f"diagram.comment.params[{index}]")

    layout = diagram.get("layout", {})
    layout = require_mapping(layout, "diagram.layout")
    layout_mode = layout.get("mode", "grid")
    if layout_mode not in {"auto", "grid", "graphviz", "builtin"}:
        fail("diagram.layout.mode must be auto, grid, graphviz, or builtin")
    positions = require_mapping(layout.get("positions", {}), "diagram.layout.positions")
    if "generated" in layout and not isinstance(layout["generated"], bool):
        fail("diagram.layout.generated must be a boolean")
    if "sourceFingerprint" in layout:
        require_text(layout["sourceFingerprint"], "diagram.layout.sourceFingerprint")
    for node_id, raw_position in positions.items():
        require_text(node_id, "diagram.layout.positions key")
        position = require_mapping(raw_position, f"diagram.layout.positions[{node_id!r}]")
        for key in ("row", "column"):
            value = position.get(key)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                fail(f"diagram.layout.positions[{node_id!r}].{key} must be a non-negative integer")
    merges = require_list(layout.get("merges", []), "diagram.layout.merges")
    for index, raw_merge in enumerate(merges):
        merge = require_mapping(raw_merge, f"diagram.layout.merges[{index}]")
        target = require_text(merge.get("target"), f"diagram.layout.merges[{index}].target")
        if "row" in merge and (not isinstance(merge["row"], int) or merge["row"] < 0):
            fail(f"diagram.layout.merges[{index}].row must be a non-negative integer")
        if "column" in merge and (not isinstance(merge["column"], int) or merge["column"] < 0):
            fail(f"diagram.layout.merges[{index}].column must be a non-negative integer")

    node_by_id: dict[str, dict[str, Any]] = {}
    for index, raw_node in enumerate(nodes):
        node = require_mapping(raw_node, f"diagram.nodes[{index}]")
        node_id = require_text(node.get("id"), f"diagram.nodes[{index}].id")
        if node_id in node_by_id:
            fail(f"duplicate node id: {node_id!r}")
        node_type = require_text(node.get("type"), f"node {node_id!r}.type")
        if node_type not in ALLOWED_NODE_TYPES:
            fail(f"node {node_id!r} has unsupported type {node_type!r}")
        require_text(node.get("label"), f"node {node_id!r}.label")
        if "comment" in node:
            require_text(node["comment"], f"node {node_id!r}.comment")
        placement = require_mapping(node.get("placement", {}), f"node {node_id!r}.placement")
        unknown = set(placement) - PLACEMENT_KEYS
        if unknown:
            fail(f"node {node_id!r}.placement has unsupported field {min(unknown)!r}")
        for key, target in placement.items():
            require_text(target, f"node {node_id!r}.placement.{key}")
        node_by_id[node_id] = node

    for node in nodes:
        for key, target in node.get("placement", {}).items():
            if target not in node_by_id:
                fail(f"node {node['id']!r}.placement.{key} references missing node {target!r}")
            if target == node["id"]:
                fail(f"node {node['id']!r}.placement.{key} cannot reference itself")

    for node_id in positions:
        if node_id not in node_by_id:
            fail(f"layout position references missing node {node_id!r}")
    occupied: dict[tuple[int, int], str] = {}
    for node_id, position in positions.items():
        cell = (position["row"], position["column"])
        if cell in occupied:
            fail(
                f"diagram.layout.positions: nodes {occupied[cell]!r} and {node_id!r} "
                f"occupy grid cell {cell!r}"
            )
        occupied[cell] = node_id
    for index, raw_merge in enumerate(merges):
        if raw_merge["target"] not in node_by_id:
            fail(f"layout merge {index} references missing target {raw_merge['target']!r}")
        if "row" in raw_merge and "column" in raw_merge:
            merge_cell = (raw_merge["row"], raw_merge["column"])
            if merge_cell in occupied:
                fail(
                    f"diagram.layout.merges[{index}] occupies visible node "
                    f"{occupied[merge_cell]!r} at grid cell {merge_cell!r}"
                )

    edge_ids: set[str] = set()
    incoming: dict[str, list[dict[str, Any]]] = defaultdict(list)
    outgoing: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for index, raw_edge in enumerate(edges):
        edge = require_mapping(raw_edge, f"diagram.edges[{index}]")
        edge_id = require_text(edge.get("id"), f"diagram.edges[{index}].id")
        if edge_id in edge_ids:
            fail(f"duplicate edge id: {edge_id!r}")
        edge_ids.add(edge_id)
        source = require_text(edge.get("source"), f"edge {edge_id!r}.source")
        target = require_text(edge.get("target"), f"edge {edge_id!r}.target")
        if source not in node_by_id:
            fail(f"edge {edge_id!r} references missing source {source!r}")
        if target not in node_by_id:
            fail(f"edge {edge_id!r} references missing target {target!r}")
        if "label" in edge:
            require_text(edge["label"], f"edge {edge_id!r}.label", allow_empty=True)
        style = edge.get("style", "solid")
        if style not in ALLOWED_EDGE_STYLES:
            fail(f"edge {edge_id!r} has unsupported style {style!r}")
        incoming[target].append(edge)
        outgoing[source].append(edge)

    connector_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for node in nodes:
        if node["type"] == "start2":
            connector_groups[node["label"]].append(node)
    connector_pairs: list[tuple[str, str]] = []
    connector_in_ids: set[str] = set()
    connector_out_ids: set[str] = set()
    connector_origin_by_out: dict[str, str] = {}
    for label, group in connector_groups.items():
        if len(group) != 2:
            fail(f"connector label {label!r} must occur exactly twice")
        inbound = [node for node in group if node["id"].endswith("_in")]
        outbound = [node for node in group if node["id"].endswith("_out")]
        if len(inbound) != 1 or len(outbound) != 1:
            fail(f"connector label {label!r} needs one *_in and one *_out node")
        in_id, out_id = inbound[0]["id"], outbound[0]["id"]
        connector_in_ids.add(in_id)
        connector_out_ids.add(out_id)
        connector_origin_by_out[out_id] = label
        for edge in edges:
            if {edge["source"], edge["target"]} == {in_id, out_id}:
                fail(
                    f"connector pair {in_id!r}/{out_id!r} must not have a direct edge"
                )
        if outgoing[in_id]:
            fail(f"connector destination {in_id!r} must not have outgoing edges")
        if incoming[out_id]:
            fail(f"connector continuation {out_id!r} must not have incoming edges")
        connector_pairs.append((in_id, out_id))

    exit_ids = {
        node["id"]
        for node in nodes
        if node["type"] == "terminator"
        and not [
            edge
            for edge in outgoing[node["id"]]
            if not is_annotation_edge(edge, node_by_id)
        ]
    }
    if len(exit_ids) != 1:
        fail(
            "diagram must have exactly one exit terminator; found "
            + ", ".join(repr(value) for value in sorted(exit_ids))
        )

    # Track the provenance of an entire visible segment, not only the first
    # edge after N_out. A segment started at connector A may split and merge
    # with its own branches, but it cannot merge with a direct path or with a
    # segment started at another connector.
    direct_origin = "<direct>"
    provenance: dict[str, set[str]] = defaultdict(set)
    flow_outgoing: dict[str, list[dict[str, Any]]] = defaultdict(list)
    flow_indegree: dict[str, int] = defaultdict(int)
    for edge in edges:
        if is_annotation_edge(edge, node_by_id):
            continue
        flow_outgoing[edge["source"]].append(edge)
        flow_indegree[edge["target"]] += 1
    provenance_queue: deque[str] = deque()
    for node in nodes:
        node_id = node["id"]
        if node["type"] == "annotation":
            continue
        if node_id in connector_origin_by_out:
            provenance[node_id].add(connector_origin_by_out[node_id])
            provenance_queue.append(node_id)
        elif flow_indegree[node_id] == 0:
            provenance[node_id].add(direct_origin)
            provenance_queue.append(node_id)
    while provenance_queue:
        source = provenance_queue.popleft()
        for edge in flow_outgoing[source]:
            target = edge["target"]
            combined = provenance[target] | provenance[source]
            # The single final terminator is the only legal convergence point
            # for segments arriving through different connector labels.
            if len(combined) > 1 and target not in exit_ids:
                readable = ["прямой поток" if item == direct_origin else f"метка {item!r}" for item in sorted(combined)]
                fail(
                    f"node {target!r} mixes flow segments with different connector "
                    f"origins ({', '.join(readable)}); edge {edge['id']!r} joins a "
                    "segment that did not start at the same connector"
                )
            if combined != provenance[target]:
                provenance[target] = combined
                provenance_queue.append(target)

    for node in nodes:
        node_id = node["id"]
        if node["type"] == "decision":
            branch_edges = [
                edge
                for edge in outgoing[node_id]
                if not is_annotation_edge(edge, node_by_id)
            ]
            if len(branch_edges) != 2:
                fail(f"decision {node_id!r} must have exactly two outgoing branches")
            labels = [edge.get("label", "").strip() for edge in branch_edges]
            if any(not label for label in labels):
                fail(f"every branch of decision {node_id!r} must have a label")
            if len(set(labels)) != len(labels):
                fail(f"decision {node_id!r} must have distinct branch labels")
        elif node["type"] in {"loopLimit", "loopLimitEnd"}:
            flow_edges = [
                edge
                for edge in outgoing[node_id]
                if not is_annotation_edge(edge, node_by_id)
            ]
            if len(flow_edges) != 1:
                role = "start" if node["type"] == "loopLimit" else "end"
                fail(f"loop {role} {node_id!r} must have exactly one outgoing edge")
            if (
                node["type"] == "loopLimitEnd"
                and node_by_id[flow_edges[0]["target"]]["type"] == "loopLimit"
            ):
                fail(
                    f"loop end {node_id!r} must continue after the loop, "
                    "not point back to loopLimit"
                )
        elif node["type"] == "start2":
            flow_edges = [
                edge
                for edge in outgoing[node_id]
                if not is_annotation_edge(edge, node_by_id)
            ]
            if node_id.endswith("_out") and len(flow_edges) != 1:
                fail(f"connector continuation {node_id!r} must have exactly one outgoing edge")
        elif node["type"] == "terminator":
            flow_edges = [
                edge
                for edge in outgoing[node_id]
                if not is_annotation_edge(edge, node_by_id)
            ]
            if len(flow_edges) > 1:
                fail(f"terminator {node_id!r} may have at most one outgoing edge")
        elif node["type"] != "annotation":
            flow_edges = [
                edge
                for edge in outgoing[node_id]
                if not is_annotation_edge(edge, node_by_id)
            ]
            if len(flow_edges) != 1:
                fail(f"ordinary node {node_id!r} must have exactly one outgoing edge")

    loop_starts = [node["id"] for node in nodes if node["type"] == "loopLimit"]
    loop_ends = [node["id"] for node in nodes if node["type"] == "loopLimitEnd"]
    if len(loop_starts) != len(loop_ends):
        fail(
            "loopLimit/loopLimitEnd nodes must form pairs; "
            f"found starts={loop_starts!r}, ends={loop_ends!r}"
        )

    flow_nodes = [node for node in nodes if node["type"] != "annotation"]
    entry_nodes = [
        node
        for node in flow_nodes
        if node["type"] == "terminator"
        and not [
            edge
            for edge in incoming[node["id"]]
            if not is_annotation_edge(edge, node_by_id)
        ]
    ]
    exit_nodes = [
        node
        for node in flow_nodes
        if node["type"] == "terminator"
        and not [
            edge
            for edge in outgoing[node["id"]]
            if not is_annotation_edge(edge, node_by_id)
        ]
    ]
    if not entry_nodes:
        fail("diagram needs an entry terminator without incoming flow edges")
    if len(exit_nodes) != 1:
        fail("diagram must have exactly one exit terminator")

    adjacency: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        if not is_annotation_edge(edge, node_by_id):
            adjacency[edge["source"]].append(edge["target"])
    for in_id, out_id in connector_pairs:
        adjacency[in_id].append(out_id)
    seen: set[str] = set()
    queue = deque(node["id"] for node in entry_nodes)
    while queue:
        current = queue.popleft()
        if current in seen:
            continue
        seen.add(current)
        queue.extend(adjacency[current])
    unreachable = [node["id"] for node in flow_nodes if node["id"] not in seen]
    if unreachable:
        fail("unreachable flow nodes: " + ", ".join(repr(value) for value in unreachable))

    reverse_adjacency: dict[str, list[str]] = defaultdict(list)
    for source, targets in adjacency.items():
        for target in targets:
            reverse_adjacency[target].append(source)
    reaches_exit: set[str] = set()
    queue = deque(node["id"] for node in exit_nodes)
    while queue:
        current = queue.popleft()
        if current in reaches_exit:
            continue
        reaches_exit.add(current)
        queue.extend(reverse_adjacency[current])
    trapped = [node["id"] for node in flow_nodes if node["id"] not in reaches_exit]
    if trapped:
        fail("flow nodes cannot reach an exit terminator: " + ", ".join(repr(value) for value in trapped))

    diagram["_connector_pairs"] = connector_pairs
    return diagram


def source_fingerprint(diagram: dict[str, Any]) -> str:
    """Hash only data which can change the logical grid arrangement."""
    layout = diagram.get("layout", {})
    payload = {
        "nodes": sorted(
            (
                {
                    "id": node["id"],
                    "type": node["type"],
                    "placement": node.get("placement", {}),
                }
                for node in diagram["nodes"]
            ),
            key=lambda item: item["id"],
        ),
        "edges": sorted(
            (
                {
                    "id": edge["id"],
                    "source": edge["source"],
                    "target": edge["target"],
                    "style": edge.get("style", "solid"),
                    "label": edge.get("label", ""),
                }
                for edge in diagram.get("edges", [])
            ),
            key=lambda item: item["id"],
        ),
        "merges": sorted(
            (
                {key: merge[key] for key in ("target", "row", "column") if key in merge}
                for merge in layout.get("merges", [])
            ),
            key=lambda item: (item["target"], item.get("row", -1), item.get("column", -1)),
        ),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def segment_layout_order(diagram: dict[str, Any]) -> list[str]:
    """Visit a whole visible segment before continuing from connector outputs."""
    nodes = diagram["nodes"]
    node_by_id = {node["id"]: node for node in nodes}
    outgoing: dict[str, list[dict[str, Any]]] = defaultdict(list)
    incoming_count: dict[str, int] = defaultdict(int)
    for edge in diagram.get("edges", []):
        if is_annotation_edge(edge, node_by_id):
            continue
        outgoing[edge["source"]].append(edge)
        incoming_count[edge["target"]] += 1

    def edge_priority(edge: dict[str, Any]) -> tuple[int, str, str]:
        label = edge.get("label", "").strip().casefold()
        branch = 0 if label in {"да", "yes", "true"} else 1
        return branch, label, edge["id"]

    for edges in outgoing.values():
        edges.sort(key=edge_priority)

    pairs: dict[str, str] = {}
    groups: dict[str, list[str]] = defaultdict(list)
    for node in nodes:
        if node["type"] == "start2":
            groups[node["label"]].append(node["id"])
    for ids in groups.values():
        in_id = next(node_id for node_id in ids if node_id.endswith("_in"))
        out_id = next(node_id for node_id in ids if node_id.endswith("_out"))
        pairs[in_id] = out_id

    connector_outputs = set(pairs.values())
    roots = sorted(
        node["id"]
        for node in nodes
        if node["type"] != "annotation"
        and incoming_count[node["id"]] == 0
        and node["id"] not in connector_outputs
    )
    pending_segments: deque[str] = deque(roots)
    queued_segments = set(roots)
    visited: set[str] = set()
    order: list[str] = []
    while pending_segments:
        root = pending_segments.popleft()
        stack = [root]
        while stack:
            current = stack.pop()
            if current in visited:
                continue
            visited.add(current)
            order.append(current)
            if current in pairs:
                out_id = pairs[current]
                if out_id not in queued_segments:
                    pending_segments.append(out_id)
                    queued_segments.add(out_id)
                continue
            targets = [edge["target"] for edge in outgoing[current]]
            stack.extend(reversed(targets))

    order.extend(
        node["id"]
        for node in sorted(nodes, key=lambda item: item["id"])
        if node["id"] not in visited
    )
    return order


def _topological_grid(diagram: dict[str, Any]) -> dict[str, dict[str, int]]:
    """Build a deterministic grid from graph topology, then satisfy placement."""
    nodes = diagram["nodes"]
    flow_ids = {node["id"] for node in nodes if node["type"] != "annotation"}
    outgoing: dict[str, list[dict[str, Any]]] = defaultdict(list)
    incoming: dict[str, list[str]] = defaultdict(list)
    for edge in diagram.get("edges", []):
        if edge["source"] in flow_ids and edge["target"] in flow_ids and edge.get("style") != "annotation_link":
            outgoing[edge["source"]].append(edge)
            incoming[edge["target"]].append(edge["source"])
    connector_groups: dict[str, list[str]] = defaultdict(list)
    for node in nodes:
        if node["type"] == "start2":
            connector_groups[node["label"]].append(node["id"])
    for label, ids in connector_groups.items():
        in_id = next(node_id for node_id in ids if node_id.endswith("_in"))
        out_id = next(node_id for node_id in ids if node_id.endswith("_out"))
        virtual = {"id": f"__connector_{label}", "source": in_id, "target": out_id, "label": "", "_connector_jump": True}
        outgoing[in_id].append(virtual)
        incoming[out_id].append(in_id)
    for values in outgoing.values():
        values.sort(key=lambda edge: (edge.get("label", ""), edge["target"], edge["id"]))

    roots = sorted(node_id for node_id in flow_ids if not incoming[node_id])
    rows: dict[str, int] = {node_id: 0 for node_id in roots}
    queue = deque(roots)
    visits: dict[str, int] = defaultdict(int)
    while queue:
        source = queue.popleft()
        for edge in outgoing[source]:
            target = edge["target"]
            proposed = rows[source] + 1
            if proposed > rows.get(target, -1):
                rows[target] = proposed
                visits[target] += 1
                if visits[target] <= len(flow_ids):
                    queue.append(target)
    next_row = max(rows.values(), default=-1) + 1
    for node_id in sorted(flow_ids):
        if node_id not in rows:
            rows[node_id] = next_row
            next_row += 1

    columns: dict[str, int] = {}
    for root in roots:
        columns[root] = 0
    queue = deque(roots)
    seen: set[str] = set()
    while queue:
        source = queue.popleft()
        if source in seen:
            continue
        seen.add(source)
        edges = outgoing[source]
        base = columns.get(source, 0)
        for index, edge in enumerate(edges):
            label = edge.get("label", "").strip().casefold()
            if label in {"да", "yes", "true"}:
                # Keep the positive branch on the main vertical axis.
                offset = 0
            elif label in {"нет", "no", "false"} or edge.get("_connector_jump"):
                offset = 1
            elif len(edges) == 1:
                offset = 0
            else:
                offset = index - (len(edges) - 1) // 2
            columns.setdefault(edge["target"], base + offset)
            queue.append(edge["target"])
    for node_id in flow_ids:
        columns.setdefault(node_id, 0)
    for target, predecessors in incoming.items():
        if len(predecessors) > 1:
            deepest = max(predecessors, key=lambda node_id: (rows.get(node_id, 0), node_id))
            columns[target] = columns[deepest]

    # Relative constraints are relaxed as order/equality constraints. A failure
    # to converge indicates a cycle such as A leftOf B and B leftOf A.
    all_rows = dict(rows)
    all_columns = dict(columns)
    annotation_row = 0
    for node in sorted(nodes, key=lambda item: item["id"]):
        if node["type"] == "annotation":
            all_rows[node["id"]] = annotation_row
            all_columns[node["id"]] = min(all_columns.values(), default=0) - 2
            annotation_row += 1
    limit = max(1, len(nodes) * len(nodes) * 2)
    for iteration in range(limit):
        changed = False
        for node in sorted(nodes, key=lambda item: item["id"]):
            node_id = node["id"]
            for key, target in sorted(node.get("placement", {}).items()):
                if key == "above" and all_rows[node_id] >= all_rows[target]:
                    all_rows[target] = all_rows[node_id] + 1; changed = True
                elif key == "below" and all_rows[node_id] <= all_rows[target]:
                    all_rows[node_id] = all_rows[target] + 1; changed = True
                elif key == "leftOf" and all_columns[node_id] >= all_columns[target]:
                    all_columns[target] = all_columns[node_id] + 1; changed = True
                elif key == "rightOf" and all_columns[node_id] <= all_columns[target]:
                    all_columns[node_id] = all_columns[target] + 1; changed = True
                elif key == "sameRow" and all_rows[node_id] != all_rows[target]:
                    all_rows[node_id] = all_rows[target]; changed = True
                elif key == "sameColumn" and all_columns[node_id] != all_columns[target]:
                    all_columns[node_id] = all_columns[target]; changed = True
        if not changed:
            break
    else:
        fail("diagram.nodes placement constraints are cyclic or incompatible")

    min_column = min(all_columns.values(), default=0)
    result = {
        node_id: {"row": all_rows[node_id], "column": all_columns[node_id] - min_column}
        for node_id in all_rows
    }
    # Resolve topology-created collisions deterministically. Placement equality
    # is checked afterwards so an impossible sameRow/sameColumn remains an error.
    occupied: dict[tuple[int, int], str] = {}
    node_by_id = {node["id"]: node for node in nodes}
    rank = {node_id: index for index, node_id in enumerate(segment_layout_order(diagram))}
    for node_id in sorted(
        result,
        key=lambda value: (
            rank.get(value, len(rank)),
            result[value]["row"],
            result[value]["column"],
            value,
        ),
    ):
        predecessors = incoming.get(node_id, [])
        ordinary_continuation = (
            len(predecessors) == 1
            and node_by_id[predecessors[0]]["type"] != "decision"
            and not any(
                key in node_by_id[node_id].get("placement", {})
                for key in ("leftOf", "rightOf", "sameColumn")
            )
        )
        if ordinary_continuation and predecessors[0] in result:
            source_id = predecessors[0]
            result[node_id]["column"] = result[source_id]["column"]
            result[node_id]["row"] = max(
                result[node_id]["row"], result[source_id]["row"] + 1
            )
        cell = (result[node_id]["row"], result[node_id]["column"])
        while cell in occupied:
            if ordinary_continuation:
                result[node_id]["row"] += 1
            else:
                result[node_id]["column"] += 1
            cell = (result[node_id]["row"], result[node_id]["column"])
        occupied[cell] = node_id
    return result


def _check_placement(diagram: dict[str, Any], positions: dict[str, dict[str, int]]) -> None:
    for node in diagram["nodes"]:
        here = positions[node["id"]]
        for key, target in node.get("placement", {}).items():
            there = positions[target]
            valid = {
                "above": here["row"] < there["row"],
                "below": here["row"] > there["row"],
                "leftOf": here["column"] < there["column"],
                "rightOf": here["column"] > there["column"],
                "sameRow": here["row"] == there["row"],
                "sameColumn": here["column"] == there["column"],
            }[key]
            if not valid:
                fail(f"node {node['id']!r}.placement.{key} conflicts with node {target!r}")


def _connector_data(
    diagram: dict[str, Any],
) -> tuple[dict[str, tuple[str, str]], list[tuple[str, str]]]:
    groups: dict[str, list[str]] = defaultdict(list)
    for node in diagram["nodes"]:
        if node["type"] == "start2":
            groups[node["label"]].append(node["id"])
    pairs = {
        label: (
            next(node_id for node_id in ids if node_id.endswith("_in")),
            next(node_id for node_id in ids if node_id.endswith("_out")),
        )
        for label, ids in groups.items()
    }
    node_by_id = {node["id"]: node for node in diagram["nodes"]}
    outgoing: dict[str, list[str]] = defaultdict(list)
    incoming_count: dict[str, int] = defaultdict(int)
    for edge in diagram.get("edges", []):
        if not is_annotation_edge(edge, node_by_id):
            outgoing[edge["source"]].append(edge["target"])
            incoming_count[edge["target"]] += 1
    in_to_pair = {in_id: (label, out_id) for label, (in_id, out_id) in pairs.items()}
    relations: list[tuple[str, str]] = []
    for label, (_, out_id) in pairs.items():
        queue = deque(outgoing[out_id])
        seen: set[str] = set()
        while queue:
            current = queue.popleft()
            if current in seen or incoming_count[current] > 1:
                continue
            seen.add(current)
            if current in in_to_pair:
                next_label, _ = in_to_pair[current]
                relations.append((label, next_label))
                break
            if len(outgoing[current]) > 1:
                # A branching point starts independent connector numbering in
                # each branch, as required by the grid connector rules.
                continue
            queue.extend(outgoing[current])
    return pairs, sorted(set(relations))


def _check_connector_columns(
    diagram: dict[str, Any], positions: dict[str, dict[str, int]]
) -> None:
    pairs, _ = _connector_data(diagram)
    node_by_id = {node["id"]: node for node in diagram["nodes"]}
    incoming: dict[str, list[str]] = defaultdict(list)
    for edge in diagram.get("edges", []):
        if not is_annotation_edge(edge, node_by_id):
            incoming[edge["target"]].append(edge["source"])
    for in_id, out_id in pairs.values():
        if len(incoming[in_id]) == 1:
            source = incoming[in_id][0]
            if positions[in_id]["column"] != positions[source]["column"]:
                fail(f"connector input {in_id!r} must be in the same column as source {source!r}")
            if positions[in_id]["row"] <= positions[source]["row"]:
                fail(f"connector input {in_id!r} must be below source {source!r}")


def flow_path_warnings(
    diagram: dict[str, Any], positions: dict[str, dict[str, int]]
) -> list[str]:
    """Warn when a transition is not vertical or a decision branch."""
    node_by_id = {node["id"]: node for node in diagram["nodes"]}
    merge_targets = {
        merge["target"] for merge in diagram.get("layout", {}).get("merges", [])
    }
    warnings: list[str] = []
    for edge in sorted(diagram.get("edges", []), key=lambda item: item["id"]):
        if is_annotation_edge(edge, node_by_id):
            continue
        source_id, target_id = edge["source"], edge["target"]
        source = positions[source_id]
        target = positions[target_id]
        downward = target["row"] > source["row"]
        vertical_down = downward and target["column"] == source["column"]
        decision_branch = node_by_id[source_id]["type"] == "decision"
        lateral_decision = (
            decision_branch
            and target["column"] != source["column"]
            and target["row"] >= source["row"]
        )
        enters_merge = target_id in merge_targets
        enters_connector = (
            node_by_id[target_id]["type"] == "start2" and target_id.endswith("_in")
        )
        ordinary_downward = (
            node_by_id[source_id]["type"] != "decision" and downward
        )
        if ordinary_downward or vertical_down or lateral_decision or (
            downward and (enters_merge or enters_connector)
        ):
            continue
        warnings.append(
            "W_NONSTANDARD_FLOW_PATH: ребро "
            f"{edge['id']!r} ({source_id!r} -> {target_id!r}) идёт из "
            f"клетки ({source['row']}, {source['column']}) в "
            f"({target['row']}, {target['column']}). Поток должен идти "
            "вниз; боковой выход допустим только для decision."
        )
    return warnings


def prepare_layout(
    document: dict[str, Any], *, rebuild: bool = False, strict: bool = False
) -> tuple[list[str], list[str], list[str]]:
    """Complete diagram.layout in-place and return placed node IDs and warnings."""
    if rebuild:
        raw_diagram = require_mapping(require_mapping(document, "document").get("diagram"), "diagram")
        raw_layout = require_mapping(raw_diagram.setdefault("layout", {}), "diagram.layout")
        raw_layout["positions"] = {}
        raw_layout["merges"] = []
    diagram = validate_document(document)
    diagram.pop("_connector_pairs", None)
    layout = diagram.setdefault("layout", {})
    old_fingerprint = layout.get("sourceFingerprint")
    current_fingerprint = source_fingerprint(diagram)
    stale = bool(old_fingerprint and old_fingerprint != current_fingerprint)
    existing = copy.deepcopy(layout.get("positions", {}))
    generated = layout.get("generated", False)
    full_rebuild = rebuild or stale and generated or not existing
    if strict and (full_rebuild or len(existing) != len(diagram["nodes"])):
        fail("--strict requires complete diagram.layout.positions")

    warnings: list[str] = []
    if stale and not full_rebuild:
        warnings.append("W_STALE_LAYOUT: sourceFingerprint does not match; preserved fixed positions. Run with --rebuild-layout")
    calculated = _topological_grid(diagram)
    positions = {} if full_rebuild else existing
    placed: list[str] = []
    occupied = {(value["row"], value["column"]): key for key, value in positions.items()}
    rank = {
        node_id: index for index, node_id in enumerate(segment_layout_order(diagram))
    }
    for node_id in sorted(
        calculated,
        key=lambda value: (
            rank.get(value, len(rank)),
            calculated[value]["row"],
            calculated[value]["column"],
            value,
        ),
    ):
        if node_id in positions:
            continue
        candidate = dict(calculated[node_id])
        while (candidate["row"], candidate["column"]) in occupied:
            candidate["column"] += 1
        positions[node_id] = candidate
        occupied[(candidate["row"], candidate["column"])] = node_id
        placed.append(node_id)

    connector_groups: dict[str, list[str]] = defaultdict(list)
    for node in diagram["nodes"]:
        if node["type"] == "start2":
            connector_groups[node["label"]].append(node["id"])
    fixed_layout = bool(existing) and not full_rebuild
    node_by_id = {node["id"]: node for node in diagram["nodes"]}
    flow_incoming: dict[str, list[str]] = defaultdict(list)
    flow_outgoing: dict[str, list[str]] = defaultdict(list)
    for edge in diagram.get("edges", []):
        if not is_annotation_edge(edge, node_by_id):
            flow_incoming[edge["target"]].append(edge["source"])
            flow_outgoing[edge["source"]].append(edge["target"])
    segment_order = segment_layout_order(diagram)
    segment_rank = {node_id: index for index, node_id in enumerate(segment_order)}

    def continuation_nodes(root: str) -> set[str]:
        """Return one visible section, stopping at connector inputs."""
        queue = deque([root])
        result: set[str] = set()
        while queue:
            current = queue.popleft()
            if current in result:
                continue
            result.add(current)
            if node_by_id[current]["type"] == "start2" and current.endswith("_in"):
                continue
            queue.extend(flow_outgoing[current])
        return result

    ordered_labels = sorted(
        connector_groups,
        key=lambda label: segment_rank[
            next(node_id for node_id in connector_groups[label] if node_id.endswith("_out"))
        ],
    )
    first_output_rank = min(
        segment_rank[
            next(node_id for node_id in connector_groups[label] if node_id.endswith("_out"))
        ]
        for label in ordered_labels
    ) if ordered_labels else len(segment_order)
    previous_section_right = max(
        (
            positions[node_id]["column"]
            for node_id in segment_order[:first_output_rank]
            if node_id in positions and node_by_id[node_id]["type"] != "annotation"
        ),
        default=-1,
    )

    for label in ordered_labels:
        ids = connector_groups[label]
        in_id = next(node_id for node_id in ids if node_id.endswith("_in"))
        out_id = next(node_id for node_id in ids if node_id.endswith("_out"))
        if not fixed_layout and flow_incoming[in_id]:
            sources = flow_incoming[in_id]
            source_columns = {positions[source]["column"] for source in sources}
            if len(source_columns) == 1:
                column = next(iter(source_columns))
            else:
                deepest = max(sources, key=lambda source: positions[source]["row"])
                column = positions[deepest]["column"]
            row = max(positions[source]["row"] for source in sources) + 1
            blockers = sorted(
                (
                    (value["row"], node_id)
                    for node_id, value in positions.items()
                    if node_id not in {in_id, out_id}
                    and value["column"] == column
                    and value["row"] >= row
                ),
                reverse=True,
            )
            for _, blocker in blockers:
                positions[blocker]["row"] += 1
            positions[in_id] = {"row": row, "column": column}

        if not fixed_layout:
            column = previous_section_right + 1
            occupied_without_out = {
                (value["row"], value["column"])
                for node_id, value in positions.items()
                if node_id != out_id
            }
            continuation = [
                edge["target"]
                for edge in diagram.get("edges", [])
                if edge["source"] == out_id
                and not is_annotation_edge(edge, node_by_id)
            ]
            if len(continuation) == 1:
                first = continuation[0]
                section = continuation_nodes(first)
                terminal_return = (
                    node_by_id[first]["type"] == "terminator"
                    and not flow_outgoing[first]
                )
                if terminal_return:
                    # A connector returning directly to the sole final node is
                    # not a new chart section and must not widen the layout.
                    column = max(0, positions[first]["column"] - 1)
                else:
                    # A continued chart starts globally at the top: connector
                    # in row 0 and its first real block immediately below it.
                    row_delta = 1 - positions[first]["row"]
                    queue = deque([first])
                    shifted_rows: set[str] = set()
                    while queue:
                        current = queue.popleft()
                        if current in shifted_rows:
                            continue
                        shifted_rows.add(current)
                        positions[current]["row"] += row_delta
                        if (
                            node_by_id[current]["type"] == "start2"
                            and current.endswith("_in")
                        ):
                            continue
                        queue.extend(flow_outgoing[current])
                occupied_without_out = {
                    (value["row"], value["column"])
                    for node_id, value in positions.items()
                    if node_id != out_id
                }
                target_row = positions[first]["row"]
                preferred_row = max(0, target_row - 1)
                candidates = [
                    (candidate_row, candidate_column)
                    for candidate_row in range(0, max(target_row + 2, 2))
                    for candidate_column in (column,)
                    if (candidate_row, candidate_column) not in occupied_without_out
                    or (
                        not terminal_return
                        and any(
                            positions[node_id]["row"] == candidate_row
                            and positions[node_id]["column"] == candidate_column
                            for node_id in section
                        )
                    )
                ]
                row, column = min(
                    candidates,
                    key=lambda cell: (
                        abs(cell[0] - preferred_row),
                        cell[0] > preferred_row,
                        abs(cell[1] - column),
                        -cell[1],
                    ),
                )
            else:
                row = 0
                while (row, column) in occupied_without_out:
                    row += 1
            positions[out_id] = {"row": row, "column": column}
            if len(continuation) == 1:
                first = continuation[0]
                delta = column - positions[first]["column"]
                if delta:
                    queue = deque([first])
                    shifted: set[str] = set()
                    while queue:
                        current = queue.popleft()
                        if current in shifted:
                            continue
                        shifted.add(current)
                        positions[current]["column"] += delta
                        if (
                            node_by_id[current]["type"] == "start2"
                            and current.endswith("_in")
                        ):
                            continue
                        queue.extend(flow_outgoing[current])
                if not terminal_return:
                    previous_section_right = max(
                        previous_section_right,
                        *(positions[node_id]["column"] for node_id in section),
                    )
            else:
                previous_section_right = max(previous_section_right, column)

    if not fixed_layout:
        pairs, _ = _connector_data(diagram)
        connector_ids = {
            node_id
            for pair in pairs.values()
            for node_id in pair
        }
        while True:
            cells: dict[tuple[int, int], list[str]] = defaultdict(list)
            for node_id, value in positions.items():
                cells[(value["row"], value["column"])].append(node_id)
            conflict = next((ids for ids in cells.values() if len(ids) > 1), None)
            if conflict is None:
                break
            keep = min(
                conflict,
                key=lambda node_id: (node_id not in connector_ids, node_id),
            )
            occupied_cells = set(cells)
            for node_id in sorted(value for value in conflict if value != keep):
                candidate = positions[node_id]
                occupied_cells.discard((candidate["row"], candidate["column"]))
                candidate["column"] += 1
                while (candidate["row"], candidate["column"]) in occupied_cells:
                    candidate["column"] += 1
                occupied_cells.add((candidate["row"], candidate["column"]))

        # Connector sections may have been lifted to row 0.  Keep the sole
        # final terminator below every branch that enters it, so no return edge
        # has to travel upward or detour around a later section.
        exit_ids = [
            node["id"]
            for node in diagram["nodes"]
            if node["type"] == "terminator" and not flow_outgoing[node["id"]]
        ]
        if len(exit_ids) == 1 and flow_incoming[exit_ids[0]]:
            exit_id = exit_ids[0]
            connector_returns = [
                source
                for source in flow_incoming[exit_id]
                if node_by_id[source]["type"] == "start2" and source.endswith("_out")
            ]
            ordinary_returns = [
                source for source in flow_incoming[exit_id] if source not in connector_returns
            ]
            if ordinary_returns:
                longest_source = max(
                    ordinary_returns,
                    key=lambda source: (positions[source]["row"], -positions[source]["column"]),
                )
                positions[exit_id]["column"] = positions[longest_source]["column"]
                if connector_returns:
                    return_row = positions[longest_source]["row"] + 1
                    for offset, source in enumerate(sorted(connector_returns), start=1):
                        positions[source]["row"] = return_row
                        positions[source]["column"] = max(
                            0, positions[longest_source]["column"] - offset
                        )
                    positions[exit_id]["row"] = return_row + 2
                elif len(flow_incoming[exit_id]) == 1:
                    positions[exit_id]["row"] = positions[longest_source]["row"] + 1
                else:
                    positions[exit_id]["row"] = positions[longest_source]["row"] + 2
            else:
                positions[exit_id]["row"] = max(
                    positions[source]["row"]
                    for source in flow_incoming[exit_id]
                ) + 2
                for source in connector_returns:
                    positions[source]["row"] = positions[exit_id]["row"] - 2
    _check_placement(diagram, positions)
    _check_connector_columns(diagram, positions)

    # Create conventional junctions for unambiguous multi-input targets.
    if full_rebuild:
        layout["merges"] = []
    merges = layout.setdefault("merges", [])
    merge_targets = {merge["target"] for merge in merges}
    node_by_id = {node["id"]: node for node in diagram["nodes"]}
    incoming: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for edge in diagram.get("edges", []):
        if edge.get("style") != "annotation_link" and node_by_id[edge["source"]]["type"] != "annotation":
            incoming[edge["target"]].append(edge)
    created_merges: list[str] = []
    for target in sorted(incoming):
        # A visible *_in connector is itself the convergence point.  Adding an
        # invisible merge immediately before it is redundant and, during a
        # rebuild, can push the connector below the segment started at *_out.
        if node_by_id[target]["type"] == "start2" and target.endswith("_in"):
            continue
        if len(incoming[target]) >= 2 and target not in merge_targets:
            if strict:
                fail(
                    f"--strict requires diagram.layout.merges entry for multi-input "
                    f"target {target!r}"
                )
            target_position = positions[target]
            if full_rebuild:
                original_target_row = target_position["row"]
                tail: set[str] = set()
                tail_queue = deque(flow_outgoing[target])
                while tail_queue:
                    current = tail_queue.popleft()
                    if current in tail:
                        continue
                    tail.add(current)
                    if (
                        node_by_id[current]["type"] == "start2"
                        and current.endswith("_in")
                    ):
                        continue
                    tail_queue.extend(flow_outgoing[current])
                occupied_without_target = {
                    (value["row"], value["column"])
                    for node_id, value in positions.items()
                    if node_id != target and node_id not in tail
                }
                source_rows = [
                    positions[edge["source"]]["row"] for edge in incoming[target]
                ]
                target_position["row"] = max(source_rows) + 2
                while (
                    (target_position["row"] - 1, target_position["column"])
                    in occupied_without_target
                    or (target_position["row"], target_position["column"])
                    in occupied_without_target
                ):
                    target_position["row"] += 1
                row_delta = target_position["row"] - original_target_row
                if row_delta:
                    for current in tail:
                        positions[current]["row"] += row_delta
            merges.append({
                "target": target,
                "row": max(0, target_position["row"] - 1),
                "column": target_position["column"],
            })
            merge_targets.add(target)
            created_merges.append(target)

    for merge in merges:
        target_position = positions[merge["target"]]
        if strict and ("row" not in merge or "column" not in merge):
            fail(
                f"--strict requires row and column for layout merge {merge['target']!r}"
            )
        merge.setdefault("row", max(0, target_position["row"] - 1))
        merge.setdefault("column", target_position["column"])

    layout["mode"] = layout.get("mode", "grid")
    layout["generated"] = True if full_rebuild else generated
    layout["positions"] = positions
    # Fingerprint must include the final auto-created merge set.
    layout["sourceFingerprint"] = source_fingerprint(diagram)
    validate_document(document)
    warnings.extend(flow_path_warnings(diagram, positions))
    return placed, created_merges, warnings


def sequence_warnings(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]], connector_pairs: list[tuple[str, str]]
) -> list[str]:
    """Warn about long uninterrupted flow segments that need a connector label."""
    node_by_id = {node["id"]: node for node in nodes}
    adjacency: dict[str, list[str]] = defaultdict(list)
    reverse: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        if not is_annotation_edge(edge, node_by_id):
            adjacency[edge["source"]].append(edge["target"])
            reverse[edge["target"]].append(edge["source"])
    for in_id, out_id in connector_pairs:
        adjacency[in_id].append(out_id)
        reverse[out_id].append(in_id)

    warnings: list[str] = []
    connector_nodes = {node_id for pair in connector_pairs for node_id in pair}
    seen_segments: set[tuple[str, ...]] = set()
    for node in nodes:
        node_id = node["id"]
        if (
            node["type"] == "annotation"
            or node_id in connector_nodes
            or len(adjacency[node_id]) != 1
        ):
            continue
        predecessor_count = len(reverse[node_id])
        if predecessor_count == 1 and len(adjacency[reverse[node_id][0]]) == 1:
            continue
        segment = [node_id]
        current = node_id
        visited = {current}
        while len(adjacency[current]) == 1:
            target = adjacency[current][0]
            if target in connector_nodes:
                break
            if target in visited or len(reverse[target]) != 1:
                segment.append(target)
                break
            segment.append(target)
            visited.add(target)
            current = target
        key = tuple(segment)
        if len(key) > 7 and key not in seen_segments:
            seen_segments.add(key)
            warnings.append(
                "W_LONG_LINEAR_SEGMENT: линейный участок содержит "
                f"{len(key)} элементов\n({', '.join(key)}).\n"
                "Рекомендуется разорвать участок парой соединителей "
                "start2 (*_in/*_out).\nПосле добавления соединителей или "
                "изменения порядка узлов запустите скрипт с "
                "--rebuild-layout для принудительной перекомпоновки расстановки."
            )
    return warnings


def unique_id(base: str, existing: set[str]) -> str:
    candidate = base
    counter = 2
    while candidate in existing:
        candidate = f"{base}_{counter}"
        counter += 1
    existing.add(candidate)
    return candidate


def expand_annotations(diagram: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    nodes = copy.deepcopy(diagram["nodes"])
    edges = copy.deepcopy(diagram.get("edges", []))
    node_ids = {node["id"] for node in nodes}
    edge_ids = {edge["id"] for edge in edges}

    entry = next(
        (
            node
            for node in nodes
            if node["type"] == "terminator"
            and node["label"].strip().casefold() in {"начало", "start"}
        ),
        next(node for node in nodes if node["type"] == "terminator"),
    )
    diagram_comment = diagram.get("comment")
    if diagram_comment:
        text = diagram_comment["text"]
        params = diagram_comment.get("params", [])
        if params:
            text += "\n\nПараметры:\n" + "\n".join(f"- {param}" for param in params)
        ann_id = unique_id("ann_diagram", node_ids)
        edge_id = unique_id(f"edge_{ann_id}_to_{entry['id']}", edge_ids)
        nodes.append({"id": ann_id, "type": "annotation", "label": text})
        edges.append(
            {
                "id": edge_id,
                "source": ann_id,
                "target": entry["id"],
                "style": "annotation_link",
                "label": "",
            }
        )

    for node in list(nodes):
        if node["type"] == "annotation" or not node.get("comment"):
            continue
        ann_id = unique_id(f"ann_{node['id']}", node_ids)
        edge_id = unique_id(f"edge_{ann_id}_to_{node['id']}", edge_ids)
        nodes.append({"id": ann_id, "type": "annotation", "label": node["comment"]})
        edges.append(
            {
                "id": edge_id,
                "source": ann_id,
                "target": node["id"],
                "style": "annotation_link",
                "label": "",
            }
        )
    return nodes, edges


def node_size(node: dict[str, Any]) -> tuple[float, float]:
    if node.get("_merge"):
        return MERGE_SIZE, MERGE_SIZE
    if node["type"] == "annotation":
        lines = node["label"].splitlines() or [""]
        wrapped_lines = sum(max(1, math.ceil(len(line) / 38)) for line in lines)
        return ANNOTATION_WIDTH, max(96.0, min(260.0, 28.0 + wrapped_lines * 18.0))
    base_width, base_height = NODE_BASE_SIZES[node["type"]]
    wrapped_lines = wrap_label(node["label"], NODE_WRAP_WIDTH).splitlines()
    content_width = max((len(line) for line in wrapped_lines), default=0) * 7.0
    width = max(base_width, content_width + 2 * TEXT_HORIZONTAL_PADDING)
    return width, max(
        base_height,
        len(wrapped_lines) * TEXT_LINE_HEIGHT + TEXT_VERTICAL_PADDING,
    )


def dot_quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def flow_edges(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]]
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    node_by_id = {node["id"]: node for node in nodes}
    result = [edge for edge in edges if not is_annotation_edge(edge, node_by_id)]
    return node_by_id, result


def materialize_merges(
    diagram: dict[str, Any], nodes: list[dict[str, Any]], edges: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, dict[str, int]]]:
    """Insert invisible junction nodes requested by diagram.layout.merges."""
    layout = diagram.get("layout", {})
    requested = layout.get("merges", [])
    if not requested:
        return nodes, edges, {}
    node_by_id = {node["id"]: node for node in nodes}
    existing_ids = set(node_by_id)
    existing_edge_ids = {edge["id"] for edge in edges}
    positions = layout.get("positions", {})
    merge_positions: dict[str, dict[str, int]] = {}
    result_nodes = list(nodes)
    result_edges: list[dict[str, Any]] = []
    merges_by_target: dict[str, dict[str, Any]] = {}
    for index, raw_merge in enumerate(requested):
        target = raw_merge["target"]
        if target in merges_by_target:
            fail(f"multiple layout merges for target {target!r} are ambiguous")
        incoming = [edge for edge in edges if edge["target"] == target and edge.get("style") != "annotation_link"]
        if len(incoming) < 2:
            fail(f"layout merge target {target!r} must have at least two incoming flow edges")
        merge_id = f"__merge_{target}"
        if merge_id in existing_ids:
            merge_id = unique_id(merge_id, existing_ids)
        else:
            existing_ids.add(merge_id)
        result_nodes.append({"id": merge_id, "label": "", "type": "process", "_merge": True})
        target_position = raw_merge
        if "row" not in target_position or "column" not in target_position:
            target_position = positions.get(target, {})
        if "row" not in target_position or "column" not in target_position:
            fail(f"layout merge {target!r} needs row and column")
        merge_positions[merge_id] = {
            "row": target_position["row"],
            "column": target_position["column"],
        }
        merges_by_target[target] = {"id": merge_id, "incoming": incoming}

    for edge in edges:
        merge = merges_by_target.get(edge["target"])
        if merge and edge in merge["incoming"]:
            rewritten = dict(edge)
            rewritten["target"] = merge["id"]
            result_edges.append(rewritten)
        else:
            result_edges.append(edge)
    for target, merge in merges_by_target.items():
        edge_id = unique_id(f"edge_{merge['id']}_to_{target}", existing_edge_ids)
        result_edges.append({"id": edge_id, "source": merge["id"], "target": target, "label": "", "_merge_out": True})
    return result_nodes, result_edges, merge_positions


def assert_orthogonal(routes: dict[str, list[tuple[float, float]]]) -> None:
    for edge_id, points in routes.items():
        for first, second in pairwise(points):
            if not (math.isclose(first[0], second[0], abs_tol=0.01) or math.isclose(first[1], second[1], abs_tol=0.01)):
                fail(f"edge {edge_id!r} contains a non-orthogonal segment")


def compact_route(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Remove duplicate and redundant collinear points from a Manhattan path."""
    compact: list[tuple[float, float]] = []
    for point in points:
        if compact and all(math.isclose(a, b, abs_tol=0.01) for a, b in zip(compact[-1], point)):
            continue
        compact.append(point)
    index = 1
    while index < len(compact) - 1:
        previous, current, following = compact[index - 1 : index + 2]
        if (
            math.isclose(previous[0], current[0], abs_tol=0.01)
            and math.isclose(current[0], following[0], abs_tol=0.01)
        ) or (
            math.isclose(previous[1], current[1], abs_tol=0.01)
            and math.isclose(current[1], following[1], abs_tol=0.01)
        ):
            compact.pop(index)
        else:
            index += 1
    return compact


def segment_crosses_box(
    first: tuple[float, float], second: tuple[float, float], box: dict[str, float]
) -> bool:
    """Return whether an orthogonal segment enters a node's padded interior."""
    left = box["x"] - ROUTE_CLEARANCE
    right = box["x"] + box["width"] + ROUTE_CLEARANCE
    top = box["y"] - ROUTE_CLEARANCE
    bottom = box["y"] + box["height"] + ROUTE_CLEARANCE
    if math.isclose(first[0], second[0], abs_tol=0.01):
        low, high = sorted((first[1], second[1]))
        return left < first[0] < right and low < bottom and high > top
    low, high = sorted((first[0], second[0]))
    return top < first[1] < bottom and low < right and high > left


def route_is_clear(
    points: list[tuple[float, float]],
    positions: dict[str, dict[str, float]],
    excluded: set[str],
) -> bool:
    return not any(
        segment_crosses_box(first, second, position)
        for first, second in pairwise(points)
        for node_id, position in positions.items()
        if node_id not in excluded
    )


def route_between_nodes(
    source_id: str,
    target_id: str,
    positions: dict[str, dict[str, float]],
    existing_routes: dict[str, list[tuple[float, float]]] | None = None,
    source_type: str | None = None,
    source_is_merge: bool = False,
    target_is_merge: bool = False,
    branch_label: str = "",
) -> list[tuple[float, float]]:
    """Choose the shortest clear Manhattan route on grid lanes."""
    source = positions[source_id]
    target = positions[target_id]
    source_center = (source["x"] + source["width"] / 2.0, source["y"] + source["height"] / 2.0)
    target_center = (target["x"] + target["width"] / 2.0, target["y"] + target["height"] / 2.0)
    dx = target_center[0] - source_center[0]

    normalized_label = branch_label.strip().casefold()
    lateral_negative_branch = (
        source_type == "decision"
        and normalized_label in {"нет", "no", "false"}
        and target_center[1] > source_center[1] + 1.0
        and math.isclose(dx, 0.0, abs_tol=1.0)
    )
    if lateral_negative_branch:
        start = (source["x"] + source["width"], source_center[1])
        end = (target_center[0], target["y"])
        approach_y = end[1] - ROUTE_CLEARANCE
        half_lane = source_center[0] + GRID_X / 2.0
        route = compact_route(
            [
                start,
                (half_lane, start[1]),
                (half_lane, approach_y),
                (end[0], approach_y),
                end,
            ]
        )
        if route_is_clear(route, positions, {source_id, target_id}):
            return route
        outer_x = max(
            position["x"] + position["width"] for position in positions.values()
        ) + ROUTE_CLEARANCE
        return compact_route(
            [
                start,
                (outer_x, start[1]),
                (outer_x, approach_y),
                (end[0], approach_y),
                end,
            ]
        )

    candidates: list[list[tuple[float, float]]] = []
    target_is_lower = target_center[1] > source_center[1] + 1.0
    if not math.isclose(dx, 0.0, abs_tol=1.0):
        if source_type != "decision" and target_is_lower:
            start = (source_center[0], source["y"] + source["height"])
        elif dx > 0:
            start = (source["x"] + source["width"], source_center[1])
        else:
            start = (source["x"], source_center[1])
        if target_is_lower:
            # A lower block is always entered through its top edge, including
            # a lateral decision branch.
            end = (target_center[0], target["y"])
            approach_y = end[1] - ROUTE_CLEARANCE
            source_lane = start[0] + math.copysign(ROUTE_CLEARANCE, dx)
            outer_x = (
                max(position["x"] + position["width"] for position in positions.values())
                + ROUTE_CLEARANCE
                if dx > 0
                else min(position["x"] for position in positions.values()) - ROUTE_CLEARANCE
            )
            first_y = start[1] + ROUTE_CLEARANCE
            if source_type == "decision" and math.isclose(
                abs(dx), GRID_X, abs_tol=1.0
            ):
                # A one-column lateral branch leaves the decision horizontally
                # up to the target axis, then descends straight into its top.
                candidates.append(
                    compact_route([start, (end[0], start[1]), end])
                )
            candidates.extend(
                compact_route(
                    [
                        start,
                        *(([(start[0], first_y), (lane, first_y)]) if source_type != "decision" else [(lane, start[1])]),
                        (lane, approach_y),
                        (end[0], approach_y),
                        end,
                    ]
                )
                for lane in (start[0], source_lane, outer_x)
            )
        else:
            if dx > 0:
                end = (target["x"], target_center[1])
            else:
                end = (target["x"] + target["width"], target_center[1])
            tracks = [
                (start[0] + end[0]) / 2.0,
                start[0] + math.copysign(ROUTE_CLEARANCE, dx),
                end[0] - math.copysign(ROUTE_CLEARANCE, dx),
            ]
            candidates.extend(
                compact_route([start, (track, start[1]), (track, end[1]), end])
                for track in tracks
            )
            source_lane = start[0] + math.copysign(ROUTE_CLEARANCE, dx)
            target_lane = end[0] - math.copysign(ROUTE_CLEARANCE, dx)
            top_lane = min(position["y"] for position in positions.values()) - ROUTE_CLEARANCE
            bottom_lane = max(position["y"] + position["height"] for position in positions.values()) + ROUTE_CLEARANCE
            candidates.extend(
                compact_route(
                    [
                        start,
                        (source_lane, start[1]),
                        (source_lane, lane),
                        (target_lane, lane),
                        (target_lane, end[1]),
                        end,
                    ]
                )
                for lane in (top_lane, bottom_lane)
            )
    else:
        dy = target_center[1] - source_center[1]
        if dy >= 0:
            start = (source_center[0], source["y"] + source["height"])
            end = (target_center[0], target["y"])
        else:
            start = (source_center[0], source["y"])
            end = (target_center[0], target["y"] + target["height"])
        tracks = [
            (start[1] + end[1]) / 2.0,
            start[1] + math.copysign(ROUTE_CLEARANCE, dy or 1.0),
            end[1] - math.copysign(ROUTE_CLEARANCE, dy or 1.0),
        ]
        candidates.extend(
            compact_route([start, (start[0], track), (end[0], track), end])
            for track in tracks
        )
        source_lane = start[1] + math.copysign(ROUTE_CLEARANCE, dy or 1.0)
        target_lane = end[1] - math.copysign(ROUTE_CLEARANCE, dy or 1.0)
        # When aligned nodes are separated by a blocker, use the lane halfway
        # between grid columns before considering a diagram-wide outer detour.
        adjacent_left = start[0] - GRID_X / 2.0
        adjacent_right = start[0] + GRID_X / 2.0
        candidates.extend(
            compact_route(
                [
                    start,
                    (start[0], source_lane),
                    (lane, source_lane),
                    (lane, target_lane),
                    (end[0], target_lane),
                    end,
                ]
            )
            for lane in (adjacent_right, adjacent_left)
        )

    excluded = {source_id, target_id}
    clear = [route for route in candidates if route_is_clear(route, positions, excluded)]
    if not clear:
        # A deterministic outer lane is the safe fallback for a densely filled grid.
        start, end = candidates[0][0], candidates[0][-1]
        if not math.isclose(dx, 0.0, abs_tol=1.0):
            outer_x = max(position["x"] + position["width"] for position in positions.values()) + ROUTE_CLEARANCE
            if dx < 0:
                outer_x = min(position["x"] for position in positions.values()) - ROUTE_CLEARANCE
            clear = [compact_route([start, (outer_x, start[1]), (outer_x, end[1]), end])]
        else:
            # Aligned nodes may still have blocks between them. Detour through
            # an outer side corridor instead of keeping the blocked X axis.
            outer_x = (
                max(position["x"] + position["width"] for position in positions.values())
                + ROUTE_CLEARANCE
            )
            direction = 1.0 if end[1] >= start[1] else -1.0
            source_y = start[1] + direction * ROUTE_CLEARANCE
            target_y = end[1] - direction * ROUTE_CLEARANCE
            clear = [
                compact_route(
                    [
                        start,
                        (start[0], source_y),
                        (outer_x, source_y),
                        (outer_x, target_y),
                        (end[0], target_y),
                        end,
                    ]
                )
            ]
    def intersection_count(route: list[tuple[float, float]]) -> int:
        count = 0
        for first, second in pairwise(route):
            for existing in (existing_routes or {}).values():
                for other_first, other_second in pairwise(existing):
                    vertical = math.isclose(first[0], second[0], abs_tol=0.01)
                    other_vertical = math.isclose(other_first[0], other_second[0], abs_tol=0.01)
                    if vertical == other_vertical:
                        continue
                    v1, v2 = (first, second) if vertical else (other_first, other_second)
                    h1, h2 = (other_first, other_second) if vertical else (first, second)
                    vx = v1[0]
                    hy = h1[1]
                    if (
                        min(v1[1], v2[1]) < hy < max(v1[1], v2[1])
                        and min(h1[0], h2[0]) < vx < max(h1[0], h2[0])
                    ):
                        count += 1
        return count

    selected = min(
        clear,
        key=lambda route: (
            sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in pairwise(route)),
            max(0, len(route) - 2),
            intersection_count(route),
        ),
    )
    if source_is_merge:
        selected[0] = source_center
    if target_is_merge:
        selected[-1] = target_center
    return compact_route(selected)


def grid_layout(
    diagram: dict[str, Any],
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    connector_pairs: list[tuple[str, str]],
    merge_positions: dict[str, dict[str, int]],
) -> tuple[dict[str, dict[str, float]], dict[str, list[tuple[float, float]]]]:
    """Place LLM-specified nodes on a grid and route all edges Manhattan-style."""
    layout = diagram.get("layout", {})
    requested = layout.get("positions", {})
    _, main_edges = flow_edges(nodes, edges)
    positions: dict[str, dict[str, float]] = {}
    used_cells: set[tuple[int, int]] = set()
    for node in nodes:
        raw = merge_positions.get(node["id"], requested.get(node["id"]))
        if raw is None:
            continue
        cell = (raw["row"], raw["column"])
        if cell in used_cells and not node.get("_merge"):
            fail(f"grid cell {cell!r} is occupied by more than one node")
        if not node.get("_merge"):
            used_cells.add(cell)
        width, height = node_size(node)
        positions[node["id"]] = {
            "x": cell[1] * GRID_X - width / 2.0,
            "y": cell[0] * GRID_Y - height / 2.0,
            "width": width,
            "height": height,
        }

    # Missing nodes retain deterministic builtin placement, snapped to free cells.
    if len(positions) < len(nodes):
        fallback_positions, _ = builtin_layout(nodes, edges, connector_pairs)
        for node in nodes:
            if node["id"] in positions:
                continue
            fallback = fallback_positions[node["id"]]
            row = max(0, round(fallback["y"] / GRID_Y))
            column = max(0, round(fallback["x"] / GRID_X))
            while (row, column) in used_cells:
                column += 1
            used_cells.add((row, column))
            width, height = node_size(node)
            positions[node["id"]] = {
                "x": column * GRID_X - width / 2.0,
                "y": row * GRID_Y - height / 2.0,
                "width": width,
                "height": height,
            }

    routes: dict[str, list[tuple[float, float]]] = {}
    node_by_id = {node["id"]: node for node in nodes}
    for edge in main_edges:
        routes[edge["id"]] = route_between_nodes(
            edge["source"],
            edge["target"],
            positions,
            routes,
            node_by_id[edge["source"]]["type"],
            bool(node_by_id[edge["source"]].get("_merge")),
            bool(node_by_id[edge["target"]].get("_merge")),
            edge.get("label", ""),
        )
    place_annotations(
        nodes,
        edges,
        positions,
        routes,
        preserve_positions={
            node["id"]
            for node in nodes
            if node["type"] == "annotation" and node["id"] in requested
        },
    )
    normalize_layout(positions, routes)
    assert_orthogonal(routes)
    return positions, routes


def graphviz_layout(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    connector_pairs: list[tuple[str, str]],
) -> tuple[dict[str, dict[str, float]], dict[str, list[tuple[float, float]]]]:
    executable = shutil.which("dot")
    if not executable:
        raise RuntimeError("Graphviz executable 'dot' was not found")

    main_nodes = [node for node in nodes if node["type"] != "annotation"]
    aliases = {node["id"]: f"n{index}" for index, node in enumerate(main_nodes)}
    _, main_edges = flow_edges(nodes, edges)
    lines = [
        "digraph G {",
        "graph [rankdir=TB, splines=ortho, nodesep=0.65, ranksep=0.80, margin=0.05];",
        "node [shape=box, fixedsize=true, margin=0];",
    ]
    for node in main_nodes:
        width, height = node_size(node)
        lines.append(
            f"{aliases[node['id']]} [label={dot_quote(node['id'])}, "
            f"width={width / GRAPHVIZ_SCALE:.5f}, height={height / GRAPHVIZ_SCALE:.5f}];"
        )
    for edge in main_edges:
        lines.append(f"{aliases[edge['source']]} -> {aliases[edge['target']]};")
    for source, target in connector_pairs:
        lines.append(
            f"{aliases[source]} -> {aliases[target]} [style=invis, weight=20];"
        )
    lines.append("}")

    completed = subprocess.run(
        [executable, "-Tplain"],
        input="\n".join(lines),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or "unknown Graphviz error"
        raise RuntimeError(f"Graphviz failed: {detail}")

    reverse_aliases = {alias: node_id for node_id, alias in aliases.items()}
    graph_height = 0.0
    raw_centers: dict[str, tuple[float, float]] = {}
    route_queues: dict[tuple[str, str], deque[list[tuple[float, float]]]] = defaultdict(deque)
    for raw_line in completed.stdout.splitlines():
        parts = shlex.split(raw_line)
        if not parts:
            continue
        if parts[0] == "graph":
            graph_height = float(parts[3])
        elif parts[0] == "node":
            node_id = reverse_aliases[parts[1]]
            raw_centers[node_id] = (float(parts[2]), float(parts[3]))
        elif parts[0] == "edge":
            source = reverse_aliases[parts[1]]
            target = reverse_aliases[parts[2]]
            count = int(parts[3])
            values = [float(value) for value in parts[4 : 4 + count * 2]]
            points = list(zip(values[0::2], values[1::2]))
            route_queues[(source, target)].append(points)

    positions: dict[str, dict[str, float]] = {}
    for node in main_nodes:
        center_x, center_y = raw_centers[node["id"]]
        width, height = node_size(node)
        positions[node["id"]] = {
            "x": center_x * GRAPHVIZ_SCALE - width / 2.0,
            "y": (graph_height - center_y) * GRAPHVIZ_SCALE - height / 2.0,
            "width": width,
            "height": height,
        }

    routes: dict[str, list[tuple[float, float]]] = {}
    for edge in main_edges:
        queue = route_queues[(edge["source"], edge["target"])]
        raw_points = queue.popleft() if queue else []
        routes[edge["id"]] = [
            (x * GRAPHVIZ_SCALE, (graph_height - y) * GRAPHVIZ_SCALE)
            for x, y in raw_points
        ]
    place_annotations(nodes, edges, positions, routes)
    normalize_layout(positions, routes)
    assert_orthogonal(routes)
    return positions, routes


def builtin_layout(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    connector_pairs: list[tuple[str, str]],
) -> tuple[dict[str, dict[str, float]], dict[str, list[tuple[float, float]]]]:
    main_nodes = [node for node in nodes if node["type"] != "annotation"]
    node_by_id, main_edges = flow_edges(nodes, edges)
    adjacency: dict[str, list[str]] = defaultdict(list)
    indegree: dict[str, int] = defaultdict(int)
    for edge in main_edges:
        adjacency[edge["source"]].append(edge["target"])
        indegree[edge["target"]] += 1
    for source, target in connector_pairs:
        adjacency[source].append(target)
        indegree[target] += 1

    roots = [node["id"] for node in main_nodes if indegree[node["id"]] == 0]
    if not roots:
        roots = [main_nodes[0]["id"]]
    levels: dict[str, int] = {}
    queue = deque((root, 0) for root in roots)
    while queue:
        node_id, level = queue.popleft()
        if node_id in levels:
            continue
        levels[node_id] = level
        queue.extend((target, level + 1) for target in adjacency[node_id])
    next_level = max(levels.values(), default=-1) + 1
    for node in main_nodes:
        if node["id"] not in levels:
            levels[node["id"]] = next_level
            next_level += 1

    grouped: dict[int, list[str]] = defaultdict(list)
    for node_id, level in levels.items():
        grouped[level].append(node_id)
    positions: dict[str, dict[str, float]] = {}
    horizontal_gap = 100.0
    vertical_gap = 80.0
    current_y = 0.0
    for level in sorted(grouped):
        ids = grouped[level]
        widths = [node_size(node_by_id[node_id])[0] for node_id in ids]
        row_width = sum(widths) + horizontal_gap * (len(ids) - 1)
        current_x = -row_width / 2.0
        row_height = max(node_size(node_by_id[node_id])[1] for node_id in ids)
        for node_id, width in zip(ids, widths):
            node_width, node_height = node_size(node_by_id[node_id])
            positions[node_id] = {
                "x": current_x,
                "y": current_y + (row_height - node_height) / 2.0,
                "width": node_width,
                "height": node_height,
            }
            current_x += width + horizontal_gap
        current_y += row_height + vertical_gap

    routes: dict[str, list[tuple[float, float]]] = {}
    for edge in main_edges:
        source = positions[edge["source"]]
        target = positions[edge["target"]]
        sx = source["x"] + source["width"] / 2.0
        sy = source["y"] + source["height"]
        tx = target["x"] + target["width"] / 2.0
        ty = target["y"]
        midpoint = (sy + ty) / 2.0
        routes[edge["id"]] = [(sx, sy), (sx, midpoint), (tx, midpoint), (tx, ty)]
    place_annotations(nodes, edges, positions, routes)
    normalize_layout(positions, routes)
    return positions, routes


def place_annotations(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    positions: dict[str, dict[str, float]],
    routes: dict[str, list[tuple[float, float]]],
    preserve_positions: set[str] | None = None,
) -> None:
    node_by_id = {node["id"]: node for node in nodes}
    annotation_nodes = [node for node in nodes if node["type"] == "annotation"]
    annotation_edges: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for edge in edges:
        if is_annotation_edge(edge, node_by_id):
            if node_by_id[edge["source"]]["type"] == "annotation":
                annotation_edges[edge["source"]].append(edge)
            elif node_by_id[edge["target"]]["type"] == "annotation":
                annotation_edges[edge["target"]].append(edge)

    occupied: list[tuple[float, float, float, float]] = []
    main_left = min((pos["x"] for pos in positions.values()), default=0.0)
    orphan_y = 0.0
    for node in annotation_nodes:
        if node["id"] in (preserve_positions or set()) and node["id"] in positions:
            preserved = positions[node["id"]]
            occupied.append(
                (preserved["x"], preserved["y"], preserved["width"], preserved["height"])
            )
            continue
        width, height = node_size(node)
        links = annotation_edges[node["id"]]
        anchor_id = None
        if links:
            first = links[0]
            candidate = first["target"] if first["source"] == node["id"] else first["source"]
            if candidate in positions:
                anchor_id = candidate
        if anchor_id:
            anchor = positions[anchor_id]
            x = anchor["x"] - width - 80.0
            y = anchor["y"] + anchor["height"] / 2.0 - height / 2.0
        else:
            x = main_left - width - 100.0
            y = orphan_y
            orphan_y += height + 40.0
        while any(
            x < ox + ow + 20.0
            and x + width + 20.0 > ox
            and y < oy + oh + 20.0
            and y + height + 20.0 > oy
            for ox, oy, ow, oh in occupied
        ):
            y += height + 30.0
        positions[node["id"]] = {
            "x": x,
            "y": y,
            "width": width,
            "height": height,
        }
        occupied.append((x, y, width, height))

    for edge in edges:
        if not is_annotation_edge(edge, node_by_id):
            continue
        source = positions[edge["source"]]
        target = positions[edge["target"]]
        source_is_annotation = node_by_id[edge["source"]]["type"] == "annotation"
        sx = source["x"] + (source["width"] if source_is_annotation else source["width"] / 2.0)
        sy = source["y"] + source["height"] / 2.0
        target_is_annotation = node_by_id[edge["target"]]["type"] == "annotation"
        tx = target["x"] if target_is_annotation else target["x"] + target["width"] / 2.0
        ty = target["y"] + target["height"] / 2.0
        if math.isclose(sx, tx):
            routes[edge["id"]] = [(sx, sy), (tx, ty)]
        else:
            mid_x = (sx + tx) / 2.0
            routes[edge["id"]] = [(sx, sy), (mid_x, sy), (mid_x, ty), (tx, ty)]


def normalize_layout(
    positions: dict[str, dict[str, float]],
    routes: dict[str, list[tuple[float, float]]],
) -> None:
    route_points = [point for points in routes.values() for point in points]
    min_x = min(
        [position["x"] for position in positions.values()]
        + [point[0] for point in route_points]
        + [0.0]
    )
    min_y = min(
        [position["y"] for position in positions.values()]
        + [point[1] for point in route_points]
        + [0.0]
    )
    shift_x = MARGIN - min_x
    shift_y = MARGIN - min_y
    for position in positions.values():
        position["x"] += shift_x
        position["y"] += shift_y
    for edge_id, points in routes.items():
        routes[edge_id] = [(x + shift_x, y + shift_y) for x, y in points]


def wrap_label(text: str, width: int = 30) -> str:
    result: list[str] = []
    for paragraph in text.splitlines() or [""]:
        result.extend(textwrap.wrap(paragraph, width=width) or [""])
    return "\n".join(result)


def add_graphml_keys(root: ET.Element) -> None:
    keys = [
        {"id": "d0", "for": "graph", "attr.name": "Description", "attr.type": "string"},
        {"id": "d1", "for": "port", "yfiles.type": "portgraphics"},
        {"id": "d2", "for": "port", "yfiles.type": "portgeometry"},
        {"id": "d3", "for": "port", "yfiles.type": "portuserdata"},
        {"id": "d4", "for": "node", "attr.name": "url", "attr.type": "string"},
        {"id": "d5", "for": "node", "attr.name": "description", "attr.type": "string"},
        {"id": "d6", "for": "node", "yfiles.type": "nodegraphics"},
        {"id": "d7", "for": "graphml", "yfiles.type": "resources"},
        {"id": "d8", "for": "edge", "attr.name": "url", "attr.type": "string"},
        {"id": "d9", "for": "edge", "attr.name": "description", "attr.type": "string"},
        {"id": "d10", "for": "edge", "yfiles.type": "edgegraphics"},
    ]
    for attributes in keys:
        ET.SubElement(root, "key", attributes)


def build_graphml(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    positions: dict[str, dict[str, float]],
    routes: dict[str, list[tuple[float, float]]],
    backend: str,
) -> str:
    node_by_id = {node["id"]: node for node in nodes}
    root = ET.Element(
        "graphml",
        {
            "xmlns": "http://graphml.graphdrawing.org/xmlns",
            "xmlns:java": "http://www.yworks.com/xml/yfiles-common/1.0/java",
            "xmlns:sys": "http://www.yworks.com/xml/yfiles-common/markup/primitives/2.0",
            "xmlns:x": "http://www.yworks.com/xml/yfiles-common/markup/2.0",
            "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
            "xmlns:y": "http://www.yworks.com/xml/graphml",
            "xmlns:yed": "http://www.yworks.com/xml/yed/3",
            "xsi:schemaLocation": (
                "http://graphml.graphdrawing.org/xmlns "
                "http://www.yworks.com/xml/schema/graphml/1.1/ygraphml.xsd"
            ),
        },
    )
    root.insert(0, ET.Comment(f"Created by generate-yed-flowchart; layout={backend}"))
    add_graphml_keys(root)
    graph = ET.SubElement(root, "graph", {"edgedefault": "directed", "id": "G"})
    ET.SubElement(graph, "data", {"key": "d0"})

    for node in nodes:
        position = positions[node["id"]]
        node_element = ET.SubElement(graph, "node", {"id": node["id"]})
        data = ET.SubElement(node_element, "data", {"key": "d6"})
        generic_node = ET.SubElement(
            data,
            "y:GenericNode",
            {"configuration": f"com.yworks.flowchart.{node['type']}"},
        )
        ET.SubElement(
            generic_node,
            "y:Geometry",
            {
                "height": f"{position['height']:.3f}",
                "width": f"{position['width']:.3f}",
                "x": f"{position['x']:.3f}",
                "y": f"{position['y']:.3f}",
            },
        )
        if node.get("_merge"):
            ET.SubElement(
                generic_node,
                "y:Fill",
                {"color": "#FFFFFF", "color2": "#FFFFFF", "hasColor": "false", "transparent": "true"},
            )
            ET.SubElement(
                generic_node,
                "y:BorderStyle",
                {"color": "#FFFFFF", "type": "line", "width": "0.0"},
            )
        else:
            ET.SubElement(
                generic_node,
                "y:Fill",
                {"color2": "#B7C9E3", "hasColor": "false", "transparent": "false"},
            )
            ET.SubElement(
                generic_node,
                "y:BorderStyle",
                {"color": "#000000", "type": "line", "width": "1.0"},
            )
        node_label = ET.SubElement(
            generic_node,
            "y:NodeLabel",
            {
                "alignment": "center",
                "autoSizePolicy": "content",
                "fontFamily": "Dialog",
                "fontSize": "11",
                "fontStyle": "plain",
                "hasBackgroundColor": "false",
                "hasLineColor": "false",
                "horizontalTextPosition": "center",
                "iconTextGap": "4",
                "modelName": "internal",
                "modelPosition": "c",
                "textColor": "#000000",
                "verticalTextPosition": "bottom",
                "visible": "true",
                "xml:space": "preserve",
            },
        )
        node_label.text = "" if node.get("_merge") else wrap_label(
            node["label"], COMMENT_WRAP_WIDTH if node["type"] == "annotation" else NODE_WRAP_WIDTH
        )
        if node["type"] == "annotation":
            properties = ET.SubElement(generic_node, "y:StyleProperties")
            ET.SubElement(
                properties,
                "y:Property",
                {
                    "class": "java.lang.Byte",
                    "name": "com.yworks.flowchart.style.orientation",
                    "value": ANNOTATION_ORIENTATION_LEFT,
                },
            )

    for edge in edges:
        edge_element = ET.SubElement(
            graph,
            "edge",
            {"id": edge["id"], "source": edge["source"], "target": edge["target"]},
        )
        data = ET.SubElement(edge_element, "data", {"key": "d10"})
        points = routes.get(edge["id"], [])
        source_position = positions[edge["source"]]
        target_position = positions[edge["target"]]
        if points:
            source_center = (
                source_position["x"] + source_position["width"] / 2.0,
                source_position["y"] + source_position["height"] / 2.0,
            )
            target_center = (
                target_position["x"] + target_position["width"] / 2.0,
                target_position["y"] + target_position["height"] / 2.0,
            )
            path_attributes = {
                "sx": f"{points[0][0] - source_center[0]:.3f}",
                "sy": f"{points[0][1] - source_center[1]:.3f}",
                "tx": f"{points[-1][0] - target_center[0]:.3f}",
                "ty": f"{points[-1][1] - target_center[1]:.3f}",
            }
        else:
            path_attributes = {"sx": "0.0", "sy": "0.0", "tx": "0.0", "ty": "0.0"}
        polyline = ET.SubElement(data, "y:PolyLineEdge")
        path = ET.SubElement(polyline, "y:Path", path_attributes)
        for x, y in points[1:-1]:
            ET.SubElement(path, "y:Point", {"x": f"{x:.3f}", "y": f"{y:.3f}"})
        annotation_link = is_annotation_edge(edge, node_by_id)
        target_is_merge = bool(node_by_id[edge["target"]].get("_merge"))
        line_type = "dashed" if annotation_link or edge.get("style") == "dashed" else "line"
        ET.SubElement(
            polyline,
            "y:LineStyle",
            {"color": "#000000", "type": line_type, "width": "1.0"},
        )
        ET.SubElement(
            polyline,
            "y:Arrows",
            {
                "source": "none",
                "target": "none" if annotation_link or target_is_merge else "standard",
            },
        )
        label = edge.get("label", "")
        if label:
            edge_label = ET.SubElement(
                polyline,
                "y:EdgeLabel",
                {
                    "alignment": "center",
                    "distance": "2.0",
                    "fontFamily": "Dialog",
                    "fontSize": "12",
                    "fontStyle": "plain",
                    "backgroundColor": "#FFFFFF",
                    "hasBackgroundColor": "true",
                    "hasLineColor": "false",
                    "modelName": "six_pos",
                    "modelPosition": "shead",
                    "preferredPlacement": "anywhere",
                    "ratio": "0.5",
                    "textColor": "#000000",
                    "verticalTextPosition": "bottom",
                    "visible": "true",
                    "xml:space": "preserve",
                },
            )
            edge_label.text = label
            ET.SubElement(
                edge_label,
                "y:PreferredPlacementDescriptor",
                {
                    "angle": "0.0",
                    "angleOffsetOnRightSide": "0",
                    "angleReference": "absolute",
                    "angleRotationOnRightSide": "co",
                    "distance": "8.0",
                    "frozen": "true",
                    "placeAlongEdge": "at_source",
                    "sideOfEdge": "left_of_edge",
                    "sideReference": "relative_to_edge_flow",
                },
            )
        ET.SubElement(polyline, "y:BendStyle", {"smoothed": "false"})

    resources = ET.SubElement(root, "data", {"key": "d7"})
    ET.SubElement(resources, "y:Resources")
    try:
        ET.indent(root, space="  ")
    except AttributeError:  # pragma: no cover - Python < 3.9
        pass
    declaration = '<?xml version="1.0" encoding="UTF-8" standalone="no"?>'
    return declaration + "\n" + ET.tostring(root, encoding="unicode") + "\n"


def layout_document(
    document: Any, layout: str
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, dict[str, float]],
    dict[str, list[tuple[float, float]]],
    str,
    list[str],
]:
    """Validate and lay out a document for GraphML and preview renderers."""
    diagram = validate_document(document)
    connector_pairs = diagram.pop("_connector_pairs")
    warnings: list[str] = sequence_warnings(
        diagram["nodes"], diagram.get("edges", []), connector_pairs
    )
    nodes, edges = expand_annotations(diagram)
    nodes, edges, merge_positions = materialize_merges(diagram, nodes, edges)
    requested_layout = diagram.get("layout", {}).get("mode", "grid")
    if layout == "auto" and requested_layout != "auto":
        layout = requested_layout
    backend = layout
    if layout == "grid":
        positions, routes = grid_layout(
            diagram, nodes, edges, connector_pairs, merge_positions
        )
        backend = "grid"
        return nodes, edges, positions, routes, backend, warnings
    if layout in {"auto", "graphviz"}:
        try:
            positions, routes = graphviz_layout(nodes, edges, connector_pairs)
            backend = "graphviz"
        except RuntimeError as error:
            if layout == "graphviz":
                raise DiagramError(str(error)) from error
            warnings.append(f"{error}; using builtin layout")
            positions, routes = builtin_layout(nodes, edges, connector_pairs)
            backend = "builtin"
    else:
        positions, routes = builtin_layout(nodes, edges, connector_pairs)
        backend = "builtin"
    return nodes, edges, positions, routes, backend, warnings


def render_document(document: Any, layout: str) -> tuple[str, str, list[str]]:
    nodes, edges, positions, routes, backend, warnings = layout_document(document, layout)
    return build_graphml(nodes, edges, positions, routes, backend), backend, warnings


def parse_arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate flowchart JSON and build yEd-compatible GraphML."
    )
    parser.add_argument("input", type=Path, help="input JSON file")
    parser.add_argument("output", type=Path, help="output GraphML file")
    parser.add_argument(
        "--layout",
        choices=("auto", "grid", "graphviz", "builtin"),
        default="grid",
        help="layout backend (default: grid)",
    )
    parser.add_argument(
        "--rebuild-layout",
        action="store_true",
        help="discard coordinates and rebuild the complete grid layout",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="reject an incomplete layout instead of calculating missing positions",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv or sys.argv[1:])
    input_temporary: Path | None = None
    output_temporary: Path | None = None
    input_replaced = False
    original_input: bytes | None = None
    try:
        if args.input.resolve() == args.output.resolve():
            fail("input JSON and output GraphML must be different files")
        original_input = args.input.read_bytes()
        with args.input.open("r", encoding="utf-8") as stream:
            document = json.load(stream)
        placed, created_merges, layout_warnings = prepare_layout(
            document, rebuild=args.rebuild_layout, strict=args.strict
        )
        xml, backend, warnings = render_document(document, args.layout)
        warnings = layout_warnings + warnings
        args.output.parent.mkdir(parents=True, exist_ok=True)
        input_temporary = args.input.with_name(args.input.name + ".tmp")
        output_temporary = args.output.with_name(args.output.name + ".tmp")
        input_temporary.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        output_temporary.write_text(xml, encoding="utf-8")
        # Both complete files exist before either destination is replaced.
        os.replace(input_temporary, args.input)
        input_replaced = True
        os.replace(output_temporary, args.output)
    except (OSError, json.JSONDecodeError, DiagramError) as error:
        if input_replaced and original_input is not None:
            rollback = args.input.with_name(args.input.name + ".rollback.tmp")
            try:
                rollback.write_bytes(original_input)
                os.replace(rollback, args.input)
            except OSError:
                pass
        for temporary in (input_temporary, output_temporary):
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    if placed:
        print("Automatically placed: " + ", ".join(placed))
    if created_merges:
        print("Automatically created merges: " + ", ".join(created_merges))
    for warning in warnings:
        # Keep warnings on stdout as well: weaker subagents often only capture
        # the normal tool output and would otherwise miss layout guidance.
        print(f"WARNING {warning}" if warning.startswith("W_") else f"WARNING: {warning}")
    print(f"Created {args.output} (layout={backend})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
