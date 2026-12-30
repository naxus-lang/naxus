#define _DARWIN_C_SOURCE 1
// Thread-local reactor. Workers only touch copied inputs and private outputs.
// A release/acquire handoff publishes worker results. Mixed waits use a pipe.
#define _POSIX_C_SOURCE 200809L
#include "naxus_async.h"
#ifdef NX_REQUEST_NET
#define NX_ASYNC_NET 1
#define NX_ASYNC_TLS 1
#endif
#ifdef NX_WEB
#include "naxus_web.h"
#endif
#include "naxus_string.h"
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#ifdef __APPLE__
#include <sys/event.h>
#else
#include <sys/epoll.h>
#endif

// Regular files use bounded byte buffering. Pipes retain getline semantics
// so the consumer can see the first line before the writer closes.
typedef struct {
  FILE *stream;
  size_t start, next, end, capacity;
  int regular;
} Lines;
// Direct C users get the full ABI. The IR linker can exclude unused paths.
#ifndef NX_ASYNC_FILES
#define NX_ASYNC_FILES 1
#endif
#ifndef NX_ASYNC_LINES
#define NX_ASYNC_LINES 1
#endif
#ifndef NX_ASYNC_SOCKETS
#define NX_ASYNC_SOCKETS 1
#endif
#define NX_ASYNC_IO (NX_ASYNC_FILES || NX_ASYNC_SOCKETS)
typedef struct Job Job;
struct Job {
  Job *next, *work;
  void *scope;
  const void *queue;
#ifndef NX_NO_REACTIVE
  const void *subscription;
#endif
  int64_t lane;
  size_t heap_slot;
  int64_t deadline, finished;
  int64_t id, signal, due, limit;
  int fd;
  uint8_t op, status, queued, done, aborted, eof, discard, buffered;
  _Atomic uint8_t published;
  size_t size, sent;
  char *path, *data;
  Lines *reader;
#ifdef NX_ASYNC_NET
  struct Network *net;
#ifdef NX_REQUEST_NET
  // Only request-owned DNS work uses a private completion descriptor.
  void (*notify_request)(Job *);
#endif
#endif
};
typedef struct {
  Job *list, *head, *tail;
  Job first; // A sequential chain never needs a heap node.
  int pipe[2], started, stop;
#if NX_ASYNC_FILES
  unsigned runtime_depth;
  size_t outstanding;
  pthread_t threads[4];
#endif
  pthread_mutex_t lock;
  pthread_cond_t cond, completed;
  int notify;
  int64_t serial;
  Job **timers;
  size_t used, capacity;
  size_t parked, simple;
#ifdef __APPLE__
  int timer_kq; // descriptor + 1, zero before first use
#endif
} Loop;
static _Thread_local Loop loop;
static int64_t now(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return t.tv_sec * 1000000000LL + t.tv_nsec;
}
static int64_t deadline(int64_t ms) {
  int64_t t = now();
  if (t < 0 || ms < 0 || ms > (INT64_MAX - t) / 1000000)
    return -13;
  return t + ms * 1000000;
}
static Job *find(int64_t id) {
  if (!id)
    return NULL;
  for (Job *j = loop.list; j; j = j->next)
    if (j->id == id)
      return j;
  return NULL;
}
// Indices are one-based so a zeroed job is never considered registered.
static void put_timer(size_t i, Job *j) {
  loop.timers[i] = j;
  j->heap_slot = i;
}
// Keep one copy of heap repair across registration, timeout and cleanup.
// Inlining all three can push a small file reader into another text page.
#if NX_ASYNC_FILES && (defined(__GNUC__) || defined(__clang__))
__attribute__((noinline))
#endif
static void sift_timer(size_t i, Job *j) {
  while (i > 1 && loop.timers[i / 2]->deadline > j->deadline) {
    put_timer(i, loop.timers[i / 2]);
    i /= 2;
  }
  while (2 * i <= loop.used) {
    size_t child = 2 * i;
    if (child < loop.used &&
        loop.timers[child + 1]->deadline < loop.timers[child]->deadline)
      child++;
    if (loop.timers[child]->deadline >= j->deadline)
      break;
    put_timer(i, loop.timers[child]);
    i = child;
  }
  put_timer(i, j);
}
static int arm(Job *j) {
  if (j->deadline == NX_ASYNC_NO_DEADLINE)
    return 0;
  if (loop.used == loop.capacity) {
    if (loop.capacity > SIZE_MAX / sizeof(Job *) / 2 - 1)
      return -1;
    size_t cap = loop.capacity ? 2 * loop.capacity : 8;
    Job **p = realloc(loop.timers, (cap + 1) * sizeof *p);
    if (!p)
      return -1;
    loop.timers = p;
    loop.capacity = cap;
  }
  sift_timer(++loop.used, j);
  return 0;
}
static void disarm(Job *j) {
  size_t i = j->heap_slot;
  if (!i)
    return;
  Job *last = loop.timers[loop.used--];
  if (i <= loop.used)
    sift_timer(i, last);
  j->heap_slot = 0;
}
// Skip complete ASCII words only. The first non-ASCII word and everything
// following it go through the common UTF-8 validator, including split scalars.
static int valid_text(const char *data, size_t size) {
  while (size >= 16) {
    uint64_t words[2];
    memcpy(words, data, sizeof words);
    if ((words[0] | words[1]) & UINT64_C(0x8080808080808080))
      break;
    data += 16;
    size -= 16;
  }
  return !size || naxus_valid_utf8(data, size);
}
static char *copy(const NaxusString *s) {
  if (!s || s->len > SIZE_MAX - 1)
    return NULL;
  char *p = malloc(s->len + 1);
  if (p) {
    memcpy(p, s->data, s->len);
    p[s->len] = 0;
  }
  return p;
}
// Inspect only bytes already read. A consumer may stop before the next
// line, so defer validation, allocation and errors until it asks for it.
static int select_line(Job *j, size_t scan) {
  Lines *r = j->reader;
  const char *nl =
      r->end > scan ? memchr(j->data + scan, '\n', r->end - scan) : NULL;
  if (!nl && !feof(r->stream) && !ferror(r->stream))
    return 0;
  if (!nl && ferror(r->stream)) {
    j->status = 13;
    return 1;
  }
  size_t end = nl ? (size_t)(nl - j->data) : r->end;
  r->next = end + (nl != NULL);
  j->eof = !nl && end == r->start;
  if (end > r->start && j->data[end - 1] == '\r')
    end--;
  j->size = end - r->start;
  return 1;
}

#if NX_ASYNC_FILES
static void read_line(Job *j) {
  Lines *r = j->reader;
  FILE *f = r->stream;
  if (!r->regular) {
    ssize_t n = getline(&j->data, &r->capacity, f);
    if (n < 0) {
      j->eof = 1;
      if (!feof(f))
        j->status = 13;
    } else {
      if (n && j->data[n - 1] == '\n')
        n--;
      if (n && j->data[n - 1] == '\r')
        n--;
      j->size = (size_t)n;
    }
    return;
  }
  if (r->start) {
    r->end -= r->start;
    if (r->end)
      memmove(j->data, j->data + r->start, r->end);
    r->start = 0;
  }
  for (;;) {
    if (r->end == r->capacity) {
      if (r->capacity > SIZE_MAX / 2) {
        j->status = 5;
        return;
      }
      size_t cap = r->capacity ? 2 * r->capacity : 8192;
      char *data = realloc(j->data, cap);
      if (!data) {
        j->status = 5;
        return;
      }
      j->data = data;
      r->capacity = cap;
    }
    size_t scan = r->end;
    size_t amount = r->capacity - scan;
    if (amount > 8192)
      amount = 8192;
    r->end += fread(j->data + scan, 1, amount, f);
    if (select_line(j, scan))
      return;
  }
}

static void file_job(Job *j) {
  if (NX_ASYNC_LINES && j->reader) {
    read_line(j);
    return;
  }
  FILE *f = fopen(j->path, j->op == 3 ? "wb" : "rb");
  if (!f) {
    j->status = 13;
    return;
  }
  if (NX_ASYNC_LINES && j->op == 4) {
    Lines *r = calloc(1, sizeof *r);
    if (!r) {
      fclose(f);
      j->status = 5;
      return;
    }
    struct stat st;
    r->regular = !fstat(fileno(f), &st) && S_ISREG(st.st_mode);
    r->stream = f;
    j->reader = r;
    read_line(j);
    return;
  }
  if (j->op == 3) {
    if (fwrite(j->data, 1, j->size, f) != j->size)
      j->status = 13;
  } else {
    // Reserve the string header while reading so full-size results can move
    // to the consumer. One extra byte distinguishes an exact block from EOF.
    size_t cap = 4097;
    for (;;) {
      char *buf = realloc(j->data, sizeof(NaxusString) + cap + 1);
      if (!buf) {
        j->status = 5;
        break;
      }
      j->data = buf;
      j->size +=
          fread(buf + sizeof(NaxusString) + j->size, 1, cap - j->size, f);
      if (ferror(f)) {
        j->status = 13;
        break;
      }
      if (feof(f))
        break;
      if (cap > (SIZE_MAX - sizeof(NaxusString) - 1) / 2) {
        j->status = 5;
        break;
      }
      cap *= 2;
    }
  }
  if (fclose(f))
    j->status = 13;
}
#ifdef NX_ASYNC_NET
#include "naxus_net.h"
#ifdef NX_REQUEST_NET
#include "naxus_request_net.h"
#endif
#endif
static void *worker(void *arg) {
  Loop *l = arg;
  pthread_mutex_lock(&l->lock);
  for (;;) {
    while (!l->head && !l->stop)
      pthread_cond_wait(&l->cond, &l->lock);
    if (!l->head)
      break;
    Job *j = l->head;
    l->head = j->work;
    if (!l->head)
      l->tail = NULL;
    pthread_mutex_unlock(&l->lock);
#ifdef NX_ASYNC_NET
    if (j->net)
      resolve_host(j);
    else
#endif
      file_job(j);
    j->finished = now();
    pthread_mutex_lock(&l->lock);
    l->outstanding--;
    j->done = 1;
#ifdef NX_REQUEST_NET
    if (j->notify_request) {
      j->notify_request(j);
      continue;
    }
#endif
    // After publication the executor can consume and release j immediately.
    atomic_store_explicit(&j->published, 1, memory_order_release);
    if (l->notify) {
      l->notify = 0;
      while (write(l->pipe[1], "!", 1) < 0 && errno == EINTR) {
      }
    }
    pthread_cond_signal(&l->completed);
  }
  pthread_mutex_unlock(&l->lock);
  return NULL;
}
// With no remaining registrations, serialize with the last worker's
// notification (publication may precede the pipe write).
static void close_notification(void) {
  if (loop.pipe[0] < 0)
    return;
  pthread_mutex_lock(&loop.lock);
  loop.notify = 0;
  close(loop.pipe[0]);
  close(loop.pipe[1]);
  loop.pipe[0] = -1;
  pthread_mutex_unlock(&loop.lock);
}
static void shutdown_pool(void) {
  if (!loop.started)
    return;
  pthread_mutex_lock(&loop.lock);
  loop.stop = 1;
  pthread_cond_broadcast(&loop.cond);
  pthread_mutex_unlock(&loop.lock);
  for (int i = 0; i < loop.started; i++)
    pthread_join(loop.threads[i], NULL);
  pthread_mutex_destroy(&loop.lock);
  pthread_cond_destroy(&loop.completed);
  pthread_cond_destroy(&loop.cond);
  loop.started = loop.stop = 0;
}
void nx_async_runtime_enter(void) { loop.runtime_depth++; }
void nx_async_runtime_leave(void) {
  if (!loop.runtime_depth)
    return;
  loop.runtime_depth--;
  if (!loop.runtime_depth && !loop.list)
    shutdown_pool();
}
static int submit(Job *j) {
  if (!loop.started) {
    loop.pipe[0] = -1;
    if (pthread_mutex_init(&loop.lock, NULL))
      return -1;
    if (pthread_cond_init(&loop.cond, NULL)) {
      pthread_mutex_destroy(&loop.lock);
      return -1;
    }
    if (pthread_cond_init(&loop.completed, NULL)) {
      pthread_cond_destroy(&loop.cond);
      pthread_mutex_destroy(&loop.lock);
      return -1;
    }
  }
  pthread_mutex_lock(&loop.lock);
#ifdef NX_REQUEST_NET
  // Timed out DNS lookups still count until getaddrinfo returns.
  if (j->notify_request && loop.outstanding >= 64) {
    pthread_mutex_unlock(&loop.lock);
    return -1;
  }
#endif
  // Count both queued and running jobs. A sequential reader needs one
  // worker. If expansion fails the existing threads drain the queue.
  if (loop.outstanding >= (size_t)loop.started &&
      (size_t)loop.started < sizeof loop.threads / sizeof *loop.threads) {
    if (!pthread_create(&loop.threads[loop.started], NULL, worker, &loop))
      loop.started++;
    else if (!loop.started) {
      pthread_mutex_unlock(&loop.lock);
      pthread_cond_destroy(&loop.completed);
      pthread_cond_destroy(&loop.cond);
      pthread_mutex_destroy(&loop.lock);
      return -1;
    }
  }
  loop.outstanding++;
  if (loop.tail)
    loop.tail->work = j;
  else
    loop.head = j;
  loop.tail = j;
  atomic_store_explicit(&j->published, 0, memory_order_relaxed);
  j->queued = 1;
  pthread_cond_signal(&loop.cond);
  pthread_mutex_unlock(&loop.lock);
  return 0;
}
#else
static int submit(Job *j) {
  (void)j;
  return -1;
}
#endif
static int plain_timer(Job *j) {
  // A separate timeout or signal can set aborted between park and unpark.
  // Only count timers whose classification stays stable during polling.
  return j->op == 1 && j->limit == NX_ASYNC_NO_DEADLINE &&
         !j->signal && !j->aborted;
}
static void unpark(Job *j) {
  if (!j->queue)
    return;
  loop.parked--;
  loop.simple -= plain_timer(j);
  j->queue = NULL;
}
static void remove_job(Job *j) {
  unpark(j);
  disarm(j);
  if (NX_ASYNC_FILES && j->queued) {
    pthread_mutex_lock(&loop.lock);
    while (!j->done)
      pthread_cond_wait(&loop.completed, &loop.lock);
    pthread_mutex_unlock(&loop.lock);
  }
  Job **p = &loop.list;
  while (*p != j)
    p = &(*p)->next;
  *p = j->next;
#ifdef NX_ASYNC_NET
  if (j->net)
    release_network(j);
#endif
  if (NX_ASYNC_SOCKETS && j->fd >= 0)
    close(j->fd);
  if (NX_ASYNC_LINES && j->reader) {
    fclose(j->reader->stream);
    free(j->reader);
  }
  free(j->path);
  free(j->data);
  if (j != &loop.first)
    free(j);
}
static int registration_error(Job *j, int code) {
  remove_job(j);
  return -code;
}
static void socket_io(Job *j) {
  ssize_t n;
  if (j->op == 5) {
    n = recv(j->fd, j->data, j->size, MSG_DONTWAIT);
    if (n >= 0) {
      j->size = n;
      j->done = 1;
    }
  } else {
    n = send(j->fd, j->data + j->sent, j->size - j->sent,
             MSG_DONTWAIT | MSG_NOSIGNAL);
    if (n >= 0) {
      j->sent += n;
      j->done = j->sent == j->size;
    }
  }
  if (n < 0 && errno != EINTR && errno != EAGAIN && errno != EWOULDBLOCK) {
    j->status = 13;
    j->done = 1;
  }
}
// Rebuild the wait set from live registrations. No pointer survives a wait.
// Always check completion both before registration and after returning.
static int wait_io(int64_t ns, int timed, Job *self, const void *queue) {
#ifdef __APPLE__
  int k = kqueue();
#else
  int k = epoll_create1(EPOLL_CLOEXEC);
#endif
  if (k < 0)
    return -1;
  int rc = -1;
  for (Job *j = loop.list;; j = j->next) {
    if (j && (self ? self != j : j->queue != queue))
      continue;
    int fd = j ? j->fd : (loop.started ? loop.pipe[0] : -1);
    if (fd >= 0) {
      int wr = j && j->op == 6;
#ifdef NX_ASYNC_NET
      if (j && j->net)
        wr = j->net->writing;
#endif
#ifdef __APPLE__
      struct kevent e;
      EV_SET(&e, fd, wr ? EVFILT_WRITE : EVFILT_READ, EV_ADD, 0, 0, NULL);
      if (kevent(k, &e, 1, NULL, 0, NULL) < 0)
        goto end;
#else
      struct epoll_event e = {.events = wr ? EPOLLOUT : EPOLLIN, .data.fd = fd};
      if (epoll_ctl(k, EPOLL_CTL_ADD, fd, &e) < 0)
        goto end;
#endif
    }
    if (!j)
      break;
  }
#ifdef __APPLE__
  struct kevent out;
  struct timespec t = {ns / 1000000000, ns % 1000000000};
  rc = kevent(k, NULL, 0, &out, 1, timed ? &t : NULL);
#else
  struct epoll_event out;
  rc = epoll_wait(k, &out, 1,
                  !timed                    ? -1
                  : ns / 1000000 >= INT_MAX ? INT_MAX
                                            : (int)((ns + 999999) / 1000000));
#endif
  if (rc < 0 && errno == EINTR)
    rc = 0;
  if (loop.started && loop.pipe[0] >= 0) {
    char buf[128];
    while (read(loop.pipe[0], buf, sizeof buf) > 0) {
    }
  }
end:
  close(k);
  return rc;
}
static void wait_timer(int64_t ns) {
#ifdef __APPLE__
  // Short deadlines are sensitive to the kernel's default timer coalescing.
  // Reuse a private descriptor, never spin or change thread scheduling policy.
  if (ns <= 2000000) {
    if (!loop.timer_kq)
      loop.timer_kq = kqueue() + 1;
    if (loop.timer_kq) {
      struct kevent event, out;
      EV_SET(&event, 1, EVFILT_TIMER, EV_ADD | EV_ONESHOT,
             NOTE_NSECONDS | NOTE_CRITICAL, ns, NULL);
      int rc = kevent(loop.timer_kq - 1, &event, 1, &out, 1, NULL);
      if ((rc > 0 && !(out.flags & EV_ERROR)) || (rc < 0 && errno == EINTR))
        return;
    }
  }
#endif
  struct timespec delay = {ns / 1000000000, ns % 1000000000};
  nanosleep(&delay, NULL);
}
// Recheck under the publication lock before sleeping. File-only groups
// need no kernel event set. Arm just one pipe notification for mixed I/O.
static int wait_workers(Job *self, const void *queue, int mixed) {
  pthread_mutex_lock(&loop.lock);
  for (Job *j = loop.list; j; j = j->next) {
    if ((self ? self == j : j->queue == queue) && j->queued && j->done) {
      pthread_mutex_unlock(&loop.lock);
      return 0;
    }
  }
  if (mixed) {
    if (loop.pipe[0] < 0) {
      int fd[2];
      if (pipe(fd)) {
        pthread_mutex_unlock(&loop.lock);
        return -1;
      }
      if (fcntl(fd[0], F_SETFL, O_NONBLOCK) < 0 ||
          fcntl(fd[1], F_SETFL, O_NONBLOCK) < 0) {
        close(fd[0]);
        close(fd[1]);
        pthread_mutex_unlock(&loop.lock);
        return -1;
      }
      loop.pipe[0] = fd[0];
      loop.pipe[1] = fd[1];
    }
    loop.notify = 1;
  } else
    pthread_cond_wait(&loop.completed, &loop.lock);
  pthread_mutex_unlock(&loop.lock);
  return mixed;
}
static int timed_out(const Job *j, int64_t t) {
  if (j->op == 1)
    return nx_async_timeout_first(j->limit, j->due) && t >= j->limit;
  // A published I/O result can win a tie, even if it finished at zero.
  if (j->limit == NX_ASYNC_NO_DEADLINE)
    return 0;
  return j->done ? j->finished > j->limit : t >= j->limit;
}
static int pending(Job *self, const void *queue, int64_t live) {
  for (;;) {
#ifdef NX_WEB
    int cancelled = nx_web_cancelled();
    if (cancelled) return -cancelled;
#endif
    int count = 0, ready = 0, io = 0, workers = 0;
    int64_t t = now();
    for (Job *j = loop.list; j; j = j->next) {
      if (j->op > 6 || (self ? self != j : j->queue != queue))
        continue;
      count++;
      Job *signal = find(j->signal);

      if (NX_ASYNC_FILES && j->queued) {
        if (atomic_load_explicit(&j->published, memory_order_acquire)) {
          j->queued = 0;
#ifdef NX_ASYNC_NET
          if (j->net && !j->status) {
            j->done = 0;
            j->finished = 0;
          }
#endif
        } else {
          if (j->limit != NX_ASYNC_NO_DEADLINE && t >= j->limit)
            disarm(j);
          workers = 1;
          continue;
        }
      }
      if (!j->aborted && timed_out(j, t))
        j->aborted = 11;
      if (signal && signal->aborted &&
          (!j->done || signal->finished < j->finished) &&
          (j->op != 1 || signal->finished < j->due) &&
          (j->limit == NX_ASYNC_NO_DEADLINE || signal->finished < j->limit))
        j->aborted = 12;
      if (j->aborted) {
        j->done = 1;
        j->status = j->aborted;
      }
      if (j->op == 1 && t >= j->due)
        j->done = 1;
      if (NX_ASYNC_SOCKETS && !j->done &&
          (j->fd >= 0
#ifdef NX_ASYNC_NET
           || j->net
#endif
           )) {
#ifdef NX_ASYNC_NET
        if (j->net)
          network_io(j);
        else
#endif
          socket_io(j);
        io = 1;
      }
      if (j->done) {
        ready++;
        disarm(j);
        continue;
      }
    }
    if (self && !self->queued && self->done)
      return 0;
    if (!count)
      return 0;
    if (ready || count < live)
      return 1;
    Job *next = NULL;
    if (loop.used) {
      // Nested executors may own earlier deadlines. Only wait on this queue.
      Job *first = loop.timers[1];
      if (self ? self == first : first->queue == queue)
        next = first;
      else
        for (size_t k = 1; k <= loop.used; k++) {
          Job *entry = loop.timers[k];
          if ((self ? self == entry : entry->queue == queue) &&
              (!next || entry->deadline < next->deadline))
            next = entry;
        }
    }
    int64_t ns = next ? next->deadline - now() : INT64_MAX;
    if (ns <= 0)
      continue;
#ifdef NX_WEB
    if (nx_web_active()) {
      // Give the HTTP loop ownership of sleeping and disconnect detection.
      // Pending worker jobs publish completion on the next tick.
      int64_t ms = (io || workers) ? 1 : ns / 1000000 + (ns % 1000000 != 0);
      nx_web_wait(-1,0,nx_web_now()+ms);
      continue;
    }
#endif
    if (NX_ASYNC_FILES && workers) {
      int armed = wait_workers(self, queue, io || next);
      if (armed < 0)
        return -13;
      if (!armed)
        continue;
    }
    if (NX_ASYNC_IO && (io || workers)) {
      if (wait_io(ns, next != NULL, self, queue) < 0)
        return -13;
    } else {
      wait_timer(ns);
    }
  }
}
int64_t nx_async_cmd(void *scope, int op, int64_t x, int64_t y, int64_t z,
                     const NaxusString *a, const NaxusString *b) {
#ifdef NX_ASYNC_NET
  if ((op == 5 || op == 6) && x > INT_MAX)
    return nx_async_net(scope, op, x, y, z, a, b);
#endif
  if ((!NX_ASYNC_FILES && op >= 2 && op <= 4) || (!NX_ASYNC_LINES && op == 4) ||
      (!NX_ASYNC_SOCKETS && (op == 5 || op == 6)))
    return -13;
#ifndef NX_NO_REACTIVE
  if (op == 35) return now();
#endif
  if (op == 99) {
    Job *next;
    for (Job *j = loop.list; j; j = next) {
      next = j->next;
      if (j->scope == scope)
        remove_job(j);
    }
    if (!loop.list) {
#if NX_ASYNC_FILES
      if (loop.started) {
        close_notification();
        if (!loop.runtime_depth)
          shutdown_pool();
      }
#endif
#ifdef __APPLE__
      if (loop.timer_kq)
        close(loop.timer_kq - 1);
      loop.timer_kq = 0;
#endif
      free(loop.timers);
      loop.timers = NULL;
      loop.used = loop.capacity = 0;
    }
    return 0;
  }
  if (op == 8)
    return deadline(x);
  if (op == 18)
    return x < 0 ? -13 : now() >= x ? -11 : 0;
  if (op >= 1 && op <= 7 && y < NX_ASYNC_NO_DEADLINE)
    return -13;
  // Keep the descriptor and stdio buffer between pulls, never the line.
  if (NX_ASYNC_LINES && op == 4 && x) {
    Job *j = find(x);
    if (!j || j->op != 4 || j->queued || j->scope != scope || !j->reader)
      return -13;
    j->work = NULL;
    j->buffered = 0;
    j->done = 0;
    j->finished = 0;
    Lines *r = j->reader;
    if (r->regular) {
      r->start = r->next;
      if (select_line(j, r->start)) {
        j->finished = now();
        j->done = 1;
        j->buffered = 1;
        if (timed_out(j, j->finished))
          j->status = 11;
        return j->id;
      }
    }
    if (arm(j))
      return registration_error(j, 5);
    if (submit(j))
      return registration_error(j, 13);
    return j->id;
  }
  if (op >= 1 && op <= 7) {
    Job *j;
    if (!loop.list) {
      j = &loop.first;
      memset(j, 0, sizeof *j);
    } else
      j = calloc(1, sizeof *j);
    if (!j)
      return -5;
    atomic_init(&j->published, 0);
    j->id = ++loop.serial;
    j->scope = scope;
    j->op = op;
    j->fd = -1;
    j->next = loop.list;
    loop.list = j;
    j->limit = y;
    j->signal = z;
    Job *sig = find(z);
    if (z && (!sig || sig->op != 7))
      return registration_error(j, 12);
    if (sig && sig->aborted) {
      j->aborted = j->status = 12;
      j->done = 1;
      return j->id;
    }
    j->deadline = y;
    if (op == 1) {
      j->due = deadline(x);
      if (j->due < 0)
        return registration_error(j, 13);
      if (!nx_async_timeout_first(y, j->due))
        j->deadline = j->due;
    } else if (y != NX_ASYNC_NO_DEADLINE && y <= now()) {
      j->status = 11;
      j->done = 1;
      return j->id;
    }
    if (arm(j))
      return registration_error(j, 5);
    if (NX_ASYNC_FILES && op >= 2 && op <= 4) {
      if (!a || memchr(a->data, 0, a->len))
        return registration_error(j, 13);
      if (!(j->path = copy(a)))
        return registration_error(j, 5);
      if (op == 3) {
        if (!(j->data = copy(b)))
          return registration_error(j, 5);
        j->size = b->len;
      }

      if (submit(j))
        return registration_error(j, 13);
    }
    if (NX_ASYNC_SOCKETS && (op == 5 || op == 6)) {
      if (x < 0 || x > INT_MAX || (op == 6 && !a))
        return registration_error(j, 13);
      if (op == 5) {
        j->size = 4096;
        j->data = malloc(j->size);
      } else {
        j->size = a->len;
        j->data = (char *)a->data;
      }
      if (!j->data)
        return registration_error(j, 5);
      // Borrow only for the first nonblocking attempt. A parked operation
      // owns its descriptor and any unsent suffix, never a caller pointer.
      j->fd = (int)x;
      socket_io(j);
      j->fd = -1;
      if (op == 6)
        j->data = NULL;
      if (j->done) {
        j->finished = now();
        j->buffered = 1;
      } else {
        j->fd = dup((int)x);
        if (j->fd < 0)
          return registration_error(j, 13);
        if (op == 6) {
          j->size -= j->sent;
          j->data = malloc(j->size);
          if (!j->data)
            return registration_error(j, 5);
          memcpy(j->data, a->data + j->sent, j->size);
          j->sent = 0;
        }
      }
    }
    return j->id;
  }
#ifndef NX_NO_REACTIVE
  if (op == 34) {
    Job *next;
    for (Job *job = loop.list; job; job = next) {
      next = job->next;
      if (job->scope == scope && job->subscription == a)
        remove_job(job);
    }
    return 0;
  }
#endif
  if (op == 21) {
    for (Job *j = loop.list; j; j = j->next)
      if (j->queue && j->queue == a) {
        loop.simple -= plain_timer(j);
        j->discard = 1;
        j->aborted = 12;
      }
    return 0;
  }
#ifdef NX_WEB
  if (!x && (op == 10 || op == 17) && nx_web_active()) {
    int cancelled = nx_web_peer_closed();
    return op == 10 ? cancelled != 0 : -cancelled;
  }
#endif
  Job *j = find(x);
  if (!j)
    return -13;
  if (op == 9) {
    if (j->queue)
      loop.simple -= plain_timer(j);
    if (!j->aborted)
      j->finished = now();
    j->aborted = 1;
    return 0;
  }
  if (op == 10)
    return j->aborted != 0;
  if (op == 11) {
    if (!a)
      return pending(j, NULL, 1);
    // An immediately ready read/write still yields once inside a group.
    if (!j->queued && j->done && !j->buffered)
      return 0;
    j->buffered = 0;
    if (!j->queue) {
      loop.parked++;
      loop.simple += plain_timer(j);
    }
    j->lane = y;
    j->queue = a;
#ifndef NX_NO_REACTIVE
    j->subscription = b;
#endif
    return 1;
  }
  if (op == 12) {
    int status = j->status;
    if (status)
      remove_job(j);
    return -status;
  }
  if (op == 13)
    return j->id;
  if (op == 14)
    return j->eof;
  if (NX_ASYNC_IO && op == 15) {
    char *bytes = j->data;
    if (j->op == 2) {
      if (!bytes)
        return -13;
      bytes += sizeof(NaxusString);
    }
    if (NX_ASYNC_LINES && j->reader && j->size)
      bytes += j->reader->start;
    if (!valid_text(bytes, j->size)) {
      remove_job(j);
      return -13;
    }
    NaxusString *s;
    if (j->op == 2 && j->size >= 2048) {
      s = (NaxusString *)j->data;
      j->data = NULL;
    } else {
      if (j->size > SIZE_MAX - sizeof *s - 1 ||
          !(s = malloc(sizeof *s + j->size + 1))) {
        remove_job(j);
        return -5;
      }
      if (j->size)
        memcpy(s + 1, bytes, j->size);
    }
    s->data = (char *)(s + 1);
    s->len = j->size;
    ((char *)(s + 1))[s->len] = 0;
    return (intptr_t)s;
  }
  if (op == 19) {
    remove_job(j);
    return 0;
  }
  if (op == 16) {
    if (NX_ASYNC_LINES && j->op == 4 && !j->eof) {
      j->size = 0;
      return 0;
    }
    remove_job(j);
    return 0;
  }
  if (op == 17)
    return j->aborted ? -12 : 0;
  return -13;
}

// Each pending job is absent from the runnable queue. Reinsert its lane
// once, after removing the registration. A parked parent is not runnable.
void nx_async_wake(void *queue, void *tail, void *live, int32_t *waiting,
                   int64_t width, int dynamic) {
  int64_t active = dynamic ? *(int64_t *)live : *(int32_t *)live;
  if (waiting && *waiting >= 0)
    active--;
  if (!active || !loop.parked)
    return;
  // At least one runnable lane, no external wake source, and the earliest
  // deadline in any nested queue is still in the future.
  if (loop.parked < (uint64_t)active && loop.simple == loop.parked &&
      loop.used && loop.timers[1]->deadline > now())
    return;
  int rc = pending(NULL, queue, active);
  Job *next;
  for (Job *j = loop.list; j; j = next) {
    next = j->next;
    if (j->queue != queue)
      continue;
    if (NX_ASYNC_FILES && j->queued && rc < 0) {
      pthread_mutex_lock(&loop.lock);
      while (!j->done)
        pthread_cond_wait(&loop.completed, &loop.lock);
      pthread_mutex_unlock(&loop.lock);
      j->queued = 0;
    }
    if (j->queued)
      continue;
    if (rc < 0) {
      j->status = 13;
      j->done = 1;
    }
    if (!j->done)
      continue;
    unpark(j);
    if (dynamic) {
      int64_t *back = tail;
      ((int64_t *)queue)[*back] = j->lane;
      *back = (*back + 1) % width;
    } else {
      int32_t *back = tail;
      ((int32_t *)queue)[*back] = (int32_t)j->lane;
      *back = (*back + 1) % width;
    }
    if (j->discard)
      remove_job(j);
  }
}
