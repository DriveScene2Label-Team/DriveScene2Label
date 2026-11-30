"""Render time, GPU memory and box-agreement SVGs from single-frame experiment records."""
import argparse
import json
import math
import statistics
import textwrap
from collections import defaultdict
from pathlib import Path
import xml.etree.ElementTree as ET


def number(row, key):
    value = row.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"Invalid {key}: {value!r}")
    return value


def fmt(value):
    return "N/A" if value is None else f"{value:.5g}"


def text(node, x, y, value, size=14, color="#243b53", bold=False):
    ET.SubElement(node, "text", x=str(x), y=str(y), fill=color,
                  attrib={"font-size": str(size), "font-weight": "bold" if bold else "normal"}).text = str(value)


def bar(node, x, y, width, color):
    ET.SubElement(node, "rect", x=str(x), y=str(y), width=str(width), height="6", fill=color)


def chart(title, subtitle, height):
    node = ET.Element("svg", xmlns="http://www.w3.org/2000/svg", width="1180", height=str(height),
                      viewBox=f"0 0 1180 {height}", role="img", attrib={"font-family": "Arial, sans-serif"})
    ET.SubElement(node, "title").text = title
    ET.SubElement(node, "desc").text = subtitle
    ET.SubElement(node, "rect", width="1180", height=str(height), fill="white")
    text(node, 24, 40, title, 24, bold=True)
    text(node, 24, 69, subtitle)
    return node


def series_chart(title, subtitle, data):
    # Each case has one or more metrics with the same unit and scale.
    longest = max((metric[1] for _, metrics in data for metric in metrics if metric[1] is not None), default=0)
    rows = [(textwrap.wrap(name, 24), metrics) for name, metrics in data]
    heights = [max(20 * len(name), 25 * len(metrics)) + 22 for name, metrics in rows]
    node = chart(title, subtitle, 109 + sum(heights))
    y = 108
    for (lines, metrics), height in zip(rows, heights):
        for i, line in enumerate(lines):
            text(node, 24, y+18*i, line, bold=True)
        for i, (series, value, description, color) in enumerate(metrics):
            yy = y + 25*i
            text(node, 262, yy, series, color=color)
            if value is not None:
                bar(node, 445, yy-8, 395, "#eff2f5")
                if longest:
                    bar(node, 445, yy-8, 395*value/longest, color)
            text(node, 855, yy, description)
        y += height
    return node


def render(groups, quality):
    times, memory = [], []
    for name, rows in groups.items():
        ok = [row for row in rows if not row.get("error") and row.get("status") not in ("error", "failed")]
        def values(key):
            return [v for row in ok if (v := number(row,key)) is not None]
        ts = values("seconds")
        med = statistics.median(ts) if ts else None
        timing = f"{fmt(med)} s" if ts else "N/A"
        if ts:
            timing += f"  [{fmt(min(ts))}, {fmt(max(ts))}]"
        times.append((name, [("Median", med, f"{timing}  (n={len(ts)}/{len(rows)})", "#226da1")]))
        metrics = []
        for key, series, color in (("peak_allocated_mib","Allocator allocated","#226da1"),
                                   ("peak_reserved_mib","Allocator reserved","#16826a"),
                                   ("device_peak_used_mib","Device sampled peak","#b25b20")):
            sample = values(key)
            maximum = max(sample, default=None)
            metrics.append((series, maximum, f"{fmt(maximum)} MiB  (n={len(sample)}/{len(rows)})", color))
        memory.append((name, metrics))
    time_chart = series_chart("Single-frame elapsed time (seconds)",
                              "Bars show the median. Brackets show the fastest and slowest measured run.", times)
    memory_chart = series_chart("Peak GPU memory (MiB)",
                                "Maximum across repeats. Allocator metrics refer to this process. Optional device telemetry includes other processes.", memory)
    cases = list(dict.fromkeys([*groups, *quality]))
    heights = [max(36, 18*len(textwrap.wrap(name, 24))+12) for name in cases]
    qual = chart("Box agreement with the reference",
                 "Match counts, minimum intersection-over-union and maximum score difference. N/A = no supplied measurement.", 144+sum(heights))
    columns = [(265, "matched", "Matched"), (410, "missing", "Missing"), (540, "extra", "Extra"),
               (670, "min_iou", "Minimum IoU"), (880, "max_score_delta", "Maximum score delta")]
    for x, key, heading in columns:
        text(qual, x, 104, heading, bold=True)
    y = 132
    for name, height in zip(cases, heights):
        for i, line in enumerate(textwrap.wrap(name, 24)):
            text(qual, 24, y+18*i, line, bold=True)
        for x, key, _ in columns:
            value = number(quality.get(name, {}), key)
            text(qual, x, y, fmt(value))
            if key == 'min_iou' and value is not None:
                if value > 1:
                    raise ValueError(f"Invalid IoU for {name}: {value}")
                bar(qual, x, y+4, 95, "#eff2f5")
                bar(qual, x, y+4, 95*value, "#16826a")
        y += height
    return {"time.svg": time_chart, "gpu-memory.svg": memory_chart, "quality.svg": qual}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path)
    parser.add_argument("--quality", type=Path, help="Optional JSON keyed by case; defaults to sibling quality.json")
    parser.add_argument("--out", type=Path, help="Defaults to plots/ alongside the runs")
    args = parser.parse_args()
    try:
        groups = defaultdict(list)
        for line in args.runs.read_text(encoding="utf-8-sig").splitlines():
            if line.strip():
                row = json.loads(line)
                if not isinstance(row, dict) or not isinstance(row.get("case"), str) or not row["case"].strip():
                    raise ValueError("Each measurement needs a case name")
                groups[row["case"]].append(row)
        if not groups:
            raise ValueError("No measurement rows")
        path = args.quality or args.runs.with_name("quality.json")
        quality = json.loads(path.read_text(encoding="utf-8-sig")) if args.quality or path.exists() else {}
        if not isinstance(quality,dict) or not all(isinstance(row,dict) for row in quality.values()):
            raise ValueError("Expected a case-to-metrics quality mapping")
        graphs = render(groups,quality)
        out = args.out or args.runs.parent / "plots"
        out.mkdir(parents=True,exist_ok=True)
        for filename, node in graphs.items():
            ET.ElementTree(node).write(out/filename,encoding="utf-8",xml_declaration=True)
    except (ValueError,OSError) as exc:
        parser.exit(2,f"plot_results: {exc}\n")


if __name__ == "__main__":
    main()