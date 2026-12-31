// Cooperative, bounded HTTP/1.1 server. One poll set and scheduler per
// worker. The legacy Http.serve object is independent of this translation unit.
#define _XOPEN_SOURCE 700
#define _DARWIN_C_SOURCE 1
#define _DEFAULT_SOURCE 1
#include "naxus_web.h"
#ifdef NX_REQUEST_NET
#include "naxus_async.h"
#endif
#include "naxus_http_reply.h"
#include "naxus_http_fields.h"
#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#ifdef NX_WEB_TLS
#include <openssl/err.h>
#include <openssl/ssl.h>
#endif
#include "naxus_stack.h"
#include <pthread.h>
#ifdef __APPLE__
#include <sched.h>
#endif
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>
#ifndef MSG_NOSIGNAL
#define MSG_NOSIGNAL 0
#endif
extern void *naxus_map_new(void);
extern void naxus_map_free(void *);
extern double naxus_map_set_string(void *, const NaxusString *,
                                   const NaxusString *);
extern const NaxusString *naxus_map_get_string(void *, const NaxusString *);
extern void naxus_string_free(NaxusString *);
typedef struct {
  const NaxusString *method, *path, *query, *body;
  void *headers;
} Request;
typedef NxHttpResponse Response;
typedef const Response *(*Handler)(void *, Response *, const Request *);
typedef struct {
  int workers, connections, requests, timeout;
} Limits;
static _Thread_local Limits config;
static _Thread_local char address[INET6_ADDRSTRLEN];
static _Thread_local int invalid;
static int option(char *out, size_t cap, const NaxusString *value) {
  if (!value || !value->len || value->len >= cap ||
      memchr(value->data, 0, value->len))
    return 0;
  memcpy(out, value->data, value->len);
  out[value->len] = 0;
  return 1;
}
void nx_web_bind(const NaxusString *ip) {
  if (!option(address, sizeof address, ip))
    invalid = 1;
}
static int endpoint(struct sockaddr_storage *dst, uint16_t port) {
  struct sockaddr_in *v4 = (void *)dst;
  struct sockaddr_in6 *v6 = (void *)dst;
  if (!address[0] || inet_pton(AF_INET, address, &v4->sin_addr) == 1) {
    v4->sin_family = AF_INET;
    v4->sin_port = htons(port);
    if (!address[0])
      v4->sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    return sizeof(*v4);
  }
  if (inet_pton(AF_INET6, address, &v6->sin6_addr) != 1)
    return 0;
  v6->sin6_family = AF_INET6;
  v6->sin6_port = htons(port);
  return sizeof(*v6);
}
void nx_web_limits(int64_t w, int64_t c, int64_t r, int64_t t) {
  config = (Limits){.workers = -1};
  if (w > 0 && w <= 64 && c > 0 && c <= 1000000 && r > 0 && r <= c && t > 0 &&
      t <= INT_MAX)
    config = (Limits){w, c, r, t};
}
// A permit only limits concurrency. Its holder owns all external resources.
// Waiters live on suspended stacks, and unlink themselves before resuming.
typedef struct Waiter {
  struct Waiter *prev, *next;
  int signal;
} Waiter;
typedef struct {
  Waiter *first, *last;
  char *key;
  void *(*open)(const char *);
  void (*drop)(void *);
  void **idle;
  size_t used;
  int64_t active, waiting, limit, pending;
} Gate;
typedef struct {
  Gate *gate;
  int checked_out;
} Permit;
enum { GateCount = 5 };
typedef struct {
  pthread_mutex_t lock;
  Gate gates[GateCount];
#ifdef NX_WEB_TLS
  SSL_CTX *tls;
#endif
  int listener;
  Limits limit;
  _Atomic int count, busy;
  void *instance;
  Handler handle;
} Server;
typedef struct {
  void *value;
  void (*release)(void *);
} Resource;
typedef struct Client Client;
struct Client {
#ifdef NX_WEB_TLS
  SSL *tls;
  int tls_error;
#endif
  int queued, fd, waitfd, flags, done, closed, cancelled, stream, error;
  int64_t wake, deadline, cleanup_deadline;
  int cleaning;
  Stack context;
  void *stack;
  Resource resource[4];
  char *fields;
  int redirect;
  size_t field_bytes;
  void *headers;
#ifdef NX_WEB_DELIVERY
  Response *output;
#endif
  char *data;
  size_t size, cap, offset;
};
typedef struct {
  Server *server;
  Stack root;
  Client *current;
  void *spare;
  size_t page, bytes;
} Worker;
static _Thread_local Worker *thread;
static _Atomic int stop;
static atomic_flag serving = ATOMIC_FLAG_INIT;
void nx_web_stop(void) { stop = 1; }
static void on_stop(int sig) {
  (void)sig;
  stop = 1;
}
int64_t nx_web_now(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return t.tv_sec * 1000LL + t.tv_nsec / 1000000;
}
int nx_web_active(void) { return thread && thread->current; }
int nx_web_cancelled(void) {
  if (!nx_web_active())
    return 0;
  Client *c = thread->current;
  if (!c->cancelled && nx_web_now() >= c->deadline)
    c->cancelled = 11;
  return c->cancelled;
}
#ifdef NX_WEB_TLS
static _Thread_local char cert_file[4096], key_file[4096];
static _Thread_local int tls_requested;
void nx_web_tls(const NaxusString *chain, const NaxusString *key) {
  tls_requested = 1;
  if (!option(cert_file, sizeof cert_file, chain) ||
      !option(key_file, sizeof key_file, key))
    invalid = 1;
}
static SSL_CTX *server_tls(void) {
  SSL_CTX *ctx = SSL_CTX_new(TLS_server_method());
  if (!ctx)
    return NULL;
  if (SSL_CTX_set_min_proto_version(ctx, TLS1_2_VERSION) != 1 ||
      SSL_CTX_use_certificate_chain_file(ctx, cert_file) != 1 ||
      SSL_CTX_use_PrivateKey_file(ctx, key_file, SSL_FILETYPE_PEM) != 1 ||
      SSL_CTX_check_private_key(ctx) != 1) {
    SSL_CTX_free(ctx);
    return NULL;
  }
  SSL_CTX_set_options(ctx, SSL_OP_NO_COMPRESSION | SSL_OP_NO_RENEGOTIATION);
  SSL_CTX_set_mode(ctx,
                   SSL_MODE_RELEASE_BUFFERS | SSL_MODE_ENABLE_PARTIAL_WRITE);
  return ctx;
}
// Query the error immediately on the originating worker. A retry keeps
// exactly the same arguments and yields to the direction requested by TLS.
static int retry_tls(Client *c, int result, int64_t until) {
  int error = SSL_get_error(c->tls, result);
  short events = error == SSL_ERROR_WANT_READ    ? POLLIN
                 : error == SSL_ERROR_WANT_WRITE ? POLLOUT
                                                 : 0;
  if (events && nx_web_now() < until && !nx_web_wait(c->fd, events, until))
    return 1;
  c->tls_error = error != SSL_ERROR_ZERO_RETURN;
  c->cancelled = 12;
  return 0;
}
static int handshake(Client *c, SSL_CTX *ctx) {
  c->tls = SSL_new(ctx);
  if (!c->tls || !SSL_set_fd(c->tls, c->fd))
    return 0;
  do {
    ERR_clear_error();
    int r = SSL_accept(c->tls);
    if (r == 1)
      return 1;
    if (!retry_tls(c, r, c->deadline))
      return 0;
  } while (!stop);
  return 0;
}
static ssize_t transfer(Client *c, void *data, size_t n, int write,
                        int64_t until) {
  size_t k;
  for (;;) {
    ERR_clear_error();
    int result = write ? SSL_write_ex(c->tls, data, n, &k)
                       : SSL_read_ex(c->tls, data, n, &k);
    if (result == 1)
      return (ssize_t)k;
    if (!retry_tls(c, result, until)) {
      errno = EIO;
      return -1;
    }
  }
}
#endif
static ssize_t receive(Client *c, void *data, size_t n) {
#ifdef NX_WEB_TLS
  if (c->tls)
    return transfer(c, data, n, 0, INT64_MAX);
#endif
  return recv(c->fd, data, n, 0);
}
static int buffered(Client *c) {
#ifdef NX_WEB_TLS
  if (c->tls && SSL_has_pending(c->tls))
    return 1;
#endif
  return c->size != 0;
}
static ssize_t peek_peer(Client *c) {
  char byte;
#ifdef NX_WEB_TLS
  if (c->tls) {
    ERR_clear_error();
    int r = SSL_peek(c->tls, &byte, 1);
    if (r > 0)
      return r;
    int err = SSL_get_error(c->tls, r);
    if (err == SSL_ERROR_WANT_READ || err == SSL_ERROR_WANT_WRITE) {
      errno = EAGAIN;
      return -1;
    }
    c->tls_error = err != SSL_ERROR_ZERO_RETURN;
    return 0;
  }
#endif
  return recv(c->fd, &byte, 1, MSG_PEEK);
}
int nx_web_peer_closed(void) {
  if (!nx_web_active())
    return 0;
  Client *c = thread->current;
  ssize_t n = peek_peer(c);
  if (!n ||
      (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR))
    c->cancelled = 12;
  return nx_web_cancelled();
}
void nx_web_fail(int status) {
  if (nx_web_active())
    thread->current->error = status;
}
void **nx_web_resource(int i, void (*release)(void *)) {
  if (!nx_web_active() || i < 0 || i >= 4)
    return NULL;
  Resource *r = &thread->current->resource[i];
  if (r->value && r->release != release)
    return NULL;
  r->release = release;
  return &r->value;
}
static void release_all(Client *c) {
  for (int i = 3; i >= 0; i--) {
    Resource *r = &c->resource[i];
    if (r->value)
      r->release(r->value);
    *r = (Resource){0};
  }
}
#ifdef NX_WEB_POOL
Client *nx_web_local_waiter(void) {
  return nx_web_active() && thread->server->limit.workers == 1 ? thread->current
                                                               : NULL;
}
void nx_web_wake_local(Client *waiter) {
  // Wake on this or the next poll turn, never re-enter a locked pool.
  waiter->wake = 0;
}
#endif
int nx_web_wait(int fd, short events, int64_t until) {
  Client *c = thread->current;
  if (nx_web_cancelled())
    return -1;
  c->waitfd = fd;
  c->flags = events;
  c->wake = until;
  stack_switch(&c->context, &thread->root, 0);
  return nx_web_cancelled() ? -1 : 0;
}
static int io_events(int direction) {
  if (direction == 3)
    return POLLIN | POLLOUT;
  return direction == 1 ? POLLIN : direction == 2 ? POLLOUT : 0;
}
int nx_web_wait_io(int fd, int direction, int64_t until) {
  int events = io_events(direction);
  if (!nx_web_active() || fd < 0 || !events || nx_web_now() >= until)
    return -1;
  return nx_web_wait(fd, events, until) || nx_web_now() >= until ? -1 : 0;
}
// A cancelled request may still have to notify another peer. Do not poll
// the disconnected client, reset cancellation, or extend this allowance.
int nx_web_wait_cleanup(int fd, int direction, int64_t until) {
  int events = io_events(direction);
  if (!nx_web_active() || fd < 0 || !events)
    return -1;
  Client *c = thread->current;
  int64_t now = nx_web_now();
  if (!c->cleanup_deadline)
    c->cleanup_deadline = now + 100;
  if (until > c->cleanup_deadline)
    until = c->cleanup_deadline;
  if (now >= until)
    return -1;
  c->cleaning = 1;
  c->waitfd = fd;
  c->flags = events;
  c->wake = until;
  stack_switch(&c->context, &thread->root, 0);
  c->cleaning = 0;
  return nx_web_now() >= until ? -1 : 0;
}

// Closing the write end posts a persistent, nonblocking notification. Only
// the head may take a permit. No worker suspends while holding the lock.
static void notify_head(Gate *g) {
  if (g->active < g->limit && g->first && g->first->signal >= 0) {
    close(g->first->signal);
    g->first->signal = -1;
  }
}
void *nx_web_acquire(int64_t slot, int64_t limit, int64_t pending, int64_t until) {
  if (!nx_web_active() || slot < 0 || slot >= GateCount || limit < 1 ||
      limit > 1000000 || pending < 0 || pending > INT_MAX ||
      nx_web_cancelled() || nx_web_now() >= until)
    return NULL;
  Server *s = thread->server;
  Gate *g = &s->gates[slot];
  pthread_mutex_lock(&s->lock);
  if (!g->limit) {
    g->limit = limit;
    g->pending = pending;
  }
  if (g->limit != limit || g->pending != pending)
    goto fail;
  if (g->first || g->active == g->limit) {
    int fds[2];
    if (g->waiting >= pending || pipe(fds))
      goto fail;
    if (fcntl(fds[0], F_SETFD, FD_CLOEXEC) || fcntl(fds[1], F_SETFD, FD_CLOEXEC)) {
      close(fds[0]);
      close(fds[1]);
      goto fail;
    }
    Waiter w = {.prev = g->last, .signal = fds[1]};
    if (g->last)
      g->last->next = &w;
    else
      g->first = &w;
    g->last = &w;
    g->waiting++;
    pthread_mutex_unlock(&s->lock);
    int failed = nx_web_wait_io(fds[0], 1, until);
    pthread_mutex_lock(&s->lock);
    if (w.prev)
      w.prev->next = w.next;
    else
      g->first = w.next;
    if (w.next)
      w.next->prev = w.prev;
    else
      g->last = w.prev;
    g->waiting--;
    close(fds[0]);
    if (w.signal >= 0)
      close(w.signal);
    if (failed || w.prev || w.signal >= 0)
      goto fail;
  }
  if (nx_web_cancelled() || nx_web_now() >= until)
    goto fail;
  Permit *permit = calloc(1, sizeof *permit);
  if (!permit)
    goto fail;
  permit->gate = g;
  g->active++;
  notify_head(g);
  pthread_mutex_unlock(&s->lock);
  return permit;
fail:
  notify_head(g);
  pthread_mutex_unlock(&s->lock);
  return NULL;
}
// The first checkout binds one gate to a resource type and configuration.
// Ownership crosses the lock, but opening and destroying resources never do.
void *nx_web_take(void *permit, const char *key, void *(*open)(const char *),
                  void (*drop)(void *)) {
  if (!permit || !key || !open || !drop || !nx_web_active())
    return NULL;
  Permit *owner = permit;
  if (owner->checked_out)
    return NULL;
  Gate *g = owner->gate;
  Server *s = thread->server;
  pthread_mutex_lock(&s->lock);
  if (!g->idle) {
    char *copy = strdup(key);
    if (!copy)
      goto fail;
    g->idle = calloc((size_t)g->limit, sizeof(void *));
    if (!g->idle) {
      free(copy);
      goto fail;
    }
    g->key = copy;
    g->open = open;
    g->drop = drop;
  }
  if (g->open != open || g->drop != drop || strcmp(g->key, key))
    goto fail;
  void *value = NULL;
  if (g->used) {
    value = g->idle[--g->used];
    g->idle[g->used] = NULL;
  }
  pthread_mutex_unlock(&s->lock);
  if (!value)
    value = open(key);
  owner->checked_out = value != NULL;
  return value;
fail:
  pthread_mutex_unlock(&s->lock);
  return NULL;
}
void nx_web_store(void *permit, void *value) {
  Permit *owner = permit;
  Gate *g = owner->gate;
  owner->checked_out = 0;
  Server *s = thread->server;
  pthread_mutex_lock(&s->lock);
  if (g->used < (size_t)g->limit) {
    g->idle[g->used++] = value;
    value = NULL;
  }
  pthread_mutex_unlock(&s->lock);
  if (value)
    g->drop(value);
}
// A fixed-size byte array belongs to a server, not to a request stack.
// The caller holds the gate's only permit for the entire read/modify/write.
// The existing gate owns and destroys the allocation, including on shutdown.
typedef struct {
  size_t size;
  unsigned char bytes[];
} WebArray;

static void *new_web_array(const char *key) {
  size_t size = (size_t)strtoull(key, NULL, 10);
  if (!size || size > 16 * 1024 * 1024) return NULL;
  WebArray *a = calloc(1, sizeof *a + size);
  if (a) a->size = size;
  return a;
}

static void drop_web_array(void *ptr) {
  WebArray *a = ptr;
  volatile unsigned char *p = a->bytes;
  for (size_t i = 0; i < a->size; ++i) p[i] = 0;
  free(a);
}

int nx_web_array_init(void *permit, int64_t size) {
  if (!permit || ((Permit *)permit)->gate->limit != 1 || size <= 0 || size > 16 * 1024 * 1024)
    return 0;
  char key[32];
  snprintf(key, sizeof key, "%lld", (long long)size);
  WebArray *a = nx_web_take(permit, key, new_web_array, drop_web_array);
  if (!a) return 0;
  nx_web_store(permit, a);
  return 1;
}

static unsigned char *web_array_range(void *permit, int64_t offset, size_t size) {
  if (!permit || offset < 0) return NULL;
  Gate *g = ((Permit *)permit)->gate;
  if (g->open != new_web_array || g->limit != 1 || !g->used) return NULL;
  WebArray *a = g->idle[0];
  if (size > a->size || (uint64_t)offset > a->size - size) return NULL;
  return a->bytes + offset;
}

int64_t nx_web_array_number(void *permit, int64_t offset) {
  int64_t n;
  unsigned char *p = web_array_range(permit, offset, sizeof n);
  if (!p) return -1;
  memcpy(&n, p, sizeof n);
  return n;
}

int nx_web_array_read(void *permit, int64_t offset, void *out, size_t size) {
  unsigned char *p = web_array_range(permit, offset, size);
  if (!p || !out) return 0;
  memcpy(out, p, size);
  return 1;
}

int nx_web_array_write(void *permit, int64_t offset, int64_t n, const void *data, size_t size) {
  if (size > SIZE_MAX - sizeof n || !data) return 0;
  unsigned char *p = web_array_range(permit, offset, sizeof n + size);
  if (!p) return 0;
  memcpy(p, &n, sizeof n);
  memcpy(p + sizeof n, data, size);
  return 1;
}

int nx_web_waiting(int64_t slot) {
  if (!nx_web_active() || slot < 0 || slot >= GateCount)
    return -1;
  Server *s = thread->server;
  pthread_mutex_lock(&s->lock);
  int count = (int)s->gates[slot].waiting;
  pthread_mutex_unlock(&s->lock);
  return count;
}
void nx_web_release(void *permit) {
  if (!permit)
    return;
  Server *s = thread->server;
  Gate *g = ((Permit *)permit)->gate;
  free(permit);
  pthread_mutex_lock(&s->lock);
  g->active--;
  notify_head(g);
  pthread_mutex_unlock(&s->lock);
}
static int write_bytes(Client *c, const char *p, size_t n) {
  int64_t until = nx_web_now() + 10000;
  while (n) {
    ssize_t k;
#ifdef NX_WEB_TLS
    if (c->tls)
      k = transfer(c, (void *)p, n, 1, until);
    else
#endif
      k = send(c->fd, p, n, MSG_NOSIGNAL);
    if (k > 0) {
      n -= k;
      p += k;
      continue;
    }
    if (k < 0 && errno == EINTR)
      continue;
    if (k < 0 && (errno == EAGAIN || errno == EWOULDBLOCK) &&
        nx_web_now() < until && nx_web_wait(c->fd, POLLOUT, until) == 0)
      continue;
    c->cancelled = 12;
    return -1;
  }
  return 0;
}
int nx_web_write(const void *p, size_t n) {
  return nx_web_active() && !nx_web_cancelled()
             ? write_bytes(thread->current, p, n)
             : -1;
}
int nx_web_read(void *out, size_t size) {
  Client *c = thread->current;
  char *p = out;
  while (size) {
    if (c->offset < c->size) {
      size_t k = c->size - c->offset;
      if (k > size)
        k = size;
      memcpy(p, c->data + c->offset, k);
      c->offset += k;
      size -= k;
      p += k;
      continue;
    }
    ssize_t k = receive(c, p, size);
    if (k > 0) {
      size -= k;
      p += k;
      continue;
    }
    if (k < 0 && errno == EINTR)
      continue;
    if (k < 0 && (errno == EAGAIN || errno == EWOULDBLOCK) &&
        nx_web_wait(c->fd, POLLIN, INT64_MAX) == 0)
      continue;
    // EOF while waiting for a frame is a disconnect, not a close frame.
    c->cancelled = 12;
    return -1;
  }
  return 0;
}
const NaxusString *nx_web_header(const char *key) {
  if (!nx_web_active())
    return NULL;
  NaxusString k = {key, strlen(key)};
  return naxus_map_get_string(thread->current->headers, &k);
}
// Buffer complete fields per request. An abort before reply() drops the
// entire batch.
static void drop_fields(Client *c) {
  free(c->fields);
  c->fields = NULL;
  c->field_bytes = 0;
  c->redirect = 0;
}

#ifdef NX_WEB_DELIVERY
// The SDK supplies the status, representation and extra fields. Reuse the
// ordinary response storage, HEAD suppression and keep-alive write path.
Response *nx_web_output(void) {
  return nx_web_active() ? thread->current->output : NULL;
}
const NaxusString *nx_sys_web_field(const NaxusString *name) {
  static const NaxusString empty = {"", 0};
  if (!nx_web_output()) return &empty;
  const NaxusString *v = naxus_map_get_string(thread->current->headers, name);
  return v ? v : &empty;
}
static int field_text(const NaxusString *s, size_t max) {
  if (s->len > max) return 0;
  for (size_t i = 0; i < s->len; ++i) {
    unsigned char b = s->data[i];
    if (b == 127 || (b < 32 && b != '\t')) return 0;
  }
  return 1;
}
int64_t nx_sys_web_append(const NaxusString *name, const NaxusString *value) {
  if (!nx_web_output() || !name->len || name->len > 64 || !field_text(value, 8100)) return 0;
  for (size_t i = 0; i < name->len; ++i)
    if (!isalnum((unsigned char)name->data[i]) && name->data[i] != '-') return 0;
  Client *c = thread->current;
  char line[8192];
  int n = snprintf(line, sizeof line, "%.*s: %.*s\r\n", (int)name->len, name->data,
                   (int)value->len, value->data);
  return n > 0 && (size_t)n < sizeof line && nx_http_append_field(&c->fields, &c->field_bytes, line, n);
}
int64_t nx_sys_web_reply(int64_t status, const NaxusString *reason,
                         const NaxusString *type, int64_t length, int64_t prepared) {
  Response *out = nx_web_output();
  if (!out || out->frame.state != NX_HTTP_RAW || status < 200 || status > 599 ||
      !field_text(reason, sizeof out->frame.reason - 1) || !field_text(type, 1024))
    return 0;
  NxHttpStorage *store = out->frame.storage;
  if (!prepared) {
    // If assembly failed after selecting the body or a field, no partial
    // data (especially a cookie) may survive on the fallback response.
    drop_fields(thread->current);
    if (out->body != &store->body) naxus_string_free(out->body);
    out->body = NULL;
  }
  if (length < -1 || (!store->head && (size_t)(length < 0 ? 0 : length) !=
                                      (out->body ? out->body->len : 0))) return 0;
  if (type->len && type->len <= sizeof store->media) {
    memcpy(store->media, type->data, type->len);
    store->type = (NaxusString){store->media, type->len};
    out->type = &store->type;
  } else if (type->len) {
    extern NaxusString *naxus_string_dup(const NaxusString *);
    out->type = naxus_string_dup(type);
    if (!out->type) return 0;
  }
  out->status = status;
  memcpy(out->frame.reason, reason->data, reason->len);
  out->frame.reason[reason->len] = 0;
  out->frame.has_length = length >= 0;
  out->frame.length = length < 0 ? 0 : (size_t)length;
  out->frame.send_fields = 1;
  out->frame.state = NX_HTTP_PREPARED;
  return 1;
}
#endif

static int append_location(const NaxusString *target) {
  Client *c = thread->current;
  if (c->redirect) return 0;
  char line[2070];
  int n = snprintf(line, sizeof line, "Location: %.*s\r\n", (int)target->len, target->data);
  if (n <= 0 || (size_t)n >= sizeof line || !nx_http_append_field(&c->fields, &c->field_bytes, line, (size_t)n)) return 0;
  c->redirect = 1;
  return 1;
}

int nx_web_location(const NaxusString *target) {
  if (!nx_web_active() || !local_path(target, 1)) return 0;
  return append_location(target);
}

// The SDK supplies a validated HTTPS authority and a separately encoded
// local path. Do not relax nx_web_location's local-only contract.
int nx_web_https_location(const char *host, size_t length, const char *path, size_t size) {
  if (!nx_web_active() || !host || !path || !length || length > 259 ||
      size > 2048 - 8 - length) return 0;
  for (size_t i = 0; i < length; ++i) {
    unsigned char c = host[i];
    if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
          (c >= '0' && c <= '9') || c == '.' || c == '-' || c == ':')) return 0;
  }
  NaxusString suffix = {path, size};
  if (!local_path(&suffix, 1)) return 0;
  char text[2048];
  memcpy(text, "https://", 8);
  memcpy(text + 8, host, length);
  memcpy(text + 8 + length, path, size);
  NaxusString url = {text, 8 + length + size};
  return append_location(&url);
}

// Encode one decoded query value. It cannot extend the chosen path or
// introduce a second parameter. The resulting target uses the same byte cap.
int nx_web_location_query(const NaxusString *path, const NaxusString *key,
                          const NaxusString *value) {
  static const char hex[] = "0123456789ABCDEF";
  char buf[2048];
  if (!local_path(path, 0) || !unreserved_token(key) || !value ||
      path->len + key->len + 2 > sizeof buf) return 0;
  size_t n = path->len;
  memcpy(buf, path->data, n);
  buf[n++] = '?';
  memcpy(buf + n, key->data, key->len);
  n += key->len;
  buf[n++] = '=';
  for (size_t i = 0; i < value->len; ++i) {
    unsigned char ch = value->data[i];
    if (path_char(ch) && ch != '/') {
      if (n == sizeof buf) return 0;
      buf[n++] = ch;
    } else {
      if (n > sizeof buf - 3) return 0;
      buf[n++] = '%';
      buf[n++] = hex[ch >> 4];
      buf[n++] = hex[ch & 15];
    }
  }
  const NaxusString target = {buf, n};
  return nx_web_location(&target);
}

int nx_web_encrypted(void) {
#ifdef NX_WEB_TLS
  return nx_web_active() && thread->current->tls != NULL;
#else
  return 0;
#endif
}

int nx_web_cookie(const NaxusString *name, const NaxusString *value,
                  const NaxusString *path, const NaxusString *domain,
                  int64_t seconds, int http_only, int secure,
                  const NaxusString *same_site, const NaxusString *expires) {
  if (!nx_web_active()) return 0;
  Client *c = thread->current;
#ifndef NX_HTTP_PACKAGE
  if (nx_web_encrypted()) secure = 1;
#endif
  return nx_http_cookie_field(&c->fields, &c->field_bytes, name, value, path, domain,
                              seconds, http_only, secure, same_site, expires);
}

int nx_web_stream(int kind) {
  if (!nx_web_active() || nx_web_cancelled())
    return -1;
  Client *c = thread->current;
  if (c->stream || c->error)
    return -1;
  c->stream = kind;
  c->deadline = INT64_MAX;
  return 0;
}
static int nonblock(int fd) {
  int f = fcntl(fd, F_GETFL);
  if (f < 0 || fcntl(fd, F_SETFL, f | O_NONBLOCK) < 0 ||
      fcntl(fd, F_SETFD, FD_CLOEXEC) < 0)
    return -1;
#ifdef SO_NOSIGPIPE
  int yes = 1;
  setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, sizeof yes);
#endif
  return 0;
}
enum { HeaderMax = 16384, BodyMax = 1048576 };
static int more(Client *c, size_t limit) {
  if (c->size >= limit)
    return 0;
  if (c->size == c->cap) {
    size_t cap = c->cap ? c->cap * 2 : 2048;
    if (cap > limit)
      cap = limit;
    char *next = realloc(c->data, cap + 1);
    if (!next)
      return 0;
    c->cap = cap;
    c->data = next;
  }
  for (;;) {
    size_t available = c->cap < limit ? c->cap : limit;
    ssize_t k = receive(c, c->data + c->size, available - c->size);
    if (k > 0) {
      c->size += k;
      c->data[c->size] = 0;
      return 1;
    }
    if (k < 0 && errno == EINTR)
      continue;
    if (k < 0 && (errno == EAGAIN || errno == EWOULDBLOCK) &&
        nx_web_wait(c->fd, POLLIN, INT64_MAX) == 0)
      continue;
    return 0;
  }
}
static int token(const char *v, const char *key) {
  size_t len = strlen(key);
  while (*v) {
    while (*v == ',' || *v == ' ' || *v == '\t')
      v++;
    size_t n = strcspn(v, ", \t");
    if (n == len && !strncasecmp(v, key, n))
      return 1;
    v += n;
  }
  return 0;
}
typedef struct {
  size_t method, path, query, header, body;
  int keep, head, chunked;
} Parsed;
// Bound framing independently so many empty extensions cannot exhaust memory.
// Offsets, not pointers, survive growth of the receive buffer. Compact in
// place, leaving the next pipelined request untouched at c->offset.
enum {
  MaxFraming = 65536,
  MaxLine = 8192,
  MaxWire = HeaderMax + BodyMax + MaxFraming
};
static int chunk_line(Client *c, size_t pos, size_t *end) {
  for (size_t i = pos; i - pos <= MaxLine; i++) {
    while (i >= c->size)
      if (!more(c, MaxWire))
        return 0;
    unsigned char x = c->data[i];
    if (x == '\r') {
      while (i + 1 >= c->size)
        if (!more(c, MaxWire))
          return 0;
      if (c->data[i + 1] != '\n')
        return 0;
      *end = i;
      return 1;
    }
    if ((x < 32 && x != '\t') || x == 127)
      return 0;
  }
  return 0;
}
static int token_char(unsigned char ch) {
  return isalnum(ch) || strchr("!#$%&'*+-.^_`|~", ch) != NULL;
}
static int chunk_extensions(const char *p, const char *end) {
  while (p < end) {
    while (p < end && (*p == ' ' || *p == '\t'))
      p++;
    if (p == end || *p++ != ';')
      return 0;
    while (p < end && (*p == ' ' || *p == '\t'))
      p++;
    if (p == end || !token_char(*p))
      return 0;
    while (p < end && token_char(*p))
      p++;
    while (p < end && (*p == ' ' || *p == '\t'))
      p++;
    if (p < end && *p == '=') {
      p++;
      while (p < end && (*p == ' ' || *p == '\t'))
        p++;
      if (p == end)
        return 0;
      if (*p == '"') {
        p++;
        while (p < end && *p != '"') {
          if (*p == '\\' && ++p == end)
            return 0;
          p++;
        }
        if (p == end)
          return 0;
        p++;
      } else {
        if (!token_char(*p))
          return 0;
        while (p < end && token_char(*p))
          p++;
      }
    }
  }
  return 1;
}
static int chunks(Client *c, Parsed *r) {
  size_t pos = r->header, end;
  for (;;) {
    if (!chunk_line(c, pos, &end))
      return NX_INVALID_REQUEST;
    size_t n = 0, i = pos;
    for (; i < end; i++) {
      unsigned char x = c->data[i];
      if (!isxdigit(x))
        break;
      unsigned digit = isdigit(x) ? x - '0' : tolower(x) - 'a' + 10;
      n = 16 * n + digit;
      if (n > BodyMax - r->body)
        return NX_TOO_LARGE;
    }
    if (i == pos || !chunk_extensions(c->data + i, c->data + end))
      return NX_INVALID_REQUEST;
    pos = end + 2;
    if (pos - r->header - r->body > MaxFraming)
      return NX_TOO_LARGE;
    if (!n)
      break;
    while (c->size < pos + n + 2)
      if (!more(c, MaxWire))
        return NX_INVALID_REQUEST;
    if (memcmp(c->data + pos + n, "\r\n", 2))
      return NX_INVALID_REQUEST;
    memmove(c->data + r->header + r->body, c->data + pos, n);
    r->body += n;
    pos += n + 2;
  }
  for (;;) {
    if (!chunk_line(c, pos, &end))
      return NX_INVALID_REQUEST;
    if (end + 2 - r->header - r->body > MaxFraming)
      return NX_TOO_LARGE;
    if (pos == end) {
      c->offset = end + 2;
      return 0;
    }
    // Trailers cannot change framing, routing or request authentication.
    char *key = c->data + pos;
    size_t i = pos;
    while (i < end && token_char(c->data[i]))
      i++;
    if (i == pos || i == end || c->data[i] != ':')
      return NX_INVALID_REQUEST;
    c->data[i] = 0;
    if (!strcasecmp(key, "content-length") ||
        !strcasecmp(key, "transfer-encoding") || !strcasecmp(key, "host") ||
        !strcasecmp(key, "connection") || !strcasecmp(key, "authorization") ||
        !strcasecmp(key, "upgrade"))
      return NX_INVALID_REQUEST;
    pos = end + 2;
  }
}
static int headers(Client *c, Parsed *r) {
  char *s = c->data, *end = s + r->header;
  if (memchr(s, 0, r->header))
    return NX_INVALID_REQUEST;
  char *line = strstr(s, "\r\n");
  if (!line)
    return NX_INVALID_REQUEST;
  *line = 0;
  char *target = strchr(s, ' ');
  if (!target || target == s || target[1] != '/')
    return NX_INVALID_REQUEST;
  *target++ = 0;
  for (char *p = s; *p; p++)
    if (!isupper((unsigned char)*p))
      return NX_INVALID_REQUEST;
  char *version = strchr(target, ' ');
  if (!version || strcmp(version, " HTTP/1.1"))
    return NX_INVALID_REQUEST;
  *version = 0;
  for (char *p = target; *p; p++)
    if ((unsigned char)*p <= 32 || *p == 127)
      return NX_INVALID_REQUEST;
  r->head = !strcmp(s, "HEAD");
  r->path = target - s;
  char *q = strchr(target, '?');
  if (q) {
    *q++ = 0;
    r->query = q - s;
  } else
    r->query = version - s;
  int host = 0, length = 0;
  for (char *p = line + 2; p < end - 2; p = line + 2) {
    line = strstr(p, "\r\n");
    if (!line || line >= end)
      return NX_INVALID_REQUEST;
    *line = 0;
    char *v = strchr(p, ':');
    if (!v || v == p)
      return NX_INVALID_REQUEST;
    *v++ = 0;
    for (char *a = p; *a; a++) {
      if (!isalnum((unsigned char)*a) && !strchr("!#$%&'*+-.^_`|~", *a))
        return NX_INVALID_REQUEST;
      *a = tolower((unsigned char)*a);
    }
    while (*v == ' ' || *v == '\t')
      v++;
    char *last = line;
    while (last > v && (last[-1] == ' ' || last[-1] == '\t'))
      *--last = 0;
    for (char *a = v; *a; a++)
      if (((unsigned char)*a < 32 && *a != '\t') || *a == 127)
        return NX_INVALID_REQUEST;
    if (!strcmp(p, "host") && (!*v || host++))
      return NX_INVALID_REQUEST;
    if (!strcmp(p, "transfer-encoding")) {
      if (length || r->chunked || strcasecmp(v, "chunked"))
        return NX_INVALID_REQUEST;
      r->chunked = 1;
    }
    if (!strcmp(p, "expect"))
      return NX_EXPECTATION;
    if (!strcmp(p, "connection") && token(v, "close"))
      r->keep = 0;
    if (!strcmp(p, "content-length")) {
      if (r->chunked || length++ || !*v)
        return NX_INVALID_REQUEST;
      for (char *a = v; *a; a++) {
        if (!isdigit((unsigned char)*a))
          return NX_INVALID_REQUEST;
        r->body = 10 * r->body + (*a - '0');
        if (r->body > BodyMax)
          return NX_TOO_LARGE;
      }
    }
    NaxusString k = {p, strlen(p)}, value = {v, strlen(v)};
    int error = nx_http_store_header(c->headers, &k, &value, HeaderMax, 1);
    if (error) return error;
  }
  return host ? 0 : NX_INVALID_REQUEST;
}
static int request(Client *c, Parsed *r) {
  size_t scan = 0;
  for (;;) {
    for (; scan + 4 <= c->size; scan++)
      if (!memcmp(c->data + scan, "\r\n\r\n", 4)) {
        r->header = scan + 4;
        break;
      }
    if (r->header > HeaderMax)
      return NX_LARGE_HEADERS;
    if (r->header)
      break;
    if (c->size >= HeaderMax)
      return NX_LARGE_HEADERS;
    if (!more(c, HeaderMax))
      return NX_INVALID_REQUEST;
  }
  c->headers = naxus_map_new();
  if (!c->headers)
    return NX_UNAVAILABLE;
  int code = headers(c, r);
  if (code)
    return code;
  if (r->chunked)
    return chunks(c, r);
  c->offset = r->header + r->body;
  while (c->size < c->offset)
    if (!more(c, c->offset))
      return NX_INVALID_REQUEST;
  return 0;
}
static int reply(Client *c, Response *out, int code, int keep, int head) {
  char buf[1280];
  const char *connection = keep ? "keep-alive" : "close";
  Response view;
  if (out && out->frame.state == NX_HTTP_FAILED) return 0;
  if (code) {
    view = nx_http_rejection(code);
#ifdef NX_HTTP_PACKAGE
    if (out && code == c->error) view.frame.send_fields = out->frame.rejection_fields;
#endif
    out = &view;
  } else if (!out || out->frame.state == NX_HTTP_RAW) {
#ifdef NX_HTTP_PACKAGE
    return 0;
#else
    view = nx_http_unframed(out, 1);
    out = &view;
#endif
  }
  const char *body = out->body ? out->body->data : NULL;
  size_t n = out->frame.length;
  int k = nx_http_header(buf, sizeof buf, out, connection);
  if (k <= 0 || k >= (int)sizeof buf)
    return 0;
  if (c->field_bytes && out->frame.send_fields) {
    if (write_bytes(c, buf, k - 2) < 0 ||
        write_bytes(c, c->fields, c->field_bytes) < 0) return 0;
    memcpy(buf, "\r\n", 2);
    k = 2;
  }
  if (head)
    n = 0;
  if (n && n <= sizeof buf - k) {
    memcpy(buf + k, body, n);
    k += (int)n;
    n = 0;
  }
  if (write_bytes(c, buf, k) < 0 || (n && write_bytes(c, body, n) < 0))
    return 0;
  return keep;
}
static void handle_request(void) {
  Client *c = thread->current;
  Server *s = thread->server;
  Parsed r = {.keep = 1};
  NxHttpStorage storage;
  Response out = {.frame.storage = &storage};
  int code = request(c, &r);
  int busy = 0;
  if (!code) {
    busy = atomic_fetch_add(&s->busy, 1) < s->limit.requests;
    if (!busy) {
      atomic_fetch_sub(&s->busy, 1);
      code = NX_UNAVAILABLE;
    }
  }
  if (!code) {
    char *p = c->data;
    NaxusString method = {p, strlen(p)},
                path = {p + r.path, strlen(p + r.path)},
                query = {p + r.query, strlen(p + r.query)},
                body = {p + r.header, r.body};
    Request req = {&method, &path, &query, &body, c->headers};
    storage.head = r.head;
#ifdef NX_WEB_DELIVERY
    c->output = &out;
#endif
    if (!s->handle(s->instance, &out, &req))
      code = NX_DISPATCH_FAILED;
#ifdef NX_WEB_DELIVERY
    c->output = NULL;
#endif
    if (c->error)
      code = c->error;
  }
  release_all(c);
  if (c->cancelled == 11)
    code = NX_UNAVAILABLE;
  if (!c->stream && c->cancelled != 12) {
    c->closed = !reply(c, &out, code, !code && r.keep && !stop, r.head);
  } else
    c->closed = 1;
  if (busy)
    atomic_fetch_sub(&s->busy, 1);
  drop_fields(c);
  if (out.body != &storage.body) naxus_string_free(out.body);
  if (out.type != &storage.type) naxus_string_free(out.type);
  if (c->headers)
    naxus_map_free(c->headers);
  c->headers = NULL;
  if (!c->closed) {
    c->size -= c->offset;
    memmove(c->data, c->data + c->offset, c->size);
    c->data[c->size] = 0;
    c->offset = 0;
    if (!c->size && c->cap > HeaderMax) {
      free(c->data);
      c->data = NULL;
      c->cap = 0;
    }
  }
}
static void serve_client(void) {
  Client *c = thread->current;
  stack_arrived(&c->context, &thread->root);
#ifdef NX_WEB_TLS
  if (thread->server->tls && !c->tls && !handshake(c, thread->server->tls))
    c->closed = 1;
  else
#endif
    handle_request();
  c->done = 1;
  stack_switch(&c->context, &thread->root, 1);
  abort();
}
static int start(Worker *w, Client *c) {
  c->deadline = nx_web_now() + w->server->limit.timeout;
  c->done = c->queued = c->error = 0;
  c->cleanup_deadline = 0;
  c->stack = w->spare;
  w->spare = NULL;
  if (!c->stack) {
    c->stack = mmap(NULL, w->bytes, PROT_READ | PROT_WRITE,
                    MAP_ANON | MAP_PRIVATE, -1, 0);
    if (c->stack == MAP_FAILED) {
      c->stack = NULL;
      return -1;
    }
    if (mprotect(c->stack, w->page, PROT_NONE))
      return -1;
  }
  stack_init(&c->context, (char *)c->stack + w->page, w->bytes - w->page,
             serve_client);
  return 0;
}
#ifdef __APPLE__
// Under sustained keep-alive load, let the next set of reads accumulate
// instead of having all workers repeatedly poll for a few ready sockets.
// Never coalesce the first burst, suspended work, or buffered input.
enum {
  ReadBatch = 16,
  LargeBurst = 40,
  MaxPacedReplies = 4 * ReadBatch,
  ReplyIntervalNs = 17200,
  DirectIntervalNs = 17700
};
// Only called for idle, unencrypted peers with an existing empty buffer.
// Return the same readiness indicators the request loop expects from poll.
static short try_read(Client *c) {
  size_t limit = c->cap < HeaderMax ? c->cap : HeaderMax;
  ssize_t k = recv(c->fd, c->data, limit, 0);
  if (k > 0) {
    c->size = (size_t)k;
    c->data[c->size] = 0;
    return POLLIN;
  }
  if (k < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR))
    return 0;
  return POLLHUP;
}
// Space out large bursts without accumulating the cost of slow handlers
// or late wakeups. A worker that is already behind never waits to catch up.
static void pace_replies(uint64_t start, size_t replies, int direct) {
  uint64_t elapsed = clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) - start;
  uint64_t target = replies * (direct ? DirectIntervalNs : ReplyIntervalNs);
  if (elapsed < target)
    nanosleep(&(struct timespec){.tv_nsec = (long)(target - elapsed)}, NULL);
}
static long read_window_ns(size_t connections, size_t replies, int pending,
                           int paced, int64_t started, int64_t *burst_until) {
  int consecutive = started <= *burst_until;
  int large = replies >= LargeBurst;
  *burst_until = -1;
  if (pending || connections < 16 || replies < 4 ||
      nx_web_now() > started + (large ? 2 : 1))
    return 0;
  *burst_until = started + (large ? 3 : 1);
  if (!consecutive || replies < 8 || paced)
    return 0;
  return (long)(replies < 20 ? replies : 20) * 10000L;
}
#endif
static void *run(void *arg) {
  Server *s = arg;
  Worker w = {.server = s, .page = sysconf(_SC_PAGESIZE)};
  w.bytes = w.page + 256 * 1024;
  thread = &w;
#ifdef NX_REQUEST_NET
  nx_async_runtime_enter();
#endif
#if defined(NX_WEB_TLS) && !defined(SO_NOSIGPIPE)
  if (s->tls) {
    sigset_t blocked;
    sigemptyset(&blocked);
    sigaddset(&blocked, SIGPIPE);
    pthread_sigmask(SIG_BLOCK, &blocked, NULL);
  }
#endif
  size_t capacity = 32, n = 0;
  Client **clients = calloc(capacity, sizeof(*clients));
  struct pollfd *fds = calloc(2 * capacity + 1, sizeof(*fds));
  if (!clients || !fds)
    stop = 1;
  int64_t until = INT64_MAX;
#ifdef __APPLE__
  int64_t burst_until = -1;
  size_t previous = 0;
#endif
  while (!stop || n) {
    int64_t t = nx_web_now();
    if (stop && until == INT64_MAX)
      until = t + 2000;
    int64_t wake = t + 100;
#ifdef __APPLE__
    int pending = 0;
#endif
    fds[0] = (struct pollfd){
        !stop && atomic_load(&s->count) < s->limit.connections ? s->listener
                                                               : -1,
        POLLIN, 0};
    for (size_t i = 0; i < n; i++) {
      Client *c = clients[i];
#ifdef __APPLE__
      // Check the whole set before pausing midway through a large burst.
      pending |= !c->done || c->wake == 0;
#endif
      if (c->wake < wake)
        wake = c->wake;
      if (!c->cleaning && c->deadline < wake)
        wake = c->deadline;
      fds[1 + 2 * i] = (struct pollfd){
          c->cleaning ? -1 : c->fd,
          c->done || (!c->queued && c->waitfd != c->fd) ? POLLIN : 0, 0};
      fds[2 + 2 * i] = (struct pollfd){c->done ? -1 : c->waitfd, c->flags, 0};
    }
    nfds_t nfds = 2 * n + 1;
    int timeout = wake > t ? (int)(wake - t) : 0;
#ifdef __APPLE__
    int dense = !pending && n >= LargeBurst && s->limit.workers > 1;
    uint64_t poll_ns = dense ? clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) : 0;
    // Probe only the listener when the last pass serviced at least half
    // the peers. A quiet pass falls back to blocking poll on the next turn.
    int direct = dense && n <= 2 * MaxPacedReplies && previous >= LargeBurst &&
                 previous * 2 >= n && t <= burst_until && !stop;
#ifdef NX_WEB_TLS
    direct = direct && !s->tls;
#endif
    if (direct) {
      nfds = 1;
      timeout = 0;
    }
#endif
    int ready = poll(fds, nfds, timeout);
    if (ready < 0) {
      if (errno != EINTR)
        stop = 1;
      continue;
    }
    t = nx_web_now();
#ifdef __APPLE__
    size_t replies = 0;
    pending |= fds[0].revents != 0;
    int paced = 0;
    // Count only dense bursts of ready connections, never timer/DB events.
    int large = dense && !pending && t <= burst_until &&
                (direct || (ready >= LargeBurst && (size_t)ready * 2 >= n));
    uint64_t start_ns = large ? clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) : 0;
#endif
    for (size_t i = n; i-- > 0;) {
      Client *c = clients[i];
#ifdef __APPLE__
      if (direct && c->cap && !c->size && !stop && t < c->deadline) {
        fds[1 + 2 * i].revents = try_read(c);
      } else if (direct || (paced && !pending && i < MaxPacedReplies &&
                            !fds[1 + 2 * i].revents)) {
        // Check an idle peer or one whose receive buffer was released.
        struct pollfd fd = fds[1 + 2 * i];
        if (poll(&fd, 1, 0) > 0)
          fds[1 + 2 * i].revents = fd.revents;
      }
#endif
      int disconnected =
          fds[1 + 2 * i].revents & (POLLHUP | POLLERR | POLLNVAL);
      if (!c->done && (fds[1 + 2 * i].revents & POLLIN)) {
        ssize_t peek = peek_peer(c);
        if (peek == 0 || (peek < 0 && errno != EINTR && errno != EAGAIN &&
                          errno != EWOULDBLOCK))
          disconnected = 1;
        if (peek > 0)
          c->queued = 1;
      }
      if (c->done) {
        if (stop || disconnected || t >= c->deadline)
          c->closed = 1;
        else if (!buffered(c) && !fds[1 + 2 * i].revents)
          continue;
        else if (start(&w, c) < 0)
          c->closed = 1;
      } else {
        if (disconnected || t >= until || (stop && c->stream))
          c->cancelled = 12;
        if ((c->cleaning || (!c->cancelled && t < c->deadline)) && t < c->wake &&
            !fds[2 + 2 * i].revents)
          continue;
      }
      if (!c->closed) {
        w.current = c;
        stack_switch(&w.root, &c->context, 0);
        // A completed request cannot resume. Recycle just one mapping per
        // worker, including across different keep-alive connections.
#ifdef __APPLE__
        pending |= !c->done;
        replies += c->done && !c->closed;
#endif
        if (c->done) {
          if (w.spare)
            munmap(c->stack, w.bytes);
          else
            w.spare = c->stack;
          c->stack = NULL;
        }
        w.current = NULL;
      }
      if (c->closed) {
#ifdef NX_WEB_TLS
        if (c->tls) {
          if (!c->tls_error && SSL_is_init_finished(c->tls))
            SSL_shutdown(c->tls);
          SSL_free(c->tls);
        }
#endif
        if (c->stream == NX_WEB_UPGRADED)
          shutdown(c->fd, SHUT_WR);
        close(c->fd);
        atomic_fetch_sub(&s->count, 1);
        if (c->stack)
          munmap(c->stack, w.bytes);
        free(c->data);
        free(c);
        clients[i] = clients[--n];
      } else if (c->done) {
        c->deadline = t + 30000;
        c->wake = buffered(c) ? 0 : INT64_MAX;
#ifdef __APPLE__
        pending |= c->wake == 0;
        if (large && !pending && replies <= MaxPacedReplies &&
            replies % ReadBatch == 0 && !stop) {
          paced = 1;
          // At the final checkpoint include the cost of polling as well.
          pace_replies(replies == MaxPacedReplies ? poll_ns : start_ns, replies,
                       direct);
        }
#endif
      }
    }
#ifdef __APPLE__
    if (s->limit.workers > 1 && !stop) {
      previous = replies;
      long ns = read_window_ns(n, replies, pending, paced, t, &burst_until);
      if (ns)
        nanosleep(&(struct timespec){.tv_nsec = ns}, NULL);
      else if (!paced && replies && n > 4)
        sched_yield();
    }
#endif
    if (!stop && fds[0].revents) {
      for (int b = 0; b < 32; b++) {
#ifdef __APPLE__
        // Always accept the first connection. Leave the rest for lighter
        // workers once this worker is above the current average.
        if (b &&
            n * (size_t)s->limit.workers >
                (size_t)atomic_load_explicit(&s->count, memory_order_relaxed))
          break;
#endif
        int fd = accept(s->listener, NULL, NULL);
        if (fd < 0)
          break;
        if (nonblock(fd)) {
          close(fd);
          continue;
        }
        if (atomic_fetch_add(&s->count, 1) >= s->limit.connections) {
          atomic_fetch_sub(&s->count, 1);
          close(fd);
          break;
        }
        if (n == capacity) {
          Client **list = realloc(clients, capacity * 2 * sizeof(*list));
          if (list)
            clients = list;
          struct pollfd *set = realloc(fds, (4 * capacity + 1) * sizeof(*set));
          if (set)
            fds = set;
          if (!set || !list) {
            close(fd);
            atomic_fetch_sub(&s->count, 1);
            break;
          }
          capacity *= 2;
        }
        Client *c = calloc(1, sizeof(*c));
        if (!c) {
          close(fd);
          atomic_fetch_sub(&s->count, 1);
          break;
        }
        c->fd = fd;
        c->done = 1;
        c->deadline = t + s->limit.timeout;
        c->wake = INT64_MAX;
        clients[n++] = c;
      }
    }
  }
  if (w.spare)
    munmap(w.spare, w.bytes);
  free(clients);
  free(fds);
#ifdef NX_REQUEST_NET
  nx_async_runtime_leave();
#endif
  thread = NULL;
  return NULL;
}
double nx_web_serve(double port, void *instance, Handler handle) {
  Limits limits = config.workers ? config : (Limits){4, 4096, 512, 30000};
  config = (Limits){0};
  if (!handle || !instance || limits.workers < 1 ||
      !(port >= 1 && port <= 65535) || port != (int)port ||
      atomic_flag_test_and_set(&serving))
    return 1;
  Server s = {.lock = PTHREAD_MUTEX_INITIALIZER, .limit = limits,
              .instance = instance, .handle = handle};
  struct sockaddr_storage a = {0};
  socklen_t len = endpoint(&a, (uint16_t)port);
  address[0] = 0;
  if (invalid)
    len = 0;
  invalid = 0;
  s.listener = len ? socket(a.ss_family, SOCK_STREAM, 0) : -1;
  int yes = 1, success = 0;
#ifdef NX_WEB_TLS
  if (tls_requested) {
    tls_requested = 0;
    s.tls = server_tls();
    if (!s.tls)
      goto end;
  }
#endif
  if (s.listener < 0)
    goto end;
  setsockopt(s.listener, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof yes);
  if (nonblock(s.listener) || bind(s.listener, (void *)&a, len) ||
      listen(s.listener, 256))
    goto end;
  pthread_t pool[64];
  struct sigaction prev, interrupt, sa = {.sa_handler = on_stop};
  sigemptyset(&sa.sa_mask);
  stop = 0;
  sigaction(SIGTERM, &sa, &prev);
  sigaction(SIGINT, &sa, &interrupt);
  int n = 0;
  while (n < limits.workers && !pthread_create(&pool[n], NULL, run, &s))
    n++;
  if (n != limits.workers)
    stop = 1;
  else
    success = 1;
  while (n)
    pthread_join(pool[--n], NULL);
  sigaction(SIGTERM, &prev, NULL);
  sigaction(SIGINT, &interrupt, NULL);
end:
#ifdef NX_WEB_TLS
  SSL_CTX_free(s.tls);
#endif
  if (s.listener >= 0)
    close(s.listener);
  for (int i = 0; i < GateCount; ++i) {
    Gate *g = &s.gates[i];
    while (g->used)
      g->drop(g->idle[--g->used]);
    free(g->idle);
    free(g->key);
  }
  pthread_mutex_destroy(&s.lock);
  atomic_flag_clear(&serving);
  return success ? 0 : 1;
}
