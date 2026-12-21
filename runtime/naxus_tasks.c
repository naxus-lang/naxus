// Cooperative task groups used by the native backend. Each job resumes on
// its caller's thread. The caller owns the group until all results are read.
#define _POSIX_C_SOURCE 200809L
#include "naxus_stack.h"
#include "naxus_thread_slot.h"
#include <errno.h>
#include <stddef.h>
#include <stdlib.h>
#include <time.h>

typedef int64_t (*Run)(void *, int64_t, void *);
typedef struct {
  _Alignas(16) unsigned char memory[128 * 1024];
  Stack stack, parent;
  Run run;
  int64_t input, value, due;
  int done, ready, cancelled;
  unsigned char error[32];
} Task;
typedef struct {
  Task **items;
  size_t count, capacity, live, cursor;
} Group;

NX_THREAD_SLOT active;
static int64_t ticks(void) {
  struct timespec now;
  if (clock_gettime(CLOCK_MONOTONIC, &now)) abort();
  return (int64_t)now.tv_sec * 1000000000 + now.tv_nsec;
}
static void start(void) {
  Task *t = nx_slot_get(&active);
  stack_arrived(&t->stack, &t->parent);
  t->value = t->run(NULL, t->input, t->error);
  t->done = 1;
  stack_switch(&t->stack, &t->parent, 1);
  abort();
}

void *nx_tasks_new(void) {
  Group *g = calloc(1, sizeof *g);
  if (!g) abort();
  return g;
}
int64_t nx_tasks_add(Group *g, Run run, int64_t input) {
  if (g->count == g->capacity) {
    if (g->capacity > SIZE_MAX / sizeof(Task *) / 2) abort();
    g->capacity = g->capacity ? g->capacity * 2 : 4;
    g->items = realloc(g->items, g->capacity * sizeof(Task *));
    if (!g->items) abort();
  }
  Task *t = malloc(sizeof *t);
  if (!t) abort();
  // stack_init writes the initial frame. Leave unused stack pages untouched.
  memset((unsigned char *)t + offsetof(Task, stack), 0,
         sizeof *t - offsetof(Task, stack));
  t->input = input;
  t->run = run;
  stack_init(&t->stack, t->memory, sizeof t->memory, start);
  g->items[g->count] = t;
  g->live++;
  return g->count++;
}

static void resume(Task *t) {
  Task *prior = nx_slot_get(&active);
  nx_slot_set(&active, t);
  t->ready = 0;
  stack_switch(&t->parent, &t->stack, 0);
  nx_slot_set(&active, prior);
}

static void wait_until(int64_t due) {
  int64_t left = due - ticks();
  if (left <= 0) return;
  struct timespec tm = {left / 1000000000, left % 1000000000};
  while (nanosleep(&tm, &tm)) if (errno != EINTR) abort();
}
int nx_tasks_pause(int64_t ms, int send, int64_t value) {
  int64_t now = ms ? ticks() : 0;
  if (ms < 0 || ms > (INT64_MAX - now) / 1000000) return 0;
  int64_t due = now + ms * 1000000;
  Task *t = nx_slot_get(&active);
  if (!t) {
    if (due) wait_until(due);
    return 1;
  }
  if (t->cancelled) return 0;
  t->ready = send;
  t->value = value;
  // Zero means never started to the cancellation path. One is ready now.
  t->due = ms ? due : 1;
  stack_switch(&t->stack, &t->parent, 0);
  return !t->cancelled;
}
// Poll in submission order. A generator yields one value per pull.
int64_t nx_tasks_wait(Group *g, int mode) {
  while (g->live) {
    int64_t earliest = INT64_MAX;
    for (size_t i = 0; i < g->count; ++i) {
      size_t k = g->cursor++;
      if (g->cursor == g->count) g->cursor = 0;
      Task *t = g->items[k];
      if (t->done) continue;
      if (t->due <= 1 || t->due <= ticks()) {
        resume(t);
        if (t->done) {
          g->live--;
          if (mode == 1) return k;
          continue;
        }
        if (t->ready && mode == 2) return k;
      }
      if (t->due < earliest) earliest = t->due;
    }
    if (g->live && earliest > 1) wait_until(earliest);
  }
  return -1;
}
int64_t nx_tasks_value(Group *g, int64_t index) {
  if ((uint64_t)index >= g->count) abort();
  return g->items[index]->value;
}
int nx_tasks_ok(Group *g, int64_t index) {
  if ((uint64_t)index >= g->count) abort();
  return !g->items[index]->error[0];
}
void nx_tasks_free(Group *g) {
  if (!g) return;
  for (size_t i = 0; i < g->count; ++i) {
    Task *t = g->items[i];
    if (!t->done) {
      t->cancelled = 1;
      if (t->due) resume(t);
    }
    free(t);
  }
  free(g->items);
  free(g);
}

// Admission control for a subscription. Keep at most width suspended jobs.
// A negative width replaces the previous job on every notification.
typedef void (*Sink)(void *, int64_t, void *);
static void complete_one(Group *g, Sink sink, void *owner, void *failed) {
  int64_t k = nx_tasks_wait(g, 1);
  if (k < 0) abort();
  Task *t = g->items[k];
  if (t->error[0]) *(unsigned char *)failed = 1;
  else sink(owner, t->value, failed);
  free(t);
  g->items[k] = g->items[--g->count];
  if (g->cursor >= g->count) g->cursor = 0;
}

void nx_tasks_admit(Group **slot, Run fn, Sink sink, void *owner, int64_t width,
                    int64_t input, void *failed) {
  if (width < 0) {
    nx_tasks_free(*slot);
    *slot = NULL;
  }
  if (!*slot) *slot = nx_tasks_new();
  Group *g = *slot;
  if (width > 0 && g->live == (size_t)width)
    complete_one(g, sink, owner, failed);
  if (*(unsigned char *)failed) return;
  int64_t k = nx_tasks_add(g, fn, input);
  Task *t = g->items[k];
  resume(t);
  if (t->done) {
    g->live--;
    g->count--;
    if (t->error[0]) *(unsigned char *)failed = 1;
    else sink(owner, t->value, failed);
    free(t);
  }
}
void nx_tasks_drain(Group *g, Sink sink, void *owner, void *failed) {
  while (g && g->live && !*(unsigned char *)failed)
    complete_one(g, sink, owner, failed);
}
