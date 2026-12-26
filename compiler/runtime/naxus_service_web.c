#include "naxus_application.h"
#include "naxus_web.h"

#include <strings.h>

Word nx_app_set_cookie(Context *c, Word name, Word value, Word http_only) {
    if (!nx_web_set_cookie(text(name), text(value), http_only != 0)) nx_app_abort(c);
    return 0;
}

static Word scoped_cookie(Context *c, Word name, Word value, Word options, int clear) {
    const Word *fields = (const Word *)options;
    if (!fields || !nx_web_cookie(text(name), text(value), text(fields[0]), text(fields[1]),
                                  (int64_t)fields[2], fields[3] != 0, fields[4] != 0, clear))
        nx_app_abort(c);
    return 0;
}

Word nx_app_set_scoped_cookie(Context *c, Word name, Word value, Word options) {
    return scoped_cookie(c, name, value, options, 0);
}

Word nx_app_clear_cookie(Context *c, Word name, Word options) {
    return scoped_cookie(c, name, 0, options, 1);
}

Word nx_app_empty_response(Context *c) {
    if (!nx_web_empty()) nx_app_abort(c);
    c->response->status = 200;
    return (Word)c->response;
}

Word nx_app_redirect(Context *c, Word target) {
    if (!nx_web_location(text(target))) nx_app_abort(c);
    c->response->status = 302;
    return (Word)c->response;
}

Word nx_app_redirect_query(Context *c, Word path, Word key, Word value) {
    if (!nx_web_location_query(text(path), text(key), text(value))) nx_app_abort(c);
    c->response->status = 302;
    return (Word)c->response;
}

Word nx_app_cookie(Context *c, Word name) {
    const Text *header = nx_web_header("cookie");
    if (!header || !name || !text(name)->len) return nx_app_string(c, "");
    const char *p = header->data, *end = p + header->len;
    const char *value = NULL;
    size_t len = 0;
    while (p < end) {
        while (p < end && (*p == ' ' || *p == '\t')) ++p;
        const char *next = memchr(p, ';', end - p);
        const char *stop = next ? next : end;
        const char *eq = memchr(p, '=', stop - p);
        if (eq && (size_t)(eq - p) == text(name)->len && !memcmp(p, bytes(name), eq - p)) {
            if (value) return nx_app_string(c, "");
            value = eq + 1;
            len = stop - value;
        }
        p = next ? next + 1 : end;
    }
    if (!value) return nx_app_string(c, "");
    Text view = {value, len};
    return (Word)nx_app_keep(c, naxus_string_dup(&view), naxus_string_free);
}

Word nx_app_byte_length(Context *c, Word value) {
    if (!value) nx_app_abort(c);
    return text(value)->len;
}

Word nx_app_is_json(Context *c, Word request) {
    if ((const Request *)request != c->request || !request) return 0;
    Text key = {"content-type", 12};
    const Text *type = naxus_map_get_string(c->request->headers, &key);
    if (!type || type->len < 16 || strncasecmp(type->data, "application/json", 16)) return 0;
    const char *p = type->data + 16, *end = type->data + type->len;
    while (p < end && (*p == ' ' || *p == '\t')) ++p;
    if (p == end) return 1;
    if (*p++ != ';') return 0;
    while (p < end && (*p == ' ' || *p == '\t')) ++p;
    return (end - p == 13 && !strncasecmp(p, "charset=utf-8", 13)) ||
           (end - p == 15 && !strncasecmp(p, "charset=\"utf-8\"", 15));
}

Word nx_app_cancel(Context *c) {
    if (nx_web_cancelled()) nx_app_abort(c);
    return 0;
}
Word nx_app_wait(Context *c, Word ms) {
    int64_t now = nx_web_now();
    if (ms > (Word)(INT64_MAX - now) || nx_web_wait(-1, 0, now + ms))
        nx_app_abort(c);
    return 0;
}
#ifdef NX_WS_BINARY
extern int64_t nx_sse_start(void);
extern int64_t nx_sse_emit(const Text *);
extern int64_t nx_sse_event(const Text *, const Text *, const Text *, int64_t);
extern int64_t nx_ws_start(void);
extern void nx_ws_close(void);
extern int64_t nx_ws_next(void), nx_ws_next_binary(void);
extern const Text *nx_ws_text(void);
extern int64_t nx_ws_send(const Text *);

Word nx_app_sse(Context *c) {
    if (nx_sse_start()) nx_app_abort(c);
    return 0;
}
Word nx_app_emit(Context *c, Word s) {
    if (nx_sse_emit(text(s))) nx_app_abort(c);
    return 0;
}
Word nx_app_event(Context *c, Word id, Word event, Word message, Word retry) {
    if (nx_sse_event(text(id), text(event), text(message), retry)) nx_app_abort(c);
    return 0;
}
Word nx_app_ws(Context *c) {
    if (nx_ws_start()) nx_app_abort(c);
    return 0;
}
Word nx_app_ws_next(Context *c, Word binary) {
    (void)c;
    // The service IR borrows the current message until the next iteration.
    // Socket.view covers both opcodes. Keep memory bounded on long connections.
    if (!(binary ? nx_ws_next_binary() : nx_ws_next())) return 0;
    return (Word)nx_ws_text();
}
Word nx_app_ws_send(Context *c, Word value, Word binary) {
    // Only the current binary frame has this borrowed representation.
    if (binary && text(value) != nx_ws_text()) nx_app_abort(c);
    if (nx_ws_send(text(value))) nx_app_abort(c);
    return 0;
}
Word nx_app_ws_close(Context *c) { (void)c; nx_ws_close(); return 0; }

// Bounded scalar bridge for a synchronous subject and one stream reader.
typedef struct { size_t capacity, first, count; int closed; Word data[]; } Queue;
Word nx_app_buffer(Context *c, Word capacity) {
    if (!capacity || capacity > (SIZE_MAX - sizeof(Queue)) / sizeof(Word)) nx_app_abort(c);
    Queue *q = nx_app_alloc(c, sizeof *q + capacity * sizeof(Word));
    q->capacity = capacity;
    return (Word)q;
}
Word nx_app_enqueue(Context *c, Word handle, Word value) {
    Queue *q = (Queue *)handle;
    if (q->closed) nx_app_abort(c);
    if (q->count == q->capacity) {
        q->first = (q->first + 1) % q->capacity;
        q->count--;
    }
    q->data[(q->first + q->count++) % q->capacity] = value;
    return 0;
}
Word nx_app_complete(Context *c, Word handle) {
    (void)c;
    ((Queue *)handle)->closed = 1;
    return 0;
}
Word nx_app_pending(Context *c, Word handle) {
    Queue *q = (Queue *)handle;
    if (!q->closed) nx_app_abort(c);
    return q->count != 0;
}
Word nx_app_shift(Context *c, Word handle) {
    Queue *q = (Queue *)handle;
    if (!q->count) nx_app_abort(c);
    Word n = q->data[q->first];
    q->first = (q->first + 1) % q->capacity;
    q->count--;
    return n;
}
#endif
