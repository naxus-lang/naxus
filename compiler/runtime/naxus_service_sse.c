#include "naxus_application.h"
#include "naxus_web.h"

extern int nx_sse_open(int, const Text *, const Text *, const Text *);
extern int nx_sse_write_line(const Text *, const Text *, size_t, size_t, int);
extern int nx_sse_write_number(const Text *, int64_t);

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
