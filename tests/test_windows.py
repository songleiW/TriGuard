import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import windows


class WindowTests(unittest.TestCase):
    def test_maxima_against_all_integer_endpoints(self):
        rng = random.Random(13)
        widths = [1, 2, 5, 20]
        for _ in range(20):
            rows = [(*rng.sample(range(5), 2), rng.randrange(18)) for _ in range(45)]
            rows.sort(key=lambda r: r[2])
            result = windows.maxima(rows, widths)
            for w in widths:
                counts = [len({(u, v) for u, v, time in rows if t - w < time <= t}) for t in range(18)]
                self.assertEqual(result[w], {"max_E": max(counts), "earliest_t": counts.index(max(counts))})

    def test_empty_and_invalid_windows(self):
        self.assertEqual(windows.maxima([], [1]), {1: {"max_E": 0, "earliest_t": None}})
        for widths in ([], [0], [2, 2]):
            with self.assertRaises(ValueError):
                windows.maxima([], widths)

    def test_cli_checks_entire_stream_and_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "edges.tsv"
            source.write_text("0 1 1\n1 0 2\n0 1 3\n2 1 3\n1 0 4\n")
            out = Path(tmp) / "graph"
            subprocess.run([sys.executable, str(SCRIPTS / "prepare.py"), "--dataset", "mathoverflow",
                            "--input", str(source), "--out", str(out), "--windows", "1", "2", "--at", "1"],
                           check=True, capture_output=True)
            cmd = [sys.executable, str(SCRIPTS / "windows.py"), "--data", str(out)]
            result = json.loads(subprocess.check_output(cmd))
            self.assertEqual(result["maxima"]["1"], {"max_E": 2, "earliest_t": 3})
            self.assertEqual(result["maxima"]["2"], {"max_E": 3, "earliest_t": 3})
            custom = json.loads(subprocess.check_output(cmd + ["--windows", "5"]))
            self.assertEqual(custom["maxima"], {"5": {"max_E": 3, "earliest_t": 3}})
            with (out / "stream.tsv").open("a") as stream:
                stream.write("1 2 5\n")
            bad = subprocess.run(cmd, capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("differs from the manifest", bad.stderr)


if __name__ == "__main__":
    unittest.main()
