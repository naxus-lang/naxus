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

#ifndef NAXUS_EDITOR_ONLY
#include "naxus_text_batch.h"
__attribute__((destructor)) static void driver_text_close(void) { text_reset(); }

static int driver_join(char *out, const char *dir, const char *name) {
    int n = snprintf(out, PATH_MAX, "%s/%s", dir, name);
    return n > 0 && n < PATH_MAX;
}
static void driver_hex(char *out, const unsigned char *hash) {
    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; ++i)
        sprintf(out + 2 * i, "%02x", hash[i]);
}
static int driver_hash(const char *file, char *out) {
    int fd = open(file, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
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
static int driver_publish(const char *file, const char *stage, const char *leaf) {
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
        const char *items[] = {"main.ll", "main.o", "naxus", "new.stamp",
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

const NaxusString *nx_bootstrap_info(const NaxusString *action, const NaxusString *value,
                                    const NaxusString *more) {
    static _Thread_local char buf[PATH_MAX];
    static _Thread_local NaxusString result;
    static const NaxusString empty = {"", 0};
    char op[PATH_MAX], path[PATH_MAX], other[PATH_MAX];
    if (!argument(op, action)) return &empty;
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
#ifndef NAXUS_EDITOR_ONLY
    else if (!strcmp(op, "text-next")) return text_next(&empty);
    else if (!strcmp(op, "digest")) {
        unsigned char digest[CC_SHA256_DIGEST_LENGTH];
        if (value->len > UINT32_MAX) return &empty;
        CC_SHA256(value->data, (CC_LONG)value->len, digest);
        driver_hex(buf, digest);
    } else if (!argument(path, value) || !argument(other, more)) return &empty;
    else if (!strcmp(op, "hash")) {
        if (!driver_hash(path, buf)) return &empty;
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

static int driver_exec(char *exe, char *cwd, int64_t start, int capture, int64_t timeout_ms) {
    int argc = *_NSGetArgc();
    char **argv = *_NSGetArgv();
    if (start < 0 || start >= argc) return 1;
    char **args = calloc((size_t)argc + 1, sizeof(char *));
    if (!args) return 1;
    args[0] = exe;
    if (start) for (int i = (int)start + 1; i < argc; i++) args[i-start] = argv[i];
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
    char op[PATH_MAX], a[PATH_MAX], b[PATH_MAX], stamp[PATH_MAX];
    if (!argument(op, action)) return 1;
#ifdef NAXUS_DAEMON
    if (!strcmp(op, "budget")) return budget;
    if (!strcmp(op, "next")) return next_request();
    if (!strcmp(op, "hits")) { hits = (int)index; return 0; }
    if (!strcmp(op, "misses")) { misses = (int)index; return 0; }
    if (!strcmp(op, "reply")) { reply((int)index); return 0; }
#endif
#ifndef NAXUS_EDITOR_ONLY
    if (!strncmp(op, "text-", 5)) return text_command(op + 5, file, more, index);
#endif
    if (!strcmp(op, "stderr")) return fwrite(file->data, 1, file->len, stderr) != (size_t)file->len;
    if (!argument(a, file) || !argument(b, more)) return 1;
    if (!strcmp(op, "file")) { struct stat st; return stat(a, &st) || !S_ISREG(st.st_mode); }
#ifndef NAXUS_EDITOR_ONLY
    if (!strcmp(op, "compiler-text")) { nx_text_scratch_open(); return 0; }
    if (!strcmp(op, "get")) return driver_get(a, b, index);
    if (!strcmp(op, "retain")) return driver_retain(a, b);
    if (!strcmp(op, "swap")) return renamex_np(a, b, index ? RENAME_SWAP : RENAME_EXCL) != 0;
    if (!strcmp(op, "test")) {
        char log[PATH_MAX];
        if (!driver_join(log, b, "coverage") || setenv("NAXUS_COVERAGE", log, 1)) return 1;
        return driver_exec(a, "", 0, 0, index);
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
    if (!strcmp(op, "owned")) return driver_owned(a, stamp) < 0;
    if (!strcmp(op, "publish")) return driver_publish(a, b, index ? "main.ll" : "naxus");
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
    if (!strcmp(op, "run")) return driver_exec(a, b, index, 0, 0);
    if (!strcmp(op, "capture")) return driver_exec(a, b, 0, 1, index);
    if (!strcmp(op, "regular")) { struct stat st; return lstat(a, &st) || !S_ISREG(st.st_mode); }
    if (!strcmp(op, "directory")) { struct stat st; return lstat(a, &st) || !S_ISDIR(st.st_mode); }
    if (!strcmp(op, "absent")) { struct stat st; return !lstat(a, &st) || errno != ENOENT; }
#else
    (void)stamp;
    (void)index;
#endif
    return 1;
}
