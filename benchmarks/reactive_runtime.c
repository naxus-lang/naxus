#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

typedef struct Source Source;
typedef struct Ticket Ticket;
extern int nx_rx_bind(Source **, Ticket **, void *,
                      void (*)(void *, int64_t, void *));
extern int nx_rx_emit(Source **, int64_t, void *);
extern void nx_rx_detach(Ticket **);
extern void nx_rx_close(Source **);

static int64_t sum, calls;
static int order[64];

static int64_t now(void) {
  struct timespec t;
  assert(clock_gettime(CLOCK_MONOTONIC, &t) == 0);
  return (int64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static void collect(void *owner, int64_t value, void *state) {
  (void)state;
  int n = *(int *)owner;
  if (!value)
    order[n] = (int)calls;
  sum += value + n;
  ++calls;
}

static void reenter(void *owner, int64_t value, void *state) {
  assert(nx_rx_emit(owner, value, state) == -1);
  ++calls;
}

int main(void) {
  const int64_t rounds = 100000;
  int32_t state = 0;
  int ids[64];
  int counts[] = {0, 1, 8, 64};
  for (size_t k = 0; k < 4; ++k) {
    int n = counts[k];
    Source *source = NULL;
    Ticket *tickets = NULL;
    for (int i = 0; i < n; ++i) {
      ids[i] = i;
      assert(nx_rx_bind(&source, &tickets, &ids[i], collect));
    }
    sum = calls = 0;
    int64_t start = now();
    for (int64_t i = 0; i < rounds; ++i)
      assert(nx_rx_emit(&source, i, &state) == 1);
    double elapsed = (double)(now() - start) / rounds;
    for (int i = 0; i < n; ++i)
      assert(order[i] == i);
    assert(calls == n * rounds && sum == n * rounds * (rounds + n - 2) / 2);
    nx_rx_detach(&tickets);
    nx_rx_close(&source);
    printf("emit%d %.4f\n", n, elapsed);
  }
  Source *source = NULL;
  Ticket *tickets = NULL;
  int64_t start = now();
  for (int64_t i = 0; i < rounds; ++i) {
    assert(nx_rx_bind(&source, &tickets, ids, collect));
    nx_rx_detach(&tickets);
  }
  printf("bind_detach %.4f\n", (double)(now() - start) / rounds);
  nx_rx_close(&source);
  source = NULL;
  calls = 0;
  assert(nx_rx_bind(&source, &tickets, &source, reenter));
  start = now();
  for (int64_t i = 0; i < rounds; ++i)
    assert(nx_rx_emit(&source, i, &state) == 1);
  printf("emit_reentry_rejected %.4f\n", (double)(now() - start) / rounds);
  assert(calls == rounds);
  nx_rx_detach(&tickets);
  nx_rx_close(&source);
  start = now();
  for (int64_t i = 0; i < rounds; ++i) {
    source = NULL;
    for (int j = 0; j < 8; ++j)
      assert(nx_rx_bind(&source, &tickets, ids + j, collect));
    nx_rx_detach(&tickets);
    nx_rx_close(&source);
  }
  printf("lifecycle8 %.4f\n", (double)(now() - start) / rounds);
}
