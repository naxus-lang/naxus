// argv is a sequence of NUL-terminated arguments. No shell expansion.
// Return opaque, increasing handles rather than exposing PIDs to the caller.
#include "naxus_file_kind.h"
#include <crt_externs.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <spawn.h>
#include <stdlib.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "naxus_argv.h"
enum { MAX_RUNNING = 128 };
typedef struct { pid_t pid; int handle; } Job;
static Job children[MAX_RUNNING];
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static int latest;

const NaxusString *nx_sys_jobs_separator(void) {
    static const NaxusString zero = {"", 1};
    return &zero;
}

static int finish(pid_t child, int options) {
    int status;
    pid_t result;
    do { result = waitpid(child, &status, options); } while (result < 0 && errno == EINTR);
    if (!result) return -2;
    if (result < 0) return -1;
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}

static void cleanup(void) {
    pthread_mutex_lock(&lock);
    for (int i = 0; i < MAX_RUNNING; ++i) {
        pid_t child = children[i].pid;
        if (child > 0 && finish(child, WNOHANG) == -2) {
            kill(child, SIGKILL);
            finish(child, 0);
        }
    }
    pthread_mutex_unlock(&lock);
}

static int spawn(pid_t *pid, char **args, posix_spawn_file_actions_t *actions, char *setting) {
    char **env = *_NSGetEnviron();
    if (!setting) return posix_spawn(pid, args[0], actions, NULL, args, env);
    char *equal = strchr(setting, '=');
    if (!equal || equal == setting) return EINVAL;
    size_t width = (size_t)(equal - setting + 1);
    size_t count = 0;
    while (env[count]) ++count;
    char **copy = calloc(count + 2, sizeof *copy);
    if (!copy) return ENOMEM;
    size_t n = 0;
    for (size_t i = 0; i < count; ++i)
        if (strncmp(env[i], setting, width)) copy[n++] = env[i];
    copy[n] = setting;
    int result = posix_spawn(pid, args[0], actions, NULL, args, copy);
    free(copy);
    return result;
}

int64_t nx_sys_jobs_start(const NaxusString *data, const NaxusString *directory,
                          const NaxusString *setting, const NaxusString *destination, int64_t mode) {
    char buffer[65536], *args[MAX_ARGS+1], cwd[PATH_MAX], entry[PATH_MAX], path[PATH_MAX];
    if (!unpack(args, data, buffer) || (directory->len && !nx_copy_path(cwd, directory)) ||
        (setting->len && !nx_copy_path(entry, setting)) || mode < 0 || mode > 3 ||
        (destination->len && !nx_copy_path(path, destination))) return 0;
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions)) return 0;
    int err = 0;
    if (directory->len) {
#if __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ >= 260000
        err = posix_spawn_file_actions_addchdir(&actions, cwd);
#else
        err = posix_spawn_file_actions_addchdir_np(&actions, cwd);
#endif
    }
    if (!err && destination->len) {
        int flags = O_WRONLY | O_NOFOLLOW | O_CREAT | ((mode & 2) ? O_TRUNC : O_EXCL);
        if (!strcmp(path, "/dev/null")) flags = O_WRONLY;
        err = posix_spawn_file_actions_addopen(&actions, STDOUT_FILENO, path, flags, 0600);
    }
    if (!err && (mode & 1)) err = posix_spawn_file_actions_adddup2(&actions, STDOUT_FILENO, STDERR_FILENO);
    pthread_mutex_lock(&lock);
    int handle = 0;
    static int registered;
    if (!err && latest != INT_MAX) {
        for (int i = 0; i < MAX_RUNNING; ++i) {
            if (children[i].pid) continue;
            if (!registered && atexit(cleanup)) break;
            registered = 1;
            pid_t child;
            if (!spawn(&child, args, &actions, setting->len ? entry : NULL)) {
                handle = ++latest;
                children[i] = (Job){child, handle};
            }
            break;
        }
    }
    pthread_mutex_unlock(&lock);
    posix_spawn_file_actions_destroy(&actions);
    return handle;
}

static int complete(int64_t handle, int stop) {
    pthread_mutex_lock(&lock);
    int result = -1;
    for (int i = 0; i < MAX_RUNNING; ++i) {
        Job *job = &children[i];
        if (job->handle != handle || !job->pid) continue;
        result = finish(job->pid, WNOHANG);
        if (stop && result == -2) {
            kill(job->pid, SIGKILL);
            result = finish(job->pid, 0);
        }
        if (result != -2) *job = (Job){0};
        break;
    }
    pthread_mutex_unlock(&lock);
    return result;
}

int64_t nx_sys_jobs_poll(int64_t handle) { return complete(handle, 0); }
int64_t nx_sys_jobs_stop(int64_t handle) { return complete(handle, 1); }

int64_t nx_sys_jobs_wait(int64_t handle, int64_t timeout) {
    if (timeout < -1) return -1;
    if (timeout == -1) {
        pthread_mutex_lock(&lock);
        pid_t child = 0;
        for (int i = 0; i < MAX_RUNNING; ++i) {
            if (children[i].handle != handle || !children[i].pid) continue;
            child = children[i].pid;
            children[i] = (Job){0};
            break;
        }
        pthread_mutex_unlock(&lock);
        return child ? finish(child, 0) : -1;
    }
    uint64_t start = clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
    for (;;) {
        int status = complete(handle, 0);
        if (status != -2) return status;
        if (timeout >= 0 && (clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) - start) / 1000000 >= (uint64_t)timeout)
            return -2;
        usleep(1000);
    }
}

const NaxusString *nx_sys_jobs_output(const NaxusString *data) {
    static _Thread_local char text[65536];
    static _Thread_local NaxusString result;
    static const NaxusString empty = {"", 0};
    char buffer[65536], *args[MAX_ARGS + 1];
    if (!unpack(args, data, buffer)) return &empty;
    int fds[2];
    if (pipe(fds)) return &empty;
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions)) { close(fds[0]); close(fds[1]); return &empty; }
    pid_t child;
    int err = posix_spawn_file_actions_adddup2(&actions, fds[1], STDOUT_FILENO);
    if (!err) err = posix_spawn_file_actions_addclose(&actions, fds[0]);
    if (!err) err = posix_spawn_file_actions_addopen(&actions, STDERR_FILENO, "/dev/null", O_WRONLY, 0);
    if (!err) err = spawn(&child, args, &actions, NULL);
    posix_spawn_file_actions_destroy(&actions);
    close(fds[1]);
    size_t pos = 0;
    while (!err && pos < sizeof text) {
        ssize_t n = read(fds[0], text + pos, sizeof text - pos);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) { if (n < 0) pos = 0; break; }
        pos += (size_t)n;
    }
    close(fds[0]);
    if (err || finish(child, 0) || pos == sizeof text || !naxus_valid_utf8(text, pos)) return &empty;
    text[pos] = 0;
    result = (NaxusString){text, pos};
    return &result;
}
