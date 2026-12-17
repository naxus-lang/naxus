// Time the generated function without process startup or allocation instrumentation.
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <math.h>

extern double __naxus_user_main(void);

static long long now_ns(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) abort();
    return ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    int count = atoi(argv[1]);
    double expected = atof(argv[2]), sum = 0;
    for (int i = 0; i < 100; ++i)
        if (__naxus_user_main() != expected) return 3;
    long long start = now_ns();
    for (int i = 0; i < count; ++i) sum += __naxus_user_main();
    long long elapsed = now_ns() - start;
    if (sum != expected * count || fflush(stdout)) return 4;
    fprintf(stderr, "elapsed_ns=%lld\n", elapsed);
    return 0;
}
