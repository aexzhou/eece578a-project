// Microbenchmark for the distance model (TODO Step 9): one indirect access
// A[B[j]] per iteration plus WORK steps of per-iteration integer work.
//
//   clang -O3 -DWORK=<steps> mb.c          (WORK is a compile-time constant)
//
// Why each choice:
// * WORK is a compile-time constant and the work is straight-line code
//   (macro-expanded, no inner loop), so the static model sees it: TTI costs the
//   loop body directly, and there is no subloop for Tc to miss.
// * The work depends on the loaded value v (so it cannot be hoisted) but not on
//   other iterations, so an out-of-order core can overlap iterations. That is
//   the situation reciprocal-throughput Tc models. Only the final acc += v is
//   loop-carried, and it is one add.
// * Integer hash steps, not floating point: the checksum is exact, so every
//   build must reproduce -O3 bit for bit (no FMA contraction issue as in CG).
// * Vectorisation is disabled on the timed loop: a gather-vectorised -O3
//   baseline would compare a different loop shape at every distance. This
//   isolates the effect of the prefetch distance.
// * N and the trip count are compile-time constants: SCEV knows the trip count
//   (2^24), so the N/5 cap exists but does not bind here (RandomAccess, with
//   its 128-iteration inner loop, is the kernel where it binds).
// * A is 256 MiB (10x the 25 MiB LLC), B is 64 MiB: every indirect access goes
//   to DRAM, the latency L the model uses.
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#ifndef WORK
#define WORK 0
#endif
#define N (1u << 24)          // iterations = indices
#define M (1u << 25)          // entries of A (uint64_t): 256 MiB

#define STEP v = v * 0x9E3779B97F4A7C15ULL + 0x632BE59BD9B4E019ULL; v ^= v >> 29;
#define R1 STEP
#define R2 R1 R1
#define R4 R2 R2
#define R8 R4 R4
#define R16 R8 R8
#define R32 R16 R16
#define R64 R32 R32
#if WORK == 0
#define BODY
#elif WORK == 4
#define BODY R4
#elif WORK == 16
#define BODY R16
#elif WORK == 64
#define BODY R64
#else
#error "WORK must be 0, 4, 16 or 64"
#endif

static uint64_t rng = 0x2545F4914F6CDD1DULL;
static inline uint64_t xs(void) { rng ^= rng << 13; rng ^= rng >> 7; rng ^= rng << 17; return rng; }

__attribute__((noinline))
uint64_t kernel(const uint64_t *restrict A, const uint32_t *restrict B) {
    uint64_t acc = 0;
#pragma clang loop vectorize(disable) interleave(disable)
    for (uint32_t j = 0; j < N; j++) {
        uint64_t v = A[B[j]];
        BODY
        acc += v;
    }
    return acc;
}

int main(void) {
    uint64_t *A = malloc((size_t)M * sizeof *A);
    uint32_t *B = malloc((size_t)N * sizeof *B);
    if (!A || !B) { perror("malloc"); return 1; }
    for (uint32_t i = 0; i < M; i++) A[i] = xs();
    for (uint32_t j = 0; j < N; j++) B[j] = (uint32_t)(xs() & (M - 1));

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    uint64_t acc = kernel(A, B);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    printf("time : %.6f\n", (t1.tv_sec - t0.tv_sec) + (t1.tv_nsec - t0.tv_nsec) * 1e-9);
    printf("checksum %016llx work %d\n", (unsigned long long)acc, WORK);
    printf("mb completed\n");
    return 0;
}
