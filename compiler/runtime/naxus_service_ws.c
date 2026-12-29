#include "naxus_application.h"
#include "naxus_web.h"

extern int nx_ws_open(const Text *, int, size_t);
extern int nx_ws_token(const Text *, const Text *);
extern void nx_ws_finish(int);
extern int nx_ws_opcode(void);
extern int64_t nx_ws_next(void);
extern const Text *nx_ws_text(void);
extern int64_t nx_ws_send(const Text *);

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
Word nx_app_ws_send(Context *c, Word value) {
    if (nx_ws_send(text(value))) nx_app_abort(c);
    return 0;
}
Word nx_app_ws_close(Context *c, Word code) {
    (void)c;
    nx_ws_finish(code);
    return 0;
}
