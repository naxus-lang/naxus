#include "naxus_application.h"

Word nx_app_require(Context *c, Word valid) {
    if (!valid) nx_app_abort(c);
    return 0;
}
