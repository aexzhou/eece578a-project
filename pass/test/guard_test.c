// Legality and correctness test for IndirectPrefetch.
// Every index array ends exactly at a PROT_NONE guard page, so a look-ahead
// load that reads past the end segfaults instead of passing silently.
// Build with and without the plugin and compare stdout (run_tests.sh does this).
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>

// n ints placed so that &p[n] is the first byte of an unmapped page.
static int *guarded(size_t n) {
  size_t pg = (size_t)sysconf(_SC_PAGESIZE);
  size_t bytes = n * sizeof(int), span = (bytes + pg - 1) / pg * pg;
  char *m = mmap(NULL, span + pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
  if (m == MAP_FAILED) { perror("mmap"); exit(2); }
  if (mprotect(m + span, pg, PROT_NONE)) { perror("mprotect"); exit(2); }
  return (int *)(m + span - bytes);
}

#define M (1 << 20)
static long A[M];
static int  H[M];

__attribute__((noinline)) long gather(const int *B, long n) {      // A[B[i]]
  long s = 0;
  for (long i = 0; i < n; i++) s += A[B[i]];
  return s;
}
__attribute__((noinline)) void hist(const int *B, int n) {          // IS pattern, int IV
  for (int i = 0; i < n; i++) H[B[i]]++;
}
__attribute__((noinline)) long hashed(const int *B, long n) {       // A[f(B[i])]
  long s = 0;
  for (long i = 0; i < n; i++) s += A[((unsigned)B[i] * 2654435761u) >> 12];
  return s;
}
__attribute__((noinline)) long strided(const int *B, long n) {      // step 3
  long s = 0;
  for (long i = 0; i < n; i += 3) s += A[B[i]];
  return s;
}
__attribute__((noinline)) long reversed(const int *B, long n) {     // negative step
  long s = 0;
  for (long i = n - 1; i >= 0; i--) s += A[B[i]];
  return s;
}
__attribute__((noinline)) long selfwrite(int *B, long n) {          // loop writes B ahead
  long s = 0;
  for (long i = 0; i < n; i++) { s += A[B[i]]; if (i + 5 < n) B[i + 5] = (B[i] * 7) & (M - 1); }
  return s;
}
__attribute__((noinline)) long range(const int *B, long lo, long hi) { // CG-style row
  long s = 0;
  for (long k = lo; k < hi; k++) s += A[B[k]];
  return s;
}

struct node { long v; struct node *next; };
static struct node Nodes[M];
__attribute__((noinline)) long chase(const int *B, long n) {        // HJ-2 probe shape
  long s = 0;
  for (long i = 0; i < n; i++) {
    struct node *b = &Nodes[B[i]];
    do { s += b->v; b = b->next; } while (b);
  }
  return s;
}

int main(void) {
  for (long i = 0; i < M; i++) A[i] = i * 3 + 1;
  for (long i = 0; i < M; i++) { Nodes[i].v = i; Nodes[i].next = (i % 3 == 0 && i + 1 < M) ? &Nodes[i + 1] : 0; }
  srand(578);
  long sizes[] = {0, 1, 2, 31, 32, 33, 63, 64, 65, 100, 1000, 100003};
  unsigned long check = 0;
  for (unsigned t = 0; t < sizeof sizes / sizeof *sizes; t++) {
    long n = sizes[t];
    int *B = guarded(n ? n : 1) + (n ? 0 : 1);
    for (long i = 0; i < n; i++) B[i] = rand() & (M - 1);
    long r[8];
    r[0] = gather(B, n);
    hist(B, (int)n); r[1] = 0; for (int j = 0; j < M; j++) r[1] += (long)H[j] * (j % 97);
    r[2] = hashed(B, n);
    r[3] = strided(B, n);
    r[4] = reversed(B, n);
    r[5] = range(B, n / 3, n);
    r[6] = selfwrite(B, n);
    r[7] = chase(B, n);
    printf("n=%-6ld", n);
    for (int k = 0; k < 8; k++) { printf(" %ld", r[k]); check = check * 31 + (unsigned long)r[k]; }
    printf("\n");
  }
  printf("checksum %lu\n", check);
  return 0;
}
