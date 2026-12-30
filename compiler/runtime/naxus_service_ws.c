#include "naxus_application.h"
#include "naxus_web.h"

extern int nx_ws_token(const Text *, const Text *);
extern void nx_ws_finish(int);
extern int nx_ws_header(void);
extern int nx_ws_final(void);
extern int nx_ws_payload(int, int);
extern int nx_ws_code(void);
extern int nx_ws_utf8(int);
extern int nx_ws_echo(int, int);
extern const Text *nx_ws_text(void);
extern int64_t nx_ws_send(const Text *);

Word nx_app_header_token(Context *c, Word value, Word token) {
    (void)c;
    return nx_ws_token(text(value), text(token));
}
Word nx_app_ws_fail(Context *c, Word code, Word fields) {
    c->response->frame.rejection_fields = fields != 0;
    nx_web_fail(code);
    nx_app_abort(c);
}
Word nx_app_ws(Context *c, Word key, Word status, Word limit, Word text_opcode, Word suffix,
               Word reason, Word protocol, Word mode) {
    if (nx_ws_open(text(key), status, limit, text_opcode, text(suffix), text(reason), text(protocol), text(mode)))
        nx_app_abort(c);
    c->response->frame.state = NX_HTTP_STREAM;
    return 0;
}
Word nx_app_ws_read(Context *c) {
    int op = nx_ws_header();
    if (op < 0 && nx_web_cancelled()) nx_app_abort(c);
    return (Word)op;
}
Word nx_app_ws_final(Context *c) { (void)c; return nx_ws_final(); }
Word nx_app_ws_code(Context *c) { (void)c; return (Word)nx_ws_code(); }
Word nx_app_ws_utf8(Context *c, Word control) { (void)c; return nx_ws_utf8(control); }
Word nx_app_ws_payload(Context *c, Word control, Word start) {
    int rc = nx_ws_payload(control, start);
    if (rc == -4) nx_app_abort(c);
    return (Word)rc;
}
Word nx_app_ws_echo(Context *c, Word op, Word closed) {
    if (nx_ws_echo(op, closed)) nx_app_abort(c);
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
