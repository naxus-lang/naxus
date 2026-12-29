#include "naxus_file_kind.h"
#include "naxus_sha256.h"

// Naxus snapshots the borrowed view at the method boundary.
static _Thread_local char hex[65];
static _Thread_local NaxusString view;
static const NaxusString empty = {"", 0};

const NaxusString *nx_sha256_file(const NaxusString *path) {
    char name[PATH_MAX];
    if (!nx_copy_path(name, path) || !nx_sha256_path(name, hex)) return &empty;
    view = (NaxusString){hex, 64};
    return &view;
}

const NaxusString *nx_sha256_text(const NaxusString *text) {
    if (!nx_sha256_string(text, hex)) return &empty;
    view = (NaxusString){hex, 64};
    return &view;
}
