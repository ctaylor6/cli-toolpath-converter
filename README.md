# CLI to Toolpath Converter

Small Python utility for converting ASCII CLI hatch geometry into a simple
7-column sampled toolpath CSV/TXT format.

The output columns match the provided example:

```text
x_mm, y_mm, z_mm, 1, 1, dwell_seconds, power
```

By default, the converter samples scan lines every `0.009 mm`, uses
`dwell_seconds = distance / 900`, and writes `275` in the power column.

## Requirements

Python 3.10 or newer. No external Python packages are required.

## Basic Usage

From this project folder:

```bash
./cli_to_toolpath.py "/path/to/input.cli" output_toolpath.csv
```

For the current box file:

```bash
./cli_to_toolpath.py "/Users/cartertaylor/Documents/LPBF_Parts/Box (filling).cli" box_toolpath_with_outline.csv --add-outline
```

The script also writes:

```text
output_toolpath.csv.report.json
output_toolpath.csv.preview.svg
```

The report contains validation statistics. The SVG is a visual preview.

## Testing One Layer

Convert the first nonempty layer only:

```bash
./cli_to_toolpath.py "/Users/cartertaylor/Documents/LPBF_Parts/Box (filling).cli" layer1.csv --max-layers 1 --add-outline
```

Convert specific 0-based CLI layer indexes:

```bash
./cli_to_toolpath.py "/Users/cartertaylor/Documents/LPBF_Parts/Box (filling).cli" check_layers.csv --layers 1,50,100 --add-outline
```

Note: this CLI has an empty `$$LAYER/0.0`, so the first hatch-filled layer is
layer index `1`.

## Dry Run

Estimate row count and write only the report/preview:

```bash
./cli_to_toolpath.py "/Users/cartertaylor/Documents/LPBF_Parts/Box (filling).cli" box_toolpath.csv --dry-run --add-outline
```

## Outline Mode

The provided file is hatch-only. It does not contain true contour records such
as `$$POLYLINE`.

Use:

```bash
--add-outline
```

to infer a rectangular outline from each layer's hatch extents. This is useful
for a simple box, but it is not valid for arbitrary curved or complex parts.

## Generated Files

Generated toolpaths can be very large. They are ignored by Git by default.

