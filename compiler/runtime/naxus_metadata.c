#include "naxus_file_kind.h"
#include "naxus_sha256.h"
#include <glob.h>
#include <stdlib.h>
#include <sys/utsname.h>

static int record_file(CC_SHA256_CTX *ctx, const char *file) {
    char path[PATH_MAX];
    struct stat s;
    if (!realpath(file, path) || stat(path, &s) || !S_ISREG(s.st_mode) || access(path, R_OK)) return 0;
    int64_t identity[] = {s.st_dev, s.st_ino, s.st_size, s.st_mode, s.st_mtimespec.tv_sec,
        s.st_mtimespec.tv_nsec, s.st_ctimespec.tv_sec, s.st_ctimespec.tv_nsec};
    CC_SHA256_Update(ctx, path, (CC_LONG)strlen(path) + 1);
    CC_SHA256_Update(ctx, identity, sizeof identity);
    return 1;
}


const NaxusString *nx_sys_metadata_identity(const NaxusString *file, int64_t expand) {
    static const NaxusString empty = {"", 0};
    static _Thread_local NaxusString result;
    static _Thread_local char digest[65];
    char path[PATH_MAX];
    if (!nx_copy_path(path, file)) return &empty;
    CC_SHA256_CTX ctx;
    CC_SHA256_Init(&ctx);
    int ok = 0;
    if (!expand) ok = record_file(&ctx, path);
    else {
        glob_t paths = {0};
        ok = !glob(path, GLOB_ERR, NULL, &paths) && paths.gl_pathc;
        for (size_t i = 0; ok && i < paths.gl_pathc; ++i) ok = record_file(&ctx, paths.gl_pathv[i]);
        globfree(&paths);
    }
    if (!ok) return &empty;
    unsigned char hash[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256_Final(hash, &ctx);
    nx_sha256_hex(digest, hash);
    result = (NaxusString){digest, 64};
    return &result;
}

int64_t nx_sys_metadata_executable(const NaxusString *file) {
    char path[PATH_MAX];
    return nx_copy_path(path, file) && !access(path, X_OK);
}

int64_t nx_sys_metadata_readable(const NaxusString *file) {
    char path[PATH_MAX];
    return nx_copy_path(path, file) && !access(path, R_OK);
}

int64_t nx_sys_metadata_compare(const NaxusString *file, const NaxusString *contents) {
    char path[PATH_MAX];
    if (!nx_copy_path(path, file)) return 2;
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return 2;
    unsigned char bytes[65536];
    struct stat st;
    int same = !fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_size >= 0 &&
               (uint64_t)st.st_size == contents->len;
    size_t pos = 0;
    while (same && pos < contents->len) {
        size_t left = contents->len - pos;
        ssize_t n = read(fd, bytes, left < sizeof bytes ? left : sizeof bytes);
        if (n <= 0 || memcmp(bytes, contents->data + pos, (size_t)n)) same = 0;
        else pos += (size_t)n;
    }
    close(fd);
    return same ? 0 : 2;
}


int64_t nx_sys_metadata_link(const NaxusString *file, const NaxusString *target) {
    char from[PATH_MAX], to[PATH_MAX];
    return !nx_copy_path(from, file) || !nx_copy_path(to, target) ||
           nx_file_kind(from) != NX_REGULAR || link(from, to) != 0;
}
int64_t nx_sys_metadata_unlink(const NaxusString *file, const NaxusString *retained) {
    char path[PATH_MAX], copy[PATH_MAX];
    struct stat a, b;
    return !nx_copy_path(path, file) || !nx_copy_path(copy, retained) ||
           !strcmp(path, copy) || lstat(path, &a) || lstat(copy, &b) ||
           !S_ISREG(a.st_mode) || a.st_nlink < 2 || a.st_dev != b.st_dev || a.st_ino != b.st_ino ||
           unlink(path) != 0;
}

int64_t nx_sys_metadata_remove(const NaxusString *file, const NaxusString *expected) {
    char path[PATH_MAX], hash[65];
    return !nx_copy_path(path, file) || expected->len != 64 || nx_file_kind(path) != NX_REGULAR ||
           !nx_sha256_path(path, hash) || memcmp(expected->data, hash, 64) || unlink(path) != 0;
}

int64_t nx_sys_metadata_rmdir(const NaxusString *directory) {
    char path[PATH_MAX];
    return !nx_copy_path(path, directory) || rmdir(path) != 0;
}
