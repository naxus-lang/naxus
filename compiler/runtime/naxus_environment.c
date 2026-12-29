#include "naxus_file_kind.h"
#include <mach-o/dyld.h>
#include <stdlib.h>

static const NaxusString empty = {"", 0};
static const NaxusString *view(const char *value) {
    static _Thread_local NaxusString text;
    if (!value) return &empty;
    text = (NaxusString){value, strlen(value)};
    return naxus_valid_utf8(value, text.len) ? &text : &empty;
}

const NaxusString *nx_sys_environment_value(const NaxusString *key) {
    char name[PATH_MAX];
    if (!nx_copy_path(name, key) || strchr(name, '=')) return &empty;
    return view(getenv(name));
}

int64_t nx_sys_environment_nonempty(const NaxusString *key) {
    char name[PATH_MAX];
    if (!nx_copy_path(name, key) || strchr(name, '=')) return 0;
    const char *value = getenv(name);
    return value && *value;
}

const NaxusString *nx_sys_environment_executable(void) {
    static _Thread_local char resolved[PATH_MAX];
    char path[PATH_MAX];
    uint32_t size = sizeof path;
    if (_NSGetExecutablePath(path, &size)) return &empty;
    return view(realpath(path, resolved));
}
