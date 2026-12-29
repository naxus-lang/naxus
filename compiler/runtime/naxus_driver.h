// macOS file system and process primitives for the project driver. The caller
// decides which inputs and outputs form a build. No shell or compiler fallback.
#pragma once
#include <CommonCrypto/CommonDigest.h>
#include <crt_externs.h>
#include <mach-o/dyld.h>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <time.h>
#include <signal.h>

static void driver_hex(char *out, const unsigned char *hash) {
    static const char hex[] = "0123456789abcdef";
    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; ++i) {
        out[2 * i] = hex[hash[i] >> 4];
        out[2 * i + 1] = hex[hash[i] & 15];
    }
    out[2 * CC_SHA256_DIGEST_LENGTH] = 0;
}
static int driver_hash_fd(int fd, char *out) {
    struct stat st;
    if (fd < 0) return 0;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode)) { close(fd); return 0; }
    CC_SHA256_CTX ctx;
    CC_SHA256_Init(&ctx);
    unsigned char data[65536], digest[CC_SHA256_DIGEST_LENGTH];
    ssize_t n;
    while ((n = read(fd, data, sizeof data)) > 0)
        CC_SHA256_Update(&ctx, data, (CC_LONG)n);
    close(fd);
    if (n < 0) return 0;
    CC_SHA256_Final(digest, &ctx);
    driver_hex(out, digest);
    return 1;
}

static int driver_hash(const char *file, char *out) {
    return driver_hash_fd(open(file, O_RDONLY | O_NOFOLLOW | O_NONBLOCK), out);
}

// Only accept the original spelling of a regular file. A new symlink at
// any depth or a case-only rename must go through normal import resolution.
static int driver_input_hash(const char *file, char *digest, int single) {
#ifdef O_NOFOLLOW_ANY
    if (file[0] != '/') return 0;
    int fd = open(file, O_RDONLY | O_NOFOLLOW_ANY | O_NONBLOCK);
    if (fd < 0) return 0;
    char path[PATH_MAX];
    struct stat st;
    if ((single && (fstat(fd, &st) || st.st_nlink != 1)) ||
        fcntl(fd, F_GETPATH, path) || strcmp(file, path)) { close(fd); return 0; }
    return driver_hash_fd(fd, digest);
#else
    return 0;
#endif
}

// Follow no symlinks below the canonical project root.
static int driver_tree(const char *base, const char *relative, int create) {
    if (*base != '/' || !*relative || *relative == '/') return 0;
    char path[PATH_MAX];
    strlcpy(path, relative, sizeof path);
    int fd = open(base, O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    char *part, *next = path;
    while (fd >= 0 && (part = strsep(&next, "/"))) {
        if (!*part || !strcmp(part, ".")) continue;
        if (!strcmp(part, "..")) { close(fd); return 0; }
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

#ifndef NAXUS_EDITOR_ONLY
#include "naxus_text_batch.h"
#include "naxus_transfer.h"
#include <removefile.h>
__attribute__((destructor)) static void driver_text_close(void) { text_reset(); }

// A bounded buffer of printable 60-bit words. The caller owns the record
// layout and copies the borrowed result before the next pack operation.
static _Thread_local char *driver_words;
static _Thread_local size_t driver_used, driver_capacity;
__attribute__((destructor)) static void driver_words_close(void) { free(driver_words); }

static int driver_reserve(size_t size) {
    const size_t limit = 64u << 20;
    if (size > limit - driver_used) return 0;
    size_t capacity = driver_capacity ? driver_capacity : 4096;
    while (capacity < driver_used + size) capacity *= 2;
    if (capacity != driver_capacity) {
        char *grown = realloc(driver_words, capacity + 1);
        if (!grown) return 0;
        driver_words = grown;
        driver_capacity = capacity;
    }
    return 1;
}

static int driver_pack(int64_t value) {
    if ((uint64_t)value >> 60) return 1;
    if (driver_used + 10 > driver_capacity && !driver_reserve(10)) return 1;
    for (unsigned j = 0; j < 10; ++j) {
        driver_words[driver_used++] = (char)(35 + (value & 63));
        value >>= 6;
    }
    return 0;
}

static int64_t driver_unpack(const NaxusString *data, int64_t offset) {
    if (offset < 0 || data->len < 10 || (uint64_t)offset > data->len - 10) return -1;
    uint64_t value = 0;
    for (unsigned j = 0; j < 10; ++j) {
        unsigned digit = (unsigned char)data->data[offset + j] - 35u;
        if (digit > 63) return -1;
        value |= (uint64_t)digit << (6 * j);
    }
    return (int64_t)value;
}

static int driver_join(char *out, const char *dir, const char *name) {
    int n = snprintf(out, PATH_MAX, "%s/%s", dir, name);
    return n > 0 && n < PATH_MAX;
}
static int driver_same_input(const char *file, const char *expected) {
    char digest[65];
    return strlen(expected) == 64 && driver_input_hash(file, digest, 0) && !strcmp(expected, digest);
}

// Reuse a linked program only for the default macOS Command Line Tools.
// SDK archives and the program are hashed by the driver. For large tool
// binaries use the resolved file identity and nanosecond change time.
#include <glob.h>
#include <sys/utsname.h>
static int driver_default_tools(void) {
    int fds[2];
    if (pipe(fds)) return 0;
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions)) { close(fds[0]); close(fds[1]); return 0; }
    char *args[] = {"/usr/bin/xcode-select", "-p", NULL};
    pid_t child;
    int err = posix_spawn_file_actions_adddup2(&actions, fds[1], STDOUT_FILENO);
    if (!err) err = posix_spawn_file_actions_addopen(&actions, STDERR_FILENO, "/dev/null", O_WRONLY, 0);
    if (!err) err = posix_spawn(&child, args[0], &actions, NULL, args, environ);
    posix_spawn_file_actions_destroy(&actions);
    close(fds[1]);
    char path[PATH_MAX];
    ssize_t n = err ? -1 : read(fds[0], path, sizeof path);
    close(fds[0]);
    if (err) return 0;
    int status;
    while (waitpid(child, &status, 0) < 0) if (errno != EINTR) return 0;
    const char expected[] = "/Library/Developer/CommandLineTools\n";
    return WIFEXITED(status) && !WEXITSTATUS(status) && n == sizeof expected - 1 &&
           !memcmp(path, expected, sizeof expected - 1);
}

static int driver_tool(CC_SHA256_CTX *ctx, const char *file) {
    char path[PATH_MAX];
    struct stat s;
    if (!realpath(file, path) || stat(path, &s) || !S_ISREG(s.st_mode) || access(path, R_OK)) return 0;
    int64_t identity[] = {s.st_dev, s.st_ino, s.st_size, s.st_mode, s.st_mtimespec.tv_sec,
        s.st_mtimespec.tv_nsec, s.st_ctimespec.tv_sec, s.st_ctimespec.tv_nsec};
    CC_SHA256_Update(ctx, path, (CC_LONG)strlen(path) + 1);
    CC_SHA256_Update(ctx, identity, sizeof identity);
    return 1;
}

static int driver_toolchain(const char *llvm, char *out) {
    static const char *const overrides[] = {"DEVELOPER_DIR", "TOOLCHAINS",
        "MACOSX_DEPLOYMENT_TARGET", "COMPILER_PATH", "GCC_EXEC_PREFIX",
        "NAXUS_BOOTSTRAP_TRACE", "RC_ARCHS", "RC_CFLAGS"};
    for (size_t i = 0; i < sizeof overrides / sizeof *overrides; ++i)
        if (getenv(overrides[i])) return 0;
    for (char **e = environ; *e; ++e)
        if (!strncmp(*e,"DYLD_",5) || !strncmp(*e,"LD_",3) || !strncmp(*e,"CCC_",4) ||
            !strncmp(*e,"CLANG_",6) || !strncmp(*e,"XCRUN_",6)) return 0;
    // The system Python launcher exports these defaults. CPATH does
    // not participate in an archive-only link (there are no C inputs).
    const char *sdk = getenv("SDKROOT"), *libsPath = getenv("LIBRARY_PATH");
    if (sdk && strcmp(sdk, "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk")) return 0;
    if (libsPath && strcmp(libsPath, "/usr/local/lib")) return 0;
    const char *overlays[] = {"/usr/local/lib/libSystem.dylib", "/usr/local/lib/libSystem.tbd",
                              "/usr/local/lib/libSystem.a"};
    struct stat st;
    for (size_t i = 0; i < sizeof overlays / sizeof *overlays; ++i)
        if (!lstat(overlays[i], &st) || errno != ENOENT) return 0;
    if (!driver_default_tools()) return 0;
    struct utsname system;
    if (uname(&system)) return 0;
    CC_SHA256_CTX ctx;
    CC_SHA256_Init(&ctx);
    unsigned char defaults[] = {sdk != NULL, libsPath != NULL};
    CC_SHA256_Update(&ctx, defaults, sizeof defaults);
    CC_SHA256_Update(&ctx, system.release, (CC_LONG)strlen(system.release) + 1);
    CC_SHA256_Update(&ctx, system.machine, (CC_LONG)strlen(system.machine) + 1);
    const char *files[] = {llvm, "/usr/bin/clang", "/usr/bin/ld",
        "/Library/Developer/CommandLineTools/usr/bin/clang",
        "/Library/Developer/CommandLineTools/usr/bin/ld",
        "/Library/Developer/CommandLineTools/usr/lib/libLTO.dylib",
        "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk/SDKSettings.json",
        "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk/usr/lib/libSystem.tbd"};
    for (size_t i = 0; i < sizeof files / sizeof *files; ++i)
        if (!driver_tool(&ctx, files[i])) return 0;
    glob_t libs = {0};
    int ok = !glob("/Library/Developer/CommandLineTools/usr/lib/clang/*/lib/darwin/libclang_rt.osx.a", 0, NULL, &libs);
    for (size_t i = 0; ok && i < libs.gl_pathc; ++i) ok = driver_tool(&ctx, libs.gl_pathv[i]);
    globfree(&libs);
    if (!ok) return 0;
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256_Final(digest, &ctx);
    driver_hex(out, digest);
    return 1;
}

// Compare an existing user-selected output without hashing both copies.
// 1 is reserved for older hosts without this operation, 2 means different.
static int driver_compare(const char *path, const NaxusString *contents) {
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

static int driver_owned(const char *file, char *stamp) {
    const char *name = strrchr(file, '/');
    if (!name || !name[1] || snprintf(stamp, PATH_MAX, "%.*s/.%s.naxus-sha256",
            (int)(name-file), file, name+1) >= PATH_MAX) return -1;
    struct stat st;
    if (lstat(file, &st)) {
        if (errno != ENOENT) return -1;
        return lstat(stamp, &st) && errno == ENOENT ? 0 : -1;
    }
    if (!S_ISREG(st.st_mode) || lstat(stamp, &st) || !S_ISREG(st.st_mode)) return -1;
    char actual[65], expected[65];
    if (!driver_hash(file, actual)) return -1;
    int fd = open(stamp, O_RDONLY | O_NOFOLLOW);
    if (fd < 0) return -1;
    ssize_t n = read(fd, expected, sizeof expected);
    close(fd);
    return n == 64 && !memcmp(expected, actual, 64) ? 1 : -1;
}

// Save the previous file inside the private staging directory. Commit the
// ownership stamp last and restore the file on a failed second rename.
static int driver_publish(const char *file, const char *stage, const char *leaf, char *published) {
    char stamp[PATH_MAX], src[PATH_MAX], tmp[PATH_MAX], old[PATH_MAX], hash[65];
    if (!driver_join(src, stage, leaf) || !driver_join(tmp, stage, "new.stamp") ||
        !driver_join(old, stage, "prior") || !driver_hash(src, hash)) return 1;
    int fd = open(tmp, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW, 0644);
    if (fd < 0) return 1;
    int failed = write(fd, hash, 64) != 64;
    if (close(fd) || failed) return 1;
    char directory[PATH_MAX];
    strlcpy(directory, file, sizeof directory);
    char *end = strrchr(directory, '/');
    if (!end) return 1;
    *end = 0;
    int lock = open(directory, O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    if (lock < 0) return 1;
    if (flock(lock, LOCK_EX)) { close(lock); return 1; }
    int prior = driver_owned(file, stamp);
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
    if (published) memcpy(published, hash, sizeof hash);
    result = 0;
done:
    close(lock);
    return result;
}

typedef struct DriverStage { char path[PATH_MAX]; struct DriverStage *next; } DriverStage;
static DriverStage *driver_stages;
typedef struct DriverLink {
    char path[PATH_MAX];
    dev_t dev;
    ino_t ino;
    struct DriverLink *next;
} DriverLink;
static DriverLink *driver_links;
static int driver_retain(const char *source, const char *target) {
    struct stat st;
    if (lstat(source, &st) || !S_ISREG(st.st_mode)) return 1;
    DriverLink *item = malloc(sizeof *item);
    if (!item) return 1;
    if (link(source, target)) { free(item); return 1; }
    strlcpy(item->path, target, sizeof item->path);
    item->dev = st.st_dev;
    item->ino = st.st_ino;
    item->next = driver_links;
    driver_links = item;
    return 0;
}
static void driver_cleanup(void) {
    // Both before and after the swap, the private directory contains one
    // link and the public directory retains the other.
    while (driver_links) {
        DriverLink *item = driver_links;
        driver_links = item->next;
        struct stat st;
        if (!lstat(item->path, &st) && st.st_dev == item->dev &&
            st.st_ino == item->ino && st.st_nlink > 1) unlink(item->path);
        free(item);
    }
    while (driver_stages) {
        DriverStage *s = driver_stages;
        driver_stages = s->next;
        const char *items[] = {"main.ll", "main.mjs", "main.o", "naxus", "new.stamp",
                               "main.nx", "suite", "catalog", "stdout", "stderr", "coverage", "settings", "probes", "response", "status", ".naxus-units"};
        for (size_t n = 0; n < sizeof items / sizeof items[0]; n++) {
            char p[PATH_MAX];
            if (driver_join(p, s->path, items[n])) unlink(p);
        }
        for (int i = 0; i < 64; ++i) {
            char name[24], p[PATH_MAX];
            snprintf(name, sizeof name, "unit%d.ll", i);
            if (!driver_join(p, s->path, name) || unlink(p)) break;
        }
        char scratch[PATH_MAX];
        if (driver_join(scratch, s->path, "registry"))
            removefile(scratch, NULL, REMOVEFILE_RECURSIVE);
        rmdir(s->path);
        free(s);
    }
}
static int driver_stage(char *out, const char *dir) {
    if (!*dir) dir = getenv("TMPDIR");
    if (!dir || !*dir) dir = "/tmp";
    DriverStage *s = malloc(sizeof *s);
    if (!s) return 0;
    if (!driver_join(s->path, dir, ".naxus-stage-XXXXXX") || !mkdtemp(s->path)) {
        free(s);
        return 0;
    }
    if (!driver_stages) atexit(driver_cleanup);
    s->next = driver_stages;
    driver_stages = s;
    strlcpy(out, s->path, PATH_MAX);
    return 1;
}

#endif

#ifdef NAXUS_DEBUG
#include "naxus_debug.h"
#endif
#ifdef NAXUS_DEV
#include "naxus_dev.h"
#endif

const NaxusString *nx_bootstrap_info(const NaxusString *action, const NaxusString *value,
                                    const NaxusString *more) {
    static _Thread_local char buf[PATH_MAX];
    static _Thread_local NaxusString result;
    static const NaxusString empty = {"", 0};
    char op[PATH_MAX], path[PATH_MAX], other[PATH_MAX];
    if (!argument(op, action)) return &empty;
#ifdef NAXUS_DEBUG
    if (!strcmp(op, "message")) return &message;
    if (!strcmp(op, "exchange") && argument(path, more)) return debug_exchange(value, atoi(path));
    if (!strcmp(op, "crlf")) { static const NaxusString crlf = {"\r\n", 2}; return &crlf; }
#endif
#ifdef NAXUS_DEV
    if (!strcmp(op, "read-line")) return capture_line();
    if (!strcmp(op, "request")) return &dev_view;
    if (!strcmp(op, "crlf")) { static const NaxusString crlf = {"\r\n", 2}; return &crlf; }
#endif
    buf[0] = 0;
    if (!strcmp(op, "sdk")) {
        const char *root = getenv("NAXUS_SDK");
        if (root && *root) {
            if (!realpath(root, buf)) return &empty;
        } else {
            uint32_t n = sizeof path;
            if (_NSGetExecutablePath(path, &n) || !realpath(path, buf)) return &empty;
            for (int j = 0; j < 2; j++) {
                char *end = strrchr(buf, '/');
                if (!end) return &empty;
                *end = 0;
            }
        }
    } else if (!strcmp(op, "newline")) {
        strcpy(buf, "\n");
    }
    else if (!strcmp(op, "digest")) {
        unsigned char digest[CC_SHA256_DIGEST_LENGTH];
        if (value->len > UINT32_MAX) return &empty;
        CC_SHA256(value->data, (CC_LONG)value->len, digest);
        driver_hex(buf, digest);
    } else if (!strcmp(op, "single-hash")) {
        if (!argument(path, value) || !driver_input_hash(path, buf, 1)) return &empty;
    } else if (!strcmp(op, "hash")) {
        if (!argument(path, value) || !driver_hash(path, buf)) return &empty;
    }
#ifndef NAXUS_EDITOR_ONLY
    else if (!strcmp(op, "text-next")) return text_next(&empty);
    else if (!strcmp(op, "packed")) {
        if (!driver_used) return &empty;
        driver_words[driver_used] = 0;
        result = (NaxusString){driver_words, driver_used};
        driver_used = 0;
        return &result;
    }
    else if (!argument(path, value) || !argument(other, more)) return &empty;
    else if (!strcmp(op, "toolchain")) {
        if (!driver_toolchain(path, buf)) return &empty;
    } else if (!strcmp(op, "publish-exe")) {
        if (driver_publish(path, other, "naxus", buf)) strcpy(buf, "failed");
    } else if (!strcmp(op, "publish-ir")) {
        // Return this publication's digest under the same lock. Reopening
        // the stamp could pick up another concurrent build's IR instead.
        if (driver_publish(path, other, "main.ll", buf)) strcpy(buf, "failed");
    } else if (!strcmp(op, "self")) {
        uint32_t n = sizeof path;
        if (_NSGetExecutablePath(path, &n) || !realpath(path, buf)) return &empty;
    } else if (!strcmp(op, "stage")) {
        if (!driver_stage(buf, path)) return &empty;
    } else if (!strcmp(op, "clock")) {
        uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
        snprintf(buf, sizeof buf, "%llu", (unsigned long long)(now - strtoull(path, NULL, 10)));
    }
#else
    (void)other;
    (void)value;
    (void)more;
#endif
    result = (NaxusString){buf, strlen(buf)};
    return naxus_valid_utf8(buf, result.len) ? &result : &empty;
}

#ifndef NAXUS_EDITOR_ONLY
// Children receive argument vectors. Never run a command through the shell.
static pid_t driver_jobs[64];
static int driver_wait(pid_t child, int stop) {
    int status;
    if (child <= 0) return 1;
    if (stop) kill(child, SIGKILL);
    while (waitpid(child, &status, 0) < 0) if (errno != EINTR) return 1;
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
// Isolate spec settings from later builds and from the invoking shell.
static int driver_spec(pid_t *pid, char *exe, posix_spawn_file_actions_t *actions, char **args) {
    size_t count = 0;
    while (environ[count]) count++;
    char **env = calloc(count + 2, sizeof *env);
    if (!env) return ENOMEM;
    size_t n = 0;
    for (size_t i = 0; i < count; i++)
        if (strncmp(environ[i], "NAXUS_ENV=", 10)) env[n++] = environ[i];
    env[n] = "NAXUS_ENV=spec";
    int err = posix_spawn(pid, exe, actions, NULL, args, env);
    free(env);
    return err;
}

static int driver_timed_wait(pid_t pid, int64_t timeout_ms) {
    if (timeout_ms <= 0) return driver_wait(pid, 0);
    uint64_t start = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    for (;;) {
        int status;
        pid_t result = waitpid(pid, &status, WNOHANG);
        if (result == pid) return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
        if (result < 0 && errno != EINTR) return -1;
        if ((clock_gettime_nsec_np(CLOCK_MONOTONIC) - start) / 1000000 >= (uint64_t)timeout_ms) {
            driver_wait(pid, 1);
            fprintf(stderr, "Test timeout (%lld ms)\n", (long long)timeout_ms);
            return -1;
        }
        usleep(1000);
    }
}

// A spec may only contact the local server it just started. Disable curl's
// configuration and proxies and do not follow redirects.
static int driver_get(char *dir, char *path, int64_t port) {
    char exe[PATH_MAX], url[PATH_MAX], response[PATH_MAX], status[PATH_MAX];
    if (port <= 0 || port > 65535 || path[0] != '/' || strpbrk(path, "\r\n") ||
        !driver_join(exe, dir, "naxus") || !driver_join(response, dir, "response") ||
        !driver_join(status, dir, "status")) return 1;
    int n = snprintf(url, sizeof url, "http://127.0.0.1:%lld%s", (long long)port, path);
    if (n < 0 || n >= (int)sizeof url) return 1;
    pid_t server;
    char *args[] = {exe, NULL};
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions)) return 1;
    int err = posix_spawn_file_actions_addopen(&actions, 1, "/dev/null", O_WRONLY, 0);
    if (!err) err = driver_spec(&server, exe, &actions, args);
    posix_spawn_file_actions_destroy(&actions);
    if (err) return 1;
    int result = 1;
    for (int attempt = 0; attempt < 40; attempt++) {
        usleep(25000);
        if (waitpid(server, NULL, WNOHANG) == server) return 1;
        if (posix_spawn_file_actions_init(&actions)) break;
        err = posix_spawn_file_actions_addopen(&actions, 1, status, O_WRONLY|O_CREAT|O_TRUNC|O_NOFOLLOW, 0600);
        char *get[] = {"/usr/bin/curl", "-q", "-gs", "--noproxy", "*", "--max-time", "3",
                       "--output", response, "--write-out", "%{http_code}", "--url", url, NULL};
        pid_t client;
        if (!err) err = posix_spawn(&client, get[0], &actions, NULL, get, environ);
        posix_spawn_file_actions_destroy(&actions);
        if (err) break;
        int code = driver_wait(client, 0);
        if (code == 7) continue;
        if (!code) {
            FILE *f = fopen(status, "r");
            if (f) { if (fscanf(f, "%3d", &result) != 1) result = 1; fclose(f); }
        }
        break;
    }
    if (waitpid(server, NULL, WNOHANG) == server) return 1;
    driver_wait(server, 1);
    return result;
}

static void driver_stop_jobs(void) {
    for (int i = 0; i < 64; ++i) if (driver_jobs[i]) driver_wait(driver_jobs[i], 1);
}
static int driver_start(char *dir, char *project, int64_t index, int parse) {
    char bin[PATH_MAX], out[PATH_MAX];
    uint32_t n = sizeof bin;
    if (index < 0 || index >= 64 || driver_jobs[index] || _NSGetExecutablePath(bin, &n) ||
        !driver_join(out, dir, "stdout")) return 1;
    posix_spawn_file_actions_t actions;
    int err = posix_spawn_file_actions_init(&actions);
    if (err) return 1;
    err = posix_spawn_file_actions_addopen(&actions, 1, out, O_WRONLY|O_CREAT|O_EXCL, 0600);
    if (!err && !parse) err = posix_spawn_file_actions_adddup2(&actions, 1, 2);
    char *args[] = {bin, parse ? "parse-tree" : "case", dir, project, NULL};
    pid_t child;
    if (!err) err = posix_spawn(&child, bin, &actions, NULL, args, environ);
    posix_spawn_file_actions_destroy(&actions);
    if (!err) driver_jobs[index] = child;
    return !!err;
}

// Tooling supplies a bounded argv vector, with one nonempty argument
// per line. An optional stdout destination must be a new file.
static int driver_command(char *command, char *output) {
    char *args[33];
    int n = 0;
    while (command) {
        if (n == 32 || !*command) return 1;
        args[n++] = strsep(&command, "\n");
    }
    if (!n || args[0][0] != '/') return 1;
    args[n] = NULL;
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions)) return 1;
    int err = 0;
    if (*output) err = posix_spawn_file_actions_addopen(&actions, STDOUT_FILENO, output,
                                                       O_WRONLY | O_CREAT | O_EXCL, 0600);
    pid_t child;
    if (!err) err = posix_spawn(&child, args[0], &actions, NULL, args, environ);
    posix_spawn_file_actions_destroy(&actions);
    return err ? 1 : driver_wait(child, 0);
}

static int driver_exec(char *exe, char *cwd, int64_t start, int capture, int64_t timeout_ms, int forward) {
    int argc = *_NSGetArgc();
    char **argv = *_NSGetArgv();
    if (start < 0 || start >= argc) return 1;
    char **args = calloc((size_t)argc + 1, sizeof(char *));
    if (!args) return 1;
    args[0] = exe;
    if (forward) for (int i = (int)start + 1; i < argc; i++) args[i-start] = argv[i];
    posix_spawn_file_actions_t actions;
    int err = posix_spawn_file_actions_init(&actions);
    if (err) { free(args); return 1; }
    if (capture) {
        char path[PATH_MAX];
        if (!driver_join(path, cwd, "stdout")) err = EINVAL;
        if (!err) err = posix_spawn_file_actions_addopen(&actions, 1, path,
                O_WRONLY | O_CREAT | O_EXCL, 0600);
    } else if (*cwd) {
#if __ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__ >= 260000
        err = posix_spawn_file_actions_addchdir(&actions, cwd);
#else
        err = posix_spawn_file_actions_addchdir_np(&actions, cwd);
#endif
    }
    pid_t pid;
    if (!err) err = capture ? driver_spec(&pid, exe, &actions, args)
                            : posix_spawn(&pid, exe, &actions, NULL, args, environ);
    posix_spawn_file_actions_destroy(&actions);
    free(args);
    if (err) return 1;
    return driver_timed_wait(pid, timeout_ms);
}

#endif

#ifdef NAXUS_DAEMON
#include "naxus_daemon.h"
#endif

int64_t nx_bootstrap_fs(const NaxusString *action, const NaxusString *file,
                         const NaxusString *more, int64_t index) {
#ifndef NAXUS_EDITOR_ONLY
    if (action && action->len == 6 && !memcmp(action->data, "unpack", 6))
        return driver_unpack(file, index);
    if (action && action->len == 4 && !memcmp(action->data, "pack", 4))
        return driver_pack(index);
#endif
    char op[PATH_MAX], a[PATH_MAX], b[PATH_MAX], stamp[PATH_MAX];
    if (!argument(op, action)) return 1;
#ifdef NAXUS_DEBUG
    if (!strcmp(op, "start")) return !argument(a, file) || debug_start(a, index);
    if (!strcmp(op, "poll")) return debug_poll(file->len != 0, index);
    if (!strcmp(op, "packet")) return debug_write(writer, file->data, file->len) || debug_write(writer, "", 1);
#endif
#ifdef NAXUS_DEV
    if (!strcmp(op, "listen")) return listen_local(index);
    if (!strcmp(op, "receive")) return receive_local(index);
    if (!strcmp(op, "send")) {
        int failed = send_all(file) || send_all(more);
        close(client);
        client = -1;
        return failed;
    }
    if (!strcmp(op, "capture"))
        return !argument(a, file) || !argument(b, more) || capture_child(a, b);
#endif
#ifdef NAXUS_DAEMON
    if (!strcmp(op, "budget")) return budget;
    if (!strcmp(op, "next")) return next_request();
    if (!strcmp(op, "hits")) { hits = (int)index; return 0; }
    if (!strcmp(op, "misses")) { misses = (int)index; return 0; }
    if (!strcmp(op, "reply")) { reply((int)index); return 0; }
#endif
#ifndef NAXUS_EDITOR_ONLY
    if (!strcmp(op, "compare")) return argument(a, file) ? driver_compare(a, more) : 2;
    if (!strcmp(op, "pack-bytes")) {
        if (!driver_reserve(file->len)) return 1;
        memcpy(driver_words + driver_used, file->data, file->len);
        driver_used += file->len;
        return 0;
    }
    if (!strcmp(op, "pack-reset")) { driver_used = 0; return 0; }
    if (!strncmp(op, "text-", 5)) return text_command(op + 5, file, more, index);
#endif
    if (!strcmp(op, "stderr")) return fwrite(file->data, 1, file->len, stderr) != (size_t)file->len;
    if (!argument(a, file) || !argument(b, more)) return 1;
    if (!strcmp(op, "regular")) { struct stat st; return lstat(a, &st) || !S_ISREG(st.st_mode); }
    if (!strcmp(op, "absent")) { struct stat st; return !lstat(a, &st) || errno != ENOENT; }
    if (!strcmp(op, "directory")) { struct stat st; return lstat(a, &st) || !S_ISDIR(st.st_mode); }
    if (!strcmp(op, "tree") && !index) return !driver_tree(a, b, 0);
    if (!strcmp(op, "file")) { struct stat st; return stat(a, &st) || !S_ISREG(st.st_mode); }
#ifndef NAXUS_EDITOR_ONLY
    if (!strcmp(op, "download")) return driver_transfer(a, b, 0, index);
    if (!strcmp(op, "upload")) return driver_transfer(a, b, 1, index);
    if (!strcmp(op, "dispatch")) {
        // Replace this process, preserving stdio, signals and the original argument bytes.
        int count = *_NSGetArgc();
        if (index < 0 || index >= count || (*b && chdir(b))) return 1;
        char **argv = *_NSGetArgv() + index;
        argv[0] = a;
        if (fflush(stdout) == EOF) return 1;
        execv(a, argv);
        return 1;
    }
    if (!strcmp(op, "compiler-text")) { nx_text_scratch_open(); return 0; }
    if (!strcmp(op, "get")) return driver_get(a, b, index);
    if (!strcmp(op, "retain")) return driver_retain(a, b);
    if (!strcmp(op, "swap")) return renamex_np(a, b, index ? RENAME_SWAP : RENAME_EXCL) != 0;
    if (!strcmp(op, "test")) {
        char log[PATH_MAX];
        if (!driver_join(log, b, "coverage") || setenv("NAXUS_COVERAGE", log, 1)) return 1;
        return driver_exec(a, "", 0, 0, index, 0);
    }
    if (!strcmp(op, "start") || !strcmp(op, "parse")) {
        static int registered;
        if (!registered) { if (atexit(driver_stop_jobs)) return 1; registered = 1; }
        return driver_start(a, b, index, !strcmp(op, "parse"));
    }
    if (!strcmp(op, "wait")) {
        if (index < 0 || index >= 64) return 1;
        pid_t pid = driver_jobs[index];
        driver_jobs[index] = 0;
        return driver_wait(pid, 0);
    }
    if (!strcmp(op, "tree")) return !driver_tree(a, b, index != 0);
    if (!strcmp(op, "executable")) return access(a, X_OK) != 0;
    if (!strcmp(op, "same-input")) return !driver_same_input(a, b);
    if (!strcmp(op, "owned")) return driver_owned(a, stamp) < 0;
    if (!strcmp(op, "publish-js")) return driver_publish(a, b, "main.mjs", NULL);
    if (!strcmp(op, "publish")) return driver_publish(a, b, index ? "main.ll" : "naxus", NULL);
    if (!strcmp(op, "clean")) {
        int prior = driver_owned(a, stamp);
        if (prior < 0) return 1;
        if (!prior) return 0;
        return unlink(a) || unlink(stamp);
    }
    if (!strcmp(op, "doctor")) {
        char lib[PATH_MAX];
        if (!driver_join(lib, a, "lib/libnaxus_llvm.dylib")) return 1;
        void *handle = dlopen(lib, RTLD_NOW | RTLD_LOCAL);
        if (!handle) return 1;
        const char *(*get_version)(void) = dlsym(handle, "nx_llvm_version_v1");
        if (!get_version || strcmp(get_version(), "20.1.8") || !dlsym(handle, "nx_llvm_emit_v2")) return 1;
        char *argv[] = {"/usr/bin/clang", "--version", NULL};
        pid_t child;
        if (posix_spawn(&child, argv[0], NULL, NULL, argv, environ)) return 1;
        int status;
        return waitpid(child, &status, 0) != child || status;
    }
    if (!strcmp(op, "command")) return driver_command(a, b);
    if (!strcmp(op, "task")) {
        if (fflush(stdout) == EOF) return 1;
        return driver_exec(a, b, index, 0, 0, 1);
    }
    if (!strcmp(op, "run")) return driver_exec(a, b, index, 0, 0, index != 0);
    if (!strcmp(op, "capture")) return driver_exec(a, b, 0, 1, index, 0);
    if (!strcmp(op, "remove-write")) {
        int fd = open(a, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
        if (fd < 0) return 1;
        struct stat st;
        int failed = fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_nlink != 1 ||
                     fchmod(fd, st.st_mode & 0555);
        return close(fd) || failed;
    }
#else
    (void)stamp;
    (void)index;
#endif
    return 1;
}
