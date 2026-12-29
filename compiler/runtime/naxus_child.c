// Forward the caller's original argument bytes, including empty arguments.
#include "naxus_file_kind.h"
#include <crt_externs.h>
#include <errno.h>
#include <fcntl.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/wait.h>
#include <unistd.h>

static int wait_child(pid_t child) {
    int status;
    while (waitpid(child, &status, 0) < 0) if (errno != EINTR) return 1;
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}

// A bounded argv vector, with one nonempty argument
// per line. An optional stdout destination must be a new file.
int64_t nx_sys_child_command(const NaxusString *lines, const NaxusString *dest) {
    char data[PATH_MAX], output[PATH_MAX] = "";
    if (!nx_copy_path(data, lines) || (dest->len && !nx_copy_path(output, dest))) return 1;
    char *command = data;
    char *args[33];
    int n = 0;
    while (command) {
        if (n == 32) return 1;
        args[n] = strsep(&command, "\n");
        if (!*args[n++]) return 1;
    }
    if (!n || args[0][0] != '/') return 1;
    args[n] = NULL;
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions)) return 1;
    int err = 0;
    if (*output) err = posix_spawn_file_actions_addopen(&actions, STDOUT_FILENO, output,
                                                       O_WRONLY | O_CREAT | O_EXCL, 0600);
    pid_t child;
    if (!err) err = posix_spawn(&child, args[0], &actions, NULL, args, *_NSGetEnviron());
    posix_spawn_file_actions_destroy(&actions);
    return err ? 1 : wait_child(child);
}

static int forward(const NaxusString *file, const NaxusString *directory, int64_t skip, int replace) {
    char exe[PATH_MAX], cwd[PATH_MAX] = "";
    int count = *_NSGetArgc();
    if (!nx_copy_path(exe, file) || (directory->len && !nx_copy_path(cwd, directory)) ||
        skip < 0 || skip >= count || fflush(stdout) == EOF) return 1;
    char **args = calloc((size_t)(count - skip) + 1, sizeof *args);
    if (!args) return 1;
    args[0] = exe;
    for (int i = 1; i < count - skip; i++) args[i] = (*_NSGetArgv())[skip + i];
    if (replace) {
        // Restore the calling directory if exec fails.
        int saved = *cwd ? open(".", O_RDONLY | O_DIRECTORY | O_CLOEXEC) : -1;
        if (!*cwd || (saved >= 0 && !chdir(cwd))) {
            execv(exe, args);
            if (saved >= 0 && fchdir(saved)) _exit(1);
        }
        if (saved >= 0) close(saved);
        free(args);
        return 1;
    }
    posix_spawn_file_actions_t actions;
    int error = posix_spawn_file_actions_init(&actions);
    pid_t child;
    if (!error) {
        if (*cwd) {
#if __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ >= 260000
            error = posix_spawn_file_actions_addchdir(&actions, cwd);
#else
            error = posix_spawn_file_actions_addchdir_np(&actions, cwd);
#endif
        }
        if (!error) error = posix_spawn(&child, exe, &actions, NULL, args, *_NSGetEnviron());
        posix_spawn_file_actions_destroy(&actions);
    }
    free(args);
    if (error) return 1;
    return wait_child(child);
}

int64_t nx_sys_child_replace(const NaxusString *file, const NaxusString *dir, int64_t skip) {
    return forward(file, dir, skip, 1);
}

int64_t nx_sys_child_run(const NaxusString *file, const NaxusString *dir, int64_t skip) {
    return forward(file, dir, skip, 0);
}
