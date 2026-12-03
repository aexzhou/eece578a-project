// small_n.c
// checks when the array is shorter than the prefetch distance
// the pass's extra load of B[i + d/2] should not read past the end of the array.

#include <stdio.h>
#include <stdlib.h>

__attribute__((noinline)) // keep this loops as one function, dont want it to be optimized away
long gather (const int *A, const int *B, int n) {
    long s = 0;
    for (int i=0; i<n; i++) {
        s += A[B[i]]; // <-------- !!!!
    }
    return s;
}

int main(int argc, char **argv) {
    int n = argc > 1 ? atoi(argv[1]) : 10; // clamp uses real runtime n
    int *A = malloc(n*sizeof *A);
    int *B = malloc(n*sizeof *B);
    for (int i=0; i<n; i++) {
        B[i] = (i * 7) % n;
        A[i] = i;
    }
    printf("%ld\n", gather(A,B,n));
    free(A);
    free(B);
    return 0;
}