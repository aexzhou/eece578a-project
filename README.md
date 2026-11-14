# Static prefetch distance for indirect accesses (EECE 578 project)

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
