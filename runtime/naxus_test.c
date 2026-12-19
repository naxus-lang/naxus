// A test process owns one DI graph and one assertion status.
#include "naxus_string.h"
#include <stdint.h>
#include <stdatomic.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static _Atomic int failed;
static int64_t value(const char *key) {
    const char *s = getenv(key);
    return s ? strtoll(s, NULL, 10) : 0;
}
int64_t nx_test_id(void) { return value("NAXUS_CASE"); }
double nx_test_status(void) { return failed; }
int64_t nx_test_exit(void) { return value("NAXUS_APP_EXIT"); }
int64_t nx_test_port(void) { return value("NAXUS_APP_PORT"); }
const NaxusString *nx_test_stdout(void) {
    static NaxusString view;
    if (view.data) return &view;
    const char *path = getenv("NAXUS_APP_STDOUT");
    FILE *input = path ? fopen(path, "rb") : NULL;
    if (!input || fseek(input, 0, SEEK_END)) exit(2);
    long length = ftell(input);
    if (length < 0 || fseek(input, 0, SEEK_SET)) exit(2);
    char *data = malloc((size_t)length + 1);
    if (!data || fread(data, 1, length, input) != (size_t)length || fclose(input)) exit(2);
    while (length && (data[length-1] == '\n' || data[length-1] == '\r')) length--;
    data[length] = 0;
    view.data = data;
    view.len = length;
    return &view;
}
void nx_test_fail(const NaxusString *message) {
    failed = 1;
    fprintf(stderr, "%.*s\n", (int)message->len, message->data);
}
static _Atomic int64_t counts[4096];
int64_t nx_test_hits(int64_t id) {
    if (id < 0 || id >= 4096) exit(2);
    return counts[id];
}
void nx_test_hit(int64_t id) {
    if (id < 0 || id >= 4096) exit(2);
    counts[id]++;
}
void nx_test_unstubbed(const NaxusString *name) {
    fprintf(stderr, "Unexpected mock call: %.*s\n", (int)name->len, name->data);
    exit(1);
}
// Each child writes only its first hit per probe.
static void cover(int64_t id) {
    static unsigned char *seen;
    static size_t size;
    if (id < 0 || id > 100000000) exit(2);
    if ((size_t)id >= size) {
        size_t next = (size_t)id + 1024;
        void *p = realloc(seen, next);
        if (!p) exit(2);
        seen = p;
        memset(seen + size, 0, next - size);
        size = next;
    }
    if (seen[id]) return;
    const char *file = getenv("NAXUS_COVERAGE");
    FILE *log = file ? fopen(file, "a") : NULL;
    if (!log || fprintf(log, "%lld\n", (long long)id) < 0 || fclose(log)) exit(2);
    seen[id] = 1;
}
void nx_test_cover(int64_t id) {
    static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
    pthread_mutex_lock(&lock);
    cover(id);
    pthread_mutex_unlock(&lock);
}

static long http_status;
int64_t nx_test_http_status(void) {
    if (http_status == 0) {
        fprintf(stderr, "TestApp.status() requires TestApp.get() first\n");
        exit(1);
    }
    return http_status;
}

#ifdef NX_TEST_HTTP
#include <curl/curl.h>
// Retain response views for the lifetime of this single-case process.
static size_t append_body(char *data, size_t size, size_t count, void *ctx) {
    NaxusString *view = ctx;
    if (size && count > (SIZE_MAX - view->len - 1) / size) return 0;
    size_t n = size * count;
    char *buf = realloc((void *)view->data, view->len + n + 1);
    if (!buf) return 0;
    memcpy(buf + view->len, data, n);
    view->len += n;
    buf[view->len] = 0;
    view->data = buf;
    return n;
}
const NaxusString *nx_test_get(const NaxusString *path) {
    char url[8192];
    long long port = nx_test_port();
    if (!port || !path->len || path->data[0] != '/' || path->len > sizeof(url) - 64 ||
        memchr(path->data, 0, path->len)) {
        fprintf(stderr, "TestApp.get() requires an absolute request path\n");
        exit(1);
    }
    snprintf(url, sizeof(url), "http://127.0.0.1:%lld%.*s", port, (int)path->len, path->data);
    CURL *client = curl_easy_init();
    NaxusString *view = calloc(1, sizeof(*view));
    if (!client || !view) exit(2);
    curl_easy_setopt(client, CURLOPT_URL, url);
    curl_easy_setopt(client, CURLOPT_PROXY, "");
    curl_easy_setopt(client, CURLOPT_WRITEFUNCTION, append_body);
    curl_easy_setopt(client, CURLOPT_WRITEDATA, view);
    CURLcode rc = curl_easy_perform(client);
    if (rc != CURLE_OK) {
        fprintf(stderr, "TestApp.get: %s\n", curl_easy_strerror(rc));
        exit(1);
    }
    curl_easy_getinfo(client, CURLINFO_RESPONSE_CODE, &http_status);
    curl_easy_cleanup(client);
    if (!view->data) view->data = "";
    return view;
}
#endif
