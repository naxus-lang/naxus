// Run the real event drivers against the same deterministic clock. Only
// substitute the OS clock and sleep primitives in the reactor build.
#define _DARWIN_C_SOURCE 1
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>

static int64_t tick, late;
static void advance(int64_t target) {
  assert(target > tick && target <= INT64_MAX - late);
  tick = target + late;
}
#ifdef TEST_REACTOR
#define MS INT64_C(1000000)
#include <time.h>
#ifdef __APPLE__
#include <sys/event.h>
#define kqueue() (-1) // Use the nanosleep fallback for short waits.
#endif
static int read_time(clockid_t clock, struct timespec *ts) {
  assert(clock == CLOCK_MONOTONIC);
  ts->tv_sec = tick / 1000000000;
  ts->tv_nsec = tick % 1000000000;
  return 0;
}
static int sleep_for(const struct timespec *ts, struct timespec *rest) {
  (void)rest;
  advance(tick + ts->tv_sec * 1000000000LL + ts->tv_nsec);
  return 0;
}
#define clock_gettime read_time
#define nanosleep sleep_for
#include "naxus_async.c"
static void empty(void) {
  assert(!loop.list && !loop.used && !loop.parked && !loop.simple);
}
#else
#define MS INT64_C(1)
#include "naxus_clock.h"
int64_t nx_clock_ms(void) { return tick; }
void nx_clock_wait_until(int64_t target) { advance(target); }
static void empty(void) {
  for (int i = 0; i < NX_CLOCK_CAPACITY; i++)
    assert(!alarms[i].id);
}
#endif

#ifndef TEST_ABI
extern int naxus_run(double *);
int main(void) {
  int starts[] = {0, 1, 1000};
  for (int i = 0; i < 3; i++) {
    tick = starts[i] * MS;
    double value = -1;
    int rc = naxus_run(&value);
    printf("%d %.0f %" PRId64 "\n", rc, value, tick / MS - starts[i]);
    assert(tick % MS == 0);
    empty();
  }
}
#else
static char scope;
static int64_t call(int op, int64_t x, int64_t y, int64_t z, const void *p) {
  return nx_async_cmd(&scope, op, x, y, z, p, NULL);
}

static void wait_for(int64_t id, int queued, int error) {
  int32_t queue[2] = {-1, -1}, tail = 0, live = 1;
  assert(id > 0);
  int64_t parked = call(11, id, 1, 0, queued ? queue : NULL);
  if (parked) {
    assert(queued && parked == 1);
    nx_async_wake(queue, &tail, &live, NULL, 2, 0);
    nx_async_wake(queue, &tail, &live, NULL, 2, 0);
    assert(tail == 1 && queue[0] == 1);
    assert(!call(11, id, 1, 0, queue));
  }
  assert(call(12, id, 0, 0, NULL) == error);
  if (!error)
    assert(!call(16, id, 0, 0, NULL));
  assert(call(11, id, 0, 0, NULL) == -13);
  empty();
}

int main(void) {
  assert(NX_ASYNC_NO_DEADLINE == -1);
  assert(call(8, 0, 0, 0, NULL) == 0);
  assert(call(8, 1, 0, 0, NULL) == MS);
  assert(call(18, -1, 0, 0, NULL) == -13);
  assert(call(18, 0, 0, 0, NULL) == -11);
  assert(call(18, MS, 0, 0, NULL) == 0);
  assert(call(8, -1, 0, 0, NULL) == -13);
  assert(call(1, -1, 0, 0, NULL) == -13);
  assert(call(1, 0, -13, 0, NULL) == -13);
  empty();
  // The old untimed registration encoded 0. It now means absolute time 0.
  wait_for(call(1, 2, 0, 0, NULL), 1, -11);
  assert(!tick);
#ifdef TEST_REACTOR
  Job io = {.op = 2, .limit = 0};
  assert(timed_out(&io, 0));
  io.done = 1;
  assert(!timed_out(&io, MS));
  io.finished = 1;
  assert(timed_out(&io, MS));
  // Heap registration must distinguish zero from an absent wake time.
  int64_t zero = call(1, 0, NX_ASYNC_NO_DEADLINE, 0, NULL);
  assert(loop.used == 1 && loop.timers[1] == find(zero));
  wait_for(zero, 1, 0);
#else
  tick = -1;
  assert(call(8, 0, 0, 0, NULL) == -13);
  tick = 0;
#endif
  for (int queued = 0; queued < 2; queued++) {
    for (int limit = 1; limit <= 3; limit++) {
      tick = 0;
      late = 4 * MS;
      wait_for(call(1, 2, limit * MS, 0, NULL), queued, limit == 1 ? -11 : 0);
      assert(tick == (limit == 1 ? 5 : 6) * MS);
    }
    late = 0;
    tick = INT64_MAX - MS;
    assert(call(8, 1, 0, 0, NULL) == INT64_MAX);
    assert(call(8, 2, 0, 0, NULL) == -13);
    wait_for(call(1, 1, INT64_MAX, 0, NULL), queued, 0);
    assert(tick == INT64_MAX);
    assert(call(8, 0, 0, 0, NULL) == INT64_MAX);
    assert(call(1, 1, NX_ASYNC_NO_DEADLINE, 0, NULL) == -13);
    wait_for(call(1, 0, INT64_MAX, 0, NULL), queued, 0);
  }
  tick = 0;
  int32_t queue[2], tail = 0, live = 1;
  int64_t id = call(1, 3, NX_ASYNC_NO_DEADLINE, 0, NULL);
  assert(call(11, id, 1, 0, queue) == 1);
  assert(!call(21, 0, 0, 0, queue));
  nx_async_wake(queue, &tail, &live, NULL, 2, 0);
  assert(tail == 1 && queue[0] == 1 && !tick);
  empty();
  assert(!call(99, 0, 0, 0, NULL));
  empty();
}
#endif
