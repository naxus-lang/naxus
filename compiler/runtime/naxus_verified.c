// A regular file and a separate SHA-256 receipt. All names come from
// the caller. Validate the pair under the destination directory lock.
#include "naxus_file_kind.h"
#include "naxus_sha256.h"
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <sys/file.h>
#include <unistd.h>

#ifdef O_NOFOLLOW_ANY
// On macOS another reader of a hard link can change F_GETPATH for an
// already open descriptor. Check the exact directory entry against the
// opened inode, retaining the spelling and no-symlink requirements.
static int exact_link(int fd, const char *file) {
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_nlink < 2) return 0;
    const char *slash = strrchr(file, '/');
    if (!slash || !slash[1] || (slash > file && slash[-1] == '/')) return 0;
    const char *leaf = slash + 1;
    char parent[PATH_MAX], actual[PATH_MAX];
    size_t length = slash == file ? 1 : (size_t)(slash - file);
    memcpy(parent, file, length);
    parent[length] = 0;
    int dir = open(parent, O_RDONLY | O_DIRECTORY | O_NOFOLLOW_ANY | O_CLOEXEC);
    if (dir < 0) return 0;
    if (fcntl(dir, F_GETPATH, actual) || strcmp(parent, actual)) { close(dir); return 0; }
    DIR *entries = fdopendir(dir);
    if (!entries) { close(dir); return 0; }
    int ok = 0;
    struct dirent *entry;
    while ((entry = readdir(entries))) {
        if (strcmp(entry->d_name, leaf)) continue;
        struct stat current;
        ok = !fstatat(dirfd(entries), leaf, &current, AT_SYMLINK_NOFOLLOW) &&
             current.st_dev == st.st_dev && current.st_ino == st.st_ino;
        break;
    }
    return !closedir(entries) && ok;
}
#endif

static int exact_hash(const char *file, char *digest, int single) {
#ifdef O_NOFOLLOW_ANY
    if (file[0] != '/') return 0;
    int fd = open(file, O_RDONLY | O_NOFOLLOW_ANY | O_NONBLOCK);
    if (fd < 0) return 0;
    char path[PATH_MAX];
    struct stat st;
    if ((single && (fstat(fd, &st) || st.st_nlink != 1)) ||
        fcntl(fd, F_GETPATH, path) ||
        (strcmp(file, path) && (single || !exact_link(fd, file)))) { close(fd); return 0; }
    return nx_sha256_fd(fd, digest);
#else
    return 0;
#endif
}


const NaxusString *nx_sys_verified_exact(const NaxusString *path, int64_t single) {
    char name[PATH_MAX];
    static const NaxusString empty = {"", 0};
    static _Thread_local char hash[65];
    static _Thread_local NaxusString result;
    if (!nx_copy_path(name, path) || !exact_hash(name, hash, single != 0)) return &empty;
    result = (NaxusString){hash, 64};
    return &result;
}

static int verify(const char *file, const char *stamp) {
    struct stat st;
    if (lstat(file, &st)) {
        if (errno != ENOENT) return -1;
        return lstat(stamp, &st) && errno == ENOENT ? 0 : -1;
    }
    if (!S_ISREG(st.st_mode) || lstat(stamp, &st) || !S_ISREG(st.st_mode)) return -1;
    char actual[65], expected[65];
    if (!nx_sha256_path(file, actual)) return -1;
    int fd = open(stamp, O_RDONLY | O_NOFOLLOW);
    if (fd < 0) return -1;
    ssize_t n = read(fd, expected, sizeof expected);
    close(fd);
    return n == 64 && !memcmp(expected, actual, 64) ? 1 : -1;
}


static int lock_parent(const char *path) {
    char parent[PATH_MAX];
    strlcpy(parent, path, sizeof parent);
    char *end = strrchr(parent, '/');
    if (!end || !end[1]) return -1;
    if (end == parent) ++end;
    *end = 0;
    int fd = open(parent, O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    if (fd >= 0 && flock(fd, LOCK_EX)) { close(fd); return -1; }
    return fd;
}

int64_t nx_sys_verified_check(const NaxusString *path, const NaxusString *receipt) {
    char file[PATH_MAX], stamp[PATH_MAX];
    if (!nx_copy_path(file, path) || !nx_copy_path(stamp, receipt) || !strcmp(file, stamp)) return 1;
    return verify(file, stamp) < 0;
}

int64_t nx_sys_verified_remove(const NaxusString *path, const NaxusString *receipt) {
    char file[PATH_MAX], stamp[PATH_MAX];
    if (!nx_copy_path(file, path) || !nx_copy_path(stamp, receipt) || !strcmp(file, stamp)) return 1;
    int lock = lock_parent(file);
    if (lock < 0) return verify(file, stamp) != 0;
    int prior = verify(file, stamp);
    int failed = prior < 0 || (prior && (unlink(file) || unlink(stamp)));
    close(lock);
    return failed;
}

static int publish(const char *file, const char *stamp, const char *src,
                   const char *tmp, const char *old, char *published) {
    char hash[65];
    if (!strcmp(file, stamp) || !nx_sha256_path(src, hash)) return 1;
    int fd = open(tmp, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW, 0644);
    if (fd < 0) return 1;
    int failed = write(fd, hash, 64) != 64;
    if (close(fd) || failed) { unlink(tmp); return 1; }
    int lock = lock_parent(file);
    if (lock < 0) { unlink(tmp); return 1; }
    int prior = verify(file, stamp);
    int result = 1;
    if (prior < 0 || (prior && link(file, old))) goto done;
    if (renameatx_np(AT_FDCWD, src, AT_FDCWD, file, prior ? 0 : RENAME_EXCL)) {
        if (prior) unlink(old);
        goto done;
    }
    if (renameatx_np(AT_FDCWD, tmp, AT_FDCWD, stamp, prior ? 0 : RENAME_EXCL)) {
        if (prior) rename(old, file);
        else unlink(file);
        goto done;
    }
    if (prior) unlink(old);
    memcpy(published, hash, sizeof hash);
    result = 0;
done:
    if (result) unlink(tmp);
    close(lock);
    return result;
}


const NaxusString *nx_sys_verified_publish(const NaxusString *path, const NaxusString *receipt,
                                          const NaxusString *source, const NaxusString *temporary,
                                          const NaxusString *backup) {
    char file[PATH_MAX], stamp[PATH_MAX], src[PATH_MAX], tmp[PATH_MAX], old[PATH_MAX];
    static const NaxusString empty = {"", 0};
    static _Thread_local char hash[65];
    static _Thread_local NaxusString result;
    if (!nx_copy_path(file, path) || !nx_copy_path(stamp, receipt) || !nx_copy_path(src, source) ||
        !nx_copy_path(tmp, temporary) || !nx_copy_path(old, backup) ||
        publish(file, stamp, src, tmp, old, hash)) return &empty;
    result = (NaxusString){hash, 64};
    return &result;
}
