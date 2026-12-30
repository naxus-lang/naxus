// SDK LLVM adapter. This is the only compiler-specific native connection.
#include "naxus_file_kind.h"
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>

static int (*resolve(const NaxusString *library, const NaxusString *version))(const char *, const char *, int) {
    char path[PATH_MAX], expected[PATH_MAX];
    if (!nx_copy_path(path, library) || !nx_copy_path(expected, version)) return NULL;
    void *handle = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!handle) {
        fprintf(stderr, "LLVM: %s\n", dlerror());
        return NULL;
    }
    const char *(*get_version)(void) = dlsym(handle, "nx_llvm_version_v1");
    int (*emit)(const char *, const char *, int) = dlsym(handle, "nx_llvm_emit_v2");
    if (!get_version || !emit || strcmp(get_version(), expected)) {
        fprintf(stderr, "Expected SDK LLVM %s with nx_llvm_emit_v2\n", expected);
        return NULL;
    }
    return emit;
}

int64_t nx_llvm_check(const NaxusString *library, const NaxusString *version) {
    return resolve(library, version) == NULL;
}

int64_t nx_llvm_emit(const NaxusString *library, const NaxusString *version,
                     const NaxusString *input, const NaxusString *output, int64_t level) {
    char src[PATH_MAX], dst[PATH_MAX];
    if (!nx_copy_path(src, input) || !nx_copy_path(dst, output) || level < 0 || level > 3) return 1;
    int (*emit)(const char *, const char *, int) = resolve(library, version);
    if (!emit) return 1;
    return emit(src, dst, (int)level);
}
