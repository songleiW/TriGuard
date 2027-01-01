#!/usr/bin/env python3
"""Run TriGuard on fixed snapshots and summarize measured per-query counters."""
import argparse
import csv
import hashlib
import json
import math
import platform
import random
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parents[1]
STAGES = ("secPrep", "secAgg", "secCopy", "secCount")
SIZES = (32, 64, 128, 192, 251, 252, 255, 256, 512)
VARIANTS = (("full", "parallel"), ("recompute", "parallel"),
            ("reuse", "parallel"), ("reuse", "sequential"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def oracle(edges):
    out, incoming = defaultdict(set), defaultdict(set)
    for u, v in edges:
        if u == v or v in out[u]:
            raise ValueError("each snapshot must contain unique loop-free directed edges")
        out[u].add(v)
        incoming[v].add(u)
    cycle = sum(len(incoming[u] & out[v]) for u, v in edges)
    flow = sum(len(out[u] & incoming[v]) for u, v in edges)
    return cycle // 3, flow


def stream(k, size, seed):
    prefix = [(0, 1), (1, 2), (2, 0), (0, 2)]
    pool = [(u, v) for u in range(k) for v in range(k) if u != v and (u, v) not in prefix]
    return prefix + random.Random(seed).sample(pool, size - len(prefix))


def case(dataset, k, t, w, source, edges, index=0):
    cycle, flow = oracle(edges)
    return dict(dataset=dataset, K=k, t=t, W=w, stream=index, E=len(edges),
                source_sha256=sha(source), reference_cycle=cycle, reference_flow=flow)


def inputs(args):
    if args.mode != "compare":
        k, sizes = (8, (4, 7, 8, 12)) if args.mode == "smoke" else (256, SIZES)
        folder = args.out / "streams"
        folder.mkdir(exist_ok=True)
        for i in range(args.streams):
            path = folder / f"{i:03}.tsv"
            edges = stream(k, max(sizes), args.seed + i)
            data = "".join(f"{u}\t{v}\t{j}\n" for j, (u, v) in enumerate(edges, 1))
            if path.exists() and path.read_text() != data:
                raise ValueError(f"stream changed: {path}")
            path.write_text(data)
            yield path, [case(args.mode, k, e, e, path, edges[:e], i) for e in sizes]
        return
    seen = set()
    for folder in args.data:
        meta = json.loads((folder / "manifest.json").read_text())
        name = meta["dataset"]
        if meta.get("dblp_proxy"):
            name += "-" + meta["dblp_proxy"]
        if name in seen:
            raise ValueError(f"duplicate dataset {name}")
        seen.add(name)
        for w in sorted(meta["windows"]):
            path = folder / "snapshots" / f"{w}.tsv"
            info = meta["snapshots"][str(w)]
            if sha(path) != info["sha256"]:
                raise ValueError(f"snapshot changed: {path}")
            edges = []
            for line in path.read_text().splitlines():
                u, v, t = map(int, line.split())
                if not (meta["t"] - w < t <= meta["t"] and 0 <= min(u, v) <= max(u, v) < meta["K"]):
                    raise ValueError(f"invalid endpoint or time in {path}")
                edges.append((u, v))
            if len(edges) != info["E"]:
                raise ValueError(f"unexpected edge count in {path}")
            yield path, [case(name, meta["K"], meta["t"], w, path, edges)]


def triguard(binary, path, cases, variant, scan):
    cmd = [str(binary.resolve()), "--input", str(path), "--vertices", str(cases[0]["K"]),
           "--variant", variant, "--scan", scan]
    for c in cases:
        cmd.extend(["--query", f"{c['t']}:{c['W']}"])
    lines = subprocess.check_output(cmd, text=True).splitlines()
    if len(lines) != len(cases):
        raise ValueError(f"expected {len(cases)} query results, received {len(lines)}")
    for c, line in zip(cases, lines):
        row = json.loads(line)
        width = c["K"] if variant == "full" else min(c["K"], c["E"])
        if (row["t"], row["W"], row["K"], row["B"], row["variant"], row["scan"]) != (
                c["t"], c["W"], c["K"], width, variant, scan):
            raise ValueError(f"unexpected query configuration: {line}")
        row["method"] = "triguard"
        yield row


def baseline(method, root, path, k):
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.json"
        cmd = [sys.executable, str(ROOT / "baselines/run.py"), "--method", method,
               "--root", str(root), "--snapshot", str(path), "--output", str(report),
               "--vertices", str(k)]
        subprocess.run(cmd, check=True)
        row = json.loads(report.read_text())
    if row["method"] != method:
        raise ValueError("unexpected baseline method")
    yield row


def validate(c, row):
    if row.get("snapshot_sha256", c["source_sha256"]) != c["source_sha256"]:
        raise ValueError("baseline received a different snapshot")
    if row["E"] != c["E"]:
        raise ValueError("method received a different number of active edges")
    if row["method"] != "sectric" and (row["cycle"], row["flow"]) != (c["reference_cycle"], c["reference_flow"]):
        raise ValueError(f"direct enumeration disagrees with {row['method']} on {c}")
    for metric in ("runtime_s", "server_bytes"):
        value = row[metric]
        if value is None and metric == "server_bytes" and row["method"] != "triguard":
            continue
        if value < 0 or not math.isfinite(value):
            raise ValueError(f"invalid {metric}")
    if row["method"] == "triguard":
        for metric in ("runtime_s", "server_bytes", "rounds"):
            parts = [row["stages"][stage][metric] for stage in STAGES]
            tol = 5e-6 if metric == "runtime_s" else 0
            if min(parts) < 0 or not math.isclose(sum(parts), row[metric], abs_tol=tol, rel_tol=0):
                raise ValueError(f"stage totals disagree for {metric}")


def records(folder):
    with (folder / "raw.jsonl").open() as log:
        for line in log:
            row = json.loads(line)
            validate(row, row)
            yield row


def run(args):
    if args.out.exists() and any(args.out.iterdir()) and not args.resume:
        raise ValueError("use a new output directory or --resume")
    args.out.mkdir(parents=True, exist_ok=True)
    external = {m: root for m, root in (("mp-spdz", args.mp_spdz), ("sectric", args.sectric)) if root}
    variants = VARIANTS if args.mode != "compare" else (("reuse", "parallel"),)
    methods = [("triguard", v, s) for v, s in variants] + [(m, "", "") for m in external]
    snapshots = sum(len(json.loads((p / "manifest.json").read_text())["windows"]) for p in args.data)
    if args.mode != "compare":
        snapshots = args.streams * (4 if args.mode == "smoke" else len(SIZES))
    binaries = {"mp-spdz": "replicated-ring-party.x", "sectric": "bin/gcf_psi"}
    settings = dict(total_trials=snapshots * len(methods) * args.repeats, mode=args.mode, seed=args.seed,
                    streams=args.streams, repeats=args.repeats,
                    dependencies={m: sha(path / binaries[m]) for m, path in external.items()},
                    binary_sha256=sha(args.binary), methods=["triguard", *external],
                    python=platform.python_version(), system=platform.system(), cpu=platform.machine(),
                    manifests=[sha(d / "manifest.json") for d in args.data])
    config = args.out / "run.json"
    if args.resume:
        if json.loads(config.read_text()) != settings:
            raise ValueError("settings or binary changed, choose a new --out")
    else:
        config.write_text(json.dumps(settings, indent=2) + "\n")
    jobs = list(inputs(args))
    log = args.out / "raw.jsonl"
    done = {r["trial"] for r in records(args.out)} if log.exists() else set()
    with log.open("a") as f:
        for repeat in range(args.repeats):
            for method, variant, scan in methods:
                for path, batch in jobs:
                    trials = [f"{c['dataset']}/{c['stream']}/{c['W']}/{method}/{variant}/{scan}/{repeat}" for c in batch]
                    if all(key in done for key in trials):
                        continue
                    print("Running", trials[0], flush=True)
                    if method == "triguard":
                        results = triguard(args.binary, path, batch, variant, scan)
                    else:
                        results = baseline(method, external[method], path, batch[0]["K"])
                    for c, trial, row in zip(batch, trials, results):
                        validate(c, row)
                        if trial not in done:
                            result = dict(row, **c, trial=trial, repeat=repeat, variant=variant, scan=scan)
                            f.write(json.dumps(result, allow_nan=False) + "\n")
                            f.flush()
                            done.add(trial)


def write_csv(folder, name, rows):
    if rows:
        with (folder / name).open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


def savings(current, base):
    return 100 * (1 - current / base) if current is not None and base else None


def dataset_rows(comparison):
    for name in sorted({row["dataset"] for row in comparison}):
        rows = [row for row in comparison if row["dataset"] == name]
        largest = max(rows, key=lambda r: r["W"])
        rates = [r["traffic_saved_pct"] for r in rows]
        yield dict(dataset=name, windows=len(rows), largest_W=largest["W"],
                   largest_window_speedup=largest["speedup"],
                   largest_window_sectric_overhead_pct=largest["sectric_overhead_pct"],
                   mean_traffic_saved_pct=mean(rates) if None not in rates else None)


def summarize(folder):
    config = json.loads((folder / "run.json").read_text())
    keys = ("dataset", "K", "t", "W", "E", "method", "variant", "scan")
    groups = defaultdict(list)
    seen = set()
    for row in records(folder):
        if row["trial"] in seen:
            raise ValueError(f"duplicate trial {row['trial']}")
        seen.add(row["trial"])
        groups[tuple(row[k] for k in keys)].append(row)
    expected = (config["streams"] or 1) * config["repeats"]
    required = config["total_trials"]
    if not groups or len(seen) != required or any(len(rows) != expected for rows in groups.values()):
        raise ValueError(f"incomplete trial log ({len(seen)}/{required}), rerun the original command with --resume")
    summary, breakdown, comparison, ablation = [], [], [], []
    windows = defaultdict(dict)
    for key, rows in sorted(groups.items()):
        ident = dict(zip(keys, key))
        times = median(r["runtime_s"] for r in rows)
        sent = [r["server_bytes"] for r in rows]
        total = median(sent) if None not in sent else None
        tg = ident["method"] == "triguard"
        item = dict(ident, n=len(rows), runtime_s=times, server_bytes=total,
                    B=rows[0]["B"] if tg else None, rounds=median(r["rounds"] for r in rows) if tg else None,
                    tuple_bytes=median(r["tuple_bytes"] for r in rows) if tg else None)
        for name in ("uploaded_edges", "upload_bytes"):
            item[name] = median(r[name] for r in rows) if tg else None
        for name in ("reshares", "sorts"):
            item[name] = median(sum(r["stages"][s][name] for s in STAGES) for r in rows) if tg else None
        summary.append(item)
        windows[key[:5]][key[5:]] = item
        if tg:
            stages = [dict(ident, stage=s) for s in STAGES]
            for metric in ("runtime_s", "server_bytes", "rounds", "reshares", "sorts"):
                prev = 0
                for j, stage in enumerate(stages, 1):
                    end = median(sum(r["stages"][s][metric] for s in STAGES[:j]) for r in rows)
                    if j == len(stages):
                        end = item[metric]
                    stage[metric], stage["cumulative_" + metric] = end - prev, end
                    prev = end
            breakdown.extend(stages)
    for key, methods in windows.items():
        ident = dict(zip(keys[:5], key))
        current = methods.get(("triguard", "reuse", "parallel"))
        if config["mode"] == "compare" and current:
            mp = methods.get(("mp-spdz", "", ""), {})
            dp = methods.get(("sectric", "", ""), {})
            t, base, other = current["runtime_s"], mp.get("runtime_s"), dp.get("runtime_s")
            comparison.append(dict(ident, triguard_s=t, mp_spdz_s=base, sectric_s=other,
                                   speedup=base / t if t and base else None,
                                   traffic_saved_pct=savings(current["server_bytes"], mp.get("server_bytes")),
                                   sectric_overhead_pct=100 * (t / other - 1) if other else None))
        if config["mode"] != "compare":
            full = methods.get(("triguard", "full", "parallel"), {})
            for item in methods.values():
                ablation.append(dict(ident, variant=item["variant"], scan=item["scan"], B=item["B"],
                                     n=item["n"], runtime_ms=item["runtime_s"] * 1000,
                                     sent_mb_per_server=item["server_bytes"] / 3e6,
                                     rounds=item["rounds"], tuple_mib_per_server=item["tuple_bytes"] / 2**20,
                                     reshares=item["reshares"], sorts=item["sorts"],
                                     runtime_saved_pct=savings(item["runtime_s"], full.get("runtime_s"))))
    for name, rows in [("summary", summary), ("breakdown", breakdown),
                       ("comparison", comparison), ("datasets", list(dataset_rows(comparison))),
                       ("ablation", ablation)]:
        write_csv(folder, name + ".csv", rows)
    print(f"Wrote {len(summary)} groups to {folder}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("smoke", "ablation", "compare", "summarize"):
        cmd = sub.add_parser(mode)
        cmd.add_argument("--out", type=Path, required=True)
        if mode == "summarize":
            continue
        cmd.add_argument("--binary", type=Path, default=ROOT / "build/triguard")
        cmd.add_argument("--repeats", type=int, default=1)
        cmd.add_argument("--resume", action="store_true")
        if mode == "compare":
            cmd.add_argument("--data", type=Path, nargs="+", required=True)
            cmd.add_argument("--mp-spdz", type=Path)
            cmd.add_argument("--sectric", type=Path)
        else:
            cmd.add_argument("--seed", type=int, default=0)
            cmd.add_argument("--streams", type=int, default=1 if mode == "smoke" else 20)
    parser.set_defaults(data=[], mp_spdz=None, sectric=None, streams=None, seed=None)
    args = parser.parse_args()
    try:
        if args.mode != "summarize":
            if args.repeats < 1 or (args.streams is not None and args.streams < 1):
                parser.error("streams and repeats must be positive")
            run(args)
        summarize(args.out)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
