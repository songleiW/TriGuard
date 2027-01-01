#!/usr/bin/env python3
"""Run TriGuard on fixed snapshots and summarize measured per-query counters."""
import argparse
import csv
import hashlib
import json
import math
import os
import platform
import random
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parents[1]
STAGES = ("secPrep", "secAgg", "secCopy", "secCount")
DOMAIN = 256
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


def mt19937(seed):
    # Match std::mt19937's single-word initializer, which differs from Python's seed().
    state = [seed & 0xffffffff]
    for i in range(1, 624):
        x = state[-1]
        state.append((1812433253 * (x ^ (x >> 30)) + i) & 0xffffffff)
    rng = random.Random(0)
    rng.setstate((3, tuple(state) + (624,), None))
    return rng


def stream(k, size, seed):
    edges = [(0, 1), (1, 2), (2, 0), (0, 2)]
    if not len(edges) <= size <= k * (k - 1) or k < 3:
        raise ValueError("invalid stream size or vertex domain")
    if k != DOMAIN:
        pool = [(u, v) for u in range(k) for v in range(k) if u != v and (u, v) not in edges]
        return edges + random.Random(seed).sample(pool, size - len(edges))
    rng = mt19937(seed)
    seen = set(edges)
    while len(edges) < size:
        x = rng.getrandbits(32)
        edge = (x >> 8) & 255, x & 255
        if edge[0] != edge[1] and edge not in seen:
            seen.add(edge)
            edges.append(edge)
    return edges


def stream_bytes(edges):
    return "".join(f"{u}\t{v}\t{j}\n" for j, (u, v) in enumerate(edges, 1)).encode()


def case(dataset, k, t, w, source, edges, index=0):
    cycle, flow = oracle(edges)
    return dict(dataset=dataset, K=k, t=t, W=w, stream=index, E=len(edges),
                source_sha256=sha(source), reference_cycle=cycle, reference_flow=flow)


def inputs(args):
    if args.mode != "compare":
        k, sizes = (8, (4, 7, 8, 12)) if args.mode == "smoke" else (DOMAIN, SIZES)
        folder = args.out / "streams"
        folder.mkdir(exist_ok=True)
        for i in range(args.streams):
            path = folder / f"{i:03}.tsv"
            edges = stream(k, max(sizes), args.seed + i)
            data = stream_bytes(edges)
            if path.exists() and path.read_bytes() != data:
                raise ValueError(f"stream changed: {path}")
            path.write_bytes(data)
            yield path, [case(args.mode, k, e, e, path, edges[:e], i) for e in sizes]
        return
    for plan, path, edges in snapshots(args.data, args.max_tuple_mib):
        if not plan["fits_tuple_limit"]:
            raise ValueError(f"{path} requires {plan['required_tuple_mib']} MiB per server, "
                             f"above --max-tuple-mib {args.max_tuple_mib}. Check available RAM and use --plan.")
        yield path, [case(plan["dataset"], plan["K"], plan["t"], plan["W"], path, edges)]


def snapshots(folders, limit):
    seen = set()
    for folder in folders:
        meta = json.loads((folder / "manifest.json").read_text())
        name = meta["dataset"]
        if meta.get("dblp_proxy"):
            name += "-" + meta["dblp_proxy"]
        if name in seen:
            raise ValueError(f"duplicate dataset {name}")
        seen.add(name)
        k, end, windows = meta["K"], meta["t"], meta["windows"]
        if not (type(k) is int and 2 <= k <= 2**32 and type(end) is int and 0 <= end < 2**64
                and windows and all(type(w) is int and 0 < w < 2**64 for w in windows)
                and len(set(windows)) == len(windows)):
            raise ValueError(f"invalid domain or window schedule in {folder}")
        for w in sorted(windows):
            path = folder / "snapshots" / f"{w}.tsv"
            info = meta["snapshots"][str(w)]
            if sha(path) != info["sha256"]:
                raise ValueError(f"snapshot changed: {path}")
            edges = []
            previous = 0
            for line in path.read_text().splitlines():
                u, v, t = map(int, line.split())
                if not (end - w < t <= end and previous <= t and 0 <= min(u, v) < max(u, v) < k):
                    raise ValueError(f"invalid endpoint or time in {path}")
                edges.append((u, v))
                previous = t
            e = len(edges)
            if e != info["E"] or e != meta["active_edges"][str(w)]:
                raise ValueError(f"unexpected edge count in {path}")
            if len(set(edges)) != e:
                raise ValueError(f"duplicate ordered pair in {path}")
            if e**3 >= 2**64:
                raise ValueError(f"{path} exceeds the 32-bit count bound")
            b = min(k, e)
            mib = 2 * 3 * e * (2 * (k - 1).bit_length() + 1 + 6 * b) * 8 / 2**20
            plan = dict(dataset=name, clock=meta["clock"], t=end, W=w, K=k, E=e, B=b,
                        tuple_mib_per_server=mib, required_tuple_mib=math.ceil(mib),
                        max_tuple_mib=limit, fits_tuple_limit=mib <= limit, mp_spdz_triples=math.comb(e, 3))
            yield plan, path, edges


def triguard(binary, path, cases, variant, scan, max_tuple_mib=None):
    cmd = [str(binary.resolve()), "--input", str(path), "--vertices", str(cases[0]["K"]),
           "--variant", variant, "--scan", scan]
    if max_tuple_mib is not None:
        cmd.extend(["--max-tuple-mib", str(max_tuple_mib)])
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


def loopback_qdisc():
    if sys.platform.startswith("linux") and shutil.which("tc"):
        status = subprocess.run(["tc", "qdisc", "show", "dev", "lo"], capture_output=True, text=True)
        if status.returncode == 0:
            return status.stdout.strip()
    return None


def run(args):
    if args.out.exists() and any(args.out.iterdir()) and not args.resume:
        raise ValueError("use a new output directory or --resume")
    jobs = list(inputs(args)) if args.mode == "compare" else None
    args.out.mkdir(parents=True, exist_ok=True)
    external = {m: root for m, root in (("mp-spdz", args.mp_spdz), ("sectric", args.sectric)) if root}
    variants = VARIANTS if args.mode != "compare" else (("reuse", "parallel"),)
    methods = [("triguard", v, s) for v, s in variants] + [(m, "", "") for m in external]
    count = len(jobs) if jobs is not None else args.streams * (4 if args.mode == "smoke" else len(SIZES))
    binaries = {"mp-spdz": "replicated-ring-party.x", "sectric": "bin/gcf_psi"}
    settings = dict(total_trials=count * len(methods) * args.repeats, mode=args.mode, seed=args.seed,
                    streams=args.streams, repeats=args.repeats,
                    dependencies={m: sha(path / binaries[m]) for m, path in external.items()},
                    binary_sha256=sha(args.binary), methods=["triguard", *external],
                    python=platform.python_version(), system=platform.system(), cpu=platform.machine(),
                    loopback_qdisc=loopback_qdisc(), manifests=[sha(d / "manifest.json") for d in args.data])
    if args.mode == "compare":
        settings["max_tuple_mib"] = args.max_tuple_mib
    else:
        settings["generator"] = "std-mt19937-byte-pairs" if args.mode == "ablation" else "python-sample"
    config = args.out / "run.json"
    if args.resume:
        if json.loads(config.read_text()) != settings:
            raise ValueError("settings or binary changed, choose a new --out")
    else:
        config.write_text(json.dumps(settings, indent=2) + "\n")
    if jobs is None:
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
                        results = triguard(args.binary, path, batch, variant, scan, args.max_tuple_mib)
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


def matched_metrics(rows):
    result = {}
    for key in ("speedup", "traffic_saved_pct", "sectric_overhead_pct"):
        values = [r[key] for r in rows if r[key] is not None]
        result["n_" + key] = len(values)
        result["mean_" + key] = mean(values) if values else None
        if key != "sectric_overhead_pct":
            result["max_" + key] = max(values, default=None)
    return result


def dataset_rows(comparison):
    for name in sorted({row["dataset"] for row in comparison}):
        rows = [row for row in comparison if row["dataset"] == name]
        largest = max(rows, key=lambda r: r["W"])
        yield dict(dataset=name, windows=len(rows), largest_W=largest["W"],
                   largest_window_speedup=largest["speedup"],
                   largest_window_sectric_overhead_pct=largest["sectric_overhead_pct"],
                   largest_window_traffic_saved_pct=largest["traffic_saved_pct"],
                   **matched_metrics(rows))


def enumerate_paths(edges):
    out = defaultdict(set)
    for u, v in edges:
        out[u].add(v)
    cycles = flows = 0
    for u, v in edges:
        for w in out[v]:
            if u < v and u < w and u in out[w]:
                cycles += 1
            if w in out[u]:
                flows += 1
    return cycles, flows


def check_ablation(folder, config, groups):
    snapshots = {}
    for i in range(config["streams"]):
        edges = stream(DOMAIN, max(SIZES), config["seed"] + i)
        path = folder / "streams" / f"{i:03}.tsv"
        if path.read_bytes() != stream_bytes(edges):
            raise ValueError(f"stream {i} differs from its seed")
        digest = sha(path)
        previous = 0
        for e in SIZES:
            snapshots[i, e] = (digest, *enumerate_paths(edges[:e]), e - previous)
            previous = e

    pending = {(i, e, v, s, j) for i, e in snapshots for v, s in VARIANTS for j in range(config["repeats"])}
    ell = (DOMAIN - 1).bit_length()
    for rows in groups.values():
        for row in rows:
            i, e, variant, scan = (row[k] for k in ("stream", "E", "variant", "scan"))
            key = (i, e, variant, scan, row["repeat"])
            if key not in pending or row["method"] != "triguard" or row["dataset"] != "ablation":
                raise ValueError(f"unexpected ablation trial {key}")
            pending.remove(key)
            signature = (row["source_sha256"], row["cycle"], row["flow"], row["uploaded_edges"])
            if signature != snapshots[i, e] or (row["K"], row["t"], row["W"]) != (DOMAIN, e, e):
                raise ValueError(f"unmatched ablation snapshot {key}")
            # Each server receives a timestamp and two ring components per endpoint bit.
            if row["upload_bytes"] != 3 * row["uploaded_edges"] * (8 + 8 * 2 * ell):
                raise ValueError(f"incorrect owner payload at {key}")
            compact = variant != "full" and e < DOMAIN
            b = e if compact else DOMAIN
            stages = row["stages"]
            sorts = sum(stages[name]["sorts"] for name in STAGES)
            observed = (row["B"], row["tuple_bytes"], sorts, stages["secCopy"]["reshares"],
                        stages["secCount"]["reshares"])
            expected = (b, 16 * 3 * e * (2 * ell + 1 + 6 * b), 7 + int(compact and variant == "recompute"),
                        4 * (3 * e - 1) * b, 2 * e)
            if observed != expected:
                raise ValueError(f"incorrect protocol counters at {key}")
    if pending:
        raise ValueError(f"missing {len(pending)} ablation trials")
    print(f"Verified {len(snapshots)} snapshots and {config['total_trials']} native trials.")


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
    if config["mode"] == "ablation":
        check_ablation(folder, config, groups)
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
    datasets = list(dataset_rows(comparison))
    if comparison:
        write_csv(folder, "overall.csv", [dict(datasets=len(datasets), settings=len(comparison),
                                              **matched_metrics(comparison))])
    for name, rows in [("summary", summary), ("breakdown", breakdown),
                       ("comparison", comparison), ("datasets", datasets), ("ablation", ablation)]:
        write_csv(folder, name + ".csv", rows)
    print(f"Wrote {len(summary)} groups to {folder}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("smoke", "ablation", "compare", "summarize"):
        cmd = sub.add_parser(mode)
        cmd.add_argument("--out", type=Path, required=mode != "compare")
        if mode == "summarize":
            continue
        cmd.add_argument("--binary", type=Path, default=ROOT / "build/triguard")
        cmd.add_argument("--repeats", type=int, default=1)
        cmd.add_argument("--resume", action="store_true")
        if mode == "compare":
            cmd.add_argument("--data", type=Path, nargs="+", required=True)
            cmd.add_argument("--plan", action="store_true", help="validate snapshots and print a CSV plan without running")
            cmd.add_argument("--max-tuple-mib", type=int, default=os.getenv("TRIGUARD_MAX_TUPLE_MIB", "1024"),
                             help="per-server tuple-buffer limit in MiB (default: TRIGUARD_MAX_TUPLE_MIB or 1024)")
            cmd.add_argument("--mp-spdz", type=Path)
            cmd.add_argument("--sectric", type=Path)
        else:
            cmd.add_argument("--seed", type=int, default=0)
            cmd.add_argument("--streams", type=int, default=1 if mode == "smoke" else 20)
    parser.set_defaults(data=[], mp_spdz=None, sectric=None, streams=None, seed=None, max_tuple_mib=None)
    args = parser.parse_args()
    try:
        if args.mode == "compare":
            if not 0 < args.max_tuple_mib < 2**64:
                parser.error("--max-tuple-mib must be a positive unsigned 64-bit integer")
            if args.plan:
                rows = [plan for plan, _, _ in snapshots(args.data, args.max_tuple_mib)]
                writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
                writer.writeheader()
                writer.writerows(rows)
                return
            if args.out is None:
                parser.error("compare requires --out unless --plan is set")
        if args.mode != "summarize":
            if args.repeats < 1 or (args.streams is not None and args.streams < 1):
                parser.error("streams and repeats must be positive")
            run(args)
        summarize(args.out)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
