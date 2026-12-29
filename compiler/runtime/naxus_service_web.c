#include "naxus_application.h"
#include "naxus_web.h"

Word nx_app_redirect(Context *c, Word target) {
    if (!nx_web_location(text(target))) nx_app_abort(c);
    return 0;
}

Word nx_app_redirect_query(Context *c, Word path, Word key, Word value) {
    if (!nx_web_location_query(text(path), text(key), text(value))) nx_app_abort(c);
    return 0;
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
extern int nx_sse_open(int, const Text *, const Text *, const Text *);
extern int nx_sse_write_line(const Text *, const Text *, size_t, size_t, int);
extern int nx_sse_write_number(const Text *, int64_t);
extern int nx_ws_open(const Text *, int, size_t);
extern int nx_ws_token(const Text *, const Text *);
extern void nx_ws_finish(int);
extern int nx_ws_opcode(void);
extern int64_t nx_ws_next(void);
extern const Text *nx_ws_text(void);
extern int64_t nx_ws_send(const Text *);

Word nx_app_require(Context *c, Word valid) {
    if (!valid) nx_app_abort(c);
    return 0;
}
Word nx_app_sse(Context *c, Word status, Word reason, Word mime, Word cache) {
    if (nx_sse_open(status, text(reason), text(mime), text(cache))) nx_app_abort(c);
    c->response->frame.state = NX_HTTP_STREAM;
    return 0;
}
Word nx_app_utf8(Context *c, Word value) {
    (void)c;
    return value && naxus_valid_utf8(bytes(value), text(value)->len);
}
Word nx_app_line_end(Context *c, Word value, Word start) {
    if (!value || start > text(value)->len) nx_app_abort(c);
    for (size_t i = start; i < text(value)->len; ++i)
        if (bytes(value)[i] == '\r' || bytes(value)[i] == '\n') return i;
    return text(value)->len;
}
Word nx_app_write_line(Context *c, Word prefix, Word value, Word start, Word end, Word last) {
    if (nx_sse_write_line(text(prefix), text(value), start, end, last)) nx_app_abort(c);
    return 0;
}
Word nx_app_write_number(Context *c, Word prefix, Word number) {
    if (nx_sse_write_number(text(prefix), (int64_t)number)) nx_app_abort(c);
    return 0;
}
Word nx_app_header_token(Context *c, Word value, Word token) {
    (void)c;
    return nx_ws_token(text(value), text(token));
}
Word nx_app_ws_fail(Context *c, Word code) {
    nx_web_fail(code);
    nx_app_abort(c);
}
Word nx_app_ws(Context *c, Word key, Word status, Word limit) {
    if (nx_ws_open(text(key), status, limit)) nx_app_abort(c);
    c->response->frame.state = NX_HTTP_STREAM;
    return 0;
}
Word nx_app_ws_read(Context *c) {
    if (nx_ws_next()) return nx_ws_opcode();
    if (nx_web_cancelled()) nx_app_abort(c);
    return 0;
}
Word nx_app_ws_next(Context *c) {
    // Borrow the current frame only after the package accepted its opcode.
    const Text *frame = nx_ws_text();
    if (!frame || nx_web_cancelled()) nx_app_abort(c);
    return (Word)frame;
}
Word nx_app_ws_send(Context *c, Word value, Word binary) {
    if (binary && text(value) != nx_ws_text()) nx_app_abort(c);
    if (nx_ws_send(text(value))) nx_app_abort(c);
    return 0;
}
Word nx_app_ws_close(Context *c, Word code) {
    (void)c;
    nx_ws_finish(code);
    return 0;
}

// Bounded scalar bridge for a synchronous subject and one stream reader.
typedef struct Queue {
    struct Queue *previous;
    size_t capacity, first, count;
    int closed;
    Word data[];
} Queue;

// A disconnect unwinds the entire request. Detach before releasing any
// borrowed storage. Completion alone must still allow draining pending data.
static void unsubscribe(void *ptr) {
    for (Queue *q = ptr; q; q = q->previous) {
        q->closed = 1;
        q->count = 0;
    }
}
Word nx_app_buffer(Context *c, Word capacity) {
    if (!capacity || capacity > (SIZE_MAX - sizeof(Queue)) / sizeof(Word)) nx_app_abort(c);
    Queue *q = nx_app_alloc(c, sizeof *q + capacity * sizeof(Word));
    q->capacity = capacity;
    q->previous = c->subscriptions;
    c->subscriptions = q;
    c->unsubscribe = unsubscribe;
    return (Word)q;
}
Word nx_app_enqueue(Context *c, Word handle, Word value) {
    Queue *q = (Queue *)handle;
    if (!q || q->closed || nx_web_cancelled()) nx_app_abort(c);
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
    if (!q || !q->closed || nx_web_cancelled()) nx_app_abort(c);
    return q->count != 0;
}
Word nx_app_shift(Context *c, Word handle) {
    Queue *q = (Queue *)handle;
    if (!q || !q->count || nx_web_cancelled()) nx_app_abort(c);
    Word n = q->data[q->first];
    q->first = (q->first + 1) % q->capacity;
    q->count--;
    return n;
}
#endif
