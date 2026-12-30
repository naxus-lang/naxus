// Immutable, process-lifetime byte buffers. The SDK supplies every path,
// digest and lookup key during startup, before any worker can read them.
#include "naxus_file_kind.h"
#include "naxus_http_reply.h"
#include "naxus_sha256.h"
#include "naxus_web.h"
#include <fts.h>
#include <stdlib.h>
#include <zlib.h>

extern NxHttpResponse *nx_web_output(void);
typedef struct Buffer {
    NaxusString name, bytes, compressed;
    struct Buffer *next;
} Buffer;
static Buffer *buffers;
static NaxusString paths;
static const NaxusString empty = {"", 0};
static size_t total;

static void cleanup(void) {
    free((void *)paths.data);
    while (buffers) {
        Buffer *b = buffers;
        buffers = b->next;
        free((void *)b->name.data);
        free((void *)b->bytes.data);
        free((void *)b->compressed.data);
        free(b);
    }
}

// In-memory startup settings can precede (or omit) a file snapshot.
// Register their common owner once, before the listener starts workers.
static int own_buffers(void) {
    static int registered;
    if (!registered && atexit(cleanup)) return 0;
    registered = 1;
    return 1;
}

static int order(const FTSENT **a, const FTSENT **b) {
    return strcmp((*a)->fts_name, (*b)->fts_name);
}

// Post-order, with a trailing slash on directories. Never follow links.
const NaxusString *nx_sys_web_list(const NaxusString *base) {
    char path[PATH_MAX];
    if (nx_web_active() || paths.data || !nx_copy_path(path, base) || !own_buffers()) return &empty;
    char *roots[] = {path, NULL};
    FTS *dir = fts_open(roots, FTS_PHYSICAL | FTS_NOCHDIR, order);
    if (!dir) return &empty;
    char *names = NULL;
    size_t size = 0, cap = 0;
    int ok = 1;
    for (;;) {
        errno = 0;
        FTSENT *e = fts_read(dir);
        if (!e) { if (errno) ok = 0; break; }
        if (e->fts_info == FTS_D) continue;
        if (e->fts_info != FTS_F && e->fts_info != FTS_DP) { ok = 0; break; }
        if (!e->fts_level) continue;
        if (e->fts_level > 67 || e->fts_pathlen <= base->len || strchr(e->fts_name, '\n')) { ok = 0; break; }
        size_t n = e->fts_pathlen - base->len;
        if (size + n + 2 > 4 * 1024 * 1024) { ok = 0; break; }
        if (size + n + 2 > cap) {
            cap = 2 * (size + n + 2);
            char *more = realloc(names, cap);
            if (!more) { ok = 0; break; }
            names = more;
        }
        memcpy(names + size, e->fts_path + base->len, n);
        size += n;
        if (e->fts_info == FTS_DP) names[size++] = '/';
        names[size++] = '\n';
    }
    if (fts_close(dir) || !ok || !size || !naxus_valid_utf8(names, size)) {
        free(names);
        return &empty;
    }
    paths = (NaxusString){names, size};
    return &paths;
}

static Buffer *find(const NaxusString *key) {
    for (Buffer *b = buffers; b; b = b->next)
        if (b->name.len == key->len && !memcmp(b->name.data, key->data, key->len)) return b;
    return NULL;
}

static Buffer *reserve(const NaxusString *key, size_t size) {
    if (nx_web_active() || find(key) || size > 256 * 1024 * 1024 - total || !own_buffers()) return NULL;
    Buffer *b = calloc(1, sizeof *b);
    if (!b) return NULL;
    b->name = (NaxusString){malloc(key->len + 1), key->len};
    b->bytes = (NaxusString){malloc(size + 1), size};
    if (!b->name.data || !b->bytes.data) {
        free((void *)b->name.data);
        free((void *)b->bytes.data);
        free(b);
        return NULL;
    }
    memcpy((char *)b->name.data, key->data, key->len);
    b->next = buffers;
    buffers = b;
    total += size;
    return b;
}

int64_t nx_sys_web_store(const NaxusString *key, const NaxusString *value) {
    Buffer *b = reserve(key, value->len);
    if (!b) return 0;
    memcpy((char *)b->bytes.data, value->data, value->len);
    return 1;
}

static int gzip_bytes(Buffer *b) {
    z_stream s = {0};
    if (deflateInit2(&s, Z_DEFAULT_COMPRESSION, Z_DEFLATED, 15 + 16, 8, Z_DEFAULT_STRATEGY) != Z_OK)
        return 0;
    s.next_in = (Bytef *)b->bytes.data;
    s.avail_in = (uInt)b->bytes.len;
    s.avail_out = (uInt)deflateBound(&s, s.avail_in);
    Bytef *encoded = malloc(s.avail_out);
    s.next_out = encoded;
    int ok = encoded && deflate(&s, Z_FINISH) == Z_STREAM_END;
    if (deflateEnd(&s) != Z_OK || !ok) { free(encoded); return 0; }
    b->compressed = (NaxusString){(char *)encoded, s.total_out};
    return 1;
}

int64_t nx_sys_web_pin(const NaxusString *key, const NaxusString *file,
                       const NaxusString *digest, int64_t compress) {
    char path[PATH_MAX], actual[65];
    if (nx_web_active() || !paths.data || digest->len != 64 || !nx_copy_path(path, file)) return 0;
    int fd = open(path, O_RDONLY | O_NOFOLLOW_ANY | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) return 0;
    struct stat st;
    Buffer *b = NULL;
    if (!fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_nlink == 1 && st.st_size >= 0)
        b = reserve(key, (size_t)st.st_size);
    if (!b) { close(fd); return 0; }
    size_t used = 0;
    while (used < b->bytes.len) {
        ssize_t n = read(fd, (char *)b->bytes.data + used, b->bytes.len - used);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        used += n;
    }
    if (close(fd) || used != b->bytes.len || !nx_sha256_string(&b->bytes, actual) ||
        memcmp(digest->data, actual, 64)) return 0;
    return !compress || gzip_bytes(b);
}

const NaxusString *nx_sys_web_text(const NaxusString *key) {
    Buffer *b = find(key);
    if (!b || !naxus_valid_utf8(b->bytes.data, b->bytes.len)) return &empty;
    return &b->bytes;
}

int64_t nx_sys_web_select(const NaxusString *key, int64_t gzip) {
    Buffer *b = find(key);
    NxHttpResponse *out = nx_web_output();
    if (!b || !out || out->body) return -1;
    NaxusString bytes = gzip ? b->compressed : b->bytes;
    if (!bytes.data) return -1;
    out->frame.storage->body = bytes;
    out->body = &out->frame.storage->body;
    return bytes.len;
}
