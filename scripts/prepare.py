#!/usr/bin/env python3
"""Prepare a directed stream and reproducible snapshots from local files or SNAP."""

import argparse
import gzip
import hashlib
import json
import shutil
import tempfile
import urllib.request
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path


SNAP = "https://snap.stanford.edu/data/"
FILES = {
    "mathoverflow": ("sx-mathoverflow.txt.gz",),
    "askubuntu": ("sx-askubuntu.txt.gz",),
    "reddit": ("soc-redditHyperlinks-body.tsv", "soc-redditHyperlinks-title.tsv"),
    "dblp": ("bigdata/communities/com-dblp.ungraph.txt.gz",),
}
WINDOWS = [20000, 40000, 60000, 80000, 100000]
MAX_TIME = (1 << 63) - 1


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as src:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def download(dataset, directory):
    directory.mkdir()
    paths = []
    for name in FILES[dataset]:
        path = directory / Path(name).name
        with urllib.request.urlopen(SNAP + name, timeout=120) as src, path.open("wb") as dst:
            if not src.geturl().startswith("https://"):
                raise ValueError("download redirected away from HTTPS")
            shutil.copyfileobj(src, dst, 1024 * 1024)
            size = src.headers.get("Content-Length")
            if size is not None and dst.tell() != int(size):
                raise ValueError("incomplete download of " + path.name)
        paths.append(path)
    return paths


def lines(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig") as src:
        for n, line in enumerate(src, 1):
            if line.strip() and not line.lstrip().startswith("#"):
                yield n, line.rstrip("\r\n")


def timestamp(value):
    t = int(value)
    if not 0 <= t <= MAX_TIME:
        raise ValueError("timestamp outside nonnegative int64 range")
    return t


def reddit_time(value):
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return timestamp(int(dt.timestamp()))


def events(path, fmt, proxy, mapping, source=None):
    records = iter(lines(path))
    if fmt == "reddit-tsv":
        _, header = next(records, (None, ""))
        fields = header.strip().upper().split("\t")
        try:
            i, j, k = (fields.index(x) for x in ("SOURCE_SUBREDDIT", "TARGET_SUBREDDIT", "TIMESTAMP"))
        except ValueError:
            raise ValueError(f"{path.name}: expected a SNAP Reddit TSV header") from None
    schedule = iter(lines(mapping)) if mapping else None
    rank = 0
    for rank, (n, line) in enumerate(records, 1):
        try:
            if fmt == "reddit-tsv":
                row = line.split("\t", max(i, j, k) + 1)
                s, d = row[i].strip(), row[j].strip()
                if not s or not d:
                    raise ValueError("empty subreddit")
                yield s, d, reddit_time(row[k])
            elif fmt == "dblp-static":
                s, d = line.split()
                if schedule is None:
                    t, direction = rank, proxy
                else:
                    _, entry = next(schedule, (None, ""))
                    fields = entry.split()
                    if len(fields) != 3 or int(fields[0]) != rank:
                        raise ValueError(f"expected DBLP map entry for row {rank}")
                    direction, t = fields[1], timestamp(fields[2])
                    if direction not in ("as-listed", "reverse", "bidirectional"):
                        raise ValueError(f"invalid DBLP direction for row {rank}")
                if direction != "reverse":
                    yield s, d, t
                if direction != "as-listed":
                    yield d, s, t
            else:
                columns = line.split()
                if len(columns) != 3:
                    raise ValueError("expected src dst time. For static DBLP, set --dblp-map or --dblp-proxy")
                s, d, raw = columns
                yield s, d, timestamp(raw)
        except (ValueError, IndexError, OverflowError) as exc:
            raise ValueError(f"{path.name}:{n}: {exc}") from None
    if schedule is not None and next(schedule, None) is not None:
        raise ValueError("DBLP map contains extra rows")
    if source is not None:
        source["input_records"] = rank


def write_edges(path, edges):
    count = 0
    with path.open("w", encoding="utf-8", newline="\n") as out:
        for s, d, t in edges:
            out.write(f"{s}\t{d}\t{t}\n")
            count += 1
    return count


def snapshots(rows, t, windows, directory):
    directory.mkdir()
    latest = {}
    times = []
    lower = t - max(windows)
    for pos, (s, d, time) in enumerate(rows):
        if time > t:
            break
        if time > lower:
            times.append(time)
            latest[s, d] = pos
    active = [rows[p] for p in sorted(latest.values())]
    result = {}
    for width in windows:
        path = directory / f"{width}.tsv"
        count = write_edges(path, (r for r in active if r[2] > t - width))
        events_in_window = len(times) - bisect_right(times, t - width)
        result[str(width)] = {"path": "snapshots/" + path.name, "E": count, "sha256": digest(path),
                              "events": events_in_window, "duplicates_removed": events_in_window - count}
    return result


def prepare(args, out):
    paths = download(args.dataset, out / "raw") if args.download else args.input
    fmt = args.format
    if args.dblp_proxy or args.dblp_map:
        fmt = "dblp-static"
    elif fmt == "auto":
        fmt = "reddit-tsv" if args.dataset == "reddit" else "triples"
    ids, rows, sources = {}, [], []
    source_ids, destination_ids = set(), set()
    latest_time, loops = None, 0
    for index, path in enumerate(paths):
        info = {"file": path.name, "sha256": digest(path)}
        if args.download:
            info["url"] = SNAP + FILES[args.dataset][index]
        sources.append(info)
        for src, dst, time in events(path, fmt, args.dblp_proxy, args.dblp_map, info):
            s = ids.setdefault(src, len(ids))
            d = ids.setdefault(dst, len(ids))
            source_ids.add(s)
            destination_ids.add(d)
            latest_time = time if latest_time is None else max(latest_time, time)
            if s == d:
                loops += 1
            else:
                rows.append((s, d, time))
    if latest_time is None:
        raise ValueError("no input records")
    K = args.domain if args.domain is not None else max(2, len(ids))
    if K > 1 << 32:
        raise ValueError("domain cannot exceed 2^32")
    if K < max(2, len(ids)):
        raise ValueError(f"domain must be at least {max(2, len(ids))}")
    t = latest_time if args.at is None else args.at
    rows.sort(key=lambda r: r[2])
    stream = out / "stream.tsv"
    write_edges(stream, rows)
    snaps = snapshots(rows, t, args.windows, out / "snapshots")
    manifest = {
        "dataset": args.dataset, "K": K, "vertices": len(ids), "t": t,
        "source_vertices": len(source_ids), "destination_vertices": len(destination_ids),
        "input_records": sum(source["input_records"] for source in sources),
        "directed_events": len(rows) + loops,
        "windows": args.windows, "active_edges": {w: v["E"] for w, v in snaps.items()},
        "snapshots": snaps, "events": len(rows), "self_loops_removed": loops,
        "format": fmt, "sources": sources, "stream_sha256": digest(stream),
        "clock": "row-index" if args.dblp_proxy else ("unix-seconds" if fmt == "reddit-tsv" else "input"),
        "dblp_proxy": args.dblp_proxy, "window": "(t-W,t]", "duplicates": "latest ordered pair",
        "tie_break": "source file order, then row order",
    }
    if args.dblp_map:
        manifest["dblp_map"] = {"file": args.dblp_map.name, "sha256": digest(args.dblp_map)}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, choices=FILES)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--input", type=Path, nargs="+", metavar="FILE", help="local files in tie-break order")
    sources.add_argument("--download", action="store_true", help="fetch the public SNAP files over HTTPS")
    parser.add_argument("--out", type=Path, required=True, help="new or empty directory")
    parser.add_argument("--at", type=timestamp, help="query endpoint (default: latest input time)")
    parser.add_argument("--windows", nargs="+", type=int, default=WINDOWS, help="positive widths in input time units")
    parser.add_argument("--domain", type=int, help="public domain size K (default: number of distinct IDs, at least 2)")
    parser.add_argument("--format", choices=("auto", "triples"), default="auto",
                        help="use triples to read a local directed src dst time stream, including Reddit")
    dblp = parser.add_mutually_exclusive_group()
    dblp.add_argument("--dblp-map", type=Path, help="per-edge DBLP row, direction, timestamp file")
    dblp.add_argument("--dblp-proxy", choices=("as-listed", "bidirectional"), help="use static DBLP row numbers as times")
    args = parser.parse_args()
    if not all(0 < w <= MAX_TIME for w in args.windows) or len(set(args.windows)) != len(args.windows):
        parser.error("window widths must be distinct positive signed 64-bit integers")
    if args.download and args.format != "auto":
        parser.error("--format applies only to local input")
    if args.dblp_map or args.dblp_proxy:
        if args.dataset != "dblp" or args.format != "auto" or (args.input and len(args.input) != 1):
            parser.error("provide one static DBLP edge list or --download with a DBLP conversion")
    elif args.dataset == "dblp" and args.download:
        parser.error("SNAP DBLP lacks directions and timestamps. Supply --dblp-map or select --dblp-proxy")
    try:
        out = args.out
        if out.exists() and (not out.is_dir() or any(out.iterdir())):
            parser.error("--out must be a new or empty directory")
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".prepare-", dir=str(out.parent)) as staging:
            work = Path(staging) / "prepared"
            work.mkdir(mode=0o700)
            manifest = prepare(args, work)
            work.rename(out)
    except (OSError, EOFError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps({k: manifest[k] for k in ("dataset", "K", "t", "active_edges", "dblp_proxy")}))


if __name__ == "__main__":
    main()
