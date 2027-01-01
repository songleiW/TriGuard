#!/usr/bin/env python3
"""Find the largest directed snapshots and their earliest query times."""

import argparse
import hashlib
import json
from collections import OrderedDict
from pathlib import Path


def records(path, manifest):
    digest = hashlib.sha256()
    previous = -1
    K = manifest["K"]
    with path.open("rb") as stream:
        for n, line in enumerate(stream, 1):
            digest.update(line)
            u, v, t = map(int, line.split())
            if not (0 <= u < K and 0 <= v < K and u != v and 0 <= t and previous <= t):
                raise ValueError(f"invalid edge or timestamp at row {n}")
            previous = t
            yield u, v, t
    if digest.hexdigest() != manifest["stream_sha256"]:
        raise ValueError("stream.tsv differs from the manifest")


def maxima(rows, widths):
    if not widths or min(widths) <= 0 or len(set(widths)) != len(widths):
        raise ValueError("provide distinct positive window widths")
    active = {w: OrderedDict() for w in widths}
    best = {w: {"max_E": 0, "earliest_t": None} for w in widths}
    for u, v, t in rows:
        pair = (u, v)
        for w, latest in active.items():
            # Keep one timestamp per ordered pair, oldest update first.
            latest.pop(pair, None)
            latest[pair] = t
            while next(iter(latest.values())) <= t - w:
                latest.popitem(last=False)
            if len(latest) > best[w]["max_E"]:
                best[w] = {"max_E": len(latest), "earliest_t": t}
    return best


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True, help="directory written by prepare.py")
    parser.add_argument("--windows", nargs="+", type=int, help="override manifest widths")
    args = parser.parse_args()
    try:
        meta = json.loads((args.data / "manifest.json").read_text(encoding="utf-8"))
        sizes = args.windows or meta["windows"]
        result = {k: meta[k] for k in ("dataset", "K", "clock", "dblp_proxy", "stream_sha256")}
        result["maxima"] = maxima(records(args.data / "stream.tsv", meta), sizes)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
