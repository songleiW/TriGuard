#!/usr/bin/env python3
"""Export the parallel-scan ablation results as a booktabs table."""
import argparse
import csv
import math
from pathlib import Path

VARIANTS = ("full", "recompute", "reuse")
METRICS = (("runtime_ms", ".1f"), ("sent_mb_per_server", ".2f"),
           ("rounds", "g"), ("tuple_mib_per_server", ".2f"))


def table(rows):
    data = {}
    domains, samples = set(), set()
    for row in rows:
        if row["scan"] != "parallel":
            continue
        k, e, b = (int(row[key]) for key in ("K", "E", "B"))
        domains.add(k)
        samples.add(int(row["n"]))
        variant = row["variant"]
        if variant not in VARIANTS or variant in data.setdefault(e, {}):
            raise ValueError(f"unexpected or duplicate variant at E={e}")
        if b != (k if variant == "full" else min(k, e)):
            raise ValueError(f"incorrect width at E={e}")
        data[e][variant] = row
    if len(domains) != 1 or len(samples) != 1 or min(samples) < 1:
        raise ValueError("expected one domain and the same positive sample count in each group")
    k, n = domains.pop(), samples.pop()
    lines = [
        r"\begin{table*}[t]",
        rf"\caption{{Per-snapshot costs of \emph{{Full}} (F), \emph{{Recompute}} (C), and \emph{{Reuse}} (U) at $K={k}$. Values are medians over $n={n}$ runs per configuration. The width $B$ applies to C and U. Data sent and peak tuple-buffer memory are per server.}}",
        r"\label{tab:tg-encoding-ablation}",
        r"\centering\small",
        r"\setlength{\tabcolsep}{2pt}",
        r"\renewcommand{\arraystretch}{1.10}",
        r"\begin{tabular*}{\textwidth}{@{\extracolsep{\fill}}rr*{12}{r}@{}}",
        r"\toprule",
        r"& & \multicolumn{3}{c}{Runtime (ms)} & \multicolumn{3}{c}{Data sent (MB)} & \multicolumn{3}{c}{Rounds} & \multicolumn{3}{c}{Peak buffers (MiB)}\\",
        r"\cmidrule(lr){3-5}\cmidrule(lr){6-8}\cmidrule(lr){9-11}\cmidrule(lr){12-14}",
        r"$E$ & $B$ & F & C & U & F & C & U & F & C & U & F & C & U\\",
        r"\midrule",
    ]
    previous = None
    for e, group in sorted(data.items()):
        if set(group) != set(VARIANTS):
            raise ValueError(f"missing parallel variant at E={e}")
        if previous is not None and previous < k <= e:
            lines.append(r"\midrule")
        cells = [str(e), str(min(k, e))]
        for metric, spec in METRICS:
            for variant in VARIANTS:
                value = float(group[variant][metric])
                if not math.isfinite(value) or value < 0:
                    raise ValueError(f"invalid {metric} at E={e}")
                cells.append(format(value, spec))
        lines.append(" & ".join(cells) + r"\\")
        previous = e
    lines += [r"\bottomrule", r"\end{tabular*}", r"\end{table*}"]
    return "\n%\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="directory containing ablation.csv")
    args = parser.parse_args()
    try:
        with (args.out / "ablation.csv").open(newline="") as file:
            source = table(csv.DictReader(file))
        path = args.out / "ablation.tex"
        path.write_text(source)
        print(path)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
