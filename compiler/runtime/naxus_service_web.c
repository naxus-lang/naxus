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
