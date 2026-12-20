// Host bridge for the macOS bootstrap driver. No compiler state or shell.
#include "naxus_string.h"
#ifdef __APPLE__
#include <dlfcn.h>
#include <errno.h>
#include <limits.h>
#include <spawn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>

extern char **environ;

static int argument(char *dest, const NaxusString *s) {
    if (!s || s->len >= PATH_MAX || memchr(s->data, 0, s->len)) return 0;
    memcpy(dest, s->data, s->len);
    dest[s->len] = 0;
    return 1;
}

int64_t nx_bootstrap_emit(const NaxusString *library, const NaxusString *version,
                          const NaxusString *input, const NaxusString *output, int64_t level) {
    char path[PATH_MAX], expected[PATH_MAX], src[PATH_MAX], dst[PATH_MAX];
    if (!argument(path, library) || !argument(expected, version) ||
        !argument(src, input) || !argument(dst, output) || (level != 0 && level != 2))
        return 1;
    void *handle = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!handle) {
        fprintf(stderr, "LLVM: %s\n", dlerror());
        return 1;
    }
    const char *(*get_version)(void) = dlsym(handle, "nx_llvm_version_v1");
    int (*emit)(const char *, const char *, int) = dlsym(handle, "nx_llvm_emit_v2");
    if (!get_version || !emit || strcmp(get_version(), expected)) {
        fprintf(stderr, "Expected SDK LLVM %s with nx_llvm_emit_v2\n", expected);
        return 1;
    }
    if (getenv("NAXUS_BOOTSTRAP_TRACE"))
        fprintf(stderr, "llvm\t%s\t%s\t%s\t%s\t%lld\n", path, expected, src, dst, (long long)level);
    // LLVM globals live until the compiler process exits.
    return emit(src, dst, (int)level);
}

int64_t nx_bootstrap_link(const NaxusString *input, const NaxusString *output,
                          int64_t level, const NaxusString *base, const NaxusString *list,
                          const NaxusString *io, const NaxusString *process, const NaxusString *path,
                          const NaxusString *backend, const NaxusString *iconv) {
    const NaxusString *items[] = {input, base, list, io, process, path, backend, iconv};
    char paths[8][PATH_MAX], dest[PATH_MAX];
    if (!argument(dest, output) || dest[0] != '/' || (level != 0 && level != 2)) return 1;
    char *args[16] = {"/usr/bin/clang", level ? "-O2" : "-O0", "-Wl,-reproducible"};
    int n = 3;
    for (int i = 0; i < 8; ++i) {
        if (!items[i]->len) continue;
        if (!argument(paths[i], items[i])) return 1;
        if (i == 7 ? strcmp(paths[i], "-liconv") != 0 : paths[i][0] != '/') return 1;
        args[n++] = paths[i];
    }
    args[n++] = "-o";
    args[n++] = dest;
    args[n] = NULL;
    if (getenv("NAXUS_BOOTSTRAP_TRACE")) {
        fputs("link", stderr);
        for (int i = 0; i < n; ++i) fprintf(stderr, "\t%s", args[i]);
        fputc('\n', stderr);
    }
    pid_t pid;
    int error = posix_spawn(&pid, args[0], NULL, NULL, args, environ);
    if (error) { fprintf(stderr, "clang: %s\n", strerror(error)); return 1; }
    int status;
    while (waitpid(pid, &status, 0) < 0) if (errno != EINTR) return 1;
    return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}
#endif
