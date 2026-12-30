// Nonblocking loopback socket and bounded request-local byte storage.
// Timeouts, waits, HTTP parsing, credentials and routing belong to the SDK.
#include "naxus_http_reply.h"
#include "naxus_web.h"
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <unistd.h>

extern NxHttpResponse *nx_web_output(void);
extern NaxusString *naxus_string_dup(const NaxusString *);
typedef struct {
    int fd;
    char *bytes;
    size_t size, cap;
    NaxusString prefix;
} Peer;

static void release(void *value) {
    Peer *p = value;
    if (p->fd >= 0) close(p->fd);
    free(p->bytes);
    free(p);
}
static Peer *current(void) {
    void **slot = nx_web_resource(1, release);
    return slot ? *slot : NULL;
}

int64_t nx_sys_web_connect(int64_t port) {
    void **slot = nx_web_resource(1, release);
    if (!slot || *slot || port < 1 || port > 65535) return -1;
    Peer *p = calloc(1, sizeof *p);
    if (!p) return -1;
    *slot = p;
    int fd = p->fd = socket(AF_INET, SOCK_STREAM, 0);
    int one = 1;
    if (fd < 0 || fcntl(fd, F_SETFD, FD_CLOEXEC) || fcntl(fd, F_SETFL, O_NONBLOCK) ||
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one)) return -1;
    struct sockaddr_in to = {.sin_family = AF_INET, .sin_port = htons((uint16_t)port),
                             .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    if (connect(fd, (struct sockaddr *)&to, sizeof to) && errno != EINPROGRESS) return -1;
    return fd;
}

int64_t nx_sys_web_connected(void) {
    Peer *p = current();
    int error = 0;
    socklen_t length = sizeof error;
    return p && !getsockopt(p->fd, SOL_SOCKET, SO_ERROR, &error, &length) && !error;
}

static int retry(void) {
    return errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK;
}

int64_t nx_sys_web_send(const NaxusString *s, int64_t start) {
    Peer *p = current();
    if (!p || start < 0 || (size_t)start >= s->len) return -1;
    ssize_t n = send(p->fd, s->data + start, s->len - start, 0);
    return n < 0 && retry() ? 0 : n;
}

// Return the complete size at EOF, -2 when waiting, -1 on failure.
int64_t nx_sys_web_receive(int64_t limit) {
    Peer *p = current();
    if (!p || limit <= 0 || p->size > (size_t)limit) return -1;
    if (p->size == p->cap) {
        size_t cap = p->cap ? 2 * p->cap : 8192;
        if (cap > (size_t)limit + 1) cap = (size_t)limit + 1;
        char *bytes = realloc(p->bytes, cap);
        if (!bytes) return -1;
        p->bytes = bytes;
        p->cap = cap;
    }
    ssize_t n = recv(p->fd, p->bytes + p->size, p->cap - p->size, 0);
    if (n < 0) return retry() ? -2 : -1;
    if (n == 0) return p->size;
    p->size += n;
    return p->size > (size_t)limit ? -1 : -2;
}

const NaxusString *nx_sys_web_prefix(const NaxusString *delimiter, int64_t limit) {
    static const NaxusString empty = {"", 0};
    Peer *p = current();
    if (!p || !delimiter->len || limit < 1) return &empty;
    size_t end = p->size < (size_t)limit ? p->size : (size_t)limit;
    for (size_t i = 0; i + delimiter->len <= end; ++i) {
        if (memcmp(p->bytes + i, delimiter->data, delimiter->len)) continue;
        if (!naxus_valid_utf8(p->bytes, i)) break;
        p->prefix = (NaxusString){p->bytes, i};
        return &p->prefix;
    }
    return &empty;
}

// The peer is released before the listener writes. Transfer only the
// selected range to the listener's normal owning response slot.
int64_t nx_sys_web_take(int64_t offset, int64_t count) {
    Peer *p = current();
    NxHttpResponse *out = nx_web_output();
    if (!p || !out || out->body || offset < 0 || count < 0 ||
        (size_t)offset > p->size || (size_t)count > p->size - offset) return 0;
    if (count == 0) return 1;
    NaxusString view = {p->bytes + offset, (size_t)count};
    out->body = naxus_string_dup(&view);
    return out->body != NULL;
}
