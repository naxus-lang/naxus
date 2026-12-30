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

#include <crt_externs.h>
#include <sys/utsname.h>

int64_t nx_sys_environment_defined(const NaxusString *key) {
    char name[PATH_MAX];
    return nx_copy_path(name, key) && !strchr(name, '=') && getenv(name) != NULL;
}

int64_t nx_sys_environment_prefix(const NaxusString *key) {
    char prefix[PATH_MAX];
    if (!nx_copy_path(prefix, key) || strchr(prefix, '=')) return 0;
    for (char **e = *_NSGetEnviron(); *e; ++e)
        if (!strncmp(*e, prefix, key->len)) return 1;
    return 0;
}

const NaxusString *nx_sys_environment_release(void) {
    static _Thread_local struct utsname host;
    return uname(&host) ? &empty : view(host.release);
}

const NaxusString *nx_sys_environment_machine(void) {
    static _Thread_local struct utsname host;
    return uname(&host) ? &empty : view(host.machine);
}
