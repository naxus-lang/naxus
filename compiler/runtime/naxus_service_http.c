#include "naxus_application.h"
extern double naxus_http_route_param_match(const Text *, const Text *);
extern double naxus_http_route_param_match_int(const Text *, const Text *);
extern Text *naxus_http_route_param_string(const Text *, const Text *);
extern int64_t naxus_http_route_param_int(const Text *, const Text *);
extern void *naxus_http_parse_query(const Text *);
extern Word nx_app_equal(Context *, Word, Word);
extern Word nx_app_lookup(Context *, Word, Word);

const Response *nx_app_dispatch(void *unused, Response *out, const Request *req) {
    (void)unused;
    // Unwind and release the failed request before running the package's
    // failure handler. A second failure cannot re-enter application code.
    if (nx_app_invoke(req, out) && nx_app_invoke(NULL, out)) {
        // Close on persistent allocation failure. Never fabricate a miss.
        out->frame.state = NX_HTTP_FAILED;
        return NULL;
    }
    return out;
}
static int named_match(Context *, const Text *, const Text *);

Word nx_app_match(Context *c, Word method, Word path, Word binding) {
    c->path_params = NULL;
    if (!nx_app_equal(c, method, (Word)c->request->method)) return 0;
    if (binding == 3) return named_match(c, text(path), c->request->path);
    if (binding == 1) return naxus_http_route_param_match_int(text(path), c->request->path);
    if (binding == 2) return naxus_http_route_param_match(text(path), c->request->path);
    return nx_app_equal(c, path, (Word)c->request->path);
}
Word nx_app_parameter(Context *c, Word path, Word binding) {
    if (binding == 1) return naxus_http_route_param_int(text(path), c->request->path);
    return (Word)nx_app_keep(c, naxus_http_route_param_string(text(path), c->request->path),
                             naxus_string_free);
}
Word nx_app_request(Context *c) { return (Word)c->request; }
Word nx_app_query(Context *c, Word raw) {
    return (Word)nx_app_keep(c, naxus_http_parse_query(text(raw)), naxus_map_free);
}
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

// HttpWire is borrowed until the request ends. Publish a complete response
// only after both copies succeed, including when a handler returned a view.
Word nx_app_reply(Context *c, Word wire) {
    const Word *v = (const Word *)wire;
    Response *out = c->response;
    if (!v || !out) nx_app_abort(c);
    double status = number(v[0]);
    const Text *reason = text(v[1]), *type = text(v[2]), *body = text(v[3]);
    if (!(status >= 100 && status < 600) || !body || body->len != v[4] ||
        !field_bytes(reason, sizeof out->frame.reason - 1) || !field_bytes(type, 1024))
        nx_app_abort(c);
    Text *data = body->len ? naxus_string_dup(body) : NULL;
    if (body->len && !data) nx_app_abort(c);
    Text *mime = type->len ? naxus_string_dup(type) : NULL;
    if (type->len && !mime) {
        naxus_string_free(data);
        nx_app_abort(c);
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
#include "naxus_integer.h"
typedef struct { Text key, value; } QueryPair;
typedef struct { size_t count; int valid; QueryPair pairs[]; } Query;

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

// Match encoded boundaries first. In particular %2F is data and '+' is
// literal. Publish captures only once the entire path has matched.
typedef struct Capture {
    Text name, value;
    const struct Capture *next;
} Capture;

static int named_match(Context *c, const Text *pattern, const Text *path) {
    const Capture *head = NULL;
    size_t i = 0, j = 0;
    while (i < pattern->len && j < path->len) {
        if (pattern->data[i++] != '/' || path->data[j++] != '/') return 0;
        size_t a = i, b = j;
        while (i < pattern->len && pattern->data[i] != '/') ++i;
        while (j < path->len && path->data[j] != '/') ++j;
        if (a == i || b == j) return 0;
        if (pattern->data[a] != ':') {
            if (i-a != j-b || memcmp(pattern->data+a, path->data+b, i-a)) return 0;
            continue;
        }
        if (i == a+1) return 0;
        Capture *param = nx_app_alloc(c, sizeof *param);
        param->name = (Text){pattern->data+a+1, i-a-1};
        for (const Capture *p = head; p; p = p->next)
            if (nx_app_equal(c, (Word)&p->name, (Word)&param->name)) return 0;
        char *cursor = nx_app_alloc(c, j-b+1);
        Text *v = &param->value;
        if (!decode_part(v, path->data+b, j-b, &cursor, 0) ||
            memchr(v->data, 0, v->len) || !strcmp(v->data, ".") || !strcmp(v->data, "..")) return 0;
        param->next = head;
        head = param;
    }
    if (i != pattern->len || j != path->len) return 0;
    c->path_params = head;
    return 1;
}

Word nx_app_path_param(Context *c, Word key) {
    static const Text empty = {"", 0};
    for (const Capture *p = c->path_params; p; p = p->next)
        if (nx_app_equal(c, (Word)&p->name, key)) return (Word)&p->value;
    return (Word)&empty;
}

Word nx_app_query_values(Context *c, Word raw) {
    size_t n = raw ? text(raw)->len : 0, capacity = 1;
    const char *s = raw ? bytes(raw) : "";
    if (n > (SIZE_MAX - sizeof(Query)) / sizeof(QueryPair) - 1) nx_app_abort(c);
    for (size_t i = 0; i < n; ++i) if (s[i] == '&') ++capacity;
    Query *q = nx_app_alloc(c, sizeof(Query) + capacity * sizeof(QueryPair));
    char *cursor = nx_app_alloc(c, n + capacity + 1);
    for (size_t i = 0; i < n;) {
        size_t end = i, eq = i;
        while (end < n && s[end] != '&') ++end;
        while (eq < end && s[eq] != '=') ++eq;
        if (end > i) {
            QueryPair *p = q->pairs + q->count;
            size_t value = eq < end ? eq + 1 : end;
            if (!decode_part(&p->key, s + i, eq - i, &cursor, 1) ||
                !decode_part(&p->value, s + value, end - value, &cursor, 1)) {
                q->count = 0;
                return (Word)q;
            }
            ++q->count;
        }
        i = end + 1;
    }
    q->valid = 1;
    return (Word)q;
}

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

static NxIntegerStatus query_integer(const Text *t, int64_t *out) {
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
