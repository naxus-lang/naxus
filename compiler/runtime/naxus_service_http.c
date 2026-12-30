#include "naxus_application.h"
#include "naxus_http_fields.h"
#include "naxus_integer.h"
#include <strings.h>
#ifdef NX_WEB
#include "naxus_web.h"
#endif
extern Word nx_app_equal(Context *, Word, Word);
extern Word nx_app_lookup(Context *, Word, Word);

const Response *nx_app_dispatch(void *unused, Response *out, const Request *req) {
    (void)unused;
    // Unwind and release the failed request before running the package's
    // failure handler. A second failure cannot re-enter application code.
    if (nx_app_invoke(req, out) && out->frame.state != NX_HTTP_STREAM && nx_app_invoke(NULL, out)) {
        // Close on persistent allocation failure. Never fabricate a miss.
        out->frame.state = NX_HTTP_FAILED;
        return NULL;
    }
    return out;
}

Word nx_app_request(Context *c) { return (Word)c->request; }
Word nx_app_handling_failure(Context *c) { return c->request == NULL; }
Word nx_app_byte_length(Context *c, Word value) {
    if (!value) nx_app_abort(c);
    return text(value)->len;
}

Word nx_app_empty_response(Context *c, Word row) {
    if (c->bare || c->redirect) nx_app_abort(c);
    return c->bare = row;
}
Word nx_app_redirect_response(Context *c, Word row) {
    if (c->bare || c->redirect) nx_app_abort(c);
    return c->redirect = row;
}
Word nx_app_is_empty(Context *c, Word row) {
    if (c->bare && c->bare != row) nx_app_abort(c);
    return c->bare != 0;
}
Word nx_app_is_redirect(Context *c, Word row) {
    if (c->redirect && c->redirect != row) nx_app_abort(c);
    return c->redirect != 0;
}

static int field_bytes(const Text *t, size_t limit) {
    return t && t->len <= limit && !memchr(t->data, 0, t->len) &&
           !memchr(t->data, '\r', t->len) && !memchr(t->data, '\n', t->len);
}

// Only request buffers survive the handler. Copy their descriptors into
// listener storage; all other bodies must be owned through the last write.
Word nx_app_reply(Context *c, Word wire) {
    const Word *v = (const Word *)wire;
    Response *out = c->response;
    if (!v || !out) nx_app_abort(c);
    double status = number(v[0]);
    const Text *reason = text(v[1]), *type = text(v[2]), *body = text(v[3]);
    if (!(status >= 100 && status < 600) || !body || body->len != v[4] ||
        !field_bytes(reason, sizeof out->frame.reason - 1) || !field_bytes(type, 1024))
        nx_app_abort(c);
    NxHttpStorage *store = out->frame.storage;
    const Request *req = c->request;
    Text *data = NULL;
    if (body->len && !(store && store->head)) {
        if (store && body == &store->body) {
            data = &store->body;
        } else if (store && req && (body == req->body || body == req->query || body == req->path || body == req->method)) {
            store->body = *body;
            data = &store->body;
        } else {
            data = naxus_string_dup(body);
            if (!data) nx_app_abort(c);
        }
    }
    Text *mime = NULL;
    if (type->len && store && type->len <= sizeof store->media) {
        memcpy(store->media, type->data, type->len);
        store->type = (Text){store->media, type->len};
        mime = &store->type;
    } else if (type->len) {
        mime = naxus_string_dup(type);
        if (!mime) {
            if (!store || data != &store->body) naxus_string_free(data);
            nx_app_abort(c);
        }
    }
    out->status = status;
    out->body = data;
    out->type = mime;
    memcpy(out->frame.reason, reason->data, reason->len);
    out->frame.reason[reason->len] = 0;
    out->frame.length = v[4];
    out->frame.has_length = v[5] != 0;
    out->frame.send_fields = v[6] != 0;
    out->frame.state = NX_HTTP_PREPARED;
    return (Word)out;
}

// Keep order and duplicates. Decode only after splitting the raw query.
typedef struct { Text key, value; } QueryPair;
typedef struct { size_t count, capacity; char *cursor, *limit; int valid; QueryPair pairs[]; } Query;

static int digit_value(char c) {
    if (nx_digit(c)) return c - '0';
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}

static int decode_part(Text *out, const char *s, size_t n, char **cursor, int form) {
    char *start = *cursor;
    for (size_t i = 0; i < n; ++i) {
        char c = s[i];
        if (c == '%') {
            if (n - i < 3) return 0;
            int a = digit_value(s[++i]), b = digit_value(s[++i]);
            if (a < 0 || b < 0) return 0;
            c = (char)(16 * a + b);
        } else if (form && c == '+') c = ' ';
        *(*cursor)++ = c;
    }
    *out = (Text){start, (size_t)(*cursor - start)};
    *(*cursor)++ = 0;
    return naxus_valid_utf8(start, out->len);
}

// Byte ranges used by the package never own or terminate the input.
static Text range(Context *c, Word input, Word start, Word end) {
    if (!input || start > end || end > text(input)->len) nx_app_abort(c);
    return (Text){bytes(input) + start, end - start};
}
Word nx_app_last(Context *c, Word input, Word byte) {
    if (!input) nx_app_abort(c);
    for (size_t i = text(input)->len; i; --i)
        if ((unsigned char)bytes(input)[i - 1] == byte) return i - 1;
    return (Word)-1;
}
// The listener supplies a NUL-terminated path. Retain the existing signed
// conversion (including a leading sign); routing decides which values match.
Word nx_app_parameter_int(Context *c, Word input, Word start) {
    if (!input || start >= text(input)->len) nx_app_abort(c);
    const char *p = bytes(input) + start;
    char *end;
    long long value = strtoll(p, &end, 10);
    if (end == p || end != bytes(input) + text(input)->len) return (Word)-1;
    if (nx_int32_status(value) != NX_EXACT) return (Word)-1;
    return (Word)value;
}
Word nx_app_parameter_text(Context *c, Word input, Word start, Word end) {
    Text v = range(c, input, start, end);
    if (end != text(input)->len)
        return (Word)nx_app_keep(c, naxus_string_dup(&v), naxus_string_free);
    // Only the selected scalar handler asks for this suffix. Its address
    // stays valid as long as the listener owns the original path.
    NxHttpStorage *store = c->response->frame.storage;
    if (store && c->request && text(input) == c->request->path) {
        store->body = v;
        return (Word)&store->body;
    }
    Text *view = nx_app_alloc(c, sizeof *view);
    *view = v;
    return (Word)view;
}
Word nx_app_byte(Context *c, Word input, Word index) {
    if (!input) nx_app_abort(c);
    return index < text(input)->len ? (unsigned char)bytes(input)[index] : (Word)-1;
}
Word nx_app_find(Context *c, Word input, Word start, Word end, Word byte) {
    Text v = range(c, input, start, end);
    const char *p = memchr(v.data, byte, v.len);
    return p ? start + (p - v.data) : end;
}
Word nx_app_range_equal(Context *c, Word a, Word start, Word end, Word b, Word from, Word to) {
    Text x = range(c, a, start, end), y = range(c, b, from, to);
    return nx_app_equal(c, (Word)&x, (Word)&y);
}

Word nx_app_skip_space(Context *c, Word input, Word index) {
    if (!input || index > text(input)->len) nx_app_abort(c);
    while (index < text(input)->len && (bytes(input)[index] == ' ' || bytes(input)[index] == '\t'))
        ++index;
    return index;
}
Word nx_app_ascii_equal(Context *c, Word input, Word index, Word token) {
    if (!input || !token) nx_app_abort(c);
    size_t n = text(token)->len;
    return index <= text(input)->len && n <= text(input)->len - index &&
           !strncasecmp(bytes(input) + index, bytes(token), n);
}
Word nx_app_cookie(Context *c, Word input, Word start, Word end) {
    Text v = range(c, input, start, end);
    return (Word)nx_app_keep(c, naxus_string_dup(&v), naxus_string_free);
}
Word nx_app_encrypted(Context *c) {
    (void)c;
#ifdef NX_WEB
    return nx_web_encrypted();
#else
    return 0;
#endif
}
Word nx_app_set_cookie(Context *c, Word name, Word value, Word path, Word domain, Word seconds,
                       Word http_only, Word secure, Word same_site, Word expires) {
#ifdef NX_WEB
    int ok = nx_web_cookie(text(name), text(value), text(path), text(domain), (int64_t)seconds,
                           http_only, secure, text(same_site), text(expires));
#else
    Response *out = c->response;
    int ok = out && nx_http_cookie_field(&out->frame.fields, &out->frame.field_bytes,
                                         text(name), text(value), text(path), text(domain),
                                         (int64_t)seconds, http_only, secure, text(same_site), text(expires));
#endif
    if (!ok) nx_app_abort(c);
    return 0;
}

typedef struct Capture {
    Text name, value;
    const struct Capture *next;
    char storage[];
} Capture;
Word nx_app_path_begin(Context *c) {
    c->path_params = c->captures = NULL;
    return 0;
}
Word nx_app_capture(Context *c, Word pattern, Word start, Word end, Word path, Word from, Word to) {
    static const Text invalid = {"", 0};
    Text key = range(c, pattern, start, end), value = range(c, path, from, to);
    for (const Capture *p = c->captures; p; p = p->next)
        if (nx_app_equal(c, (Word)&p->name, (Word)&key)) return (Word)&invalid;
    if (value.len >= SIZE_MAX - sizeof(Capture)) nx_app_abort(c);
    Capture *param = nx_app_alloc(c, sizeof *param + value.len + 1);
    char *cursor = param->storage;
    if (!decode_part(&param->value, value.data, value.len, &cursor, 0)) return (Word)&invalid;
    param->name = key;
    param->next = c->captures;
    c->captures = param;
    return (Word)&param->value;
}
Word nx_app_path_commit(Context *c) {
    c->path_params = c->captures;
    c->captures = NULL;
    return 0;
}
Word nx_app_path_param(Context *c, Word key) {
    static const Text empty = {"", 0};
    for (const Capture *p = c->path_params; p; p = p->next)
        if (nx_app_equal(c, (Word)&p->name, key)) return (Word)&p->value;
    return (Word)&empty;
}

extern void *naxus_map_new(void);
extern double naxus_map_set_string(void *, const Text *, const Text *);

// One builder at a time. Finished values stay in the request's ownership
// list and can be read even after another query has been materialized.
Word nx_app_pairs_begin(Context *c, Word raw, Word ordered, Word separator) {
    if (!raw) nx_app_abort(c);
    if (!ordered) {
        c->pairs = nx_app_keep(c, naxus_map_new(), naxus_map_free);
        c->ordered = 0;
        return 0;
    }
    size_t n = text(raw)->len, capacity = 1;
    if (n > (SIZE_MAX - sizeof(Query)) / (sizeof(QueryPair) + 3) - 1) nx_app_abort(c);
    for (size_t i = 0; i < n; ++i) if ((unsigned char)bytes(raw)[i] == separator) ++capacity;
    size_t extra = n + capacity + 1;
    Query *q = nx_app_alloc(c, sizeof *q + capacity * sizeof(QueryPair) + extra);
    q->cursor = (char *)(q->pairs + capacity);
    q->limit = q->cursor + extra;
    q->capacity = capacity;
    q->valid = 1;
    c->pairs = q;
    c->ordered = 1;
    return 0;
}
Word nx_app_pair(Context *c, Word raw, Word start, Word key, Word value, Word end, Word form) {
    Text k = range(c, raw, start, key), v = range(c, raw, value, end);
    if (!c->pairs || key > value) nx_app_abort(c);
    if (!c->ordered) {
        if (naxus_map_set_string(c->pairs, &k, &v) != 0) nx_app_abort(c);
        return 1;
    }
    Query *q = c->pairs;
    if (q->count >= q->capacity || (size_t)(q->limit - q->cursor) < k.len + v.len + 2) nx_app_abort(c);
    QueryPair *p = q->pairs + q->count;
    if (!decode_part(&p->key, k.data, k.len, &q->cursor, form) ||
        !decode_part(&p->value, v.data, v.len, &q->cursor, form)) {
        q->valid = 0;
        q->count = 0;
        return 0;
    }
    ++q->count;
    return 1;
}
static Word finish_pairs(Context *c, int ordered) {
    if (!c->pairs || ordered != c->ordered) nx_app_abort(c);
    Word result = (Word)c->pairs;
    c->pairs = NULL;
    return result;
}
Word nx_app_query(Context *c) { return finish_pairs(c, 0); }
Word nx_app_query_values(Context *c) { return finish_pairs(c, 1); }

Word nx_app_query_valid(Context *c, Word query) {
    (void)c;
    return ((Query *)query)->valid;
}
Word nx_app_query_count(Context *c, Word query, Word key) {
    Query *q = (Query *)query;
    Word count = 0;
    for (size_t i = 0; i < q->count; ++i)
        count += nx_app_equal(c, (Word)&q->pairs[i].key, key);
    return count;
}
Word nx_app_query_at(Context *c, Word query, Word key, Word position) {
    Query *q = (Query *)query;
    static const Text empty = {"", 0};
    for (size_t i = 0; i < q->count; ++i)
        if (nx_app_equal(c, (Word)&q->pairs[i].key, key) && !position--)
            return (Word)&q->pairs[i].value;
    return (Word)&empty;
}
Word nx_app_query_first(Context *c, Word query, Word key) {
    return nx_app_query_at(c, query, key, 0);
}
Word nx_app_query_nul(Context *c, Word query, Word key) {
    const Text *t = text(nx_app_query_first(c, query, key));
    return memchr(t->data, 0, t->len) != NULL;
}

// ECMAScript whitespace in a UTF-8 query value.
static size_t query_space(const unsigned char *s, size_t n) {
    if (*s == ' ' || (*s >= 9 && *s <= 13)) return 1;
    if (n >= 2 && *s == 0xc2 && s[1] == 0xa0) return 2;
    if (n < 3) return 0;
    if (*s == 0xe2 && s[1] == 0x80 && ((s[2] >= 0x80 && s[2] <= 0x8a) ||
        s[2] == 0xa8 || s[2] == 0xa9 || s[2] == 0xaf)) return 3;
    if (!memcmp(s, "\xe1\x9a\x80", 3) || !memcmp(s, "\xe2\x81\x9f", 3) ||
        !memcmp(s, "\xe3\x80\x80", 3) || !memcmp(s, "\xef\xbb\xbf", 3)) return 3;
    return 0;
}

static NxIntegerStatus query_number(const Text *t, int64_t *out) {
    size_t begin = t->len, end = 0;
    for (size_t i = 0; i < t->len;) {
        size_t size = query_space((const unsigned char *)t->data + i, t->len - i);
        if (size) i += size;
        else { if (begin == t->len) begin = i; end = ++i; }
    }
    if (!end) { *out = 0; return NX_EXACT; }
    const char *s = t->data + begin;
    size_t n = end - begin;
    int base = 0;
    if (n > 2 && s[0] == '0') {
        if (s[1] == 'x' || s[1] == 'X') base = 16;
        if (s[1] == 'o' || s[1] == 'O') base = 8;
        if (s[1] == 'b' || s[1] == 'B') base = 2;
    }
    if (n == 8 && !memcmp(s, "Infinity", 8)) return NX_HUGE;
    if (n == 9 && !memcmp(s + 1, "Infinity", 8)) {
        if (*s == '-') return NX_NEG_FRACTION;
        if (*s == '+') return NX_HUGE;
    }
    if (!base) return nx_decimal(s, n, out);
    int64_t value = 0;
    int high = 0;
    for (size_t i = 2; i < n; ++i) {
        int digit = digit_value(s[i]);
        if (digit < 0 || digit >= base) return NX_INVALID;
        if (value > (INT64_MAX - digit) / base) high = 1;
        if (!high) value = value * base + digit;
    }
    if (high) return NX_HIGH;
    *out = value;
    return NX_EXACT;
}
static NxIntegerStatus query_integer(const Text *t, int64_t *out) {
    int64_t value;
    NxIntegerStatus status = query_number(t, &value);
    if (status != NX_EXACT) return status;
    status = nx_int32_status(value);
    if (status == NX_EXACT) *out = value;
    return status;
}
Word nx_app_query_int(Context *c, Word query, Word key) {
    int64_t value = 0;
    query_integer(text(nx_app_query_first(c, query, key)), &value);
    return (Word)value;
}
Word nx_app_query_status(Context *c, Word query, Word key) {
    int64_t value;
    NxIntegerStatus status = query_integer(text(nx_app_query_first(c, query, key)), &value);
    static const char *const names[] = {"integer", "invalid", "fraction", "negativeFraction",
                                        "overflow", "underflow", "infinite", "subunit"};
    return nx_app_string(c, names[status]);
}
