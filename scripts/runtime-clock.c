// Separate translation unit: keep the result observable across optimization levels.
#define _POSIX_C_SOURCE 200809L
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static int64_t start;

static int64_t now_ns(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) abort();
    return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

void nx_bench_start(void) {
    start = now_ns();
}

void nx_bench_int(int64_t sum) {
    int64_t elapsed = now_ns() - start;
    printf("%" PRId64 " %" PRId64 "\n", elapsed, sum);
}

void nx_bench_double(double sum) {
    int64_t elapsed = now_ns() - start;
    printf("%" PRId64 " %.17g\n", elapsed, sum);
}
