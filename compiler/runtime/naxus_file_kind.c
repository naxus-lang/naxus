#include "naxus_file_kind.h"

int64_t nx_path_kind(const NaxusString *path) {
    char name[PATH_MAX];
    return nx_copy_path(name, path) ? nx_file_kind(name) : NX_OTHER;
}
