// Test-only syscall interposition, including failures after partial progress.
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "../../runtime/naxus_string.h"

static int descriptors, reads, writes, names;

static int option(const char *name) {
    const char *mode = getenv("IO_FAULT");
    return mode && !strcmp(mode, name);
}

static int start_file(const char *path, int flags, int mode) {
    if (option("denied")) { errno = EACCES; return -1; }
    return open(path, flags, mode);
}

static int opened(int fd) {
    if (fd >= 0) ++descriptors;
    return fd;
}

static int end_file(int fd) {
    int rc = close(fd);
    if (!rc) --descriptors;
    if (option("close")) { errno = EIO; return -1; }
    return rc;
}

static int end_directory(DIR *d) {
    int rc = closedir(d);
    if (!rc) --descriptors;
    return rc;
}

static ssize_t take(int fd, void *buf, size_t len) {
    if (option("read") && reads++ == 1) { errno = EIO; return -1; }
    if (option("short") && !reads++) { errno = EINTR; return -1; }
    if ((option("short") || option("read")) && len > 1) len = 1;
    return read(fd, buf, len);
}

static ssize_t put(int fd, const void *buf, size_t len) {
    if (option("zero")) return 0;
    if (option("write") && writes++ == 1) { errno = EIO; return -1; }
    if (option("short") && !writes++) { errno = EINTR; return -1; }
    if ((option("short") || option("write")) && len > 1) len = 1;
    return write(fd, buf, len);
}

static struct dirent *next_entry(DIR *dir) {
    if (option("list") && names == 1) { errno = EIO; return NULL; }
    struct dirent *e = readdir(dir);
    if (e && strcmp(e->d_name, ".") && strcmp(e->d_name, "..")) ++names;
    return e;
}

#define open(...) opened(start_file(__VA_ARGS__))
#define mkstemp(path) opened(mkstemp(path))
#define close end_file
#define closedir end_directory
#define read take
#define write put
#define readdir next_entry
#include "../../runtime/naxus_io.c"

const NaxusString *test_case(void) {
    static NaxusString mode;
    const char *name = getenv("IO_CASE");
    mode = (NaxusString){name, strlen(name)};
    return &mode;
}
int64_t *test_new(int64_t id) {
    int64_t *p = malloc(sizeof(*p));
    if (!p) return NULL;
    *p = id;
    return p;
}
int64_t test_id(int64_t *p) { return *p; }
void test_drop(int64_t *p) {
    printf("drop %lld\n", (long long)*p);
    free(p);
}

__attribute__((destructor)) static void report(void) {
    fprintf(stderr, "descriptors=%d\n", descriptors);
}
