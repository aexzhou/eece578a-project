# Static prefetch distance for indirect accesses (EECE 578A project)

Can a static cost model replace profiling for indirect-access prefetch distance in LLVM?
Reproduces Ainsworth & Jones (CGO 2017) on LLVM 23 and extends it with a static distance model.

## Layout

| Path | Contents |
|---|---|
| `pass/` | `IndirectPrefetch` new-PM plugin: simplified single-level A&J pass (see `pass/README.md`), later the cost model |
| `bench/aj-artifact/` | A&J artifact, git submodule pinned to `629b160` (MIT) |
| `bench/nas-compat.h` | Prototypes NAS IS needs under clang ≥ 16 |
| `scripts/` | Build, run, summarise; every number in the report comes from here |
| `data/raw/<batch>/` | Raw per-run CSVs, `sysinfo-*.txt`, seeds. Never edited by hand |
| `figs/` | Generated figures |
| `report/` | `acmart` sigplan report |
| `docs/ai-use-log.md` | AI-use log for report Section 7 |

## Setup (once per machine)

```sh
git clone --recurse-submodules <this repo> && cd eece578-prefetch
$EDITOR scripts/env.sh          # MACHINE, LLVM_BIN, PIN_CPU
. scripts/env.sh
```

`scripts/env.sh` reads `config/<machine>.env`, which it picks by matching `CONFIG_HOST=` against the hostname or by `MACHINE_CONFIG=<name>`. When you source it in an interactive shell, it prints a status report, and it should end with `env.sh: OK`.

## Rebuilding the plugin

The plugin has to be built against the LLVM 23.1.4 tree in `$LLVM_BIN`. Do not build it against a system LLVM 18. `LLVM_DIR` is exported by `env.sh` so that CMake cannot pick up the wrong LLVM.

```sh
. scripts/env.sh
cmake -S pass -B pass/build -DLLVM_DIR="$LLVM_DIR" \
      -DCMAKE_CXX_COMPILER="$LLVM_BIN/clang++" -DCMAKE_BUILD_TYPE=Release
cmake --build pass/build            # -> pass/build/IndirectPrefetch.so
. scripts/env.sh                    # picks up PLUGIN=pass/build/IndirectPrefetch.so
pass/test/run_tests.sh              # guard-page legality, output equality, fires on is.c:392 / cg.c:423
```

`pass/README.md` covers the pass flags and the distance model. Rebuilding the plugin changes the `port*` and `model*` binaries, so rerun `scripts/check_correct.py` (below) before timing anything.

## Regenerating results

### Tables and figures from the committed data (no root, no timing)

`results/` and `figs/` are generated from `data/raw/sweep2` and `data/raw/sweep1-isc`. These two batches are pooled because both were timed under the same machine state. IS-C has 50 runs per config.

```sh
python3 scripts/analyze.py data/raw/sweep2/runs.csv data/raw/sweep1-isc/runs.csv \
    --md results/tables-adl.md --summary results/summary-adl.csv
python3 scripts/figures.py data/raw/sweep2/runs.csv data/raw/sweep1-isc/runs.csv --out figs
```

Both scripts use only the standard library. The model's chosen d is read from `build/adl/*.cmd` when those files exist. In a clean clone it comes from the committed remarks in `data/raw/remarks-adl/` instead.

### Re-measuring from scratch (Machine 1)

```sh
. scripts/env.sh
# 1. Build every config (B0 no, B1 ldp, manual, pass d=1..256, nostride, model) for
#    is:B is:C cg:B randacc:100M mb:w0/w4/w16/w64, run each once, compare with -O3.
#    Passing binaries are recorded in $BUILD/verified.txt; run_bench.py times nothing else.
scripts/check_correct.py
# Optionally rebuild one variant by hand: scripts/build_nas.sh <bench> <input> <config> [d]

# 2. Prepare the machine: governor, turbo off, SMT sibling offline, uncore pinned to UNCORE_KHZ
sudo -E scripts/prep_machine1.sh on
scripts/machine_env.sh 1            # -> data/raw/machine1_env.txt

# 3. (Only if re-fitting L) memory latency -> L_CYCLES in config/machine1.env,
#    then go back to step 1 because the model binaries depend on it
python3 scripts/measure_latency.py

# 4. Time everything: randomised, interleaved, resumable, pinned to $PIN_CPU
git commit ...                      # run_bench.py refuses to time uncommitted code
scripts/run_bench.py --batch sweep3 --runs 10 --perf \
    $(find "$BUILD" -maxdepth 1 -type f -executable ! -name '*.*' ! -name ptrchase | sort)
#    Top-ups: rerun the same batch with a larger --runs on a subset of binaries.
#    Runs already in the CSV are skipped (sweep2 used 20 near the best d and 40 for IS-C).

sudo -E scripts/prep_machine1.sh off   # or reboot

# 5. Tables and figures, as above but from the new batch
python3 scripts/analyze.py data/raw/sweep3/runs.csv --md results/tables-adl.md --summary results/summary-adl.csv
python3 scripts/figures.py data/raw/sweep3/runs.csv --out figs
```

Use a new batch name. `run_bench.py` compares the machine settings against the batch's first launch (`log/<batch>/settings.json`) and refuses to time on a mismatch. Never mix new rows into `data/raw/sweep2`. Every launch is logged to `log/<batch>/`.

## Phase 0 baseline (Machine 1)

```sh
. scripts/env.sh
for b in is cg; do scripts/build_nas.sh $b B no; scripts/build_nas.sh $b B man 64; done
sudo -E scripts/prep_machine1.sh on
scripts/sysinfo.sh phase0
scripts/run_bench.py --batch phase0 --runs 10 --perf \
    $BUILD/is-B-no $BUILD/is-B-man-d64 $BUILD/cg-B-no $BUILD/cg-B-man-d64
sudo -E scripts/prep_machine1.sh off
scripts/summarize.py data/raw/phase0/runs.csv --md
```

## What is reused and what is new

- Reused: NAS IS/CG, RandomAccess, HJ-2/8, Graph500 sources and manual-prefetch variants from the A&J artifact; LLVM.
- New: everything under `scripts/`, `bench/nas-compat.h`, and `pass/` (simplified single-level reimplementation of A&J's technique, not a port of their code; then the cost model).
