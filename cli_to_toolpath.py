#!/usr/bin/env python3
"""
Convert an ASCII CLI hatch file into the simple 7-column toolpath CSV format.

Output columns match the provided example:
    x_mm, y_mm, z_mm, 1, 1, dwell_seconds, power

The example samples scan lines every 0.009 mm and uses dwell = distance / 900.
Those are the defaults here, but both are configurable.
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


@dataclass
class Segment:
    layer_index: int
    z_mm: float
    x1: float
    y1: float
    x2: float
    y2: float
    kind: str = "hatch"


@dataclass
class CliStats:
    units: float | None = None
    dimension: tuple[float, float, float, float, float, float] | None = None
    declared_layers: int | None = None
    layer_values: list[float] = field(default_factory=list)
    nonempty_layers: set[int] = field(default_factory=set)
    hatch_records: int = 0
    contour_records: int = 0
    segments: int = 0
    inferred_outline_segments: int = 0
    zero_length_segments: int = 0
    warnings: list[str] = field(default_factory=list)
    had_geometry_start: bool = False
    had_geometry_end: bool = False


@dataclass
class OutputStats:
    rows: int = 0
    min_x: float = math.inf
    max_x: float = -math.inf
    min_y: float = math.inf
    max_y: float = -math.inf
    min_z: float = math.inf
    max_z: float = -math.inf
    total_dwell_s: float = 0.0
    preview_segments: list[Segment] = field(default_factory=list)

    def add_point(self, x: float, y: float, z: float, dwell: float) -> None:
        self.rows += 1
        self.min_x = min(self.min_x, x)
        self.max_x = max(self.max_x, x)
        self.min_y = min(self.min_y, y)
        self.max_y = max(self.max_y, y)
        self.min_z = min(self.min_z, z)
        self.max_z = max(self.max_z, z)
        self.total_dwell_s += dwell


def parse_float_list(text: str) -> list[float]:
    return [float(item) for item in text.split(",") if item.strip()]


def parse_layer_selection(text: str | None) -> set[int] | None:
    if text is None:
        return None
    selected: set[int] = set()
    for item in text.split(","):
        item = item.strip()
        if not item:
            continue
        selected.add(int(item))
    return selected


def parse_cli_segments(
    cli_path: Path,
    max_layers: int | None = None,
    selected_layers: set[int] | None = None,
) -> tuple[list[Segment], CliStats]:
    stats = CliStats()
    segments: list[Segment] = []
    current_layer_index = -1
    current_z_mm: float | None = None
    nonempty_layer_count = 0

    with cli_path.open("r", encoding="ascii", errors="strict") as handle:
        for line_number, raw_line in enumerate(handle, start=1):
            line = raw_line.strip()
            if not line:
                continue

            if line == "$$GEOMETRYSTART":
                stats.had_geometry_start = True
                continue
            if line == "$$GEOMETRYEND":
                stats.had_geometry_end = True
                break
            if line.startswith("$$UNITS/"):
                stats.units = float(line.split("/", 1)[1])
                continue
            if line.startswith("$$DIMENSION/"):
                values = parse_float_list(line.split("/", 1)[1])
                if len(values) != 6:
                    stats.warnings.append(f"Line {line_number}: DIMENSION has {len(values)} values, expected 6.")
                else:
                    stats.dimension = tuple(values)  # type: ignore[assignment]
                continue
            if line.startswith("$$LAYERS/"):
                stats.declared_layers = int(float(line.split("/", 1)[1]))
                continue
            if line.startswith("$$LAYER/"):
                current_layer_index += 1
                layer_value = float(line.split("/", 1)[1])
                stats.layer_values.append(layer_value)
                current_z_mm = layer_value * (stats.units if stats.units is not None else 1.0)
                continue
            if not line.startswith("$$HATCHES/"):
                continue

            if current_z_mm is None:
                stats.warnings.append(f"Line {line_number}: HATCHES record appeared before any LAYER.")
                continue
            if selected_layers is not None and current_layer_index not in selected_layers:
                continue
            if max_layers is not None and nonempty_layer_count >= max_layers and current_layer_index not in stats.nonempty_layers:
                continue

            values = line.split("/", 1)[1].split(",")
            if len(values) < 2:
                stats.warnings.append(f"Line {line_number}: malformed HATCHES record.")
                continue

            stats.hatch_records += 1
            expected_segments = int(float(values[1]))
            coords = [float(item) for item in values[2:] if item.strip()]
            if len(coords) != expected_segments * 4:
                stats.warnings.append(
                    f"Line {line_number}: HATCHES says {expected_segments} segments, "
                    f"but has {len(coords)} coordinate values."
                )

            if current_layer_index not in stats.nonempty_layers:
                stats.nonempty_layers.add(current_layer_index)
                nonempty_layer_count += 1

            usable = len(coords) - (len(coords) % 4)
            for i in range(0, usable, 4):
                x1, y1, x2, y2 = [coord * (stats.units if stats.units is not None else 1.0) for coord in coords[i : i + 4]]
                if math.hypot(x2 - x1, y2 - y1) == 0:
                    stats.zero_length_segments += 1
                    continue
                segments.append(Segment(current_layer_index, current_z_mm, x1, y1, x2, y2, "hatch"))
                stats.segments += 1

    return segments, stats


def infer_rectangular_outlines(segments: list[Segment], cli_stats: CliStats) -> list[Segment]:
    """Infer one rectangular contour per layer from hatch extents.

    This is useful for hatch-only box files. It is not a substitute for true
    contour data on arbitrary curved or irregular parts.
    """
    outlines: list[Segment] = []
    by_layer: dict[int, list[Segment]] = {}
    for segment in segments:
        if segment.kind == "hatch":
            by_layer.setdefault(segment.layer_index, []).append(segment)

    for layer_index, layer_segments in sorted(by_layer.items()):
        xs = [value for segment in layer_segments for value in (segment.x1, segment.x2)]
        ys = [value for segment in layer_segments for value in (segment.y1, segment.y2)]
        z = layer_segments[0].z_mm
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        corners = [(min_x, min_y), (max_x, min_y), (max_x, max_y), (min_x, max_y)]
        for (x1, y1), (x2, y2) in zip(corners, corners[1:] + corners[:1]):
            outlines.append(Segment(layer_index, z, x1, y1, x2, y2, "outline"))

    cli_stats.inferred_outline_segments = len(outlines)
    return outlines


def choose_preview_segments(segments: list[Segment], per_layer_limit: int = 500) -> list[Segment]:
    if not segments:
        return []

    layer_ids = sorted({segment.layer_index for segment in segments})
    selected_layers = sorted({layer_ids[0], layer_ids[len(layer_ids) // 2], layer_ids[-1]})
    selected: list[Segment] = []
    counts = {layer_id: 0 for layer_id in selected_layers}
    for segment in segments:
        if segment.kind == "outline" and segment.layer_index in counts:
            selected.append(segment)
        elif segment.layer_index in counts and counts[segment.layer_index] < per_layer_limit:
            selected.append(segment)
            counts[segment.layer_index] += 1
    return selected


def iter_sampled_points(segment: Segment, point_spacing: float, scan_speed: float) -> Iterable[tuple[float, float, float, float]]:
    dx = segment.x2 - segment.x1
    dy = segment.y2 - segment.y1
    length = math.hypot(dx, dy)
    if length <= 0:
        return

    distance = 0.0
    while distance < length:
        step = min(point_spacing, length - distance)
        center_distance = distance + step / 2.0
        t = center_distance / length
        x = segment.x1 + dx * t
        y = segment.y1 + dy * t
        dwell = step / scan_speed
        yield x, y, segment.z_mm, dwell
        distance += step


def write_toolpath(
    output_path: Path,
    segments: list[Segment],
    point_spacing: float,
    scan_speed: float,
    power: float,
    flag4: int,
    flag5: int,
    dry_run: bool,
) -> OutputStats:
    out = OutputStats(preview_segments=choose_preview_segments(segments))

    handle = None if dry_run else output_path.open("w", encoding="ascii", newline="")
    try:
        for segment in segments:
            for x, y, z, dwell in iter_sampled_points(segment, point_spacing, scan_speed):
                out.add_point(x, y, z, dwell)
                if handle is not None:
                    handle.write(
                        f" {x:.8e}, {y:.8e}, {z:.8e},{flag4},{flag5},{dwell:.8e},{power:.8e}\n"
                    )
    finally:
        if handle is not None:
            handle.close()

    return out


def bbox_from_segments(segments: list[Segment]) -> tuple[float, float, float, float, float, float] | None:
    if not segments:
        return None
    xs = [value for segment in segments for value in (segment.x1, segment.x2)]
    ys = [value for segment in segments for value in (segment.y1, segment.y2)]
    zs = [segment.z_mm for segment in segments]
    return min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)


def validate(
    cli_stats: CliStats,
    output_stats: OutputStats,
    segments: list[Segment],
    tolerance_mm: float,
    check_full_dimension: bool,
) -> list[str]:
    warnings = list(cli_stats.warnings)

    if cli_stats.units is None:
        warnings.append("Missing $$UNITS; coordinates were treated as raw CLI units.")
    if not cli_stats.had_geometry_start:
        warnings.append("Missing $$GEOMETRYSTART marker.")
    if not cli_stats.had_geometry_end:
        warnings.append("Missing $$GEOMETRYEND marker.")
    if cli_stats.declared_layers is not None and cli_stats.declared_layers != len(cli_stats.layer_values):
        warnings.append(
            f"Declared layer count is {cli_stats.declared_layers}, but parsed {len(cli_stats.layer_values)} $$LAYER records."
        )
    if cli_stats.zero_length_segments:
        warnings.append(f"Skipped {cli_stats.zero_length_segments} zero-length hatch segment(s).")
    if not segments:
        warnings.append("No hatch segments were parsed.")
    if output_stats.rows == 0:
        warnings.append("No output rows were generated.")

    if check_full_dimension and cli_stats.dimension is not None and cli_stats.units is not None and segments:
        expected = tuple(value for value in cli_stats.dimension)
        actual = bbox_from_segments(segments)
        if actual is not None:
            labels = ("min_x", "min_y", "min_z", "max_x", "max_y", "max_z")
            for label, got, want in zip(labels, actual, expected):
                if abs(got - want) > tolerance_mm:
                    warnings.append(
                        f"Geometry {label} {got:.6f} mm differs from CLI DIMENSION {want:.6f} mm by more than {tolerance_mm} mm."
                    )

    return warnings


def write_report(
    report_path: Path,
    cli_path: Path,
    output_path: Path,
    cli_stats: CliStats,
    output_stats: OutputStats,
    warnings: list[str],
    args: argparse.Namespace,
    dry_run: bool,
) -> None:
    report = {
        "input_cli": str(cli_path),
        "output_toolpath": None if dry_run else str(output_path),
        "dry_run": dry_run,
        "settings": {
            "point_spacing_mm": args.point_spacing,
            "scan_speed_mm_s": args.scan_speed,
            "power": args.power,
            "flag4": args.flag4,
            "flag5": args.flag5,
            "max_layers": args.max_layers,
            "layers": args.layers,
            "add_outline": args.add_outline,
        },
        "cli": {
            "units_mm": cli_stats.units,
            "dimension_mm": cli_stats.dimension,
            "declared_layers": cli_stats.declared_layers,
            "parsed_layers": len(cli_stats.layer_values),
            "nonempty_layers": len(cli_stats.nonempty_layers),
            "hatch_records": cli_stats.hatch_records,
            "contour_records": cli_stats.contour_records,
            "segments": cli_stats.segments,
            "inferred_outline_segments": cli_stats.inferred_outline_segments,
            "zero_length_segments": cli_stats.zero_length_segments,
        },
        "toolpath": {
            "rows": output_stats.rows,
            "bbox_mm": None
            if output_stats.rows == 0
            else [output_stats.min_x, output_stats.min_y, output_stats.min_z, output_stats.max_x, output_stats.max_y, output_stats.max_z],
            "total_dwell_seconds": output_stats.total_dwell_s,
        },
        "warnings": warnings,
    }
    report_path.write_text(json.dumps(report, indent=2), encoding="ascii")


def write_svg(svg_path: Path, segments: list[Segment]) -> None:
    preview_segments = choose_preview_segments(segments)
    if not preview_segments:
        svg_path.write_text("<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"900\" height=\"900\"></svg>\n", encoding="ascii")
        return

    min_x, min_y, _min_z, max_x, max_y, _max_z = bbox_from_segments(preview_segments) or (0, 0, 0, 1, 1, 1)
    width = max(max_x - min_x, 1e-9)
    height = max(max_y - min_y, 1e-9)
    pad = 30.0
    canvas = 900.0
    scale = min((canvas - 2 * pad) / width, (canvas - 2 * pad) / height)
    colors = ["#1f77b4", "#d62728", "#2ca02c"]
    layer_ids = sorted({segment.layer_index for segment in preview_segments})
    color_by_layer = {layer_id: colors[i % len(colors)] for i, layer_id in enumerate(layer_ids)}

    def tx(x: float) -> float:
        return pad + (x - min_x) * scale

    def ty(y: float) -> float:
        return canvas - pad - (y - min_y) * scale

    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="900" height="900" viewBox="0 0 900 900">',
        '<rect width="100%" height="100%" fill="white"/>',
        f'<text x="30" y="28" font-family="Arial" font-size="16">Preview: first/middle/last nonempty layers, {len(preview_segments)} hatch segments</text>',
    ]
    for segment in preview_segments:
        stroke = "#111111" if segment.kind == "outline" else color_by_layer[segment.layer_index]
        stroke_width = "2.2" if segment.kind == "outline" else "0.65"
        stroke_opacity = "0.95" if segment.kind == "outline" else "0.55"
        lines.append(
            f'<line x1="{tx(segment.x1):.3f}" y1="{ty(segment.y1):.3f}" '
            f'x2="{tx(segment.x2):.3f}" y2="{ty(segment.y2):.3f}" '
            f'stroke="{stroke}" stroke-width="{stroke_width}" stroke-opacity="{stroke_opacity}"/>'
        )
    legend_y = 54
    for layer_id in layer_ids:
        z_values = [segment.z_mm for segment in preview_segments if segment.layer_index == layer_id]
        lines.append(
            f'<text x="30" y="{legend_y}" font-family="Arial" font-size="13" fill="{color_by_layer[layer_id]}">'
            f'layer {layer_id}, z={z_values[0]:.4f} mm</text>'
        )
        legend_y += 18
    lines.append("</svg>")
    svg_path.write_text("\n".join(lines) + "\n", encoding="ascii")


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert ASCII CLI hatches to a 7-column sampled toolpath CSV.")
    parser.add_argument("cli_file", type=Path, help="Input .cli file")
    parser.add_argument("output_toolpath", type=Path, help="Output toolpath .txt/.csv path")
    parser.add_argument("--point-spacing", type=float, default=0.009, help="Point spacing in mm; example uses 0.009")
    parser.add_argument("--scan-speed", type=float, default=900.0, help="Scan speed in mm/s; dwell = distance / speed")
    parser.add_argument("--power", type=float, default=275.0, help="Power column value; example uses 275")
    parser.add_argument("--flag4", type=int, default=1, help="Fourth output column; example uses 1")
    parser.add_argument("--flag5", type=int, default=1, help="Fifth output column; example uses 1")
    parser.add_argument("--max-layers", type=int, default=None, help="Optional limit for testing only the first N nonempty layers")
    parser.add_argument("--layers", type=str, default=None, help="Comma-separated 0-based layer indexes to convert, e.g. 1,50,100")
    parser.add_argument(
        "--add-outline",
        action="store_true",
        help="Infer a rectangular outline from hatch extents for hatch-only box files",
    )
    parser.add_argument("--dry-run", action="store_true", help="Parse and validate without writing the toolpath CSV")
    parser.add_argument("--report", type=Path, default=None, help="Validation report JSON path")
    parser.add_argument("--preview-svg", type=Path, default=None, help="Visual preview SVG path")
    parser.add_argument("--bbox-tolerance", type=float, default=0.05, help="Allowed bbox difference from CLI DIMENSION in mm")
    args = parser.parse_args()

    if args.point_spacing <= 0:
        parser.error("--point-spacing must be positive")
    if args.scan_speed <= 0:
        parser.error("--scan-speed must be positive")
    if args.max_layers is not None and args.layers is not None:
        parser.error("Use either --max-layers or --layers, not both")

    cli_path = args.cli_file.expanduser().resolve()
    output_path = args.output_toolpath.expanduser().resolve()
    report_path = (args.report or output_path.with_suffix(output_path.suffix + ".report.json")).expanduser().resolve()
    svg_path = (args.preview_svg or output_path.with_suffix(output_path.suffix + ".preview.svg")).expanduser().resolve()

    selected_layers = parse_layer_selection(args.layers)
    segments, cli_stats = parse_cli_segments(cli_path, args.max_layers, selected_layers)
    if args.add_outline:
        segments.extend(infer_rectangular_outlines(segments, cli_stats))

    output_stats = write_toolpath(
        output_path=output_path,
        segments=segments,
        point_spacing=args.point_spacing,
        scan_speed=args.scan_speed,
        power=args.power,
        flag4=args.flag4,
        flag5=args.flag5,
        dry_run=args.dry_run,
    )
    warnings = validate(
        cli_stats=cli_stats,
        output_stats=output_stats,
        segments=segments,
        tolerance_mm=args.bbox_tolerance,
        check_full_dimension=args.max_layers is None and selected_layers is None,
    )

    write_report(report_path, cli_path, output_path, cli_stats, output_stats, warnings, args, args.dry_run)
    write_svg(svg_path, segments)

    print(f"CLI layers parsed: {len(cli_stats.layer_values)} ({len(cli_stats.nonempty_layers)} nonempty)")
    print(f"Hatch segments parsed: {cli_stats.segments}")
    print(f"Toolpath rows {'estimated' if args.dry_run else 'written'}: {output_stats.rows}")
    print(f"Report: {report_path}")
    print(f"Preview SVG: {svg_path}")
    if warnings:
        print("Warnings:")
        for warning in warnings:
            print(f"  - {warning}")
        return 2
    print("Checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
