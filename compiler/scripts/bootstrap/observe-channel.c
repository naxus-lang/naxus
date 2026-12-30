// Only the SDK test links this observer. The runtime, generated callbacks,
// cancellation flags, error selection and destructors are the real ones.
#include <assert.h>
#include <inttypes.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static _Atomic(pthread_mutex_t *) waiting;
static atomic_int completed, waits, cycles;
static int spawned, joined;
static int mode(const char *name) { return !strcmp(getenv("ORDER"), name); }

static pthread_mutex_t *lock_waiter(void) {
  pthread_mutex_t *lock;
  while (!(lock = atomic_load(&waiting)))
    sched_yield();
  // The waiter published its lock while holding it. Acquiring it proves
  // that pthread_cond_timedwait has actually released the channel mutex.
  if (pthread_mutex_lock(lock)) abort();
  fprintf(stderr, "waiting\n");
  return lock;
}

static void after_wait(void) {
  if (pthread_mutex_unlock(lock_waiter())) abort();
}

static int observe_wait(pthread_cond_t *, pthread_mutex_t *, const struct timespec *);
static int observe_create(pthread_t *, const pthread_attr_t *, void *(*)(void *), void *);
static int observe_join(pthread_t id, void **value) {
  int rc = pthread_join(id, value);
  if (!rc) joined++;
  return rc;
}
#define pthread_cond_timedwait observe_wait
#define pthread_create observe_create
#define pthread_join observe_join
#define naxus_threads_leave real_leave
#define naxus_threads_spawn real_spawn
#include "naxus_threads.c"
#undef naxus_threads_spawn
#undef naxus_threads_leave
#undef pthread_join
#undef pthread_create
#undef pthread_cond_timedwait

static int observe_wait(pthread_cond_t *cv, pthread_mutex_t *lock, const struct timespec *ts) {
  static _Thread_local int saw_cancel;
  if (saw_cancel) {
    fprintf(stderr, "re-entered wait after cancellation\n");
    _Exit(2);
  }
  atomic_store(&waiting, lock);
  atomic_fetch_add(&waits, 1);
  atomic_fetch_add(&cycles, 1);
  int rc = pthread_cond_timedwait(cv, lock, ts);
  atomic_fetch_sub(&waits, 1);
  int depth = 0;
  for (Group *g = current; g; g = g->previous, depth++) {
    if (atomic_load(&g->cancelled)) {
      fprintf(stderr, "cancel depth %d\n", depth);
      saw_cancel = 1;
      break;
    }
  }
  return rc;
}

static void trace(const char *where, State *s) {
  // The thrown Point in examples/thread-ownership holds two Naxus int fields.
  int32_t point[2] = {0};
  if (s->payload) memcpy(point, s->payload, sizeof point);
  fprintf(stderr, "%s %d %" PRId32 " %" PRId32 "\n", where, s->error, point[0], point[1]);
}

static void *observe_start(void *arg) {
  Job *j = arg;
  if (mode("wait")) after_wait();
  // The failing job reads a different channel. Keep the target locked
  // until cancellation is visible to the waiter on its next wakeup.
  pthread_mutex_t *lock = mode("fail") ? lock_waiter() : NULL;
  start(j);
  trace("child", &j->state);
  if (lock && pthread_mutex_unlock(lock)) abort();
  atomic_fetch_add(&completed, 1);
  return NULL;
}

static void *delayed_start(void *arg) {
  if (mode("reverse")) {
    while (!atomic_load(&completed)) sched_yield();
  } else {
    after_wait();
  }
  return observe_start(arg);
}

static int observe_create(pthread_t *id, const pthread_attr_t *attr,
                          void *(*fn)(void *), void *arg) {
  assert(fn == start);
  int delay = ((mode("reverse") || mode("nested")) && spawned == 0) ||
              ((mode("sibling") || mode("independent")) && spawned == 1);
  spawned++;
  return pthread_create(id, attr, delay ? delayed_start : observe_start, arg);
}

void *naxus_threads_spawn(Group *g, Callback fn, void *ctx, void *binding, State *parent) {
  void *job = real_spawn(g, fn, ctx, binding, parent);
  if (mode("parent")) after_wait();
  return job;
}

void naxus_threads_leave(Group *g, State *s, Discard discard) {
  trace("enter", s);
  if (mode("independent") && g->previous) {
    while (!atomic_load(&completed)) sched_yield();
    assert(atomic_load(&g->cancelled));
    int target = atomic_load(&cycles) + 2;
    while (atomic_load(&cycles) < target) sched_yield();
    assert(!atomic_load(&g->previous->cancelled));
    fprintf(stderr, "unrelated still waiting\n");
  }
  real_leave(g, s, discard);
  trace("leave", s);
}

#define naxus_report_error real_report
#include "naxus_console.c"
#undef naxus_report_error
void naxus_report_error(int code) {
  fprintf(stderr, "report %d joined %d/%d waits %d\n", code, joined, spawned, atomic_load(&waits));
  real_report(code);
}

__attribute__((destructor)) static void check_jobs(void) {
  fprintf(stderr, "done %d/%d waits %d\n", joined, spawned, atomic_load(&waits));
}
