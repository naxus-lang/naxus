#pragma once
// Synchronous POSIX implementation of packages/@naxus/io/io-ffi.nx. Each operation
// owns its error, path and buffers. String results are borrowed until the
// next operation; the compiler snapshots them at the extern boundary.
#include "naxus_text.h"
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

enum { OK, NOT_FOUND, EXISTS, DENIED, INVALID_PATH, CLOSED, ENCODING, OTHER };
typedef struct { char *data; size_t len, cap; } Buffer;
typedef struct { NaxusString name; int kind; } Entry;
typedef struct {
    unsigned char bytes[4096];
    size_t start, end;
    int encoding, first;
    NxTranscode *codec;
    Buffer raw, decoded;
} TextInput;

typedef struct {
    int fd, error, code;
    NaxusString path, view;
    int64_t size; // last byte count, record presence or entry count
    TextInput *text;
    Entry *entries;
} IoFile;

static inline void fail(IoFile *f, int kind, int code) {
    if (!f->error) {
        f->error = kind;
        f->code = code;
    }
}

static inline void os_error(IoFile *f, int code) {
    int kind = OTHER;
    switch (code) {
        case ENOENT: kind = NOT_FOUND; break;
        case EEXIST: kind = EXISTS; break;
        case EACCES: case EPERM: kind = DENIED; break;
        case ENOTDIR: case ENAMETOOLONG: case ELOOP: kind = INVALID_PATH; break;
    }
    fail(f, kind, code);
}

static IoFile *operation(const NaxusString *path) {
    if (path->len > SIZE_MAX - sizeof(IoFile) - 1) abort();
    IoFile *f = calloc(1, sizeof(*f) + path->len + 1);
    if (!f) abort(); // same policy as object allocation
    f->fd = -1;
    char *name = (char *)(f + 1);
    if (path->len) memcpy(name, path->data, path->len);
    f->path = (NaxusString){name, path->len};
    if (!path->len || memchr(name, 0, path->len)) fail(f, INVALID_PATH, 0);
    return f;
}

static void open_file(IoFile *f, int flags) {
    if (f->error) return;
    do {
        f->fd = open(f->path.data, flags | O_CLOEXEC, 0666);
    } while (f->fd < 0 && errno == EINTR);
    if (f->fd < 0) os_error(f, errno);
}

static inline void finish(IoFile *f) {
    int fd = f->fd;
    f->fd = -1;
    // Retrying close can accidentally close a reused descriptor.
    if (fd >= 0 && close(fd) < 0) os_error(f, errno);
}

static inline int ready(IoFile *f) {
    f->code = f->error = 0;
    if (f->fd < 0) fail(f, CLOSED, 0);
    return !f->error;
}

static inline size_t read_some(IoFile *f, void *out, size_t len) {
    ssize_t n;
    do { n = read(f->fd, out, len); } while (n < 0 && errno == EINTR);
    if (n < 0) { os_error(f, errno); return 0; }
    return (size_t)n;
}

static void write_all(IoFile *f, const char *bytes, size_t len) {
    while (len) {
        ssize_t n = write(f->fd, bytes, len > 1048576 ? 1048576 : len);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) { os_error(f, errno); break; }
        if (n == 0) { fail(f, OTHER, 0); break; }
        bytes += n;
        len -= (size_t)n;
    }
}

IoFile *nx_io_open_read(const NaxusString *path);
