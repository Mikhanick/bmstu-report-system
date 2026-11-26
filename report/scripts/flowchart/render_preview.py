#!/usr/bin/env python3
"""Render flowchart JSON directly to SVG and PNG previews."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from itertools import pairwise
from pathlib import Path
from typing import Any

BUILDER_PATH = Path(__file__).with_name("build_graphml.py")
SPEC = importlib.util.spec_from_file_location("build_graphml", BUILDER_PATH)
builder = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(builder)

PADDING = 24.0
FONT_SIZE = 12


def bounds(
    positions: dict[str, dict[str, float]], routes: dict[str, list[tuple[float, float]]]
) -> tuple[float, float]:
    max_x = max((p["x"] + p["width"] for p in positions.values()), default=0.0)
    max_y = max((p["y"] + p["height"] for p in positions.values()), default=0.0)
    for points in routes.values():
        max_x = max(max_x, *(point[0] for point in points))
        max_y = max(max_y, *(point[1] for point in points))
    return max_x + PADDING, max_y + PADDING


def node_polygon(node: dict[str, Any], p: dict[str, float]) -> list[tuple[float, float]] | None:
    x, y, width, height = p["x"], p["y"], p["width"], p["height"]
    if node["type"] == "decision":
        return [(x + width / 2, y), (x + width, y + height / 2), (x + width / 2, y + height), (x, y + height / 2)]
    if node["type"] == "data":
        skew = min(24.0, width / 6)
        return [(x + skew, y), (x + width, y), (x + width - skew, y + height), (x, y + height)]
    if node["type"] == "manualOperation":
        skew = min(22.0, width / 6)
        return [(x, y), (x + width, y), (x + width - skew, y + height), (x + skew, y + height)]
    if node["type"] == "preparation":
        skew = min(24.0, width / 6)
        return [(x + skew, y), (x + width - skew, y), (x + width, y + height / 2), (x + width - skew, y + height), (x + skew, y + height), (x, y + height / 2)]
    if node["type"] == "loopLimit":
        notch = min(10.0, height / 4)
        return [(x + notch, y), (x + width - notch, y), (x + width, y + notch), (x + width, y + height), (x, y + height), (x, y + notch)]
    if node["type"] == "loopLimitEnd":
        notch = min(10.0, height / 4)
        return [(x, y), (x + width, y), (x + width, y + height - notch), (x + width - notch, y + height), (x + notch, y + height), (x, y + height - notch)]
    return None


def label_position(points: list[tuple[float, float]]) -> tuple[float, float]:
    start = points[0]
    following = next((point for point in points[1:] if point != start), start)
    if not math.isclose(start[0], following[0], abs_tol=0.01):
        direction = 1.0 if following[0] > start[0] else -1.0
        return start[0] + direction * 36.0, start[1] - 8.0
    direction = 1.0 if following[1] > start[1] else -1.0
    return start[0] + 16.0, start[1] + direction * 16.0


def svg_document(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    positions: dict[str, dict[str, float]],
    routes: dict[str, list[tuple[float, float]]],
) -> str:
    width, height = bounds(positions, routes)
    root = ET.Element("svg", {"xmlns": "http://www.w3.org/2000/svg", "width": f"{width:.0f}", "height": f"{height:.0f}", "viewBox": f"0 0 {width:.3f} {height:.3f}"})
    defs = ET.SubElement(root, "defs")
    marker = ET.SubElement(defs, "marker", {"id": "arrow", "markerWidth": "8", "markerHeight": "8", "refX": "7", "refY": "4", "orient": "auto", "markerUnits": "strokeWidth"})
    ET.SubElement(marker, "path", {"d": "M 0 0 L 8 4 L 0 8 z", "fill": "#000"})
    node_by_id = {node["id"]: node for node in nodes}
    for edge in edges:
        points = routes.get(edge["id"], [])
        if len(points) < 2:
            continue
        attributes = {"points": " ".join(f"{x:.3f},{y:.3f}" for x, y in points), "fill": "none", "stroke": "#000", "stroke-width": "1.2"}
        annotation = builder.is_annotation_edge(edge, node_by_id)
        if annotation or edge.get("style") == "dashed":
            attributes["stroke-dasharray"] = "6 4"
        if not annotation and not node_by_id[edge["target"]].get("_merge"):
            attributes["marker-end"] = "url(#arrow)"
        ET.SubElement(root, "polyline", attributes)
        if edge.get("label"):
            x, y = label_position(points)
            label_width = max(18.0, len(edge["label"]) * FONT_SIZE * 0.62)
            ET.SubElement(root, "rect", {
                "x": f"{x - label_width / 2 - 2:.3f}",
                "y": f"{y - FONT_SIZE:.3f}",
                "width": f"{label_width + 4:.3f}",
                "height": f"{FONT_SIZE + 4:.3f}",
                "fill": "white",
            })
            label = ET.SubElement(root, "text", {"x": f"{x:.3f}", "y": f"{y:.3f}", "font-family": "DejaVu Sans, sans-serif", "font-size": str(FONT_SIZE), "text-anchor": "middle"})
            label.text = edge["label"]
    for node in nodes:
        if node.get("_merge"):
            continue
        p = positions[node["id"]]
        polygon = node_polygon(node, p)
        common = {"fill": "white", "stroke": "#000", "stroke-width": "1.2"}
        if polygon:
            ET.SubElement(root, "polygon", {**common, "points": " ".join(f"{x:.3f},{y:.3f}" for x, y in polygon)})
        elif node["type"] == "terminator":
            ET.SubElement(root, "rect", {**common, "x": f"{p['x']:.3f}", "y": f"{p['y']:.3f}", "width": f"{p['width']:.3f}", "height": f"{p['height']:.3f}", "rx": f"{p['height'] / 2:.3f}"})
        elif node["type"] == "start2":
            ET.SubElement(root, "ellipse", {**common, "cx": f"{p['x'] + p['width'] / 2:.3f}", "cy": f"{p['y'] + p['height'] / 2:.3f}", "rx": f"{p['width'] / 2:.3f}", "ry": f"{p['height'] / 2:.3f}"})
        elif node["type"] == "annotation":
            ET.SubElement(root, "path", {**common, "fill": "none", "d": f"M {p['x'] + 18:.3f} {p['y']:.3f} H {p['x']:.3f} V {p['y'] + p['height']:.3f} H {p['x'] + 18:.3f}"})
        else:
            ET.SubElement(root, "rect", {**common, "x": f"{p['x']:.3f}", "y": f"{p['y']:.3f}", "width": f"{p['width']:.3f}", "height": f"{p['height']:.3f}"})
            if node["type"] == "predefinedProcess":
                for line_x in (p["x"] + 14, p["x"] + p["width"] - 14):
                    ET.SubElement(root, "line", {"x1": f"{line_x:.3f}", "y1": f"{p['y']:.3f}", "x2": f"{line_x:.3f}", "y2": f"{p['y'] + p['height']:.3f}", "stroke": "#000", "stroke-width": "1.2"})
        wrap_width = builder.COMMENT_WRAP_WIDTH if node["type"] == "annotation" else builder.NODE_WRAP_WIDTH
        lines = builder.wrap_label(node["label"], wrap_width).splitlines() or [""]
        text = ET.SubElement(root, "text", {"x": f"{p['x'] + p['width'] / 2:.3f}", "y": f"{p['y'] + p['height'] / 2 - (len(lines) - 1) * 7 + 4:.3f}", "font-family": "DejaVu Sans, sans-serif", "font-size": str(FONT_SIZE), "text-anchor": "middle"})
        for index, line in enumerate(lines):
            span = ET.SubElement(text, "tspan", {"x": text.attrib["x"], "dy": "0" if index == 0 else "14"})
            span.text = line
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def png_document(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    positions: dict[str, dict[str, float]],
    routes: dict[str, list[tuple[float, float]]],
    output: Path,
) -> None:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as error:  # pragma: no cover
        raise builder.DiagramError("PNG export requires Pillow (pip install pillow)") from error
    scale = 2
    width, height = bounds(positions, routes)
    image = Image.new("RGB", (math.ceil(width * scale), math.ceil(height * scale)), "white")
    draw = ImageDraw.Draw(image)
    font_path = next(
        (
            path
            for path in (
                Path("/usr/share/fonts/TTF/DejaVuSans.ttf"),
                Path("/usr/share/fonts/noto/NotoSans-Regular.ttf"),
                Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            )
            if path.exists()
        ),
        None,
    )
    if font_path is None:
        try:
            matched = subprocess.run(
                ["fc-match", "-f", "%{file}", "sans-serif"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            font_path = Path(matched) if matched else None
        except (OSError, subprocess.SubprocessError):
            font_path = None
    if font_path is None or not font_path.exists():
        raise builder.DiagramError("PNG export needs a Unicode font with Cyrillic glyphs")
    font = ImageFont.truetype(str(font_path), FONT_SIZE * scale)
    node_by_id = {node["id"]: node for node in nodes}
    transform = lambda point: (round(point[0] * scale), round(point[1] * scale))

    def dashed_line(points: list[tuple[int, int]], dash: int = 12, gap: int = 8) -> None:
        for first, second in pairwise(points):
            dx, dy = second[0] - first[0], second[1] - first[1]
            length = math.hypot(dx, dy)
            if length == 0:
                continue
            distance = 0.0
            while distance < length:
                end_distance = min(distance + dash, length)
                start = (round(first[0] + dx * distance / length), round(first[1] + dy * distance / length))
                end = (round(first[0] + dx * end_distance / length), round(first[1] + dy * end_distance / length))
                draw.line((start, end), fill="black", width=2)
                distance += dash + gap

    for edge in edges:
        points = routes.get(edge["id"], [])
        if len(points) < 2:
            continue
        scaled = [transform(point) for point in points]
        annotation = builder.is_annotation_edge(edge, node_by_id)
        if annotation or edge.get("style") == "dashed":
            dashed_line(scaled)
        else:
            draw.line(scaled, fill="black", width=2)
        if not annotation and not node_by_id[edge["target"]].get("_merge"):
            previous, tip = scaled[-2], scaled[-1]
            angle = math.atan2(tip[1] - previous[1], tip[0] - previous[0])
            arrow = [tip]
            for delta in (2.55, -2.55):
                arrow.append((round(tip[0] + 12 * math.cos(angle + delta)), round(tip[1] + 12 * math.sin(angle + delta))))
            draw.polygon(arrow, fill="black")
        if edge.get("label"):
            x, y = transform(label_position(points))
            box = draw.textbbox((x, y), edge["label"], font=font, anchor="mm")
            draw.rectangle((box[0] - 4, box[1] - 2, box[2] + 4, box[3] + 2), fill="white")
            draw.text((x, y), edge["label"], font=font, fill="black", anchor="mm")
    for node in nodes:
        if node.get("_merge"):
            continue
        p = positions[node["id"]]
        box = (round(p["x"] * scale), round(p["y"] * scale), round((p["x"] + p["width"]) * scale), round((p["y"] + p["height"]) * scale))
        polygon = node_polygon(node, p)
        if polygon:
            draw.polygon([transform(point) for point in polygon], fill="white", outline="black", width=2)
        elif node["type"] == "terminator":
            draw.rounded_rectangle(box, radius=round(p["height"] * scale / 2), fill="white", outline="black", width=2)
        elif node["type"] == "start2":
            draw.ellipse(box, fill="white", outline="black", width=2)
        elif node["type"] == "annotation":
            lip = round(18 * scale)
            draw.line((box[0] + lip, box[1], box[0], box[1], box[0], box[3], box[0] + lip, box[3]), fill="black", width=2)
        else:
            draw.rectangle(box, fill="white", outline="black", width=2)
            if node["type"] == "predefinedProcess":
                inset = round(14 * scale)
                draw.line((box[0] + inset, box[1], box[0] + inset, box[3]), fill="black", width=2)
                draw.line((box[2] - inset, box[1], box[2] - inset, box[3]), fill="black", width=2)
        wrap_width = builder.COMMENT_WRAP_WIDTH if node["type"] == "annotation" else builder.NODE_WRAP_WIDTH
        lines = builder.wrap_label(node["label"], wrap_width).splitlines() or [""]
        line_height = FONT_SIZE * scale + 3
        center = ((p["x"] + p["width"] / 2) * scale, (p["y"] + p["height"] / 2) * scale)
        for index, line in enumerate(lines):
            y = center[1] + (index - (len(lines) - 1) / 2) * line_height
            draw.text((center[0], y), line, font=font, fill="black", anchor="mm")
    image.save(output, format="PNG", optimize=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render flowchart JSON to SVG and/or PNG.")
    parser.add_argument("input", type=Path)
    parser.add_argument("outputs", type=Path, nargs="+")
    parser.add_argument("--layout", choices=("auto", "grid", "graphviz", "builtin"), default="grid")
    parser.add_argument("--rebuild-layout", action="store_true")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args(argv)
    temporary_files: list[Path] = []
    try:
        document = json.loads(args.input.read_text(encoding="utf-8"))
        _, _, layout_warnings = builder.prepare_layout(
            document, rebuild=args.rebuild_layout, strict=args.strict
        )
        nodes, edges, positions, routes, backend, warnings = builder.layout_document(document, args.layout)
        warnings = layout_warnings + warnings
        rendered: list[tuple[Path, Path]] = []
        for output in args.outputs:
            output.parent.mkdir(parents=True, exist_ok=True)
            temporary = output.with_name(output.name + ".tmp")
            temporary_files.append(temporary)
            if output.suffix.lower() == ".svg":
                temporary.write_text(svg_document(nodes, edges, positions, routes), encoding="utf-8")
            elif output.suffix.lower() == ".png":
                png_document(nodes, edges, positions, routes, temporary)
            else:
                raise builder.DiagramError(f"unsupported preview extension: {output.suffix or '<none>'}")
            rendered.append((temporary, output))

        json_temporary = args.input.with_name(args.input.name + ".tmp")
        temporary_files.append(json_temporary)
        json_temporary.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        # Nothing is replaced until every preview and the updated JSON is complete.
        os.replace(json_temporary, args.input)
        for temporary, output in rendered:
            os.replace(temporary, output)
            print(f"Created {output} (layout={backend})")
        for warning in warnings:
            print(f"WARNING {warning}" if warning.startswith("W_") else f"WARNING: {warning}")
        return 0
    except (OSError, json.JSONDecodeError, builder.DiagramError) as error:
        for temporary in temporary_files:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
