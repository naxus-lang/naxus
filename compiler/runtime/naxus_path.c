#define _XOPEN_SOURCE 700
#include "naxus_string.h"
#include <limits.h>
#include <stdlib.h>
#include <string.h>

// A borrowed view, copied on return across the Naxus FFI boundary.
const NaxusString *nx_path_canonical(const NaxusString *path) {
    static _Thread_local char resolved[PATH_MAX];
    static _Thread_local NaxusString view;
    static const NaxusString missing = {"", 0};
    char input[PATH_MAX];
    if (!path->len || path->len >= sizeof input || memchr(path->data, 0, path->len))
        return &missing;
    memcpy(input, path->data, path->len);
    input[path->len] = 0;
    if (!realpath(input, resolved)) return &missing;
    size_t len = strlen(resolved);
    if (!naxus_valid_utf8(resolved, len)) return &missing;
    view = (NaxusString){resolved, len};
    return &view;
}
