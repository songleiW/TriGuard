#!/usr/bin/env python3
"""Export the saved CSV summaries as standalone PGFPlots figures."""
import argparse
import csv
import math
import re
import subprocess
import tempfile
from pathlib import Path

COLORS = ("287CAE", "56B4A2", "E5BA55", "9D81B7")
METHODS = {"mp-spdz": "MP-SPDZ", "triguard": "TriGuard", "sectric": "Sectric"}
TITLES = {"askubuntu": "Ask Ubuntu", "dblp": "DBLP", "mathoverflow": "MathOverflow",
          "dblp-as-listed": "DBLP (row clock)", "dblp-bidirectional": "DBLP (bidirectional row clock)",
          "reddit": "Reddit", "smoke": "Smoke test", "ablation": "Label scan"}
STAGES = ("secPrep", "secAgg", "secCopy", "secCount")


def read(folder, name):
    with (folder / name).open(newline="") as f:
        return list(csv.DictReader(f))


def number(value):
    x = float(value)
    if not math.isfinite(x):
        raise ValueError("nonfinite plot value")
    return f"{x:.10g}"


def render(folder, stem, panels, labels, ylabel, tex_only, stacked=False, scan=False):
    columns = min(2, len(panels))
    legend = ",".join(labels)
    lines = [r"\documentclass[tikz,border=3pt]{standalone}",
             r"\usepackage{pgfplots}", r"\pgfplotsset{compat=1.17}",
             r"\begin{document}", r"\begin{tikzpicture}"]
    lines += [rf"\definecolor{{series{i}}}{{HTML}}{{{color}}}" for i, color in enumerate(COLORS)]
    use_log = not (scan or stacked) and all(
        x is not None and x > 0 for table in panels.values() for row in table.values() for x in row)
    for pos, (name, table) in enumerate(panels.items()):
        if not re.fullmatch(r"[a-zA-Z0-9-]+", name):
            raise ValueError("unexpected dataset identifier")
        title = TITLES.get(name, name.replace("-", " "))
        xs = sorted(table)
        units = 10000 if all(w % 10000 == 0 for w in xs) else 1
        xlabel = "Active edges $E$" if scan else (r"Window size $W$ ($\times 10^4$)" if units > 1 else r"Window size $W$")
        ticks = ",".join(str(w // units) for w in xs)
        indices = ",".join(map(str, range(len(xs))))
        width = 9.0 if columns == 1 else 6.0
        shiftx = (width + 2.5) * (pos % columns)
        shifty = -6.5 * (pos // columns)
        bars = "ybar stacked" if stacked else "ybar=0.7pt"
        n = len(labels)
        points = [x for values in table.values() for x in values if x is not None]
        bar_width = min(20, 17 * width / (len(xs) * (1 if stacked else n)))
        lines += [r"\begin{axis}[", rf"at={{({shiftx}cm,{shifty}cm)}},anchor=south west,",
                  rf"scale only axis,width={width}cm,height=4.4cm,{bars},bar width={bar_width:.2f}pt,",
                  rf"title={{\bfseries {title}}},xlabel={{{xlabel}}},ylabel={{{ylabel}}},",
                  r"area legend,axis x line*=bottom,axis y line*=left,ymajorgrids,grid style={black!12},",
                  r"tick label style={font=\small},label style={font=\small},",
                  rf"xmin=-0.5,xmax={len(xs)-0.5},xtick={{{indices}}},xticklabels={{{ticks}}},"]
        if pos == 0:
            center = 0.5 + (columns - 1) * (width + 2.5) / (2 * width)
            lines.append(rf"legend columns={n},legend style={{at={{({center},1.18)}},anchor=south,draw=none,font=\small}},")
        if scan:
            lines.append("extra y ticks={0},extra y tick style={grid=major,grid style={black!70}},")
        elif use_log:
            lines.append(rf"ymode=log,log origin=infty,ymin={number(min(points)*0.6)},ymax={number(max(points)*1.6)},")
        else:
            lines.append("ymin=0," if max(points) else "ymin=0,ymax=1,")
        lines.append("]")
        for col in range(n):
            pairs = " ".join(f"({i},{number(table[w][col])})" for i, w in enumerate(xs)
                             if table[w][col] is not None)
            lines.append(rf"\addplot+[fill=series{col},draw=black!75] coordinates {{{pairs}}};")
        if pos == 0:
            lines.append(r"\legend{" + legend + "}")
        lines.append(r"\end{axis}")
    lines += [r"\end{tikzpicture}", r"\end{document}"]
    source = folder / (stem + ".tex")
    source.write_text("\n".join(lines) + "\n")
    if not tex_only:
        with tempfile.TemporaryDirectory() as tmp:
            cmd = ["pdflatex", "-no-shell-escape", "-halt-on-error", "-interaction=nonstopmode",
                   "-output-directory", tmp, str(source.resolve())]
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            if proc.returncode:
                raise ValueError(proc.stdout[-1300:])
            (folder / (stem + ".pdf")).write_bytes((Path(tmp) / (stem + ".pdf")).read_bytes())
    print(stem)


def comparison(folder, tex_only):
    summary = read(folder, "summary.csv")
    stages = read(folder, "breakdown.csv")
    order = {"mathoverflow": 0, "reddit": 1, "askubuntu": 2}
    names = sorted({r["dataset"] for r in summary}, key=lambda x: (order.get(x, 3), x))
    for metric, unit, ylabel, stem in [("runtime_s", 1, "Runtime (s)", "runtime"),
                                      ("server_bytes", 1e9, "Communication (GB)", "communication")]:
        allowed = [m for m in METHODS if m != "sectric" or metric == "runtime_s"]
        methods = [m for m in allowed if any(r["method"] == m and r[metric] for r in summary)]
        panels = {}
        totals = {}
        for name in names:
            xs = sorted({int(r["W"]) for r in summary if r["dataset"] == name})
            rows = {(int(r["W"]), r["method"]): r for r in summary if r["dataset"] == name}
            data = {(int(r["W"]), r["stage"]): r for r in stages if r["dataset"] == name}
            panels[name] = {}
            totals[name] = {}
            for w in xs:
                values = [rows[w, m][metric] for m in methods]
                panels[name][w] = [float(x)/unit if x else None for x in values]
                totals[name][w] = [float(data[w, stage][metric])/unit for stage in STAGES]
        render(folder, stem, panels, [METHODS[m] for m in methods], ylabel, tex_only)
        render(folder, "breakdown-" + stem, totals, STAGES, ylabel, tex_only, stacked=True)


def scan_plot(folder, tex_only):
    rows = read(folder, "ablation.csv")
    table = {}
    for row in rows:
        if row["variant"] != "reuse":
            continue
        size = int(row["E"])
        values = table.setdefault(size, [None, None])
        values[int(row["scan"] == "parallel")] = float(row["runtime_saved_pct"])
    if set(table) == {32, 64, 128, 192, 251, 252, 255, 256, 512}:
        table = {k: v for k, v in table.items() if k not in (251, 252)}
    render(folder, "scan", {rows[0]["dataset"]: table}, ["Sequential scan", "Parallel scan"],
           r"Runtime savings (\%)", tex_only, scan=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="directory containing the CSV summaries")
    parser.add_argument("--tex-only", action="store_true", help="skip pdflatex")
    args = parser.parse_args()
    try:
        if (args.out / "ablation.csv").is_file():
            scan_plot(args.out, args.tex_only)
        else:
            comparison(args.out, args.tex_only)
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
