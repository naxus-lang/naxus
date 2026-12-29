#pragma once
#include "naxus_string.h"
#include <limits.h>
#include <stdint.h>
#include <string.h>
#include <sys/stat.h>

static inline int nx_copy_path(char dest[PATH_MAX], const NaxusString *path) {
    if (!path || !path->len || path->len >= PATH_MAX || memchr(path->data, 0, path->len)) return 0;
    memcpy(dest, path->data, path->len);
    dest[path->len] = 0;
    return 1;
}

// Like the directory listing, inspect the entry itself, not its target.
enum { NX_OTHER = 0, NX_REGULAR = 1, NX_DIRECTORY = 2 };
static inline int nx_file_kind(const char *path) {
    struct stat st;
    if (lstat(path, &st)) return NX_OTHER;
    if (S_ISREG(st.st_mode)) return NX_REGULAR;
    if (S_ISDIR(st.st_mode)) return NX_DIRECTORY;
    return NX_OTHER;
}
