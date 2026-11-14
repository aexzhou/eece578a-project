# IndirectPrefetch: simplified single-level indirect prefetching (State C fallback)

New-PM plugin for LLVM 23 (developed against LLVM 18; see "LLVM 23" below).
It replaces the full A&J port, as decided at the Nov 13 check-in.

## What it does

For each loop and each address of the form `&A[f(B[i])]`, where `B[i]` is an
affine, constant-stride access in that loop and `f` is pure arithmetic with
loop-invariant operands, it inserts A&J's two-stage stagger (t = 2):

```
prefetch(&B[min(i + c,   last)])      // stride,   offset c   (off with -ipf-stride=false)
b' = B[min(i + c/2, last)]            // real load, clamped to the last iteration
prefetch(&A[f(b')])                   // indirect, offset c/2
```

It covers two shapes: a load `x = A[f(B[i])]` in the loop body (IS, CG, RandomAccess,
Graph500), and a pointer `&A[f(B[i])]` that is dereferenced only inside an inner loop
(the HJ-2 probe: `b = &buckets[h]; do { … b = b->next; } while (b)`).

**Why it is legal (the demo question).** A prefetch cannot fault, but `b' = B[…]` is a
real load. Its index is clamped to `last`, the exact backedge-taken count from SCEV. The
pass also requires the index load to run on every iteration: the loop exits only from its
latch, and the index load's block dominates the latch. So `b'` reads only an element that
the loop itself reads, at the current iteration or a later one. `b'` feeds nothing but the
prefetch. If the loop writes `B`, `b'` may be stale; that costs performance, never
correctness. `pass/test/guard_test.c` checks this: its index arrays end at an unmapped page.
With the clamp removed the test segfaults; with it, every distance from 1 to 4096 passes.

**Not handled.** These are reported as missed remarks:
- chains of more than one dependent load (HJ-8 beyond its first level, deeper Graph500 levels)
- non-constant strides
- trip counts SCEV cannot compute
- loops with early exits
- outer-loop hoisting

**Pipeline position.** VectorizerStart: after loop simplification, before vectorisation
and runtime unrolling. So `c` counts source iterations, the same unit as `FETCHDIST` in
the artifact's manual variants.

## Build

```sh
. scripts/env.sh
cmake -S pass -B pass/build -DLLVM_DIR="$LLVM_BIN/../lib/cmake/llvm" \
      -DCMAKE_CXX_COMPILER="$LLVM_BIN/clang++" -DCMAKE_BUILD_TYPE=Release
cmake --build pass/build            # -> pass/build/IndirectPrefetch.so
pass/test/run_tests.sh              # legality + output equality + fires on IS/CG
```

## Use

```sh
P=pass/build/IndirectPrefetch.so
# clang: -Xclang -load is needed as well, so clang knows the -mllvm options
$CC -O3 -fpass-plugin=$P -Xclang -load -Xclang $P -mllvm -ipf-distance=32 \
    -Rpass=indirect-prefetch -Rpass-missed=indirect-prefetch file.c
# opt
$OPT -load-pass-plugin=$P -passes=indirect-prefetch -ipf-distance=32 in.ll -S -o out.ll
# benchmark builds (c = 64, and indirect only for C3)
scripts/build_nas.sh is B port 64; scripts/build_nas.sh is B port-nostride 64
```

| Flag | Default | Meaning |
|---|---|---|
| `-ipf-distance=<c>` | 64 | look-ahead in iterations: stride at +c, indirect at +c/2 |
| `-ipf-stride=false` | true | indirect prefetch only (claim C3) |

## LLVM 23

This was compiled and tested against LLVM 18.1. The APIs it uses still exist in LLVM 23 as
far as I know, but that was not verified. If the build fails, the likely spots are:
- the `PassPlugin.h` include path
- the `registerVectorizerStartEPCallback` signature
- `IRBuilder` constructed from an `Instruction *`

Each is a one-line fix guided by the compiler error. Note anything you change in the AI-use log.
