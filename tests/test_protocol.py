import itertools
import json
import math
import os
from pathlib import Path
import random
import subprocess
import tempfile
import unittest

from scripts.demo import events

ROOT = Path(__file__).resolve().parents[1]
BIN = Path(os.environ.get("TRIGUARD", ROOT / "build" / "triguard"))


def triples(edges):
    vertices = {x for pair in edges for x in pair}
    edges = set(edges)
    cycle = flow = 0
    for u, v, w in itertools.permutations(vertices, 3):
        if (u, v) in edges and (v, w) in edges:
            cycle += (w, u) in edges
            flow += (u, w) in edges
    return cycle // 3, flow


class Protocol(unittest.TestCase):
    def execute(self, stream, k, queries, *extra, error=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stream.tsv"
            if isinstance(stream, str):
                path.write_text(stream)
            else:
                path.write_text("".join(f"{u} {v} {t}\n" for u, v, t in stream))
            cmd = [str(BIN), "--input", str(path), "--vertices", str(k), *extra]
            for t, w in queries:
                cmd += ["--query", f"{t}:{w}"]
            result = subprocess.run(cmd, text=True, capture_output=True, timeout=120)
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = [json.loads(s) for s in result.stdout.splitlines()]
        self.assertEqual(len(rows), len(queries))
        for row in rows:
            stages = row["stages"]
            self.assertEqual(list(stages), ["secPrep", "secAgg", "secCopy", "secCount"])
            for field in ("runtime_s", "server_bytes", "rounds"):
                self.assertTrue(math.isclose(sum(s[field] for s in stages.values()), row[field], abs_tol=1e-9))
            e, b = row["E"], row["B"]
            self.assertEqual(stages["secCopy"]["reshares"], 4*max(0, 3*e-1)*b)
            self.assertEqual(stages["secCount"]["reshares"], 2*e)
            self.assertEqual(row["tuple_bytes"], 2*3*e*(2*(k-1).bit_length()+1+6*b)*8)
        return rows

    def test_paper_stream(self):
        stream = list(events())
        for variant in ("full", "recompute", "reuse"):
            rows = self.execute(stream, 8, [(6,6), (7,6), (7,6), (13,6)], "--variant", variant)
            self.assertEqual([(r["cycle"], r["flow"]) for r in rows], [(1,1), (0,2), (0,2), (0,0)])
            self.assertEqual([r["uploaded_edges"] for r in rows], [6,1,0,0])
            self.assertEqual([r["upload_bytes"] for r in rows], [1008,168,0,0])
            self.assertEqual(rows[0]["server_bytes"], rows[1]["server_bytes"])

    def test_window_boundaries_and_history(self):
        k = 5
        end = 2**64 - 1
        stream = [(0, 1, 0), (1, 2, 0), (0, 2, 1), (2, 0, 1), (3, 2, 1),
                  (3, 4, 2), (4, 0, 2), (0, 1, 3), (1, 3, end)]
        queries = [(0, 1), (1, 2), (2, 1), (2, 3), (1, 1), (0, 1),
                   (3, 3), (4, 1), (end, 1), (1, 2)]
        rows = self.execute(stream, k, queries)
        self.assertEqual([r["uploaded_edges"] for r in rows], [2, 3, 2, 0, 0, 0, 1, 0, 1, 0])
        for row, (t, w) in zip(rows, queries):
            edges = [(u, v) for u, v, ts in stream if t - w < ts <= t]
            self.assertEqual((row["cycle"], row["flow"]), triples(edges))
            self.assertEqual((row["E"], row["B"]), (len(edges), min(k, len(edges))))
            self.assertEqual(row["stages"]["secPrep"]["sorts"], int(0 < len(edges) < k))

    def test_label_scan_work(self):
        e, k = 128, 256
        edges = [(i, (i + 1) % e, 1) for i in range(e)]
        expansion = 2 * e * ((1 << e.bit_length()) - 2)
        rounds = {}
        for scan, expected in [("sequential", 6528), ("parallel", 10269)]:
            row, = self.execute(edges, k, [(1, 1)], "--scan", scan)
            prep = row["stages"]["secPrep"]
            self.assertEqual(prep["reshares"] - expansion, expected)
            rounds[scan] = prep["rounds"]
        self.assertEqual(rounds["sequential"] - rounds["parallel"], 3 * e - 16)

    def test_every_three_vertex_graph(self):
        pairs = list(itertools.permutations(range(3), 2))
        graphs = [[p for i, p in enumerate(pairs) if mask >> i & 1] for mask in range(64)]
        stream = [(u, v, t) for t, g in enumerate(graphs) for u, v in g]
        for k in (3, 7):
            rows = self.execute(stream, k, [(t, 1) for t in range(64)])
            for row, edges in zip(rows, graphs):
                self.assertEqual((row["cycle"], row["flow"]), triples(edges))
                self.assertEqual(row["B"], min(k, len(edges)))
                self.assertEqual(row["E"], len(edges))

    def test_irregular_sizes_and_scan(self):
        rng = random.Random(734)
        k = 13
        pairs = list(itertools.permutations(range(k), 2))
        sizes = [0, 1, 2, 4, 6, 7, 8, 9, 12, 13, 14, 29, 56]
        graphs = [rng.sample(pairs, n) for n in sizes]
        events = [(u, v, i) for i, g in enumerate(graphs) for u, v in g]
        for scan in ("parallel", "sequential"):
            rows = self.execute(events, k, [(i, 1) for i in range(len(graphs))], "--scan", scan)
            for row, g in zip(rows, graphs):
                self.assertEqual((row["cycle"], row["flow"]), triples(g))
                if len(g) >= k:
                    self.assertEqual(row["stages"]["secPrep"]["sorts"], 0)

    def test_one_bit_and_wide_ids(self):
        rows = self.execute("0 1 1\n1 0 2\n0 1 3\n", 2, [(1,1), (2,2), (3,2)])
        self.assertEqual([r["E"] for r in rows], [1,2,2])
        a = 2**32-1
        row, = self.execute([(0,a,1),(a,1,1),(1,0,1),(0,1,1)], 2**32, [(1,1)])
        self.assertEqual((row["cycle"],row["flow"]), (1,1))

    def test_scalar_work(self):
        e, k = 64, 256
        edges = [(i, (i + 1) % e, i) for i in range(e)]
        measured = {}
        for variant in ("full", "recompute", "reuse"):
            row, = self.execute(edges, k, [(e - 1, e)], "--variant", variant)
            measured[variant] = row
            stages = row["stages"]
            full = variant == "full"
            n = 3 * e
            h = (k - 1).bit_length() if full else e.bit_length()
            expansion = 2 * e * ((1 << h) - 2)
            # Count the affine compositions in the two passes of the prefix tree.
            up = n - bin(n).count("1")
            down = n - n.bit_length()
            labeling = 0 if full else (n + up + down) * (h + 1)
            copying = 4 * (n - 1) * (k if full else e)
            self.assertEqual(stages["secPrep"]["reshares"], labeling + expansion)
            self.assertEqual(stages["secCopy"]["reshares"], copying)
            self.assertEqual(sum(s["reshares"] for s in stages.values()), labeling + expansion + copying + 2 * e)
            self.assertEqual(sum(s["sorts"] for s in stages.values()), 8 if variant == "recompute" else 7)
        self.assertLess(measured["reuse"]["server_bytes"], measured["recompute"]["server_bytes"])

    def test_validation(self):
        for text, msg in [("1 1 1", "self-loop"), ("3 0 2", "invalid vertex"),
                          ("1 2 2\n2 1 1", "unsorted"), ("1 2 1\n1 2 2", "duplicate"),
                          ("1 2", "expected"), ("1 -1 1", "nonnegative")]:
            self.execute(text, 3, [(2,2)], error=msg)
        self.execute("0 1 1", 10**8, [(1,1)], "--variant", "full", error="MiB")
        self.execute("", 3, [(1,0)], error="positive")


if __name__ == "__main__":
    unittest.main()
