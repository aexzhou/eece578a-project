// Pointer chase: unloaded memory latency L for the distance model (TODO Step 6).
//
//   ptrchase <MiB> <hops> [seed] [--nohuge]
//
// Builds one random cycle through <MiB> of nodes, one node per 64-byte line,
// then follows it for <hops> dependent loads and prints ns per hop.
//
// * Sattolo's algorithm, not a plain shuffle: a random permutation splits into
//   many cycles, and the chase would get stuck in whichever (possibly tiny)
//   cycle holds node 0, so it could run out of cache. Sattolo's variant yields
//   a single cycle through every node.
// * Each address comes from the previous load (i = next[i]), so the misses
//   cannot overlap: this measures latency, not bandwidth.
// * One node per line, so no two consecutive hops share a line.
// * The final index is printed so the compiler cannot delete the loop.
// * Cycles per hop: scripts/measure_latency.py runs this under perf stat at
//   two hop counts and divides the difference in cycles by the difference in
//   hops, which cancels the setup cost (allocation, shuffle, page faults).
// * --nohuge: madvise(MADV_NOHUGEPAGE), for the THP comparison. Without it the
//   memory gets whatever the system THP mode gives the benchmarks.
#define _GNU_SOURCE
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>

typedef struct { uint64_t next; char pad[56]; } node;   // exactly one line

static uint64_t rng = 88172645463325252ULL;
static uint64_t xorshift(void) { rng ^= rng << 13; rng ^= rng >> 7; rng ^= rng << 17; return rng; }

int main(int argc, char **argv) {
    if (argc < 3) { fprintf(stderr, "usage: %s <MiB> <hops> [seed] [--nohuge]\n", argv[0]); return 2; }
    size_t mib = strtoull(argv[1], 0, 10);
    uint64_t hops = strtoull(argv[2], 0, 10);
    int nohuge = 0;
    for (int a = 3; a < argc; a++) {
        if (!strcmp(argv[a], "--nohuge")) nohuge = 1;
        else rng = strtoull(argv[a], 0, 10) | 1;
    }
    size_t n = (mib << 20) / sizeof(node);
    node *a = aligned_alloc(2 << 20, n * sizeof(node));        // 2 MiB-aligned for THP
    if (!a) { perror("alloc"); return 1; }
    madvise(a, n * sizeof(node), nohuge ? MADV_NOHUGEPAGE : MADV_HUGEPAGE);

    // Sattolo: for i = n-1 .. 1, swap perm[i] with perm[j], j uniform in [0, i).
    uint64_t *perm = malloc(n * sizeof *perm);
    for (size_t i = 0; i < n; i++) perm[i] = i;
    for (size_t i = n - 1; i > 0; i--) {
        size_t j = xorshift() % i;
        uint64_t t = perm[i]; perm[i] = perm[j]; perm[j] = t;
    }
    for (size_t i = 0; i < n; i++) a[i].next = perm[i];   // i -> perm[i]: one n-cycle
    free(perm);

    uint64_t i = 0;
    for (uint64_t h = 0; h < n; h++) i = a[i].next;        // warm the TLB/page tables once

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    for (uint64_t h = 0; h < hops; h++) i = a[i].next;
    clock_gettime(CLOCK_MONOTONIC, &t1);
    double ns = (t1.tv_sec - t0.tv_sec) * 1e9 + (t1.tv_nsec - t0.tv_nsec);
    printf("MiB=%zu nodes=%zu hops=%llu ns_per_hop=%.2f nohuge=%d end=%llu\n",
           mib, n, (unsigned long long)hops, ns / hops, nohuge, (unsigned long long)i);
    return 0;
}
