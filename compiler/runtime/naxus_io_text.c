#include "naxus_io_internal.h"

// Only nonnegative descriptors own OS files. Memory results own their
// bytes in the same allocation as the handle, just like a file path.
enum { MEMORY_TEXT = -2, MEMORY_BYTES = -3 };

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

static void convert(IoFile *f, NxTranscode *codec, int encode, const char *data, size_t len, Buffer *out) {
    out->len = 0;
    if (!codec) { fail(f, ENCODING, 0); return; }
    if (!len) return;
    if (len > INT64_MAX / 4) { os_error(f, EOVERFLOW); return; }
    if (!reserve(f, out, len * 4)) return;
    int64_t written = codec(encode, data, (int64_t)len, out->data, (int64_t)len * 4);
    if (written < 0) fail(f, ENCODING, (int)(-1 - written));
    else if ((size_t)written > len * 4) fail(f, ENCODING, 0);
    else out->len = (size_t)written;
}

IoFile *nx_io_open_selected(const NaxusString *path, int64_t encoding, NxTranscode *codec) {
    IoFile *f = nx_io_open_read(path);
    if (!f->error) {
        if (encoding < UTF8 || encoding > CP932 || (encoding != UTF8 && !codec)) fail(f, ENCODING, 0);
        else if (!(f->text = calloc(1, sizeof(TextInput)))) os_error(f, ENOMEM);
        else {
            f->text->first = 1;
            f->text->encoding = (int)encoding;
            f->text->codec = codec;
        }
    }
    return f;
}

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
        size_t found = line ? nx_text_line(t->encoding, b->data, b->len, src, n) : 0;
        if (found) n = found;
        if (!reserve(f, b, n)) return 0;
        memcpy(b->data + b->len, src, n);
        b->len += n;
        t->start += n;
        if (found) return 1;
    }
}

const NaxusString *nx_io_text(IoFile *f, uint8_t line) {
    if (f->fd == MEMORY_TEXT) return &f->view;
    f->view = (NaxusString){"", 0};
    if (!ready(f)) return &f->view;
    TextInput *t = f->text;
    if (!t) { fail(f, OTHER, 0); return &f->view; }
    int newline = record(f, line);
    const char *data = t->raw.data;
    size_t n = t->raw.len;
    if (t->first) {
        t->first = 0;
        int skip = nx_text_skip_bom(t->encoding, data, n);
        if (skip < 0) fail(f, ENCODING, 0);
        else if (skip) { data += skip; n -= (size_t)skip; }
    }
    f->size = n != 0;
    if (!n || f->error) return &f->view;
    if (t->encoding != UTF8) {
        convert(f, t->codec, 0, data, n, &t->decoded);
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

IoFile *nx_io_write_selected(const NaxusString *path, const NaxusString *text,
                         int64_t encoding, uint8_t replace, NxTranscode *codec) {
    IoFile *f = operation(path);
    Buffer encoded = {0};
    const char *data = text->data;
    size_t n = text->len;
    if (encoding < UTF8 || encoding > CP932 || !naxus_valid_utf8(data, n))
        fail(f, ENCODING, 0);
    if (!f->error && encoding != UTF8) {
        convert(f, codec, 1, data, n, &encoded);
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

// The bootstrap ABI and the service adapter only need UTF-8. The legacy
// Rust emitter has no checked codec operands and selects its own adapter.
static NxTranscode *legacy_codec(int64_t encoding) {
#ifdef NX_LEGACY_CODECS
    if (encoding == UTF16LE) return nx_codec_utf16le;
    if (encoding == UTF16BE) return nx_codec_utf16be;
    if (encoding == CP932) return nx_codec_cp932;
#else
    (void)encoding;
#endif
    return NULL;
}

IoFile *nx_io_open_text(const NaxusString *path, int64_t encoding) {
    return nx_io_open_selected(path, encoding, legacy_codec(encoding));
}

IoFile *nx_io_write_text(const NaxusString *path, const NaxusString *text,
                         int64_t encoding, uint8_t replace) {
    return nx_io_write_selected(path, text, encoding, replace, legacy_codec(encoding));
}

// Conversion on an owned byte buffer shares the text ABI, with no path or
// descriptor. The same handle cleanup runs on success and on an IoError.
static IoFile *memory_text(const char *data, size_t n, int64_t encoding,
                           NxTranscode *codec, int encode) {
    size_t factor = encoding == UTF8 ? 1 : 4;
    if (n > (SIZE_MAX - sizeof(IoFile)) / factor) return NULL;
    size_t capacity = n * factor;
    IoFile *f = calloc(1, sizeof(*f) + capacity);
    if (!f) return NULL;
    f->fd = encode ? MEMORY_BYTES : MEMORY_TEXT;
    f->path = f->view = (NaxusString){"", 0};
    if (encoding < UTF8 || encoding > CP932) fail(f, ENCODING, 0);
    if (!encode && !f->error) {
        int skip = nx_text_skip_bom((int)encoding, data, n);
        if (skip < 0) fail(f, ENCODING, 0);
        else if (skip) { data += skip; n -= (size_t)skip; }
    }
    if ((encode || encoding == UTF8) && !naxus_valid_utf8(data, n)) fail(f, ENCODING, 0);
    if (f->error) return f;
    Buffer result = {(char *)(f + 1), 0, capacity};
    if (encoding == UTF8) {
        if (n) memcpy(result.data, data, n);
        result.len = n;
    } else {
        convert(f, codec, encode, data, n, &result);
        if (!encode && !f->error && !naxus_valid_utf8(result.data, result.len)) fail(f, ENCODING, 0);
    }
    if (!f->error) f->view = (NaxusString){result.data, result.len};
    return f;
}

void nx_io_encoded(void *out, int64_t len, IoFile *f) {
    if (f->fd != MEMORY_BYTES || len < 0) { fail(f, OTHER, 0); return; }
    size_t n = f->view.len < (size_t)len ? f->view.len : (size_t)len;
    memcpy(out, f->view.data, n);
    f->view.data += n;
    f->view.len -= n;
    f->size = (int64_t)n;
}

IoFile *nx_io_decode_selected(const char *bytes, int64_t n, int64_t encoding, NxTranscode *codec) {
    return memory_text(bytes, (size_t)n, encoding, codec, 0);
}

IoFile *nx_io_encode_selected(const NaxusString *text, int64_t encoding, NxTranscode *codec) {
    return memory_text(text->data, text->len, encoding, codec, 1);
}

IoFile *nx_io_decode(const char *bytes, int64_t n, int64_t encoding) {
    return nx_io_decode_selected(bytes, n, encoding, legacy_codec(encoding));
}

IoFile *nx_io_encode(const NaxusString *text, int64_t encoding) {
    return nx_io_encode_selected(text, encoding, legacy_codec(encoding));
}
