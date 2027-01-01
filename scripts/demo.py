#!/usr/bin/env python3
"""Run two overlapping windows or write the first snapshot to standard output."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

BINARY = Path(__file__).resolve().parents[1] / "build" / "triguard"


def events():
    a, b, c, d, e = range(5)
    # The first window contains d -> e -> c -> d and the transitive triple (a, c, d).
    edges = [(d, e), (a, c), (b, d), (e, c), (c, d), (a, d), (b, a)]
    for t, (src, dst) in enumerate(edges, start=1):
        yield src, dst, t


def write_events(out, end):
    for src, dst, t in events():
        if t <= end:
            print(src, dst, t, sep="\t", file=out)


def run(binary=BINARY):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "stream.tsv"
        with path.open("w") as out:
            write_events(out, 7)
        result = subprocess.check_output(
            [str(binary), "--input", str(path), "--vertices", "8",
             "--query", "6:6", "--query", "7:6"], text=True)
    return [json.loads(line) for line in result.splitlines()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", action="store_true", help="print the first snapshot as TSV")
    args = parser.parse_args()
    if args.snapshot:
        write_events(sys.stdout, 6)
    else:
        for row in run():
            print(json.dumps(row))


if __name__ == "__main__":
    main()
