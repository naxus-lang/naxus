// Single-executor, freestanding timer driver. Include in exactly one host C
// file. The host provides a nonnegative monotonic millisecond clock and
// a blocking wait-until.
#pragma once
#include "naxus_async.h"
#include <stddef.h>
#include <stdint.h>
#ifndef NX_CLOCK_CAPACITY
#define NX_CLOCK_CAPACITY 64
#endif
extern int64_t nx_clock_ms(void);
extern void nx_clock_wait_until(int64_t deadline_ms);
typedef struct {
  void *scope;
  const void *queue;
  int64_t id, due, limit, lane, signal;
  int error, ready, controller, cancelled, discard;
} NxAlarm;
static NxAlarm alarms[NX_CLOCK_CAPACITY];
static int64_t generation;
static NxAlarm *lookup_alarm(int64_t id) {
  for (int i = 0; i < NX_CLOCK_CAPACITY; i++)
    if (id && alarms[i].id == id)
      return &alarms[i];
  return NULL;
}
static void update_alarm(NxAlarm *a) {
  if (a->ready)
    return;
  NxAlarm *s = lookup_alarm(a->signal);
  int64_t t = nx_clock_ms();
  if (a->discard || (s && s->cancelled))
    a->error = -12;
  else if (nx_async_timeout_first(a->limit, a->due) && t >= a->limit)
    a->error = -11;
  a->ready = a->error || t >= a->due;
}
static int64_t next_alarm(NxAlarm *a) {
  return nx_async_timeout_first(a->limit, a->due) ? a->limit : a->due;
}
int64_t nx_async_cmd(void *scope, int op, int64_t x, int64_t y, int64_t z,
                     const void *p, const void *q) {
  (void)q;
  if (op == 35) return nx_clock_ms()*1000000;
  if (op == 99 || op == 21 || op == 34) {
    for (int i = 0; i < NX_CLOCK_CAPACITY; i++) {
      NxAlarm *a = &alarms[i];
      if (a->id && a->scope == scope) {
        if (op == 99 || (op==34 && a->queue==p))
          a->id = 0;
        else if (a->queue == p)
          a->discard = 1;
      }
    }
    return 0;
  }
  if (op == 18)
    return x < 0 ? -13 : nx_clock_ms() >= x ? -11 : 0;
  if (op == 1 || op == 7 || op == 8) {
    int64_t t = nx_clock_ms();
    if (t < 0 || x < 0 || x > INT64_MAX - t)
      return -13;
    if (op == 8)
      return x + t;
    if (y < NX_ASYNC_NO_DEADLINE)
      return -13;
    for (int i = 0; i < NX_CLOCK_CAPACITY; i++)
      if (!alarms[i].id) {
        NxAlarm *a = &alarms[i];
        a->scope = scope;
        a->id = ++generation;
        a->queue = NULL;
        a->due = t + x;
        a->limit = y;
        a->signal = z;
        a->controller = op == 7;
        a->ready = a->error = a->cancelled = a->discard = 0;
        return a->id;
      }
    return -5;
  }
  NxAlarm *a = lookup_alarm(x);
  if (!a)
    return -13;
  switch (op) {
  case 9:
    a->cancelled = 1;
    return 0;
  case 10:
    return a->cancelled;
  case 11:
    update_alarm(a);
    if (a->ready)
      return 0;
    if (p) {
      a->queue = p;
      a->lane = y;
      return 1;
    }
    while (!a->ready) {
      nx_clock_wait_until(next_alarm(a));
      update_alarm(a);
    }
    return 0;
  case 12:
    // Failed awaits unwind without issuing op 16, including allSettled.
    if (a->error)
      a->id = 0;
    return a->error;
  case 16:
    a->id = 0;
    return 0;
  case 17:
    return a->cancelled ? -12 : 0;
  default:
    return -13;
  }
}
void nx_async_wake(void *queue, int32_t *tail, int32_t *live, int32_t *waiting,
                   int64_t width, int dynamic) {
  (void)dynamic; // List-backed dynamic groups require a separate heap runtime.
  for (;;) {
    int count = 0, ready = 0;
    int64_t next = INT64_MAX;
    for (int i = 0; i < NX_CLOCK_CAPACITY; i++) {
      NxAlarm *a = &alarms[i];
      if (!a->id || a->queue != queue)
        continue;
      count++;
      update_alarm(a);
      if (a->ready) {
        ((int32_t *)queue)[*tail] = a->lane;
        *tail = (*tail + 1) % width;
        a->queue = NULL;
        ready++;
        if (a->discard)
          a->id = 0;
      } else if (next_alarm(a) < next)
        next = next_alarm(a);
    }
    if (!count || ready || count < *live - (waiting && *waiting >= 0))
      return;
    nx_clock_wait_until(next);
  }
}
