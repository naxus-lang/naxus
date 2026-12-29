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
  Stack stack, parent;
  Run run;
  int64_t input, value, due;
  int done, ready, cancelled;
  unsigned char error[32];
} Task;
typedef unsigned char TaskMemory[128 * 1024];
typedef struct {
  _Alignas(16) TaskMemory memory;
  Task task;
} Frame;
typedef struct {
  Task **items;
  size_t count, capacity, live, cursor;
} Group;

// Only a single-slot group has fixed addresses for both the job and
// its ticket. Store its control block here so its full 128 KiB stack
// does not touch a separate page just for the job metadata.
typedef struct {
  Group group;
  Task *entry;
  Task task;
  void *memory;
} Single;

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
static void prepare(Task *t, void *memory, Run run, int64_t input) {
  // stack_init writes the initial frame. Leave unused stack pages untouched.
  memset(t, 0, sizeof *t);
  t->input = input;
  t->run = run;
  stack_init(&t->stack, memory, sizeof(TaskMemory), start);
}

int64_t nx_tasks_add(Group *g, Run run, int64_t input) {
  if (g->capacity == 1) abort();
  if (g->count == g->capacity) {
    if (g->capacity > SIZE_MAX / sizeof(Task *) / 2) abort();
    g->capacity = g->capacity ? g->capacity * 2 : 4;
    g->items = realloc(g->items, g->capacity * sizeof(Task *));
    if (!g->items) abort();
  }
  Frame *frame = malloc(sizeof *frame);
  if (!frame) abort();
  prepare(&frame->task, frame->memory, run, input);
  g->items[g->count] = &frame->task;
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
static void cancel(Task *t) {
  if (t->done) return;
  t->cancelled = 1;
  if (t->due) resume(t);
}

// Growable groups start at four slots. A capacity of one is reserved
// for the fixed group created by nx_tasks_restart.
static void release_task(Group *g, Task *t) {
  if (g->capacity == 1) {
    Single *s = (Single *)g;
    free(s->memory);
    s->memory = NULL;
  } else {
    free((unsigned char *)t - offsetof(Frame, task));
  }
}

void nx_tasks_free(Group *g) {
  if (!g) return;
  for (size_t i = 0; i < g->count; ++i) {
    Task *t = g->items[i];
    cancel(t);
    release_task(g, t);
  }
  if (g->capacity != 1) free(g->items);
  free(g);
}

// The caller decides whether to cancel a group before admitting a job.
void nx_tasks_discard(Group **slot) {
  nx_tasks_free(*slot);
  *slot = NULL;
}

// Reuse at most width suspended jobs, resuming one when full.
typedef void (*Sink)(void *, int64_t, void *);
static void complete_one(Group *g, Sink sink, void *owner, void *failed) {
  int64_t k = nx_tasks_wait(g, 1);
  if (k < 0) abort();
  Task *t = g->items[k];
  if (t->error[0]) *(unsigned char *)failed = 1;
  else sink(owner, t->value, failed);
  release_task(g, t);
  g->items[k] = g->items[--g->count];
  if (g->cursor >= g->count) g->cursor = 0;
}

static void launch(Group *g, Task *t, Sink sink, void *owner, void *failed) {
  resume(t);
  if (t->done) {
    g->live--;
    g->count--;
    if (t->error[0]) *(unsigned char *)failed = 1;
    else sink(owner, t->value, failed);
    release_task(g, t);
  }
}
void nx_tasks_admit(Group **slot, Run fn, Sink sink, void *owner, int64_t width,
                    int64_t input, void *failed) {
  if (!*slot) *slot = nx_tasks_new();
  Group *g = *slot;
  if (width > 0 && g->live == (size_t)width)
    complete_one(g, sink, owner, failed);
  if (*(unsigned char *)failed) return;
  int64_t k = nx_tasks_add(g, fn, input);
  launch(g, g->items[k], sink, owner, failed);
}

// A single suspended frame can be reused only after cancellation has
// returned to the parent stack. Reset all task state, including the error.
void nx_tasks_restart(Group **slot, Run fn, Sink sink, void *owner,
                      int64_t input, void *failed) {
  if (*(unsigned char *)failed) return;
  Single *s = (Single *)*slot;
  if (!s) {
    s = calloc(1, sizeof *s);
    if (!s) abort();
    *slot = &s->group;
    s->group.capacity = 1;
    s->group.items = &s->entry;
    s->entry = &s->task;
  }
  Group *g = &s->group;
  if (g->capacity != 1) abort();
  if (g->count) {
    cancel(&s->task);
    if (!s->task.done) abort();
  } else {
    s->memory = malloc(sizeof(TaskMemory));
    if (!s->memory) abort();
    g->live = g->count = 1;
  }
  prepare(&s->task, s->memory, fn, input);
  launch(g, &s->task, sink, owner, failed);
}

void nx_tasks_drain(Group *g, Sink sink, void *owner, void *failed) {
  while (g && g->live && !*(unsigned char *)failed)
    complete_one(g, sink, owner, failed);
}
