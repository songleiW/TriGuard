# TriGuard

**Enabling Oblivious Triangle Counting for Streaming Graphs**

TriGuard counts directed cycle and flow triangles in a sliding window. The graph owner uploads secret shares of each edge once. The servers derive a one-hot representation for each snapshot and reuse the stored endpoint shares across queries. Only the owner reconstructs the two counts.

[Full paper](TriGuard_full_version.pdf) · [Quick start](#quick-start) · [Protocol](#how-the-encoding-works) · [Experiments](#experiments) · [Baselines](#external-baselines) · [Metrics](#measurement-boundaries)

Start with `make verify` for an offline check. Run `make demo` to follow the example in Figure 4 or `make ablation` for the encoding experiment in Section 10.3. The [experiment guide](#experiments) maps each command to the paper and its output files. The scripts generate synthetic inputs locally and read real-world snapshots from a directory you prepare.

## Quick start

Run from the repository root. The example and tests work offline with a C++17 compiler, CMake 3.16+, Make, Python 3.8+ and OpenSSL's crypto library (1.1.1 or newer, 3.x recommended). Python scripts use the standard library. Linux and macOS are supported. On Windows, use WSL2 or Docker.

**Ubuntu 24.04**

```sh
sudo apt-get update
sudo apt-get install -y build-essential cmake libssl-dev python3 ca-certificates iproute2 util-linux
make verify
```

**macOS with the Command Line Tools and Homebrew**

```sh
brew install cmake openssl@3 python
make verify OPENSSL_ROOT_DIR="$(brew --prefix openssl@3)"
```

**Docker**

```sh
docker build -t triguard .
docker run --rm --network none triguard
docker run --rm --network none triguard make verify
```

The default container runs the two example queries. To keep output files, mount a writable folder at `/artifact/runs` and pass `--user "$(id -u):$(id -g)"` when launching an experiment script directly. The core image excludes raw datasets, third-party baseline builds and TeX.

`make verify` builds the executable, runs the tests, checks the example, runs 16 small trials in a temporary directory, regenerates CSV files and exports a plot source. Tests that require external executables are conditional. For a native build without tests use `make build`.

### Two overlapping windows

Run `make demo` to evaluate the two snapshots from Figures 2 and 4. The [example stream](scripts/demo.py) uses zero-based IDs, `K = 8` and `W = 6`. Each query emits one JSON record.

| Snapshot | Active edges `E` | Width `B` | `cycle` | `flow` | `uploaded_edges` |
| --- | ---: | ---: | ---: | ---: | ---: |
| G₆ | 6 | 6 | 1 | 1 | 6 |
| G₇ | 6 | 6 | 0 | 2 | 1 |

In G₇, the new edge `v₂ → v₁` makes `v₁` a candidate. Its latest outgoing edge, `v₁ → v₄`, now has rank 5. The servers use column 5 for `v₁` in both neighbor vectors for `v₂ → v₄`. The owner uploads only the new edge. The servers reuse the shares of the five surviving edges.

## How the encoding works

Let `K` be the public vertex domain size and `E` the number of active edges. The owner shares `2⌈log₂ K⌉` endpoint bits per edge. The servers build the one-hot messages for the active snapshot. A vertex can witness a directed triangle only if it has both an incoming edge and an outgoing edge.

* **Full** uses the original ID columns and width `K`.
* **Recompute** and **Reuse** use width `B = min(E, K)`. For `E < K`, a candidate receives the arrival rank of its latest outgoing edge in the window. The label uses `⌈log₂(E + 1)⌉` bits, reserving zero for non-candidates. All copies of a candidate use the same column.
* **Reuse** retains the source permutation for out-neighbor aggregation. **Recompute** generates the order again. For `E ≥ K` both use the original ID columns and skip label assignment.

For an edge `u → v`, the cycle witnesses are `in(u) ∩ out(v)` and the flow witnesses are `out(u) ∩ in(v)`. The encoding preserves both intersection sizes. The owner divides the cycle sum by three because each cycle contributes once per edge.

| Paper | Code | Invariant |
| --- | --- | --- |
| `3`, `4` | [rss.hpp](src/rss.hpp), [rss.cpp](src/rss.cpp) | A party holds two consecutive additive components in the 32-bit ring |
| `5`, `6` | [main.cpp](src/main.cpp), `Snapshot::prepare` in [protocol.cpp](src/protocol.cpp) | Previously uploaded endpoint bits remain unchanged |
| `6` | `Snapshot::labels`, `prefix_layer` and `expand` | Each candidate has one column and all its copies inherit it |
| `7` and Appendix A | `Snapshot::aggregate_both` | The first vertex copy carries the aggregate after adjacent differencing |
| `8` and Appendices B–C | `Snapshot::copy` and `count` | Two gated reverse passes precede two dot products per edge |
| `9` and Appendix D | `RSS::reshare`, `stable_order`, `apply` and `shuffle` | Fresh masks for every invocation, including a reused sorting order |
| `10` | `query`, `print_result` and [experiments.py](scripts/experiments.py) | All four stage totals come from the same query |

A multi-query invocation uploads up to the largest time requested so far. Each server retains its local history and uses binary search on the public timestamps to select `(T-W,T]` for a query. This permits later queries about earlier windows. Storage for this replay mode grows with the uploaded prefix. The executable processes a finite timestamped file. It does not garbage-collect expired history.

## Input and output

The input is a whitespace-separated text file with one `source destination timestamp` record per line. IDs lie in `[0,K)`. Timestamps are nonnegative integers in nondecreasing order. File order breaks ties. Blank lines and lines beginning with `#` are ignored.

| Option | Meaning |
| --- | --- |
| `--input FILE` | Stream retained by the owner |
| `--vertices K` | Public ID domain, between 2 and 2³² |
| `--query T:W` | Select `T-W < timestamp <= T` with positive `W`. Repeat the flag to reuse the uploaded records |
| `--variant full` | Original ID columns, width `K` |
| `--variant recompute` | Snapshot columns when `E < K`, regenerate the source order during aggregation |
| `--variant reuse` | Default. Apply the shared source permutation again with fresh masks |
| `--scan parallel` | Default. Parallel prefix composition for assigning witness labels |
| `--scan sequential` | Evaluate the label recurrence in order |
| `--max-tuple-mib M` | Limit both dense tuple buffers together to `M` MiB per server, default 1024 |

The secure protocol expects a loop-free snapshot with at most one active copy of each ordered pair. Both directions may coexist. A repeated pair outside the active window is allowed. The native executable checks these assumptions before sharing data. For raw streams with repeated interactions, [prepare.py](scripts/prepare.py) retains the latest occurrence of each ordered pair per snapshot. For exact counting in the 32-bit ring, the executable checks `E³ < 2⁶⁴` before starting the workers (Appendix C). An empty window returns zero for `B` and both counts.

`cycle` and `flow` are integer counts. `uploaded_edges` and `upload_bytes` refer to newly shared records. `runtime_s` covers the four protocol stages on the slowest server. `server_bytes` sums payload bytes sent by all three servers. `tuple_bytes` measures the two dense table allocations on one server. `stages` includes separate timing, byte, round, non-sort re-sharing and sort counters. [Measurement boundaries](#measurement-boundaries) specify exclusions.

## Experiments

Run commands from the repository root and use a fresh directory for each run. The experiment driver accepts `--resume` with the original settings, binaries and inputs. Git and Docker exclude local builds, datasets and generated outputs.

| Paper item | Entry point | What to inspect |
| --- | --- | --- |
| Sections 5–8 | `make demo` | Two snapshots, one new upload and both counts |
| Section 10.1 | [prepare.py](scripts/prepare.py) and `compare --plan` | Input hashes in `manifest.json`, time units, active edges and buffer requirements in the plan |
| Section 10.2, Figures 7–8 | [experiments.py](scripts/experiments.py) `compare` | Per-snapshot runtime and total server traffic on matching windows |
| Section 10.3, Table 2 and Figure 9 | `make ablation` | Vector width, permutation reuse and the two label scans on identical prefixes |

### Effect of snapshot-specific encoding (Section 10.3)

```sh
make ablation
```

This offline experiment builds the executable and writes results to `runs/ablation`. The default run uses local loopback. For a separate run with the [Linux network settings](#measurement-boundaries) from Section 10.1, use `sh scripts/network.sh make ablation OUT=runs/shaped`.

The generator fixes `K = 256` and uses 20 MT19937 streams with seeds 0–19. Each starts with `0 → 1`, `1 → 2`, `2 → 0` and `0 → 2`. The remaining ordered pairs are sampled without replacement, excluding self-loops. The nine prefixes have `E = 32, 64, 128, 192, 251, 252, 255, 256, 512`.

The driver runs Full, Recompute and Reuse with a parallel label scan where applicable, then runs Reuse with a sequential scan. It checks both counts on all 180 snapshots by neighbor-set intersection and direct enumeration of two-hop paths. Before writing the summaries, it checks all 720 trial records for matching streams, new uploads, vector widths, tuple buffers, sort counts and re-sharings during copying and counting.

| File | Contents |
| --- | --- |
| `run.json` | Seed, generator, number of trials, platform, binary hash and Linux loopback queue settings when available |
| `raw.jsonl` | One record per query, including both triangle counts, uploads, runtime and protocol counters |
| `ablation.csv` | Medians for each of the 36 combinations of prefix size, variant and scan |
| `ablation.tex` | A booktabs fragment with the columns of Table 2 and one row per prefix size |
| `scan.tex` | A standalone PGFPlots figure comparing the two scans at the seven sizes in Figure 9 |

#### Checking the comparisons

Use the same `E` and stream prefix on both sides of each comparison. The following checks use the operation counts in Section 10.3.

| Comparison | Where to look | Check |
| --- | --- | --- |
| Full vs. Recompute at `E = 64` | `ablation.csv` and `breakdown.csv` | `B` drops from 256 to 64. Copying requires `4(3E − 1)B` scalar re-sharings, giving 195,584 and 48,896 respectively |
| Recompute vs. Reuse at `E = 64` | `sorts` in `ablation.csv` | Both use 64 columns. Reuse generates seven composite orders instead of eight |
| Sequential vs. parallel Reuse at `E = 128` | `secPrep` rows in `breakdown.csv` | Subtract the 65,024 expansion re-sharings from `reshares`. The label scan uses 6,528 re-sharings sequentially and 10,269 in parallel |
| All variants at `E = 256` and `512` | `B` and `reshares` in `ablation.csv` | All use 256 ID columns and skip the label scan |

**Permutation reuse.** Use `sorts` to check the single source-order generation saved in Section 10.3. The report separates this operation from its communication cost. In [`RSS::stable_order`](src/rss.cpp), each key bit requires a radix pass. At `K = 256`, the key has eight ID bits and one tuple flag. Each pass takes eight rounds, including the shuffle phases. Keep these implementation-level round and traffic counters separate from the permutation costs reported in Table 2.

The scan plot uses `100 × (1 − Reuse / Full)` on unrounded median runtimes. Negative values indicate a slowdown. The plot omits `E = 251` and `252`, as in Figure 9. The driver times each configuration independently, including the two sizes where all variants follow Full.

For a short run, use `python3 scripts/experiments.py ablation --streams 1 --out runs/short` after `make build`. Set `--seed` to select the first stream seed. To verify a saved run and rebuild its outputs without running the protocol again, use the following commands. Omit `--tex-only` to compile the figure with `pdflatex` and PGFPlots.

```sh
python3 scripts/experiments.py summarize --out runs/ablation
python3 scripts/table.py --out runs/ablation
python3 scripts/plot.py --out runs/ablation --tex-only
```

### Prepare temporal inputs (Section 10.1)

The [preparation script](scripts/prepare.py) accepts local files or fetches public files from [SNAP](https://snap.stanford.edu/data/) when given `--download`. It assigns dense IDs, removes loops and retains the most recent event for each ordered pair in each window. Each `manifest.json` records source hashes, input rows, directed events, removed loops, distinct source and destination counts, their union, the ID domain and the time convention. Per-window entries give the event count, duplicates removed, final `E` and snapshot hash.

```sh
for dataset in mathoverflow reddit askubuntu; do
    python3 scripts/prepare.py --dataset "$dataset" --download --out "data/$dataset"
done
python3 scripts/windows.py --data data/mathoverflow
```

MathOverflow and Ask Ubuntu use interaction timestamps. Reddit combines body and title hyperlinks and converts timestamps to UTC seconds. Pass `--input FILE` in place of `--download` for local files. For local directed triples, use `--format triples`. The default endpoint is the latest timestamp. The default widths are 20,000 through 100,000 seconds in steps of 20,000. Set `--at T`, `--windows W1 W2 ...` and `--domain K` to match a particular experiment. The window audit checks attainable active edge counts across query times.

For Reddit, `source_vertices` counts 55,863 sources. The ID domain includes destination-only vertices, giving 67,180 distinct endpoints across the two files. The files have 858,490 lines including two headers. The manifest records the 858,488 data rows in `input_records`. Use `K` and the per-window `E` from the manifest when comparing methods.

For temporal DBLP, provide the directed timestamped stream. Replace the input path below with its location.

```sh
python3 scripts/prepare.py --dataset dblp --input /path/to/dblp.tsv --format triples --out data/dblp
```

The public SNAP DBLP graph is static and undirected. With `--download`, supply a `--dblp-map FILE` containing one-based row number, direction (`as-listed`, `reverse` or `bidirectional`) and timestamp for each edge. The optional `--dblp-proxy as-listed` uses row order as time and labels the output accordingly. Keep proxy runs separate from temporal DBLP experiments.

### Performance evaluation and comparison (Section 10.2)

Build the executable with `make build` and begin with one prepared input. The comparison driver runs TriGuard alone by default. Each prepared snapshot is a separate invocation. Use multiple `--query` flags on the native executable to study upload reuse.

```sh
python3 scripts/experiments.py compare --data data/mathoverflow --plan
python3 scripts/experiments.py compare --data data/mathoverflow --out runs/mathoverflow
python3 scripts/plot.py --out runs/mathoverflow --tex-only
```

`--plan` validates the snapshots without launching a protocol. It prints the clock, `t`, `W`, `K`, `E`, `B`, the two tuple buffers per server and the number of unordered edge triples for MP-SPDZ. The default buffer cap is 1,024 MiB per server. Set `--max-tuple-mib M` or `TRIGUARD_MAX_TUPLE_MIB` to change it. Allow additional RAM for all three processes, temporary storage and the baseline. Check the cubic triple count before scheduling large runs.

After [building the external baselines](#external-baselines) and preparing the four datasets, use the following commands on a [Linux host with network shaping](#measurement-boundaries). Omit either baseline flag to skip that method. The example uses three repetitions.

```sh
python3 scripts/experiments.py compare --plan \
  --data data/mathoverflow data/reddit data/askubuntu data/dblp
sh scripts/network.sh python3 scripts/experiments.py compare \
  --data data/mathoverflow data/reddit data/askubuntu data/dblp \
  --mp-spdz "$MP_SPDZ_ROOT" --sectric "$SECTRIC_ROOT" \
  --repeats 3 --out runs/comparison
python3 scripts/experiments.py summarize --out runs/comparison
python3 scripts/plot.py --out runs/comparison --tex-only
```

The runner writes configuration and binary hashes to `run.json` and per-query measurements to `raw.jsonl`. Omit `--tex-only` to compile the figures using `pdflatex` and PGFPlots.

| Output | Interpretation |
| --- | --- |
| `summary.csv` | Median runtime and traffic per method and window |
| `runtime.tex`, `communication.tex` | Figure 7 uses all enabled methods. Figure 8 compares aggregate server traffic for TriGuard and MP-SPDZ |
| `comparison.csv` | Per-window speedup `MP-SPDZ / TriGuard`, traffic saving `100 × (1 − TriGuard / MP-SPDZ)` and runtime overhead `100 × (TriGuard / Sectric − 1)` |
| `datasets.csv`, `overall.csv` | Arithmetic means of matched ratios by dataset and across all settings. The `n_` columns count available pairs. Missing baselines leave their metrics blank |
| `breakdown.csv` | Additional stage diagnostics. Use increments for stacked bars. The cumulative value at `secCount` is the query total |

For each run, retain the input manifests, query endpoint, window widths and `run.json` with the results. Pair methods by snapshot hash. Use `--at T` to select the same endpoint on a later run. TriGuard times the four server-side stages described below. Section 10.1 uses a separate graph-owner machine. The local launcher starts the owner and three single-threaded server processes on the same host and records owner uploads separately.

## Measurement boundaries

* `secPrep` starts after timestamp selection and synchronization. It includes allocation, DAG-list construction, column assignment and tree expansion. For Reuse it includes generation of the shared source permutation.
* `secAgg` includes the application of that permutation and both aggregation passes. Recompute pays for regenerating the order here.
* `secCopy` contains the two tuple reorderings and the two gated reverse scans.
* `secCount` restores vertex order, computes the dot products and adds the local shares. The result transfer and owner reconstruction follow timing.

Timing uses a monotonic clock in each process. The runtime is the maximum of the three per-server sums. All four stage times come from the same slowest process. `server_bytes` adds the outgoing application payloads of the three parties once. It includes sort and shuffle traffic. It excludes TCP headers, retransmissions, key setup, the start barrier, owner messages and result delivery. The separate `upload_bytes` counter excludes the eight-byte batch length sent over each owner channel.

A round counts one batched ring exchange or one pairwise shuffle phase. TCP segmentation and local computation add no rounds. The `reshares` field counts scalar results outside sorting and permutation. Sorting work is included in bytes, elapsed time and rounds. The `sorts` counter records composite orders generated. The two tuple buffers use `2 × 3E × (2ell + 1 + 6B) × 8` bytes per party. This excludes the stream archive, radix keys, transient label and tree storage, and transport buffers.

Communication plots use aggregate GB (10⁹ bytes). The native ablation divides total sent bytes by three and reports decimal MB per server. Tuple-buffer memory is in MiB per server. Owner traffic is recorded separately.

On Linux with `iproute2`, `util-linux` and user namespaces enabled, an optional wrapper configures a temporary network namespace for the run.

```sh
sh scripts/network.sh python3 scripts/experiments.py smoke --out runs/shaped
```

The wrapper limits aggregate loopback traffic in the temporary namespace to 1 GB/s (8 Gbit/s) with a one-way delay of 0.5 ms. It leaves the host interface unchanged. Some Linux installations restrict unprivileged namespaces. If the command fails, use a host configured for network experiments. The default commands use ordinary loopback.

## Privacy boundary

Assume a trusted owner, at most one passive non-colluding server and private pairwise channels. The public inputs include the vertex domain, timestamps, window widths, query schedule, record counts and protocol configuration. The benchmark uses a single host and native process-local data layouts. It provides no isolation against a host administrator, colluding servers, active deviation or network interception. Loopback transport is unencrypted. Use a controlled host and public test inputs. The tests check functional correctness and communication schedules. They do not constitute a security audit.

## External baselines

These drivers benchmark a **single prepared snapshot**. Each row is a nonnegative source ID, a nonnegative destination ID and an integer timestamp separated by whitespace. The window and deduplication have already been applied. The driver rejects loops and repeated ordered pairs. Both drivers use only the Python standard library in addition to their respective upstream installations.

Run from the TriGuard repository root. To create the six-edge example from the paper, use the following commands.

```bash
mkdir -p results
python3 scripts/demo.py --snapshot > results/g6.tsv
```

Each successful run writes JSON with the method, active edge count `E`, protocol, elapsed seconds, server traffic in bytes when available, snapshot SHA-256 and executable SHA-256. A missing dependency, nonzero process exit, malformed output or timeout fails the command. Use a dedicated benchmark machine. The launcher handles private inputs, runs all roles locally and can access temporary files. Result files are intended for the graph owner.

### MP-SPDZ

For the MP-SPDZ comparison, use the same public domain for both methods and keep `K ≤ 2³¹`. Use [MP-SPDZ v0.4.1](https://github.com/data61/MP-SPDZ/tree/v0.4.1), commit `9f2a641a9427fa01380b262402424798d097c789`. A fresh checkout on Ubuntu can be prepared as follows. The 32-bit ring must be enabled in both the VM and compiler.

```bash
sudo apt-get install -y build-essential clang git cmake python3 openssl libssl-dev \
    libboost-dev libboost-filesystem-dev libboost-iostreams-dev libboost-thread-dev \
    libgmp-dev libsodium-dev libntl-dev
git clone --branch v0.4.1 --depth 1 https://github.com/data61/MP-SPDZ.git ../MP-SPDZ
export MP_SPDZ_ROOT="$(cd ../MP-SPDZ && pwd)"
(
    set -e
    cd "$MP_SPDZ_ROOT"
    git submodule update --init deps/simde deps/sse2neon
    printf '%s\n' 'MY_CFLAGS = -DRING_SIZE=32' >> CONFIG.mine
    make -j2 replicated-ring-party.x
    Scripts/setup-ssl.sh 3
)
python3 baselines/run.py --method mp-spdz --root "$MP_SPDZ_ROOT" \
    --snapshot results/g6.tsv --vertices 8 --output results/mp-g6.json
cat results/mp-g6.json
```

If the TLS setup cannot find `c_rehash`, run `openssl rehash Player-Data` from the dependency checkout after all three certificate pairs are present. The six-edge snapshot has one cycle and one flow triangle. Omitting `--vertices K` selects the smallest domain covering all observed IDs. The driver uses a private working directory per run and leaves the checkout's input files untouched.

In [triangles.mpc](baselines/triangles.mpc), the three parties input fresh additive shares of each endpoint bit. They combine these shares in the 32-bit replicated ring and build edge, destination-copy and source-copy records. The triple loop only needs the edge records. It caches four endpoint equalities per edge pair and evaluates the two cyclic and six transitive orientations for each unordered triple. The last SIMD block uses zero padding. A secure row shuffle precedes the final sums. For each count, party 0 receives a masked value and party 1 receives the random mask. The owner reconstructs modulo $2^{32}$.

The driver compiles with `-M -R 32` and starts three instances of `replicated-ring-party.x` on loopback. `runtime_s` is the maximum VM-reported time across the three parties, including the VM's preprocessing. `wall_s` also includes process startup and shutdown. Neither includes compilation or owner input preparation. `server_bytes` converts the VM's global sent volume from decimal MB, subject to the precision of the printed counter. Do not add this global number across parties. Check `party_times_s` for per-party timing.

The equality cache uses quadratic memory and triple enumeration takes cubic work. Try the small example before scheduling large windows. The optional `--timeout` is a wall-clock limit in seconds for the VM group. With no limit the group runs until completion.

### Sectric

The [Sectric](https://github.com/zhentaixie/Sectric/tree/fcffd0780679bc09b3752bef88476d00fdc35aae) runner projects each snapshot onto an undirected graph and merges reciprocal edges. The collector receives the exact local triangle counts, adds independent Laplace noise to each count and divides their sum by three to obtain `noisy_undirected`.

Build Sectric on an x86-64 host with SIMD support, Boost, GMP, NTL, GLib, OpenMP and the [Kunlun](https://github.com/yuchen1024/Kunlun) OpenSSL build. Follow the linked dependency instructions and check the OpenSSL paths in `triangle_counting/CMakeLists.txt`. Use an isolated build environment and keep the system OpenSSL installation unchanged.

```bash
git clone https://github.com/zhentaixie/Sectric.git ../Sectric
export SECTRIC_ROOT="$(cd ../Sectric && pwd)"
(
    set -e
    cd "$SECTRIC_ROOT"
    git checkout fcffd0780679bc09b3752bef88476d00fdc35aae
    git submodule update --init --recursive
    bash setup.sh
    test -x bin/gcf_psi
)
python3 baselines/run.py --method sectric --root "$SECTRIC_ROOT" \
    --snapshot results/g6.tsv --vertices 8 --epsilon 1.0 --output results/sectric-g6.json
```

Run one instance at a time on an isolated host or in a separate network namespace. The executable can listen on all interfaces and uses fixed ports. The default timeout is one hour per local query. Set `--timeout SECONDS` to change it.

The comparison uses a total `ε = 1.0` per snapshot and assigns `ε/K` to each local query. Pass `--vertices K` to include isolated vertices. Vertices of degree zero or one contribute a local count of zero before noise is added.

Timing starts after the runner writes the neighbor lists. `runtime_s` includes process startup, local counting, noise generation and aggregation. The comparison uses Sectric for runtime only. Its `cycle`, `flow` and `server_bytes` fields are null.

### Integration tests

Set `MP_SPDZ_ROOT` or `SECTRIC_ROOT` to run each installed baseline. The test suite skips integrations whose environment variables are unset.

```bash
python3 -m unittest discover -s tests -p test_baselines.py -v
```

## References

* Marcel Keller. [MP-SPDZ: A Versatile Framework for Multi-Party Computation](https://doi.org/10.1145/3372297.3417872). CCS 2020.
* Minze Xu et al. [Sectric: Towards Accurate, Privacy-preserving and Efficient Triangle Counting](https://doi.org/10.14778/3748191.3748202). PVLDB 18(10), 2025.

## License

TriGuard is available under the [MIT License](LICENSE). Third-party software and datasets retain their respective terms.
