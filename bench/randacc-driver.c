// Timing and verification driver for the A&J artifact's RandomAccess
// (bench/aj-artifact/program/randacc/randacc.c), which prints nothing.
// The artifact source is compiled unchanged except -Dmain=ra_main, and linked with
//   -Wl,--wrap=malloc -Wl,--wrap=free
// so its two calls come here:
//   __wrap_malloc  records the table and starts the clock,
//   __wrap_free    stops the clock and checksums the table before freeing it.
// The timed region is therefore table init (TableSize sequential stores) plus
// the update loop (4*TableSize random read-modify-writes); init is a few
// percent of it. The checksum must match the -O3 build exactly: prefetching
// changes no arithmetic, so any difference is a miscompile.
//
// Input: A&J's run_cmd is "randacc 100000000" (bytes): an 8 Mi-entry (64 MiB)
// table, larger than the 25 MiB LLC. That is the default here, so the harness
// can run the binary without arguments.
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

int ra_main(int argc, char *argv[]);
void *__real_malloc(size_t);
void __real_free(void *);

static uint64_t *table;
static size_t table_words;
static struct timespec t0;

void *__wrap_malloc(size_t n) {
    void *p = __real_malloc(n);
    if (!table) {                       // randacc.c makes exactly one allocation
        table = p;
        table_words = n / sizeof(uint64_t);
        clock_gettime(CLOCK_MONOTONIC, &t0);
    }
    return p;
}

void __wrap_free(void *p) {
    if (p == table && table) {
        struct timespec t1;
        clock_gettime(CLOCK_MONOTONIC, &t1);
        uint64_t x = 0, s = 0;
        for (size_t i = 0; i < table_words; i++) { x ^= table[i]; s += table[i] * (i | 1); }
        printf("time : %.6f\n", (t1.tv_sec - t0.tv_sec) + (t1.tv_nsec - t0.tv_nsec) * 1e-9);
        printf("table_words %zu\nchecksum %016llx %016llx\n", table_words,
               (unsigned long long)x, (unsigned long long)s);
        printf("randacc completed\n");
    }
    __real_free(p);
}

int main(int argc, char *argv[]) {
    char *args[] = {argv[0], "100000000", NULL};
    return ra_main(argc > 1 ? argc : 2, argc > 1 ? argv : args);
}
