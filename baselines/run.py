import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack

MASK = (1 << 32) - 1
HERE = Path(__file__).resolve().parent


def snapshot(path):
    edges = []
    seen = set()
    for i, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        u, v, _ = map(int, line.split())
        if u == v or min(u, v) < 0 or (u, v) in seen:
            raise ValueError(f'line {i}: invalid snapshot, check loops, duplicates and IDs')
        edges.append((u, v))
        seen.add((u, v))
    return edges


def signed(x):
    return ((x + (1 << 31)) & MASK) - (1 << 31)


def inputs(folder, edges, bits):
    with ExitStack() as stack:
        files = [stack.enter_context((folder / f'Input-P{p}-0').open('w')) for p in range(3)]
        for field in (0, 1):
            for j in range(bits):
                for edge in edges:
                    a, b = secrets.randbits(32), secrets.randbits(32)
                    bit = (edge[field] >> j) & 1
                    for f, x in zip(files, (a, b, bit - a - b)):
                        f.write(f'{signed(x)}\n')


class Workers:
    def __init__(self, cwd, timeout, env=None):
        self.cwd, self.env = cwd, env
        self.end = time.monotonic() + timeout if timeout else None
        self.running = []

    def __enter__(self):
        return self

    def launch(self, args):
        log = tempfile.TemporaryFile(dir=self.cwd)
        try:
            proc = subprocess.Popen(args, cwd=self.cwd, env=self.env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT)
        except BaseException:
            log.close()
            raise
        self.running.append((proc, log))
        return proc

    def read(self, worker):
        timeout = max(0, self.end - time.monotonic()) if self.end else None
        worker.wait(timeout=timeout)
        i = next(i for i, (p, _) in enumerate(self.running) if p is worker)
        _, log = self.running.pop(i)
        with log:
            log.seek(0)
            result = log.read().decode(errors='replace')
        if worker.returncode:
            hint = ' Build with -DRING_SIZE=32.' if 'DRING_SIZE' in result else ''
            raise RuntimeError(f'{Path(worker.args[0]).name} failed ({worker.returncode}).{hint}')
        return result

    def __exit__(self, *args):
        for proc, _ in self.running:
            if proc.poll() is None:
                proc.kill()
        for proc, log in self.running:
            proc.wait()
            log.close()


def field(pattern, data, name):
    values = re.findall(pattern, data)
    if len(values) != 1:
        raise ValueError(f'expected one {name} in protocol output, found {len(values)}')
    return values[0]


def decode_mp(logs):
    results = {}
    for name in ('cycle', 'flow'):
        x = int(field(rf'TG_{name}_MASKED=(-?\d+)', logs[0], name))
        y = int(field(rf'TG_{name}_MASK=(-?\d+)', logs[1], name))
        results[name] = (x - y) & MASK
    mb = float(field(r'Global data sent = ([\d.eE+-]+) MB', logs[0], 'aggregate traffic'))
    times = [float(field(r'(?m)^Time = ([\d.eE+-]+) seconds', log, 'elapsed time')) for log in logs]
    results.update(server_bytes=round(mb * 1_000_000), runtime_s=max(times), party_times_s=times)
    return results


def mp_spdz(root, edges, vertices, tmp, timeout):
    binary = root / 'replicated-ring-party.x'
    if not binary.is_file() or not (root / 'compile.py').is_file():
        raise ValueError('Build replicated-ring-party.x and point --root at MP-SPDZ.')
    n, bits = len(edges), max(1, (vertices - 1).bit_length())
    if bits > 31 or n**3 >= 1 << 64:
        raise ValueError('snapshot outside the supported ring size')
    src = tmp / 'Programs' / 'Source'
    src.mkdir(parents=True)
    shutil.copyfile(HERE / 'triangles.mpc', src / 'tgtriple.mpc')
    player = tmp / 'Player-Data'
    player.mkdir()
    for pattern in ('P*.pem', 'P*.key', '*.0'):
        for f in (root / 'Player-Data').glob(pattern):
            (player / f.name).symlink_to(f)
    inputs(player, edges, bits)
    command = [sys.executable, str(root / 'compile.py'), '-M', '-R', '32', 'tgtriple', str(n), str(bits)]
    compiled = subprocess.run(command, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if compiled.returncode:
        raise RuntimeError(compiled.stdout.decode(errors='replace')[-2000:])
    env = dict(os.environ)
    for key in ('DYLD_LIBRARY_PATH', 'LD_LIBRARY_PATH'):
        env[key] = os.pathsep.join(filter(None, [str(root), env.get(key)]))
    port = str(12000 + secrets.randbelow(27000))
    start = time.monotonic()
    with Workers(tmp, timeout, env) as group:
        procs = [group.launch([str(binary), str(p), f'tgtriple-{n}-{bits}', '-pn', port,
                               '-h', '127.0.0.1', '-OF', '.']) for p in range(3)]
        result = decode_mp([group.read(p) for p in procs])
    result.update(wall_s=time.monotonic()-start, bits=bits, protocol='replicated-ring-32')
    return result


def project(edges, vertices=None):
    keys = sorted({vid for edge in edges for vid in edge})
    mapping = {u: i for i, u in enumerate(keys)}
    graph = [set() for _ in range(vertices if vertices is not None else len(keys))]
    for u, v in edges:
        a, b = mapping[u], mapping[v]
        graph[a].add(b)
        graph[b].add(a)
    return graph


def sectric_query(binary, tmp, name, v, adj, vertices, degree, timeout):
    def launch(role, key, target):
        return jobs.launch([str(binary), key, str(target), '--role', str(role), '--name', name,
                            '--num_d', str(degree), '--num_v', str(vertices)])

    with Workers(tmp, timeout) as jobs:
        client = launch(1, '--idx', v)
        for i in range(0, len(adj), 50):
            peers = [launch(2, '--neighbor', nbr) for nbr in adj[i:i+50]]
            for peer in peers:
                jobs.read(peer)
        server = launch(0, '--idx', v)
        log = jobs.read(client)
        jobs.read(server)
    count = int(field(r'The local triangle counting result is\s+(\d+)', log, 'local count'))
    if count > len(adj) * (len(adj)-1) // 2:
        raise ValueError('invalid local count returned by Sectric')
    return count


def sectric(root, edges, vertices, tmp, epsilon, timeout):
    binary = root / 'bin' / 'gcf_psi'
    if not binary.is_file():
        raise ValueError('Build bin/gcf_psi and point --root at Sectric.')
    graph = project(edges, vertices)
    size = len(graph)
    if not size:
        raise ValueError('provide --vertices to set the vertex domain of an empty snapshot')
    degree = max(map(len, graph))
    links = sum(map(len, graph)) // 2
    name = f'tg_{size}_{links}_{degree}'
    folder = tmp / 'data' / ('neighbor_files_' + name)
    folder.mkdir(parents=True)
    for v, adj in enumerate(graph):
        if adj:
            (folder / f'neighbor_{v}.txt').write_text(''.join(f'{u}\n' for u in sorted(adj)))
    rate = epsilon / size
    rand = secrets.SystemRandom()
    start = time.monotonic()
    noisy_sum = 0.0
    for v, adj in enumerate(graph):
        count = 0
        if len(adj) >= 2:
            count = sectric_query(binary, tmp, name, v, sorted(adj), size, degree, timeout)
        # A difference of independent exponentials has a Laplace distribution.
        noisy_sum += count + rand.expovariate(rate) - rand.expovariate(rate)
    return dict(cycle=None, flow=None, noisy_undirected=noisy_sum / 3,
                epsilon=epsilon, per_query_epsilon=rate, queries=size, undirected_edges=links,
                sectric_invocations=sum(len(row) >= 2 for row in graph),
                runtime_s=time.monotonic()-start, server_bytes=None,
                protocol='sectric-local-with-collector-noise')


def main():
    parser = argparse.ArgumentParser(description='Benchmark a single directed snapshot.')
    parser.add_argument('--snapshot', required=True, type=Path)
    parser.add_argument('--root', required=True, type=Path, help='built dependency checkout')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--method', required=True, choices=['mp-spdz', 'sectric'])
    parser.add_argument('--epsilon', type=float, default=1.0)
    parser.add_argument('--vertices', type=int, help='public domain size K, including isolated vertices')
    parser.add_argument('--timeout', type=float, help='seconds per MP-SPDZ job or per Sectric vertex')
    args = parser.parse_args()
    if not (0 < args.epsilon < math.inf) or (args.timeout is not None and not 0 < args.timeout < math.inf):
        parser.error('epsilon and timeout must be positive and finite')
    edges = snapshot(args.snapshot)
    domain = max((max(edge) for edge in edges), default=-1) + 1
    if args.vertices is not None and args.vertices < max(domain, 1):
        parser.error('--vertices must be positive and cover every ID')
    root = args.root.resolve()
    if args.output.resolve() == args.snapshot.resolve():
        parser.error('output must be distinct from the input snapshot')
    with tempfile.TemporaryDirectory(prefix='tg-baseline-') as folder:
        tmp = Path(folder)
        if args.method == 'mp-spdz':
            result = mp_spdz(root, edges, args.vertices or max(1, domain), tmp, args.timeout)
        else:
            result = sectric(root, edges, args.vertices, tmp, args.epsilon, args.timeout or 3600)
    binary = root / ('replicated-ring-party.x' if args.method == 'mp-spdz' else 'bin/gcf_psi')
    result.update(method=args.method, E=len(edges),
                  executable_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                  snapshot_sha256=hashlib.sha256(args.snapshot.read_bytes()).hexdigest())
    report = json.dumps(result, indent=2, allow_nan=False) + '\n'
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))
