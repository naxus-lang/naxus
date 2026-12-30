#include "naxus_argv.h"
#include "naxus_records.h"
#include <crt_externs.h>
#include <poll.h>
#include <time.h>
#include <fcntl.h>
#include <spawn.h>
#include <stdio.h>
#include <sys/wait.h>

// Channel 0 reads terminal lines. Other channels may use stdout or
// dedicated descriptors, with caller-selected byte delimiters.
enum { CHANNELS = 9, FIRST_PRIVATE = 16 };
static RecordInput input[CHANNELS];
static pid_t children[CHANNELS];
static int writers[CHANNELS];
static int initialized;
static NaxusString message;

static void reap(pid_t pid) {
    if (pid <= 0) return;
    for (int i = 0; i < 150; ++i) {
        pid_t child = waitpid(pid, NULL, WNOHANG);
        if (child == pid || (child < 0 && errno == ECHILD)) return;
        if (i == 50) kill(pid, SIGTERM);
        usleep(10000);
    }
    kill(pid, SIGKILL);
    while (waitpid(pid, NULL, 0) < 0 && errno == EINTR) {}
}

static void cleanup(void) {
    for (int i = 1; i < CHANNELS; ++i) {
        if (writers[i] >= 0) close(writers[i]);
        if (input[i].fd >= 0) close(input[i].fd);
        if (children[i] && writers[i] < 0) kill(children[i], SIGTERM);
    }
    for (int i = 0; i < CHANNELS; ++i) {
        free(input[i].data);
        if (children[i]) reap(children[i]);
    }
}

static int above_stdio(int fds[2]) {
    int tmp[2];
    if (pipe(tmp)) return -1;
    for (int i = 0; i < 2; i++) {
        fds[i] = fcntl(tmp[i], F_DUPFD_CLOEXEC, FIRST_PRIVATE);
        close(tmp[i]);
    }
    if (fds[0] >= 0 && fds[1] >= 0) return 0;
    for (int i = 0; i < 2; i++) if (fds[i] >= 0) close(fds[i]);
    return -1;
}

int64_t nx_sys_pipes_open(int64_t channel, const NaxusString *data, int64_t to_child,
                           int64_t from_child, int64_t delimiter) {
    if (channel < 1 || channel >= CHANNELS || children[channel] || delimiter < 0 || delimiter > 127 ||
        from_child < 1 || from_child >= FIRST_PRIVATE || from_child == to_child ||
        to_child < -1 || to_child >= FIRST_PRIVATE) return 1;
    if (!initialized) {
        if (atexit(cleanup)) return 1;
        input[0] = (RecordInput){.fd = STDIN_FILENO, .delimiter = '\n'};
        for (int i = 1; i < CHANNELS; ++i) input[i].fd = writers[i] = -1;
        initialized = 1;
    }
    char buffer[65536], *args[MAX_ARGS + 1];
    int reader[2], writer[2] = {-1, -1};
    if (!unpack(args, data, buffer) || above_stdio(reader)) return 1;
    if (to_child >= 0 && above_stdio(writer)) {
        close(reader[0]); close(reader[1]);
        return 1;
    }
    posix_spawn_file_actions_t acts;
    int err = posix_spawn_file_actions_init(&acts);
    if (!err) {
        if (to_child >= 0) err = posix_spawn_file_actions_adddup2(&acts, writer[0], (int)to_child);
        if (!err) err = posix_spawn_file_actions_adddup2(&acts, reader[1], (int)from_child);
        if (!err && to_child != STDIN_FILENO)
            err = posix_spawn_file_actions_addopen(&acts, STDIN_FILENO, "/dev/null", O_RDONLY, 0);
        if (!err && from_child != STDOUT_FILENO)
            err = posix_spawn_file_actions_addopen(&acts, STDOUT_FILENO, "/dev/null", O_WRONLY, 0);
        pid_t child;
        if (!err) err = posix_spawn(&child, args[0], &acts, NULL, args, *_NSGetEnviron());
        if (!err) children[channel] = child;
        posix_spawn_file_actions_destroy(&acts);
    }
    close(reader[1]);
    if (writer[0] >= 0) close(writer[0]);
    if (err) {
        close(reader[0]);
        if (writer[1] >= 0) close(writer[1]);
        return 1;
    }
    writers[channel] = writer[1];
    input[channel] = (RecordInput){.fd = reader[0], .delimiter = (char)delimiter};
    return 0;
}

int64_t nx_sys_pipes_write(int64_t channel, const NaxusString *data) {
    if (channel < 1 || channel >= CHANNELS || !children[channel] || writers[channel] < 0) return 1;
    char delimiter = input[channel].delimiter;
    return record_write(writers[channel], data->data, data->len) || record_write(writers[channel], &delimiter, 1);
}

const NaxusString *nx_sys_pipes_message(void) {
    static const NaxusString empty = {"", 0};
    return message.data ? &message : &empty;
}

int64_t nx_sys_pipes_poll(int64_t first, int64_t timeout) {
    if (!initialized || first < 0 || first > 1 || timeout < -1 || timeout > INT_MAX) return -2;
    message = (NaxusString){0};
    fflush(stdout);
    uint64_t start = clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
    for (;;) {
        if (nx_interrupt_pending) return -1;
        struct pollfd fds[CHANNELS] = {0};
        for (int i = CHANNELS-1; i >= first; i--) {
            RecordInput *s = &input[i];
            if (s->consumed) {
                s->used -= s->consumed;
                memmove(s->data, s->data + s->consumed, s->used);
                s->consumed = 0;
            }
            char *end = s->used ? memchr(s->data, s->delimiter, s->used) : NULL;
            if (end) {
                message = (NaxusString){s->data, end - s->data};
                s->consumed = message.len + 1;
                if (!naxus_valid_utf8(message.data, message.len)) return -2;
                return i + 1;
            }
            fds[i] = (struct pollfd){s->fd, POLLIN, 0};
        }
        int remaining = (int)timeout;
        if (timeout > 0) {
            uint64_t elapsed = (clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) - start) / 1000000;
            if (elapsed >= (uint64_t)timeout) return 0;
            remaining -= (int)elapsed;
        }
        int count = poll(fds + first, CHANNELS - first, remaining);
        if (count <= 0) return count;
        for (int i = first; i < CHANNELS; i++) {
            if (!fds[i].revents) continue;
            RecordInput *s = &input[i];
            if (!record_grow(s)) return -2;
            ssize_t n = read(s->fd, s->data + s->used, s->capacity - s->used);
            if (n <= 0) return i == 0 ? -1 : -2;
            s->used += n;
        }
    }
}
