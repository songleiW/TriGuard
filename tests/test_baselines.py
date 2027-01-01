import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts.demo import events

SCRIPT = Path(__file__).resolve().parents[1] / 'baselines' / 'run.py'
SPEC = importlib.util.spec_from_file_location('baseline_runner', SCRIPT)
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)
G6 = [(u, v) for u, v, t in events() if t <= 6]


class Baselines(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.tmp = Path(work.name)

    def test_private_inputs(self):
        runner.inputs(self.tmp, G6, 3)
        streams = [(self.tmp / f'Input-P{p}-0').read_text().splitlines() for p in range(3)]
        values = [sum(map(int, row)) & 0xffffffff for row in zip(*streams)]
        expected = [(uv[i] >> j) & 1 for i in range(2) for j in range(3) for uv in G6]
        self.assertEqual(expected, values)

    def test_invalid_snapshots(self):
        data = self.tmp / 'snap.tsv'
        for bad in ['0 0 7', '-1 0 7', '0 1 7\n0 1 8', '1 2']:
            with self.subTest(bad=bad):
                data.write_text(bad)
                with self.assertRaises(ValueError):
                    runner.snapshot(data)

    def test_projection(self):
        graph = runner.project([(7, 4), (4, 7), (3, 4)], 8)
        self.assertEqual(graph, [{1}, {0, 2}, {1}] + [set()] * 5)

    def test_noise_and_global_aggregation(self):
        path = self.tmp / 'bin'
        path.mkdir()
        (path / 'gcf_psi').touch()
        edges = [(0, 1), (1, 0), (1, 2), (2, 0)]
        with patch.object(runner, 'sectric_query', return_value=1) as query, \
                patch.object(runner.secrets, 'SystemRandom') as rand:
            rand.return_value.expovariate.side_effect = [1, 2, 2, 3, 4, 1, 2, 2]
            data = runner.sectric(self.tmp, edges, 4, self.tmp, 1.0, 60)
        self.assertEqual(query.call_count, 3)
        self.assertAlmostEqual(data['noisy_undirected'], 4/3)
        self.assertEqual(data['per_query_epsilon'], 0.25)
        self.assertIsNone(data['cycle'])
        self.assertIsNone(data['server_bytes'])

    def test_missing_metrics(self):
        with self.assertRaises(ValueError):
            runner.decode_mp(['TG_cycle_MASKED=1', 'TG_cycle_MASK=-1', ''])

    def execute(self, method, root, edges):
        data = self.tmp / 'snap.tsv'
        data.write_text(''.join(f'{u}\t{v}\t{i}\n' for i, (u, v) in enumerate(edges)))
        target = self.tmp / 'run.json'
        subprocess.run([sys.executable, str(SCRIPT), '--snapshot', str(data), '--method', method,
                        '--output', str(target), '--root', root, '--timeout', '300'], check=True)
        return json.loads(target.read_text())

    @unittest.skipUnless(os.getenv('MP_SPDZ_ROOT'), 'set MP_SPDZ_ROOT for the three-party test')
    def test_ring(self):
        complete = [(a, b) for a in range(3) for b in range(3) if a != b]
        for edges, counts in [(G6, (1, 1)), (complete, (2, 6)), ([], (0, 0))]:
            with self.subTest(edges=edges):
                data = self.execute('mp-spdz', os.environ['MP_SPDZ_ROOT'], edges)
                self.assertEqual((data['cycle'], data['flow']), counts)
                self.assertGreater(data['runtime_s'], 0)
                self.assertGreater(data['server_bytes'], 0)

    @unittest.skipUnless(os.getenv('SECTRIC_ROOT'), 'set SECTRIC_ROOT for the gcf_psi test')
    def test_sectric(self):
        data = self.execute('sectric', os.environ['SECTRIC_ROOT'], G6)
        self.assertEqual(data['queries'], 5)
        self.assertEqual(data['undirected_edges'], 6)
        self.assertGreater(data['runtime_s'], 0)
        self.assertIsNone(data['flow'])
        self.assertIsNone(data['server_bytes'])


if __name__ == '__main__':
    unittest.main()
