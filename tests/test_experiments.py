import csv
import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
BINARY = Path(os.environ.get("TRIGUARD", ROOT / "build/triguard"))
sys.path.insert(0, str(ROOT / "scripts"))
import experiments as exp


class ExperimentTests(unittest.TestCase):
    def test_oracle(self):
        self.assertEqual(exp.oracle([]), (0, 0))
        self.assertEqual(exp.oracle([(0, 1), (1, 2), (2, 0)]), (1, 0))
        self.assertEqual(exp.oracle([(0, 1), (1, 2), (0, 2)]), (0, 1))
        self.assertEqual(exp.oracle(list(itertools.permutations(range(3), 2))), (2, 6))
        for invalid in [[(1, 1)], [(0, 1), (0, 1)]]:
            with self.assertRaises(ValueError):
                exp.oracle(invalid)

    def test_ablation_streams(self):
        with tempfile.TemporaryDirectory() as folder:
            args = SimpleNamespace(mode="ablation", out=Path(folder), streams=20, seed=0)
            cases = list(exp.inputs(args))
            self.assertEqual(len(cases), 20)
            self.assertEqual(len({exp.sha(path) for path, _ in cases}), 20)
            for path, queries in cases:
                stream = [tuple(map(int, line.split())) for line in path.read_text().splitlines()]
                self.assertEqual(len(stream), 512)
                self.assertEqual([r[2] for r in stream], list(range(1, 513)))
                self.assertEqual([r[:2] for r in stream[:4]], [(0, 1), (1, 2), (2, 0), (0, 2)])
                self.assertEqual(tuple(c["E"] for c in queries), exp.SIZES)
                self.assertTrue(all(c["reference_cycle"] >= 1 and c["reference_flow"] >= 1 for c in queries))
            self.assertEqual(cases, list(exp.inputs(args)))

    @unittest.skipUnless(BINARY.is_file(), "build triguard to exercise the executable")
    def test_smoke_resume_and_summary(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            cmd = [sys.executable, str(ROOT / "scripts/experiments.py"), "smoke", "--out", folder,
                   "--binary", str(BINARY)]
            subprocess.run(cmd, check=True, stdout=subprocess.PIPE)
            raw = (out / "raw.jsonl").read_bytes()
            self.assertEqual(len(raw.splitlines()), 16)
            subprocess.run(cmd + ["--resume"], check=True, stdout=subprocess.PIPE)
            self.assertEqual((out / "raw.jsonl").read_bytes(), raw)
            (out / "raw.jsonl").write_bytes(raw.splitlines(keepends=True)[0])
            with self.assertRaisesRegex(ValueError, "incomplete trial log"):
                exp.summarize(out)
            (out / "raw.jsonl").write_bytes(raw)
            with (out / "breakdown.csv").open() as f:
                stages = list(csv.DictReader(f))
            for j, line in enumerate(sorted(map(json.loads, raw.splitlines()),
                                            key=lambda r: (r["W"], r["variant"], r["scan"]))):
                parts = stages[j*4:j*4+4]
                self.assertEqual([p["stage"] for p in parts], list(exp.STAGES))
                self.assertEqual(float(parts[2]["reshares"]), 4 * line["B"] * (3 * line["E"] - 1))
                self.assertEqual(float(parts[3]["reshares"]), 2 * line["E"])
                for metric in ("server_bytes", "rounds", "runtime_s"):
                    self.assertAlmostEqual(float(parts[-1]["cumulative_" + metric]), line[metric])
                    self.assertAlmostEqual(sum(float(p[metric]) for p in parts), line[metric])
            subprocess.run([sys.executable, str(ROOT / "scripts/plot.py"), "--out", folder, "--tex-only"],
                           check=True, stdout=subprocess.PIPE)
            self.assertTrue((out / "scan.tex").is_file())

    @unittest.skipUnless(BINARY.is_file(), "build triguard to exercise the executable")
    def test_compare(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            path, data, output = base / "example.tsv", base / "prepared", base / "results"
            path.write_text("0 1 1\n1 2 2\n2 0 3\n0 2 4\n0 1 5\n")
            subprocess.run([sys.executable, str(ROOT / "scripts/prepare.py"), "--input", str(path),
                            "--out", str(data), "--dataset", "mathoverflow", "--windows", "1", "4", "5", "--at", "6"],
                           check=True, stdout=subprocess.PIPE)
            cmd = [sys.executable, str(ROOT / "scripts/experiments.py"), "compare", "--out", str(output),
                   "--data", str(data), "--repeats", "2", "--binary", str(BINARY)]
            subprocess.run(cmd, check=True, stdout=subprocess.PIPE)
            with (output / "comparison.csv").open() as f:
                results = list(csv.DictReader(f))
            self.assertEqual([r["E"] for r in results], ["0", "3", "4"])
            self.assertTrue(all(r["speedup"] == r["sectric_overhead_pct"] == "" for r in results))
            subprocess.run([sys.executable, str(ROOT / "scripts/plot.py"), "--out", str(output), "--tex-only"],
                           check=True, stdout=subprocess.PIPE)
            self.assertTrue((output / "breakdown-communication.tex").is_file())
            (data / "snapshots/4.tsv").write_text("")
            proc = subprocess.run(cmd + ["--resume"], text=True, capture_output=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("snapshot changed", proc.stderr)


if __name__ == "__main__":
    unittest.main()
