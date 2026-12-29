#include "naxus_application.h"
#include "naxus_web.h"

extern const Text *nx_ws_text(void);
extern int64_t nx_ws_send(const Text *);

// HttpSocket.read accepted a binary frame. Only this frame can be
// borrowed by sendBytes until the next read.
Word nx_app_ws_binary(Context *c) {
    const Text *frame = nx_ws_text();
    if (!frame || nx_web_cancelled()) nx_app_abort(c);
    return (Word)frame;
}
Word nx_app_ws_send_bytes(Context *c, Word value) {
    if (text(value) != nx_ws_text() || nx_ws_send(text(value))) nx_app_abort(c);
    return 0;
}
