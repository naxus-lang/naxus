#include "naxus_records.h"
#include <limits.h>
#include <arpa/inet.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <sys/socket.h>
#include <time.h>

static int listener = -1, client = -1;
static NaxusString record;
static char request[16384];

int64_t nx_sys_loopback_listen(int64_t port) {
    if (listener >= 0) return -1;
    if (port < 0 || port > 65535) return -1;
    listener = socket(AF_INET, SOCK_STREAM, 0);
    if (listener < 0) return -1;
    fcntl(listener, F_SETFD, FD_CLOEXEC);
    int yes = 1;
    setsockopt(listener, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof yes);
    struct sockaddr_in address = {.sin_family = AF_INET, .sin_port = htons(port),
                                  .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    socklen_t len = sizeof address;
    if (bind(listener, (struct sockaddr *)&address, len) || listen(listener, 32) ||
        getsockname(listener, (struct sockaddr *)&address, &len)) {
        close(listener);
        listener = -1;
        return -1;
    }
    return ntohs(address.sin_port);
}

// Keep idle speculative connections from delaying the next client.
int64_t nx_sys_loopback_receive(int64_t timeout, const NaxusString *delimiter) {
    if (listener < 0 || client >= 0 || timeout < -1 || timeout > INT_MAX ||
        !delimiter->len || delimiter->len >= sizeof request) return -1;
    record = (NaxusString){"", 0};
    static struct pollfd pending[17];
    static int count;
    if (nx_interrupt_pending) return -1;
    if (!count) pending[count++] = (struct pollfd){listener, POLLIN, 0};
    fflush(stdout);
    int ready = poll(pending, count, timeout);
    if (ready < 0) return errno == EINTR ? 0 : -1;
    if (!ready) return 0;
    for (int i = 1; i < count; i++) {
        if (!pending[i].revents) continue;
        client = pending[i].fd;
        pending[i] = pending[--count];
        struct timeval tv = {.tv_usec = 250000};
        setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
        tv = (struct timeval){.tv_sec = 2};
        setsockopt(client, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
        size_t used = 0;
        uint64_t start = clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
        while (used < sizeof request - 1 && clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) - start < 500000000) {
            ssize_t n = recv(client, request + used, sizeof request - 1 - used, 0);
            if (n <= 0 || memchr(request + used, 0, n)) break;
            used += n;
            request[used] = 0;
            if (memmem(request, used, delimiter->data, delimiter->len)) {
                if (!naxus_valid_utf8(request, used)) break;
                record = (NaxusString){request, used};
                return 1;
            }
        }
        close(client);
        client = -1;
        return 0;
    }
    if (pending[0].revents & POLLIN) {
        int fd = accept(listener, NULL, NULL);
        if (fd < 0) return 0;
        fcntl(fd, F_SETFD, FD_CLOEXEC);
        if (count == 17) {
            close(pending[1].fd);
            pending[1] = pending[--count];
        }
        pending[count++] = (struct pollfd){fd, POLLIN, 0};
    }
    return 0;
}

static int send_all(const NaxusString *s) {
    for (size_t offset = 0; offset < s->len;) {
        ssize_t n = send(client, s->data + offset, s->len - offset, 0);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return 1;
        offset += n;
    }
    return 0;
}


const NaxusString *nx_sys_loopback_message(void) {
    static const NaxusString empty = {"", 0};
    return record.data ? &record : &empty;
}

int64_t nx_sys_loopback_send(const NaxusString *first, const NaxusString *second) {
    if (client < 0) return 1;
    int failed = send_all(first) || send_all(second);
    close(client);
    client = -1;
    return failed;
}

static RecordInput reply;
__attribute__((destructor)) static void release_reply(void) { free(reply.data); }

const NaxusString *nx_sys_loopback_exchange(const NaxusString *request, int64_t port) {
    static NaxusString view;
    view = (NaxusString){"", 0};
    if (port < 1 || port > 65535) return &view;
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return &view;
    struct sockaddr_in address = {.sin_family = AF_INET, .sin_port = htons(port),
                                  .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    struct timeval tv = {.tv_sec = 5};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    if (!connect(fd, (struct sockaddr *)&address, sizeof address) &&
        !record_write(fd, request->data, request->len)) {
        reply.used = 0;
        while (record_grow(&reply)) {
            ssize_t n = read(fd, reply.data + reply.used, reply.capacity - reply.used);
            if (n <= 0) {
                if (n == 0 && reply.used && naxus_valid_utf8(reply.data, reply.used))
                    view = (NaxusString){reply.data, reply.used};
                break;
            }
            reply.used += n;
        }
    }
    close(fd);
    return &view;
}
