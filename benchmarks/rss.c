// Isolate a single child's peak RSS. Do not include this wrapper in timed runs.
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>
#include <stdio.h>
#include <errno.h>

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    pid_t pid = fork();
    if (pid < 0) return 3;
    if (!pid) {
        execvp(argv[1], argv + 1);
        _exit(127);
    }
    int status;
    struct rusage usage;
    while (wait4(pid, &status, 0, &usage) < 0)
        if (errno != EINTR) return 4;
    if (!WIFEXITED(status)) return 5;
    long long bytes = usage.ru_maxrss;
#ifndef __APPLE__
    bytes *= 1024;
#endif
    fprintf(stderr, "rss_bytes=%lld\n", bytes);
    return WEXITSTATUS(status);
}
