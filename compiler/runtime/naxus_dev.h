// Private host for the development SDK. Only linked into naxus-dev.
#pragma once
#include <arpa/inet.h>
#include <poll.h>
#include <sys/socket.h>

static int listener = -1, client = -1;
static volatile sig_atomic_t stopping;
static FILE *capture;
static const NaxusString empty_view = {"", 0};
static NaxusString dev_view;
static char request[16384];
static void stop_dev(int signo) { (void)signo; stopping = 1; }

static int listen_local(int port) {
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
        getsockname(listener, (struct sockaddr *)&address, &len)) return -1;
    signal(SIGPIPE, SIG_IGN);
    struct sigaction action = {.sa_handler = stop_dev};
    sigemptyset(&action.sa_mask);
    sigaction(SIGINT, &action, NULL);
    sigaction(SIGTERM, &action, NULL);
    return ntohs(address.sin_port);
}

// Keep idle speculative connections from delaying the next real request.
static int receive_local(int timeout) {
    static struct pollfd pending[17];
    static int count;
    if (stopping) return -1;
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
            if (strstr(request, "\r\n\r\n")) {
                if (!naxus_valid_utf8(request, used)) break;
                dev_view = (NaxusString){request, used};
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

// Capture stdout without a bounded pipe or a shell. Keep stderr attached.
static int capture_child(char *binary, char *flag) {
    if (capture) fclose(capture);
    capture = tmpfile();
    if (!capture) return 1;
    int fd = fileno(capture);
    fcntl(fd, F_SETFD, FD_CLOEXEC);
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions)) return 1;
    char *args[] = {binary, "build", flag, NULL};
    pid_t pid;
    int err = posix_spawn_file_actions_adddup2(&actions, fd, STDOUT_FILENO);
    if (!err) err = posix_spawn(&pid, binary, &actions, NULL, args, environ);
    posix_spawn_file_actions_destroy(&actions);
    if (err) return 1;
    int status;
    for (;;) {
        if (stopping) kill(pid, SIGTERM);
        if (waitpid(pid, &status, 0) == pid) break;
        if (errno != EINTR) return 1;
    }
    rewind(capture);
    return !WIFEXITED(status) || WEXITSTATUS(status);
}

static const NaxusString *capture_line(void) {
    static char *line;
    static size_t size;
    ssize_t n = capture ? getline(&line, &size, capture) : -1;
    if (n <= 0) return &empty_view;
    if (line[n-1] == '\n') n--;
    dev_view = (NaxusString){line, (size_t)n};
    return &dev_view;
}
