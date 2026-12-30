// Linked only for reachable threading calls. The worker ABI mirrors
// %Naxus.State.
#ifdef __APPLE__
#define _DARWIN_C_SOURCE
#else
#define _POSIX_C_SOURCE 200809L
#endif
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

typedef struct {
  int32_t error;
  void *app, *payload;
  double result;
  void *out;
} State;
_Static_assert(offsetof(State, payload) == 16 && sizeof(State) == 40,
               "worker ABI requires LP64");
typedef int64_t (*Callback)(void *, void *, int64_t, State *);
typedef void (*Discard)(State *);
enum { THREAD_ERROR = INT32_MAX, CANCELLED = INT32_MAX - 1 };
static void merge(State *to, State *from, Discard discard) {
  if (!from->error)
    return;
  // A cancelled waiter must not mask the original child error.
  if (to->error && to->error != CANCELLED)
    discard(from);
  else {
    to->error = from->error;
    to->payload = from->payload;
  }
  from->payload = NULL;
  from->error = 0;
}
static void join_thread(pthread_t id) {
  // A failed join cannot release borrowed storage safely.
  if (pthread_join(id, NULL))
    abort();
}
typedef struct Job Job;
typedef struct Group {
  Job *first, *last;
  struct Group *previous;
  atomic_int cancelled;
} Group;
struct Job {
  Job *next;
  Group *group;
  pthread_t thread;
  Callback run;
  void *context, *binding;
  State state;
  int64_t result;
  int joined;
};
static _Thread_local Group *current;
// Each scope joins its children before it can release itself or its parent.
// The chain is immutable during a wait, only the flags change concurrently.
static int cancelled(void) {
  for (Group *g = current; g; g = g->previous)
    if (atomic_load(&g->cancelled))
      return 1;
  return 0;
}

void *naxus_threads_scope(void) {
  Group *g = calloc(1, sizeof *g);
  if (g) {
    atomic_init(&g->cancelled, 0);
    g->previous = current;
    current = g;
  }
  return g;
}
static void *start(void *arg) {
  Job *j = arg;
  current = j->group;
  j->result = j->run(j->context, j->binding, 0, &j->state);
  if (j->state.error)
    atomic_store(&current->cancelled, 1);
  current = NULL;
  return NULL;
}
void *naxus_threads_spawn(Group *g, Callback fn, void *ctx, void *binding,
                          State *parent) {
  Job *j = calloc(1, sizeof *j);
  if (!j) {
    parent->error = 5;
    return NULL;
  }
  j->group = g;
  j->run = fn;
  j->context = ctx;
  j->binding = binding;
#ifdef NX_TEST_FAIL_SECOND
  if (g->last) {
    parent->error = THREAD_ERROR;
    free(j);
    return NULL;
  }
#endif
  if (pthread_create(&j->thread, NULL, start, j)) {
    parent->error = THREAD_ERROR;
    free(j);
    return NULL;
  }
  if (g->last)
    g->last->next = j;
  else
    g->first = j;
  g->last = j;
  return j;
}
int64_t naxus_threads_join(Job *j, State *s, Discard discard) {
  if (!j->joined) {
    join_thread(j->thread);
    j->joined = 1;
    merge(s, &j->state, discard);
  }
  return j->result;
}
void naxus_threads_finish(Group *g, State *s, Discard discard) {
  if (s->error)
    atomic_store(&g->cancelled, 1);
  for (Job *j = g->first; j; j = j->next)
    naxus_threads_join(j, s, discard);
}
void naxus_threads_leave(Group *g, State *s, Discard discard) {
  naxus_threads_finish(g, s, discard);
  while (g->first) {
    Job *j = g->first;
    g->first = j->next;
    free(j);
  }
  current = g->previous;
  free(g);
}

typedef struct {
  pthread_mutex_t lock;
  void *value;
} Mutex;
void *naxus_threads_mutex(void *value) {
  Mutex *m = malloc(sizeof *m);
  if (!m)
    return NULL;
  if (pthread_mutex_init(&m->lock, NULL)) {
    free(m);
    return NULL;
  }
  m->value = value;
  return m;
}
int64_t naxus_threads_lock(Mutex *m, Callback fn, void *ctx, State *s) {
  if (pthread_mutex_lock(&m->lock)) {
    s->error = THREAD_ERROR;
    return 0;
  }
  int64_t value = fn(ctx, m->value, 0, s);
  if (pthread_mutex_unlock(&m->lock))
    abort();
  return value;
}
void naxus_threads_unlock_free(Mutex *m) {
  pthread_mutex_destroy(&m->lock);
  free(m);
}

// Bounded FIFO. Timed waits observe sibling failure even on unrelated channels.
typedef struct {
  pthread_mutex_t lock;
  pthread_cond_t changed;
  size_t capacity, head, len;
  int closed;
  int64_t data[];
} Channel;
void *naxus_threads_channel(int64_t n) {
  if (n <= 0 || (uint64_t)n > (SIZE_MAX - sizeof(Channel)) / sizeof(int64_t))
    return NULL;
  Channel *c = calloc(1, sizeof *c + (size_t)n * sizeof(int64_t));
  if (!c)
    return NULL;
  if (pthread_mutex_init(&c->lock, NULL)) {
    free(c);
    return NULL;
  }
  if (pthread_cond_init(&c->changed, NULL)) {
    pthread_mutex_destroy(&c->lock);
    free(c);
    return NULL;
  }
  c->capacity = n;
  return c;
}
void naxus_threads_close(Channel *c) {
  pthread_mutex_lock(&c->lock);
  c->closed = 1;
  pthread_cond_broadcast(&c->changed);
  pthread_mutex_unlock(&c->lock);
}
int64_t naxus_threads_transfer(Channel *c, int send, int64_t value, State *s) {
  pthread_mutex_lock(&c->lock);
  while (!c->closed && (send ? c->len == c->capacity : !c->len)) {
    if (cancelled()) {
      s->error = CANCELLED;
      break;
    }
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    ts.tv_nsec += 10000000;
    if (ts.tv_nsec >= 1000000000) {
      ts.tv_sec++;
      ts.tv_nsec -= 1000000000;
    }
    int rc = pthread_cond_timedwait(&c->changed, &c->lock, &ts);
    if (rc && rc != ETIMEDOUT) {
      s->error = THREAD_ERROR;
      break;
    }
  }
  if (c->closed && (send || !c->len))
    s->error = THREAD_ERROR;
  if (!s->error) {
    if (send) {
      c->data[(c->head + c->len) % c->capacity] = value;
      c->len++;
    } else {
      value = c->data[c->head];
      c->head = (c->head + 1) % c->capacity;
      c->len--;
    }
    pthread_cond_broadcast(&c->changed);
  }
  pthread_mutex_unlock(&c->lock);
  return value;
}
void naxus_threads_channel_free(Channel *c) {
  pthread_cond_destroy(&c->changed);
  pthread_mutex_destroy(&c->lock);
  free(c);
}

// One submitting owner. Workers sleep between batches. Static ranges provide
// disjoint writes, deterministic error order and no per-element work queue.
typedef struct Pool Pool;
typedef struct {
  Pool *pool;
  pthread_t thread;
  int id;
  State state;
  uint64_t sum;
} Worker;
struct Pool {
  pthread_mutex_t lock;
  pthread_cond_t ready, done;
  int count, started, pending, stop;
  uint64_t generation;
  int64_t n, *output;
  int mode;
  Callback *functions;
  void **contexts;
  Worker workers[];
};
enum { EACH, SUM, COUNT, MAP, FILTER, INVOKE, FILTER_I32 };
static void range(Worker *w, int count) {
  Pool *p = w->pool;
  int64_t chunk = p->n / count, rem = p->n % count;
  int64_t begin = chunk * w->id + (w->id < rem ? w->id : rem),
          end = begin + chunk + (w->id < rem);
  uint64_t sum = 0;
  for (int64_t i = begin; i < end; i++) {
    int64_t k = p->mode == INVOKE ? i : 0;
    int64_t v = p->functions[k](p->contexts[k], NULL, i, &w->state);
    if (w->state.error)
      break;
    if (p->output)
      p->output[i] = v;
    else
      sum += (uint64_t)v;
  }
  w->sum = sum;
}
static void *work(void *arg) {
  Worker *w = arg;
  Pool *p = w->pool;
  uint64_t seen = 0;
  pthread_mutex_lock(&p->lock);
  for (;;) {
    while (!p->stop && seen == p->generation)
      pthread_cond_wait(&p->ready, &p->lock);
    if (p->stop)
      break;
    seen = p->generation;
    pthread_mutex_unlock(&p->lock);
    range(w, p->count);
    pthread_mutex_lock(&p->lock);
    if (!--p->pending)
      pthread_cond_signal(&p->done);
  }
  pthread_mutex_unlock(&p->lock);
  return NULL;
}
void *naxus_threads_pool(int64_t limit) {
  if (limit == 0) {
    limit = sysconf(_SC_NPROCESSORS_ONLN);
    if (limit < 1)
      limit = 1;
    if (limit > 32)
      limit = 32;
  }
  if (limit < 1 || limit > 64)
    return NULL;
  Pool *p = calloc(1, sizeof *p + limit * sizeof(Worker));
  if (!p)
    return NULL;
  if (pthread_mutex_init(&p->lock, NULL))
    goto fail;
  if (pthread_cond_init(&p->ready, NULL))
    goto lock;
  if (pthread_cond_init(&p->done, NULL))
    goto ready;
  p->count = (int)limit;
  for (int i = 0; i < p->count; i++) {
    p->workers[i].id = i;
    p->workers[i].pool = p;
  }
  return p;
ready:
  pthread_cond_destroy(&p->ready);
lock:
  pthread_mutex_destroy(&p->lock);
fail:
  free(p);
  return NULL;
}
void naxus_threads_pool_free(Pool *p) {
  pthread_mutex_lock(&p->lock);
  p->stop = 1;
  pthread_cond_broadcast(&p->ready);
  pthread_mutex_unlock(&p->lock);
  for (int i = 0; i < p->started; i++)
    join_thread(p->workers[i].thread);
  pthread_cond_destroy(&p->ready);
  pthread_cond_destroy(&p->done);
  pthread_mutex_destroy(&p->lock);
  free(p);
}
int64_t naxus_threads_batch(Pool *p, int mode, int64_t n, Callback *functions,
                            void **contexts, State *s, Discard discard,
                            void *list, int (*push)(void *, long long),
                            const void *input) {
  // A bootstrap compiler still emits FILTER for its 64-bit input.
  int narrow = mode == FILTER_I32;
  if (narrow)
    mode = FILTER;
  if (n <= 0)
    return 0;
  int serial = p->count == 1 || n < (mode == INVOKE ? 2 : 64);
  p->n = n;
  p->mode = mode;
  p->functions = functions;
  p->contexts = contexts;
  p->output = NULL;
  if (mode == MAP || mode == FILTER) {
    p->output = calloc(n, sizeof(int64_t));
    if (!p->output) {
      s->error = 5;
      return 0;
    }
  }
  if (serial)
    range(p->workers, 1);
  else {
    while (p->started < p->count) {
      Worker *w = p->workers + p->started;
      if (pthread_create(&w->thread, NULL, work, w)) {
        free(p->output);
        s->error = THREAD_ERROR;
        return 0;
      }
      p->started++;
    }
    pthread_mutex_lock(&p->lock);
    p->pending = p->count;
    p->generation++;
    pthread_cond_broadcast(&p->ready);
    while (p->pending)
      pthread_cond_wait(&p->done, &p->lock);
    pthread_mutex_unlock(&p->lock);
  }
  uint64_t sum = 0;
  for (int i = 0; i < (serial ? 1 : p->count); i++) {
    merge(s, &p->workers[i].state, discard);
    sum += p->workers[i].sum;
  }
  if (p->output && !s->error) {
    for (int64_t i = 0; i < n; i++) {
      if (mode == FILTER && !p->output[i])
        continue;
      int64_t value = p->output[i];
      if (mode == FILTER)
        value = narrow ? ((const int32_t *)input)[i] : ((const int64_t *)input)[i];
      if (!push(list, value)) {
        s->error = 5;
        break;
      }
    }
  }
  free(p->output);
  return (int64_t)sum;
}
