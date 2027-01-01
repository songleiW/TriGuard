import gzip
import hashlib
import io
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import prepare


class PrepareTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.src = self.base / "input.txt"
        self.out = self.base / "output"

    def run_cli(self, dataset, *args, error=None):
        cmd = [sys.executable, str(ROOT / "scripts/prepare.py"), "--out", str(self.out),
               "--dataset", dataset, *map(str, args)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if error:
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(error, proc.stderr)
            return
        self.assertEqual(proc.returncode, 0, proc.stderr)
        manifest = json.loads((self.out / "manifest.json").read_text())
        self.assertEqual(json.loads(proc.stdout)["active_edges"], manifest["active_edges"])
        return manifest

    def test_order_duplicates_boundary_and_reciprocal(self):
        src = self.base / "stream.txt.gz"
        with gzip.open(src, "wt") as writer:
            writer.write("# header\n40 10 4\n10 40 3\n20 40 2\n10 40 4\n40 10 5\n20 20 7\n")
        data = self.run_cli("mathoverflow", "--input", src, "--at", 4, "--windows", 1, 2, 3, "--domain", 20)
        self.assertEqual((data["K"], data["vertices"], data["self_loops_removed"]), (20, 3, 1))
        self.assertEqual((data["input_records"], data["directed_events"], data["events"]), (6, 6, 5))
        self.assertEqual((data["source_vertices"], data["destination_vertices"]), (3, 3))
        self.assertEqual(data["active_edges"], {"1": 2, "2": 2, "3": 3})
        stream = (self.out / "stream.tsv").read_bytes()
        self.assertEqual(stream, b"2\t0\t2\n1\t0\t3\n0\t1\t4\n1\t0\t4\n0\t1\t5\n")
        self.assertEqual(data["stream_sha256"], hashlib.sha256(stream).hexdigest())
        self.assertEqual((self.out / "snapshots/2.tsv").read_text(), "0\t1\t4\n1\t0\t4\n")
        self.assertEqual((self.out / "snapshots/3.tsv").read_text(), "2\t0\t2\n0\t1\t4\n1\t0\t4\n")

    def test_snapshots_match_independent_per_window_filter(self):
        rng = random.Random(5)
        rows = [(*rng.sample(range(7), 2), rng.randrange(40)) for _ in range(200)]
        rows.sort(key=lambda r: r[2])
        windows = [1, 28, 10, 14, 100]
        for t in (0, 17, 39, 43):
            folder = self.base / str(t)
            result = prepare.snapshots(rows, t, windows, folder)
            for w in windows:
                expected = {}
                for x, y, when in rows:
                    if t - w < when <= t:
                        expected.pop((x, y), None)
                        expected[x, y] = when
                path = folder / f"{w}.tsv"
                self.assertEqual(path.read_text(), "".join(f"{x}\t{y}\t{when}\n" for (x, y), when in expected.items()))
                snapshot = result[str(w)]
                count = sum(t - w < when <= t for _, _, when in rows)
                self.assertEqual(snapshot["events"], count)
                self.assertEqual(snapshot["duplicates_removed"], count - len(expected))
                self.assertEqual(snapshot["E"], len(expected))
                self.assertEqual(snapshot["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_reddit_files_and_timezones(self):
        header = "SOURCE_SUBREDDIT\tTARGET_SUBREDDIT\tPOST_ID\tTIMESTAMP\tPOST_LABEL\tPROPERTIES\n"
        title = self.base / "title.tsv"
        self.src.write_text(header + "alpha\tbeta\tid1\t2014-01-01 00:00:01\t1\t0.1\n")
        title.write_text(header + "beta\talpha\tid2\t2014-01-01T01:00:01+01:00\t-1\t0.2\n")
        data = self.run_cli("reddit", "--input", self.src, title)
        self.assertEqual((data["K"], data["events"], data["t"]), (2, 2, 1388534401))
        self.assertEqual(data["windows"], [20000, 40000, 60000, 80000, 100000])
        self.assertEqual((self.out / "stream.tsv").read_text(), "0\t1\t1388534401\n1\t0\t1388534401\n")

    def test_reddit_counts_distinct_endpoints_and_data_rows(self):
        header = "SOURCE_SUBREDDIT\tTARGET_SUBREDDIT\tTIMESTAMP\n"
        title = self.base / "title.tsv"
        self.src.write_text(header + "a\tb\t2014-01-01 00:00:00\n\n# ignored\na\tc\t2014-01-01 00:00:01\n")
        title.write_text(header + "a\tb\t2014-01-01 00:00:02\n")
        data = self.run_cli("reddit", "--input", self.src, title, "--windows", 2, 3)
        self.assertEqual([s["input_records"] for s in data["sources"]], [2, 1])
        self.assertEqual((data["input_records"], data["directed_events"]), (3, 3))
        self.assertEqual((data["source_vertices"], data["destination_vertices"]), (1, 2))
        self.assertEqual((data["vertices"], data["K"]), (3, 3))
        self.assertEqual(data["snapshots"]["2"]["duplicates_removed"], 0)
        self.assertEqual(data["snapshots"]["3"]["duplicates_removed"], 1)

    def test_dblp_requires_explicit_conversion(self):
        self.src.write_text("# directed conversion required\n11 33\n33 99\n")
        self.run_cli("dblp", "--input", self.src, error="--dblp-map")
        self.assertFalse(self.out.exists())
        self.run_cli("dblp", "--download", error="--dblp-proxy")
        data = self.run_cli("dblp", "--input", self.src, "--dblp-proxy", "bidirectional", "--windows", 1, 2)
        self.assertEqual((data["input_records"], data["directed_events"], data["events"]), (2, 4, 4))
        self.assertEqual(data["active_edges"], {"1": 2, "2": 4})
        self.assertEqual((data["t"], data["clock"], data["dblp_proxy"]), (2, "row-index", "bidirectional"))

    def test_dblp_mapping_order_and_validation(self):
        self.src.write_text("# from to\n11 33\n33 99\n")
        mapping = self.base / "conversion.txt"
        args = ("--input", self.src, "--dblp-map", mapping)
        mapping.write_text("1 reverse 10\n")
        self.run_cli("dblp", *args, error="entry for row 2")
        mapping.write_text("1 reverse 10\n2 bidirectional 5\n")
        data = self.run_cli("dblp", *args)
        self.assertEqual((data["input_records"], data["directed_events"]), (2, 3))
        self.assertEqual((data["events"], data["t"], data["dblp_proxy"]), (3, 10, None))
        self.assertEqual((self.out / "stream.tsv").read_text(), "0\t2\t5\n2\t0\t5\n0\t1\t10\n")

    def test_input_stream_and_empty_window(self):
        self.src.write_text("9 10 7\n11 10 9\n")
        self.out.mkdir()
        self.run_cli("dblp", "--input", self.src, "--windows", 0, error="positive")
        self.run_cli("dblp", "--input", self.src, "--domain", 2, error="domain")
        self.run_cli("dblp", "--input", self.src, "--domain", 2**32 + 1, error="domain")
        data = self.run_cli("dblp", "--input", self.src, "--at", 1, "--windows", 4)
        self.assertEqual(data["active_edges"], {"4": 0})
        self.assertEqual((self.out / "snapshots/4.tsv").read_bytes(), b"")
        self.run_cli("dblp", "--input", self.src, error="new or empty")

    def test_download_and_provenance_offline(self):
        payload = gzip.compress(b"21 31 3\n")
        url = "https://snap.stanford.edu/data/sx-askubuntu.txt.gz"
        response = io.BytesIO(payload)
        response.geturl = lambda: url
        response.headers = {"Content-Length": str(len(payload))}
        args = SimpleNamespace(dataset="askubuntu", download=True, format="auto",
                               dblp_proxy=None, dblp_map=None, at=None, domain=None, windows=[1])
        self.out.mkdir()
        with patch("urllib.request.urlopen", return_value=response) as opener:
            data = prepare.prepare(args, self.out)
        opener.assert_called_once_with(url, timeout=120)
        self.assertEqual(data["sources"][0]["url"], url)
        self.assertEqual(data["sources"][0]["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(data["active_edges"], {"1": 1})


if __name__ == "__main__":
    unittest.main()
