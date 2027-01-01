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
from unittest.mock import patch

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
        self.assertEqual(exp.mt19937(5489).getrandbits(32), 3499211612)
        self.assertEqual(exp.stream(256, 6, 0)[4:], [(10, 172), (170, 47)])
        self.assertEqual(exp.stream(256, 100, 7), exp.stream(256, 512, 7)[:100])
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
    def test_ablation_log(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(exp, "SIZES", (32,)):
            out = Path(folder)
            args = SimpleNamespace(out=out, mode="ablation", seed=5, binary=BINARY, streams=1, repeats=1,
                                   data=[], mp_spdz=None, sectric=None, resume=False, max_tuple_mib=None)
            exp.run(args)
            exp.summarize(out)
            log = out / "raw.jsonl"
            rows = list(map(json.loads, log.read_text().splitlines()))
            with (out / "ablation.csv").open() as f:
                summary = {(r["variant"], r["scan"]): r for r in csv.DictReader(f)}
            self.assertEqual(set(summary), set(exp.VARIANTS))
            for row in rows:
                group = summary[row["variant"], row["scan"]]
                self.assertEqual(float(group["runtime_ms"]), row["runtime_s"] * 1000)
                self.assertEqual(float(group["sent_mb_per_server"]), row["server_bytes"] / 3e6)
                self.assertEqual(float(group["rounds"]), row["rounds"])
            for changes, error in [
                (dict(uploaded_edges=0), "unmatched ablation snapshot"),
                (dict(cycle=0, reference_cycle=0), "unmatched ablation snapshot"),
                (dict(upload_bytes=0), "incorrect owner payload"),
                (dict(tuple_bytes=0), "incorrect protocol counters"),
            ]:
                changed = [dict(rows[0], **changes), *rows[1:]]
                log.write_text("".join(json.dumps(r) + "\n" for r in changed))
                with self.assertRaisesRegex(ValueError, error):
                    exp.summarize(out)

    def test_matched_metrics(self):
        def row(name, w, speed, saved, overhead):
            return dict(dataset=name, W=w, speedup=speed, traffic_saved_pct=saved,
                        sectric_overhead_pct=overhead)

        rows = [row("a", 2, 3, 10, None), row("a", 1, 5, 0, -10), row("b", 2, 1, None, 30)]
        a, b = exp.dataset_rows(rows)
        self.assertEqual((a["largest_W"], a["largest_window_speedup"], a["max_speedup"]), (2, 3, 5))
        self.assertEqual((a["mean_speedup"], a["mean_traffic_saved_pct"]), (4, 5))
        self.assertEqual(a["largest_window_traffic_saved_pct"], 10)
        self.assertIsNone(a["largest_window_sectric_overhead_pct"])
        self.assertEqual(a["mean_sectric_overhead_pct"], -10)
        self.assertIsNone(b["mean_traffic_saved_pct"])
        all_rows = exp.matched_metrics(rows)
        self.assertEqual((all_rows["mean_speedup"], all_rows["mean_sectric_overhead_pct"]), (3, 10))
        self.assertEqual((all_rows["n_traffic_saved_pct"], all_rows["n_sectric_overhead_pct"]), (2, 2))

    def test_offline_plan(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, data, out = root / "input", root / "data", root / "run"
            edges = exp.stream(256, 80, 0)
            source.write_text("".join(f"{u} {v} {t}\n" for t, (u, v) in enumerate(edges, 1)))
            subprocess.run([sys.executable, str(ROOT / "scripts/prepare.py"), "--dataset", "mathoverflow",
                            "--input", str(source), "--out", str(data), "--domain", "256",
                            "--windows", "1", "80"], check=True, capture_output=True)
            cmd = [sys.executable, str(ROOT / "scripts/experiments.py"), "compare", "--data", str(data),
                   "--binary", str(root / "missing")]
            env = dict(os.environ, TRIGUARD_MAX_TUPLE_MIB="1")

            def invoke(*args):
                return subprocess.run([*cmd, *args], env=env, capture_output=True, text=True)

            result = invoke("--plan")
            self.assertEqual(result.returncode, 0, result.stderr)
            small, large = csv.DictReader(result.stdout.splitlines())
            self.assertEqual((small["E"], small["mp_spdz_triples"], small["fits_tuple_limit"]), ("1", "0", "True"))
            self.assertEqual((large["K"], large["B"], large["max_tuple_mib"]), ("256", "80", "1"))
            self.assertEqual(float(large["tuple_mib_per_server"]), 16 * 240 * (17 + 6 * 80) / 2**20)
            self.assertEqual((large["required_tuple_mib"], large["fits_tuple_limit"]), ("2", "False"))
            self.assertEqual(int(large["mp_spdz_triples"]), 80 * 79 * 78 // 6)
            override = invoke("--plan", "--max-tuple-mib", "2", "--out", str(out))
            self.assertEqual(override.returncode, 0, override.stderr)
            self.assertEqual([r["fits_tuple_limit"] for r in csv.DictReader(override.stdout.splitlines())],
                             ["True", "True"])
            self.assertIn("requires 2 MiB", invoke("--out", str(out)).stderr)
            self.assertIn("requires --out", invoke().stderr)
            self.assertIn("positive", invoke("--plan", "--max-tuple-mib", "0").stderr)
            self.assertFalse(out.exists())
            (data / "snapshots/80.tsv").write_text("")
            bad = invoke("--plan")
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("snapshot changed", bad.stderr)
            self.assertEqual(bad.stdout, "")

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
            config = out / "run.json"
            settings = json.loads(config.read_text())
            self.assertEqual(settings["generator"], "python-sample")
            config.write_text(json.dumps(dict(settings, generator="other")))
            bad = subprocess.run(cmd + ["--resume"], capture_output=True, text=True)
            self.assertIn("settings or binary changed", bad.stderr)
            config.write_text(json.dumps(settings))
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
                   "--data", str(data), "--repeats", "2", "--binary", str(BINARY), "--max-tuple-mib", "2"]
            subprocess.run(cmd, check=True, stdout=subprocess.PIPE, env=dict(os.environ, TRIGUARD_MAX_TUPLE_MIB="0"))
            self.assertEqual(json.loads((output / "run.json").read_text())["max_tuple_mib"], 2)
            with (output / "comparison.csv").open() as f:
                results = list(csv.DictReader(f))
            self.assertEqual([r["E"] for r in results], ["0", "3", "4"])
            self.assertTrue(all(r["speedup"] == r["sectric_overhead_pct"] == "" for r in results))
            with (output / "overall.csv").open() as f:
                overall, = csv.DictReader(f)
            self.assertEqual((overall["datasets"], overall["settings"], overall["n_speedup"]), ("1", "3", "0"))
            self.assertEqual(overall["mean_sectric_overhead_pct"], "")
            subprocess.run([sys.executable, str(ROOT / "scripts/plot.py"), "--out", str(output), "--tex-only"],
                           check=True, stdout=subprocess.PIPE)
            self.assertTrue((output / "breakdown-communication.tex").is_file())
            (data / "snapshots/4.tsv").write_text("")
            proc = subprocess.run(cmd + ["--resume"], text=True, capture_output=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("snapshot changed", proc.stderr)


if __name__ == "__main__":
    unittest.main()
