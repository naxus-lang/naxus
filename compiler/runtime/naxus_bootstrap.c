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
#include <unistd.h>

extern char **environ;

static int argument(char *dest, const NaxusString *s) {
    if (!s || s->len >= PATH_MAX || memchr(s->data, 0, s->len)) return 0;
    memcpy(dest, s->data, s->len);
    dest[s->len] = 0;
    return 1;
}

#ifndef NAXUS_EDITOR_ONLY
extern void nx_text_scratch_open(void);
extern void nx_text_scratch_close(void);
__attribute__((destructor)) static void bootstrap_close(void) { nx_text_scratch_close(); }
#endif

#include "naxus_driver.h"

#ifndef NAXUS_EDITOR_ONLY
int64_t nx_bootstrap_emit(const NaxusString *library, const NaxusString *version,
                          const NaxusString *input, const NaxusString *output, int64_t level) {
    char path[PATH_MAX], expected[PATH_MAX], src[PATH_MAX], dst[PATH_MAX];
    if (!argument(path, library) || !argument(expected, version) ||
        !argument(src, input) || !argument(dst, output) || (level < 0 || level > 3))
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
                          int64_t level, const NaxusString *inputs) {
    char src[PATH_MAX], dest[PATH_MAX], plan[PATH_MAX * 32];
    if (!argument(src, input) || src[0] != '/' || !argument(dest, output) ||
        dest[0] != '/' || (level < 0 || level > 3) || !inputs ||
        inputs->len >= sizeof plan || memchr(inputs->data, 0, inputs->len)) return 1;
    memcpy(plan, inputs->data, inputs->len);
    plan[inputs->len] = 0;
    char *levels[] = {"-O0", "-O1", "-O2", "-O3"};
    char *args[64] = {"/usr/bin/clang", levels[level], "-Wl,-reproducible"};
    int n = 3;
    // Runtime archive members can contain more entry points than the program
    // uses. Preserve the unstripped debug build and explicit dylib dependencies.
    if (level >= 2) args[n++] = "-Wl,-dead_strip";
    args[n++] = src;
    int openssl_paths = 0;
    char *next = plan, *arg;
    while ((arg = strsep(&next, "|"))) {
        if (!*arg) continue;
        if (n > 58 || strlen(arg) >= PATH_MAX) return 1;
        if (!strcmp(arg, "-lpq")) {
            int arm = !access("/opt/homebrew/opt/libpq/include/libpq-fe.h", R_OK);
            args[n++] = arm ? "-I/opt/homebrew/opt/libpq/include" : "-I/usr/local/opt/libpq/include";
            args[n++] = arm ? "-L/opt/homebrew/opt/libpq/lib" : "-L/usr/local/opt/libpq/lib";
        } else if (!strcmp(arg, "-lcrypto") || !strcmp(arg, "-lssl")) {
            if (!openssl_paths) {
                int arm = !access("/opt/homebrew/opt/openssl@3/include/openssl/ssl.h", R_OK);
                args[n++] = arm ? "-I/opt/homebrew/opt/openssl@3/include" : "-I/usr/local/opt/openssl@3/include";
                args[n++] = arm ? "-L/opt/homebrew/opt/openssl@3/lib" : "-L/usr/local/opt/openssl@3/lib";
                openssl_paths = 1;
            }
        } else if (*arg != '/' && strcmp(arg, "-liconv") && strcmp(arg, "-DNX_WEB") &&
                   strcmp(arg, "-DNX_HTTP_PACKAGE") && strcmp(arg, "-DNX_WEB_POOL") &&
                   strcmp(arg, "-DNX_WEB_TLS")) return 1;
        args[n++] = arg;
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
#endif
