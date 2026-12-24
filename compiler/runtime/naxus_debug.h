// Private macOS host for naxus-debug. Only child lifetime and byte transport.
// No CDP, source map, breakpoint or JSON processing here.
#pragma once
#include <arpa/inet.h>
#include <poll.h>
#include <sys/socket.h>

typedef struct {
    int fd;
    char delimiter;
    size_t used, consumed, capacity;
    char *data;
} DebugInput;

static DebugInput input[] = {{STDIN_FILENO, '\n'}, {-1, 0}, {-1, '\n'}};
static int writer = -1;
static pid_t browser, server;
static char profile[PATH_MAX];
static volatile sig_atomic_t interrupted;
static NaxusString message;
static DebugInput reply;

static void debug_signal(int sig) { (void)sig; interrupted = 1; }

static void debug_reap(pid_t pid) {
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

static void debug_cleanup(void) {
    if (writer >= 0) close(writer);
    if (server > 0) kill(server, SIGTERM);
    for (int i = 0; i < 3; i++) {
        if (i && input[i].fd >= 0) close(input[i].fd);
        free(input[i].data);
    }
    free(reply.data);
    debug_reap(browser);
    debug_reap(server);
    // Chrome helpers may still be replacing temporary files as the browser
    // exits. Retry only while the original private directory still exists.
    struct stat dir, current;
    if (*profile && !lstat(profile, &dir) && S_ISDIR(dir.st_mode)) {
        for (int i = 0; i < 10; ++i) {
            if (!removefile(profile, NULL, REMOVEFILE_RECURSIVE)) break;
            usleep(20000);
            if (lstat(profile, &current) || current.st_ino != dir.st_ino ||
                current.st_dev != dir.st_dev || !S_ISDIR(current.st_mode)) break;
        }
    }
}

// Move all private descriptors above Chrome's child endpoints 3 and 4.
static int debug_pipe(int fds[2]) {
    int tmp[2];
    if (pipe(tmp)) return -1;
    for (int i = 0; i < 2; i++) {
        fds[i] = fcntl(tmp[i], F_DUPFD_CLOEXEC, 5);
        close(tmp[i]);
    }
    if (fds[0] >= 0 && fds[1] >= 0) return 0;
    for (int i = 0; i < 2; i++) if (fds[i] >= 0) close(fds[i]);
    return -1;
}

static int debug_start(char *dev, int headless) {
    int log[2], in[2], out[2];
    if (server || debug_pipe(log)) return 1;
    atexit(debug_cleanup);
    signal(SIGPIPE, SIG_IGN);
    struct sigaction action = {.sa_handler = debug_signal};
    sigemptyset(&action.sa_mask);
    sigaction(SIGINT, &action, NULL);
    sigaction(SIGTERM, &action, NULL);
    posix_spawn_file_actions_t acts;
    if (posix_spawn_file_actions_init(&acts)) return 1;
    char *args[] = {dev, "debug", "--port", "0", NULL};
    int err = posix_spawn_file_actions_adddup2(&acts, log[1], STDOUT_FILENO) ||
              posix_spawn_file_actions_addopen(&acts, STDIN_FILENO, "/dev/null", O_RDONLY, 0) ||
              posix_spawn(&server, dev, &acts, NULL, args, environ);
    posix_spawn_file_actions_destroy(&acts);
    close(log[1]);
    input[2].fd = log[0];
    if (err) { server = 0; return 1; }
    char dir[] = "/private/tmp/naxus-chrome-XXXXXX";
    if (!mkdtemp(dir)) return 1;
    strlcpy(profile, dir, sizeof profile);
    char user[PATH_MAX];
    snprintf(user, sizeof user, "--user-data-dir=%s", dir);
    char *exe = getenv("CHROME");
    if (!exe || !*exe) exe = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
    char *chrome[] = {exe, user, "--no-first-run", "--disable-sync", "--disable-background-networking",
                      "--remote-debugging-pipe", headless ? "--headless" : "--no-default-browser-check",
                      "about:blank", NULL};
    if (debug_pipe(in)) return 1;
    writer = in[1];
    if (debug_pipe(out)) { close(in[0]); return 1; }
    input[1].fd = out[0];
    if (posix_spawn_file_actions_init(&acts)) return 1;
    err = posix_spawn_file_actions_adddup2(&acts, in[0], 3) ||
          posix_spawn_file_actions_adddup2(&acts, out[1], 4) ||
          posix_spawn_file_actions_addopen(&acts, STDIN_FILENO, "/dev/null", O_RDONLY, 0) ||
          posix_spawn_file_actions_addopen(&acts, STDOUT_FILENO, "/dev/null", O_WRONLY, 0) ||
          posix_spawn(&browser, exe, &acts, NULL, chrome, environ);
    posix_spawn_file_actions_destroy(&acts);
    close(in[0]);
    close(out[1]);
    if (err) browser = 0;
    return err;
}

static int debug_write(int fd, const char *data, size_t size) {
    while (size && !interrupted) {
        ssize_t n = write(fd, data, size);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return 1;
        size -= n;
        data += n;
    }
    return size != 0;
}

static int debug_grow(DebugInput *s) {
    if (s->used < s->capacity) return 1;
    if (s->capacity >= 32u * 1024 * 1024) return 0;
    size_t size = s->capacity ? s->capacity * 2 : 8192;
    char *p = realloc(s->data, size);
    if (!p) return 0;
    s->capacity = size;
    s->data = p;
    return 1;
}

// While waiting for a CDP reply, leave pending CLI lines in their own buffer.
static int debug_poll(int first, int timeout) {
    fflush(stdout);
    for (;;) {
        if (interrupted) return -1;
        struct pollfd fds[3] = {0};
        for (int i = 2; i >= first; i--) {
            DebugInput *s = &input[i];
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
        int count = poll(fds + first, 3 - first, timeout);
        if (count <= 0) return count;
        for (int i = first; i < 3; i++) {
            if (!fds[i].revents) continue;
            DebugInput *s = &input[i];
            if (!debug_grow(s)) return -2;
            ssize_t n = read(s->fd, s->data + s->used, s->capacity - s->used);
            if (n <= 0) return i == 0 ? -1 : -2;
            s->used += n;
        }
    }
}

// One bounded loopback exchange. The tool supplies and checks HTTP framing.
static const NaxusString *debug_exchange(const NaxusString *request, int port) {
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
        !debug_write(fd, request->data, request->len)) {
        reply.used = 0;
        while (debug_grow(&reply)) {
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
