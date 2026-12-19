// Synchronous POSIX implementation of packages/@naxus/io/io-ffi.nx. Each operation
// owns its error, path and buffers. String results are borrowed until the
// next operation; the compiler snapshots them at the extern boundary.
#include "naxus_string.h"
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <iconv.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

enum { OK, NOT_FOUND, EXISTS, DENIED, INVALID_PATH, CLOSED, ENCODING, OTHER };
enum { UTF8, UTF16LE, UTF16BE, CP932 };
typedef struct { char *data; size_t len, cap; } Buffer;
typedef struct { NaxusString name; int kind; } Entry;
typedef struct {
    unsigned char bytes[4096];
    size_t start, end;
    int encoding, first;
    Buffer raw, decoded;
} TextInput;

typedef struct {
    int fd, error, code;
    NaxusString path, view;
    int64_t size; // last byte count, record presence or entry count
    TextInput *text;
    Entry *entries;
} IoFile;

static void fail(IoFile *f, int kind, int code) {
    if (!f->error) {
        f->error = kind;
        f->code = code;
    }
}

static void os_error(IoFile *f, int code) {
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

int64_t nx_io_error(const IoFile *f) { return f->error; }
int64_t nx_io_code(const IoFile *f) { return f->code; }
int64_t nx_io_size(const IoFile *f) { return f->size; }
const NaxusString *nx_io_path(const IoFile *f) { return &f->path; }

static void open_file(IoFile *f, int flags) {
    if (f->error) return;
    do {
        f->fd = open(f->path.data, flags | O_CLOEXEC, 0666);
    } while (f->fd < 0 && errno == EINTR);
    if (f->fd < 0) os_error(f, errno);
}

IoFile *nx_io_open_read(const NaxusString *path) {
    IoFile *f = operation(path);
    open_file(f, O_RDONLY);
    return f;
}

IoFile *nx_io_open_write(const NaxusString *path) {
    IoFile *f = operation(path);
    open_file(f, O_WRONLY | O_CREAT | O_EXCL);
    return f;
}

static void finish(IoFile *f) {
    int fd = f->fd;
    f->fd = -1;
    // Retrying close can accidentally close a reused descriptor.
    if (fd >= 0 && close(fd) < 0) os_error(f, errno);
}

void nx_io_close(IoFile *f) {
    f->code = f->error = 0;
    finish(f);
}

void nx_io_release(IoFile *f) {
    finish(f);
    if (f->text) {
        free(f->text->raw.data);
        free(f->text->decoded.data);
        free(f->text);
    }
    if (f->entries) {
        for (int64_t i = 0; i < f->size; ++i) free((void *)f->entries[i].name.data);
        free(f->entries);
    }
    free(f);
}

static int ready(IoFile *f) {
    f->code = f->error = 0;
    if (f->fd < 0) fail(f, CLOSED, 0);
    return !f->error;
}

static size_t read_some(IoFile *f, void *out, size_t len) {
    ssize_t n;
    do { n = read(f->fd, out, len); } while (n < 0 && errno == EINTR);
    if (n < 0) { os_error(f, errno); return 0; }
    return (size_t)n;
}

void nx_io_read(void *out, int64_t len, IoFile *f) {
    if (ready(f)) f->size = (int64_t)read_some(f, out, (size_t)len);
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

void nx_io_write(IoFile *f, const char *bytes, int64_t len) {
    if (ready(f)) write_all(f, bytes, (size_t)len);
}

void nx_io_write_line(IoFile *f, const NaxusString *text) {
    if (!ready(f)) return;
    if (!naxus_valid_utf8(text->data, text->len)) { fail(f, ENCODING, 0); return; }
    write_all(f, text->data, text->len);
    if (!f->error) write_all(f, "\n", 1);
}

static int reserve(IoFile *f, Buffer *b, size_t extra) {
    if (extra > SIZE_MAX - b->len) { os_error(f, EOVERFLOW); return 0; }
    size_t needed = b->len + extra;
    if (needed <= b->cap) return 1;
    size_t cap = b->cap < 128 ? 128 : b->cap;
    while (cap < needed && cap <= SIZE_MAX / 2) cap *= 2;
    if (cap < needed) cap = needed;
    char *p = realloc(b->data, cap);
    if (!p) { os_error(f, ENOMEM); return 0; }
    b->data = p;
    b->cap = cap;
    return 1;
}

// These encodings are stateless. Convert only complete records. Reject
// non-reversible mappings even on implementations that substitute a glyph.
static void convert(IoFile *f, int from, int to, const char *data, size_t len, Buffer *out) {
    static const char *const names[] = {"UTF-8", "UTF-16LE", "UTF-16BE", "CP932"};
    if (from < UTF8 || from > CP932 || to < UTF8 || to > CP932) {
        fail(f, ENCODING, 0);
        return;
    }
    iconv_t cd = iconv_open(names[to], names[from]);
    if (cd == (iconv_t)-1) { fail(f, ENCODING, errno); return; }
#ifdef ICONV_SET_ILSEQ_INVALID
    int strict = 1;
    iconvctl(cd, ICONV_SET_ILSEQ_INVALID, &strict);
#endif
    char *input = (char *)data;
    out->len = 0;
    // UTF-16 takes at most twice the UTF-8 byte count. A single CP932
    // byte can expand to three bytes. Avoid losing a substitution count
    // on implementations that return E2BIG after converting a prefix.
    if (len > SIZE_MAX / 4) os_error(f, EOVERFLOW);
    else if (reserve(f, out, len * 4)) {
        char *dest = out->data;
        size_t available = out->cap;
        size_t result = iconv(cd, &input, &len, &dest, &available);
        if (result == (size_t)-1) fail(f, ENCODING, errno);
        else if (result || len) fail(f, ENCODING, 0);
        out->len = out->cap - available;
    }
    iconv_close(cd);
}

IoFile *nx_io_open_text(const NaxusString *path, int64_t encoding) {
    IoFile *f = nx_io_open_read(path);
    if (!f->error) {
        if (encoding < UTF8 || encoding > CP932) fail(f, ENCODING, 0);
        else if (!(f->text = calloc(1, sizeof(TextInput)))) os_error(f, ENOMEM);
        else {
            f->text->first = 1;
            f->text->encoding = (int)encoding;
        }
    }
    return f;
}

// A separator cannot occur inside a UTF-8 scalar or CP932 trail byte.
// For UTF-16 only look at aligned code units, including across read boundaries.
static int record(IoFile *f, int line) {
    TextInput *t = f->text;
    Buffer *b = &t->raw;
    b->len = 0;
    for (;;) {
        if (t->start == t->end) {
            t->start = 0;
            t->end = read_some(f, t->bytes, sizeof(t->bytes));
            if (!t->end) return 0;
        }
        const unsigned char *src = t->bytes + t->start;
        size_t n = t->end - t->start;
        int found = 0;
        if (line && (t->encoding == UTF16LE || t->encoding == UTF16BE)) {
            for (size_t i = (b->len & 1) ? 0 : 1; i < n; i += 2) {
                unsigned a = i ? src[i - 1] : (unsigned char)b->data[b->len - 1];
                unsigned unit = t->encoding == UTF16LE ? a + 256u * src[i] : 256u * a + src[i];
                if (unit == 10) { n = i + 1; found = 1; break; }
            }
        } else if (line) {
            const unsigned char *lf = memchr(src, '\n', n);
            if (lf) { n = (size_t)(lf - src) + 1; found = 1; }
        }
        if (!reserve(f, b, n)) return 0;
        memcpy(b->data + b->len, src, n);
        b->len += n;
        t->start += n;
        if (found) return 1;
    }
}

const NaxusString *nx_io_text(IoFile *f, uint8_t line) {
    f->view = (NaxusString){"", 0};
    if (!ready(f)) return &f->view;
    TextInput *t = f->text;
    if (!t) { fail(f, OTHER, 0); return &f->view; }
    int newline = record(f, line);
    const char *data = t->raw.data;
    size_t n = t->raw.len;
    if (t->first) {
        t->first = 0;
        if (t->encoding == UTF8 && n >= 3 && !memcmp(data, "\xef\xbb\xbf", 3)) {
            data += 3;
            n -= 3;
        } else if ((t->encoding == UTF16LE || t->encoding == UTF16BE) && n >= 2) {
            const char *bom = t->encoding == UTF16LE ? "\xff\xfe" : "\xfe\xff";
            if (!memcmp(data, bom, 2)) { data += 2; n -= 2; }
            else if (data[0] == bom[1] && data[1] == bom[0]) fail(f, ENCODING, 0);
        }
    }
    f->size = n != 0;
    if (!n || f->error) return &f->view;
    if (t->encoding != UTF8) {
        convert(f, t->encoding, UTF8, data, n, &t->decoded);
        if (f->error) return &f->view;
        data = t->decoded.data;
        n = t->decoded.len;
    }
    if (!naxus_valid_utf8(data, n)) { fail(f, ENCODING, 0); return &f->view; }
    if (newline && n && data[n - 1] == '\n') {
        --n;
        if (n && data[n - 1] == '\r') --n;
    }
    f->view = (NaxusString){data, n};
    return &f->view;
}

static char *temporary(IoFile *f) {
    const char *slash = strrchr(f->path.data, '/');
    size_t prefix = slash ? (size_t)(slash + 1 - f->path.data) : 0;
    const char suffix[] = ".naxus-XXXXXX";
    char *tmp = malloc(prefix + sizeof(suffix));
    if (!tmp) { os_error(f, ENOMEM); return NULL; }
    memcpy(tmp, f->path.data, prefix);
    memcpy(tmp + prefix, suffix, sizeof(suffix));
    f->fd = mkstemp(tmp);
    if (f->fd < 0) {
        os_error(f, errno);
        free(tmp);
        return NULL;
    }
    if (fcntl(f->fd, F_SETFD, FD_CLOEXEC) < 0) os_error(f, errno);
    return tmp;
}

IoFile *nx_io_write_text(const NaxusString *path, const NaxusString *text,
                         int64_t encoding, uint8_t replace) {
    IoFile *f = operation(path);
    Buffer encoded = {0};
    const char *data = text->data;
    size_t n = text->len;
    if (encoding < UTF8 || encoding > CP932 || !naxus_valid_utf8(data, n))
        fail(f, ENCODING, 0);
    if (!f->error && encoding != UTF8) {
        convert(f, UTF8, (int)encoding, data, n, &encoded);
        data = encoded.data;
        n = encoded.len;
    }
    if (!f->error) {
        char *tmp = NULL;
        if (replace) tmp = temporary(f);
        else open_file(f, O_WRONLY | O_CREAT | O_EXCL);
        if (!f->error) write_all(f, data, n);
        finish(f);
        if (tmp) {
            if (!f->error && rename(tmp, f->path.data) < 0) os_error(f, errno);
            if (f->error) unlink(tmp);
            free(tmp);
        }
    }
    free(encoded.data);
    return f;
}

IoFile *nx_io_mkdir(const NaxusString *path) {
    IoFile *f = operation(path);
    if (!f->error && mkdir(f->path.data, 0777) < 0) os_error(f, errno);
    return f;
}

static int compare_names(const void *a, const void *b) {
    return strcmp(((const Entry *)a)->name.data, ((const Entry *)b)->name.data);
}

IoFile *nx_io_list(const NaxusString *path) {
    IoFile *f = operation(path);
    open_file(f, O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    if (f->error) return f;
    DIR *dir = fdopendir(f->fd);
    if (!dir) { os_error(f, errno); return f; }
    f->fd = -1; // closedir owns the descriptor
    size_t cap = 0;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(dir);
        if (!entry) {
            if (errno) os_error(f, errno);
            break;
        }
        const char *name = entry->d_name;
        if (!strcmp(name, ".") || !strcmp(name, "..")) continue;
        size_t len = strlen(name);
        if (!naxus_valid_utf8(name, len)) { fail(f, ENCODING, 0); break; }
        struct stat st;
        if (fstatat(dirfd(dir), name, &st, AT_SYMLINK_NOFOLLOW) < 0) {
            os_error(f, errno);
            break;
        }
        if ((size_t)f->size == cap) {
            if (cap > SIZE_MAX / sizeof(Entry) / 2) { os_error(f, EOVERFLOW); break; }
            cap = cap ? cap * 2 : 16;
            Entry *entries = realloc(f->entries, cap * sizeof(Entry));
            if (!entries) { os_error(f, ENOMEM); break; }
            f->entries = entries;
        }
        char *copy = malloc(len + 1);
        if (!copy) { os_error(f, ENOMEM); break; }
        memcpy(copy, name, len + 1);
        int kind = S_ISREG(st.st_mode) ? 1 : S_ISDIR(st.st_mode) ? 2 : S_ISLNK(st.st_mode) ? 3 : 0;
        f->entries[f->size++] = (Entry){{copy, len}, kind};
    }
    if (closedir(dir) < 0) os_error(f, errno);
    if (!f->error && f->size > 1) qsort(f->entries, (size_t)f->size, sizeof(Entry), compare_names);
    return f;
}

const NaxusString *nx_io_entry_name(const IoFile *f, int64_t index) {
    if (!f->entries || index < 0 || index >= f->size) return NULL;
    return &f->entries[index].name;
}

int64_t nx_io_entry_kind(const IoFile *f, int64_t index) {
    if (!f->entries || index < 0 || index >= f->size) return 0;
    return f->entries[index].kind;
}
