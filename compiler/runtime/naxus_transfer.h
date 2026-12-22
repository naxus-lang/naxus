// Bounded single-origin transfers for the macOS development SDK. Load the
// system library only on explicit requests. Never follow redirects.
#pragma once
#include <curl/curl.h>

typedef struct { FILE *out; size_t remaining; } DriverSink;
static size_t driver_receive(char *bytes, size_t size, size_t count, void *ctx) {
    DriverSink *sink = ctx;
    size_t n = size * count;
    if (n > sink->remaining) return 0;
    sink->remaining -= n;
    return sink->out ? fwrite(bytes, 1, n, sink->out) : n;
}

static int driver_transfer(const char *url, const char *path, int put, int metadata) {
    int local = !strncmp(url, "http://127.0.0.1:", 17);
    if (!local && strncmp(url, "https://", 8)) return 1;
    const char *host = url + (local ? 17 : 8);
    const char *end = strchr(host, '/');
    if (!end || end == host || strncmp(end, "/v1/", 4)) return 1;
    if (host + strspn(host, local ? "0123456789" :
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.-:") != end) return 1;
    if (strpbrk(end, "?#\\\r\n") || strstr(end, "/../")) return 1;

    static void *lib;
    if (!lib) lib = dlopen("/usr/lib/libcurl.4.dylib", RTLD_NOW | RTLD_LOCAL);
    if (!lib) return 1;
#define DRIVER_API(name) __typeof__(&curl_##name) name = dlsym(lib, "curl_" #name); if (!name) return 1
    DRIVER_API(easy_init);
    DRIVER_API(easy_setopt);
    DRIVER_API(easy_perform);
    DRIVER_API(easy_getinfo);
    DRIVER_API(easy_cleanup);
    DRIVER_API(slist_append);
    DRIVER_API(slist_free_all);
#undef DRIVER_API
    CURL *handle = easy_init();
    if (!handle) return 1;
    long status = 0;
    int ok = 0;
    size_t limit = metadata ? 256 * 1024 : 16 * 1024 * 1024;
    struct curl_slist *headers = NULL;
    FILE *file = NULL;
    DriverSink sink = {NULL, limit};
#define DRIVER_SET(key, value) if (easy_setopt(handle, CURLOPT_##key, value) != CURLE_OK) goto done
    DRIVER_SET(URL, url);
    DRIVER_SET(TIMEOUT, 30L);
    DRIVER_SET(CONNECTTIMEOUT, 5L);
    DRIVER_SET(NOSIGNAL, 1L);
    DRIVER_SET(WRITEFUNCTION, driver_receive);
    DRIVER_SET(WRITEDATA, &sink);
    if (local) { DRIVER_SET(NOPROXY, "*"); }
    if (put) {
        const char *origin = getenv("NAXUS_REGISTRY_URL"), *token = getenv("NAXUS_REGISTRY_TOKEN");
        if (!origin || strlen(origin) != (size_t)(end-url) || strncmp(origin,url,end-url) ||
            !token || !*token || strlen(token) > 2048) goto done;
        for (const unsigned char *c = (const unsigned char *)token; *c; ++c)
            if (*c < 33 || *c > 126) goto done;
        char auth[2100];
        snprintf(auth, sizeof auth, "Authorization: Bearer %s", token);
        headers = slist_append(NULL, auth);
        if (!headers) goto done;
        if (metadata && !slist_append(headers, "If-None-Match: *")) goto done;
        struct stat st;
        int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
        if (fd < 0) goto done;
        if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size > (off_t)limit ||
            !(file = fdopen(fd, "rb"))) { close(fd); goto done; }
        DRIVER_SET(HTTPHEADER, headers);
        DRIVER_SET(UPLOAD, 1L);
        DRIVER_SET(READDATA, file);
        DRIVER_SET(INFILESIZE_LARGE, (curl_off_t)st.st_size);
    } else {
        file = fopen(path, "wbx");
        if (!file) goto done;
        sink.out = file;
    }
    if (easy_perform(handle) == CURLE_OK &&
        easy_getinfo(handle, CURLINFO_RESPONSE_CODE, &status) == CURLE_OK)
        ok = status == 200 || (put && (status == 201 || status == 204));
done:
#undef DRIVER_SET
    easy_cleanup(handle);
    slist_free_all(headers);
    if (file && fclose(file)) ok = 0;
    if (!ok && !put && file) unlink(path);
    return !ok;
}
