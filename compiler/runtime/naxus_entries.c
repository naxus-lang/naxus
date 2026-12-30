#include "naxus_file_kind.h"
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <unistd.h>

int64_t nx_sys_entries_target(const NaxusString *path) {
    char name[PATH_MAX];
    struct stat st;
    return nx_copy_path(name, path) && !stat(name, &st) && S_ISREG(st.st_mode);
}

int64_t nx_sys_entries_missing(const NaxusString *path) {
    char name[PATH_MAX];
    struct stat st;
    return nx_copy_path(name, path) && lstat(name, &st) && errno == ENOENT;
}

// Follow no symlinks below the canonical base.
static int check_tree(const char *base, const char *relative, int create) {
    if (*base != '/' || !*relative || *relative == '/') return 0;
    char path[PATH_MAX];
    strlcpy(path, relative, sizeof path);
    // Reject all parent segments before accepting a missing tail or creating any directories.
    char *part, *next = path;
    while ((part = strsep(&next, "/"))) if (!strcmp(part, "..")) return 0;
    strlcpy(path, relative, sizeof path);
    next = path;
    int fd = open(base, O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    while (fd >= 0 && (part = strsep(&next, "/"))) {
        if (!*part || !strcmp(part, ".")) continue;
        if (create && mkdirat(fd, part, 0755) && errno != EEXIST) {
            close(fd);
            return 0;
        }
        int child = openat(fd, part, O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
        int missing = child < 0 && errno == ENOENT;
        close(fd);
        if (missing && !create) return 1;
        fd = child;
    }
    if (fd < 0) return 0;
    close(fd);
    return 1;
}

int64_t nx_sys_entries_tree(const NaxusString *base, const NaxusString *relative, int64_t create) {
    char dir[PATH_MAX], path[PATH_MAX];
    return nx_copy_path(dir, base) && nx_copy_path(path, relative) && check_tree(dir, path, create != 0);
}

static int64_t protect_file(const NaxusString *path, int executable) {
    char name[PATH_MAX];
    if (!nx_copy_path(name, path)) return 1;
    int fd = open(name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return 1;
    struct stat st;
    int failed = fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_nlink != 1 ||
                 fchmod(fd, executable ? 0500 : (st.st_mode & 0555));
    return close(fd) || failed;
}

int64_t nx_sys_entries_protect(const NaxusString *path) {
    return protect_file(path, 0);
}

int64_t nx_sys_entries_executable(const NaxusString *path) {
    return protect_file(path, 1);
}

int64_t nx_sys_entries_move(const NaxusString *source, const NaxusString *dest, int64_t swap) {
    char a[PATH_MAX], b[PATH_MAX];
    if (!nx_copy_path(a, source) || !nx_copy_path(b, dest)) return 1;
    return renamex_np(a, b, swap ? RENAME_SWAP : RENAME_EXCL) != 0;
}
