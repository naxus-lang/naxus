// Adapter between the request scheduler and the existing DNS, socket and
// OpenSSL jobs. The SDK drives every wait and owns all HTTP framing.
typedef struct {
  Job connection; // First member, also submitted to the resolver.
  _Atomic unsigned references;
  int pipe[2];
  Job io;
  Network transfer;
  char buffer[32769];
  size_t first, last;
  char *body;
  size_t length, capacity;
} RequestNet;

static void drop_request_net(RequestNet *r) {
  if (atomic_fetch_sub_explicit(&r->references, 1, memory_order_acq_rel) != 1)
    return;
  Job *j = &r->connection;
  if (j->net) {
    if (r->io.op && (!r->io.done || r->io.status))
      j->net->broken = 1;
    release_network(j);
  }
  if (j->fd >= 0) close(j->fd);
  if (r->io.op == 6) free(r->io.data);
  free(j->path);
  free(r->body);
  free(r);
}

// Closing the write end wakes just this waiter. Cancellation need not wait
// for getaddrinfo, nor can a late completion wake a reused descriptor.
static void resolved_request(Job *j) {
  RequestNet *r = (RequestNet *)j;
  int fd = r->pipe[1];
  atomic_store_explicit(&j->published, 1, memory_order_release);
  close(fd);
  drop_request_net(r);
}

void nx_request_net_release(RequestNet *r) {
  if (!r) return;
  if (r->pipe[0] >= 0) close(r->pipe[0]);
  drop_request_net(r);
}

RequestNet *nx_request_net_open(const char *host, int port, int secure) {
  if (!nx_web_active() || !host || port < 1 || port > 65535 ||
      (!secure && strcmp(host, "127.0.0.1"))) return NULL;
  RequestNet *r = calloc(1, sizeof *r);
  if (!r) return NULL;
  Job *j = &r->connection;
  j->fd = -1;
  j->net = calloc(1, sizeof(Network));
  j->notify_request = resolved_request;
  atomic_init(&j->published, 0);
  atomic_init(&r->references, 2);
  NaxusString name = {host, strlen(host)};
  if (j->net && !pipe(r->pipe)) {
    if (!fcntl(r->pipe[0], F_SETFD, FD_CLOEXEC) &&
        !fcntl(r->pipe[1], F_SETFD, FD_CLOEXEC) &&
        !setup_network(j, secure ? NX_CONNECT_TLS : NX_CONNECT, port, &name, NULL))
      return r;
    close(r->pipe[0]);
    close(r->pipe[1]);
  }
  atomic_store(&r->references, 1);
  drop_request_net(r);
  return NULL;
}

int nx_request_net_fd(RequestNet *r) {
  return r->pipe[0] >= 0 ? r->pipe[0] : r->connection.fd;
}

static int direction(Job *j) {
  if (j->status) return -1;
  if (j->done) return 0;
  return j->net->writing ? 2 : 1;
}

int nx_request_net_connect(RequestNet *r) {
  Job *j = &r->connection;
  if (r->pipe[0] >= 0) {
    if (!atomic_load_explicit(&j->published, memory_order_acquire)) return 1;
    close(r->pipe[0]);
    r->pipe[0] = -1;
    if (j->status) return -1;
    j->done = 0;
  }
  network_io(j);
  if (j->done && !j->status) {
    j->op = NX_OPEN;
    r->transfer.owner = j;
    r->io.fd = j->fd;
    r->io.net = &r->transfer;
  }
  return direction(j);
}

// OpenSSL requires the same pointer on a retry. No borrowed Naxus address
// crosses a suspension point.
int nx_request_net_write(RequestNet *r, const char *bytes) {
  Job *j = &r->io;
  if (!j->op) {
    j->op = 6;
    j->net->writing = 1;
    j->size = strlen(bytes);
    j->data = strdup(bytes);
    if (!j->data) return -1;
  }
  network_io(j);
  return direction(j);
}

int nx_request_net_read(RequestNet *r) {
  Job *j = &r->io;
  if (j->done) {
    if (j->op == 6) free(j->data);
    if (r->first) {
      memmove(r->buffer, r->buffer + r->first, r->last - r->first);
      r->last -= r->first;
      r->first = 0;
    }
    j->op = 5;
    j->done = j->net->writing = 0;
    j->data = r->buffer + r->last;
    j->size = sizeof r->buffer - 1 - r->last;
    if (!j->size) return -1;
  }
  network_io(j);
  if (j->done && !j->status) {
    if (!j->size) return -1;
    r->last += j->size;
  }
  return direction(j);
}

int nx_request_net_available(RequestNet *r) { return (int)(r->last - r->first); }

int nx_request_net_find(RequestNet *r, const char *token, int start) {
  size_t n = strlen(token);
  if (start < 0 || !n) return -1;
  for (size_t i = r->first + start; i + n <= r->last; ++i)
    if (!memcmp(r->buffer + i, token, n)) return (int)(i - r->first);
  return -1;
}

const char *nx_request_net_prefix(RequestNet *r, int n, int skip) {
  if (n < 0 || skip < 1 || n > nx_request_net_available(r) - skip) return "";
  char *p = r->buffer + r->first;
  r->first += n + skip;
  p[n] = 0;
  if (memchr(p, 0, n) || !naxus_valid_utf8(p, n)) return "";
  return p;
}

// Gather selected ranges before decoding UTF-8. A scalar may straddle
// either a transport read or an application frame boundary.
int nx_request_net_take(RequestNet *r, int n, int limit) {
  if (n < 1 || n > nx_request_net_available(r) || limit < n ||
      r->length > (size_t)(limit - n)) return 0;
  if (r->length + n > r->capacity) {
    size_t cap = r->capacity ? 2 * r->capacity : 4096;
    if (cap < r->length + n) cap = r->length + n;
    if (cap > (size_t)limit) cap = limit;
    char *next = realloc(r->body, cap + 1);
    if (!next) return 0;
    r->body = next;
    r->capacity = cap;
  }
  memcpy(r->body + r->length, r->buffer + r->first, n);
  r->length += n;
  r->first += n;
  return 1;
}

const char *nx_request_net_text(RequestNet *r) {
  if (!r->length || memchr(r->body, 0, r->length) ||
      !naxus_valid_utf8(r->body, r->length)) return "";
  r->body[r->length] = 0;
  return r->body;
}
