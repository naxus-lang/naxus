#include "naxus_argv.h"
#include "naxus_interrupt.h"
#include <crt_externs.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>

static FILE *capture;
static const NaxusString empty_view = {"", 0};
static NaxusString view;

// Capture stdout without a bounded pipe or a shell. Keep stderr attached.
int64_t nx_sys_capture_run(const NaxusString *data) {
    if (capture) fclose(capture);
    capture = tmpfile();
    if (!capture) return 1;
    int fd = fileno(capture);
    fcntl(fd, F_SETFD, FD_CLOEXEC);
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions)) return 1;
    char buffer[65536], *args[MAX_ARGS + 1];
    if (!unpack(args, data, buffer)) { posix_spawn_file_actions_destroy(&actions); return 1; }
    pid_t pid;
    int err = posix_spawn_file_actions_adddup2(&actions, fd, STDOUT_FILENO);
    if (!err) err = posix_spawn(&pid, args[0], &actions, NULL, args, *_NSGetEnviron());
    posix_spawn_file_actions_destroy(&actions);
    if (err) return 1;
    int status;
    for (;;) {
        if (nx_interrupt_pending) kill(pid, SIGTERM);
        if (waitpid(pid, &status, 0) == pid) break;
        if (errno != EINTR) return 1;
    }
    rewind(capture);
    return !WIFEXITED(status) || WEXITSTATUS(status);
}

const NaxusString *nx_sys_capture_line(void) {
    static char *line;
    static size_t size;
    ssize_t n = capture ? getline(&line, &size, capture) : -1;
    if (n <= 0) return &empty_view;
    if (line[n-1] == '\n') n--;
    if (!naxus_valid_utf8(line, (size_t)n)) return &empty_view;
    view = (NaxusString){line, (size_t)n};
    return &view;
}
