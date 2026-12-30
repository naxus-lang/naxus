// Bounded transfers. Registry calls do not follow redirects. Only the
// explicit unauthenticated HTTPS download can follow HTTPS redirects.
// The caller supplies the allowed
// origin for authenticated uploads and decides the maximum body size.
#include "naxus_file_kind.h"
#include <dlfcn.h>
#include <fcntl.h>
#include <stdio.h>
#include <unistd.h>
#include <curl/curl.h>

typedef struct { FILE *out; size_t remaining; } FileSink;
static size_t receive_data(char *bytes, size_t size, size_t count, void *ctx) {
    FileSink *sink = ctx;
    size_t n = size * count;
    if (n > sink->remaining) return 0;
    sink->remaining -= n;
    return sink->out ? fwrite(bytes, 1, n, sink->out) : n;
}

static int64_t transfer(const NaxusString *address, const NaxusString *filename, int64_t maximum,
                        const NaxusString *expected, const NaxusString *bearer, int exclusive, int follow) {
    char url[PATH_MAX], path[PATH_MAX];
    if (!nx_copy_path(url, address) || !nx_copy_path(path, filename) || maximum <= 0) return 1;
    int put = expected != NULL;
    int local = !strncmp(url, "http://127.0.0.1:", 17);
    if (!local && strncmp(url, "https://", 8)) return 1;
    if (follow && (put || local)) return 1;
    const char *host = url + (local ? 17 : 8);
    const char *end = strchr(host, '/');
    if (!end || end == host) return 1;
    if (host + strspn(host, local ? "0123456789" :
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.-:") != end) return 1;
    if (strpbrk(end, "?#\\\r\n") || strstr(end, "/../")) return 1;

    static _Thread_local void *lib;
    if (!lib) lib = dlopen("/usr/lib/libcurl.4.dylib", RTLD_NOW | RTLD_LOCAL);
    if (!lib) return 1;
#define TRANSFER_API(name) __typeof__(&curl_##name) name = dlsym(lib, "curl_" #name); if (!name) return 1
    TRANSFER_API(easy_init);
    TRANSFER_API(easy_setopt);
    TRANSFER_API(easy_perform);
    TRANSFER_API(easy_getinfo);
    TRANSFER_API(easy_cleanup);
    TRANSFER_API(slist_append);
    TRANSFER_API(slist_free_all);
#undef TRANSFER_API
    CURL *handle = easy_init();
    if (!handle) return 1;
    long status = 0;
    int ok = 0;
    size_t limit = (size_t)maximum;
    struct curl_slist *headers = NULL;
    FILE *file = NULL;
    FileSink sink = {NULL, limit};
#define TRANSFER_SET(key, value) if (easy_setopt(handle, CURLOPT_##key, value) != CURLE_OK) goto done
    TRANSFER_SET(URL, url);
    TRANSFER_SET(TIMEOUT, 30L);
    TRANSFER_SET(CONNECTTIMEOUT, 5L);
    TRANSFER_SET(NOSIGNAL, 1L);
    TRANSFER_SET(WRITEFUNCTION, receive_data);
    TRANSFER_SET(WRITEDATA, &sink);
    if (local) { TRANSFER_SET(NOPROXY, "*"); }
    if (follow) {
        TRANSFER_SET(FOLLOWLOCATION, 1L);
        TRANSFER_SET(MAXREDIRS, 4L);
#if LIBCURL_VERSION_NUM >= 0x075500
        TRANSFER_SET(REDIR_PROTOCOLS_STR, "https");
#else
        TRANSFER_SET(REDIR_PROTOCOLS, (long)CURLPROTO_HTTPS);
#endif
    }
    if (put) {
        if (expected->len != (size_t)(end - url) || memcmp(expected->data, url, expected->len) ||
            !bearer->len || bearer->len > 2048) goto done;
        for (size_t i = 0; i < bearer->len; i++)
            if (bearer->data[i] < 33 || bearer->data[i] > 126) goto done;
        char auth[2100];
        snprintf(auth, sizeof auth, "Authorization: Bearer %.*s", (int)bearer->len, bearer->data);
        headers = slist_append(NULL, auth);
        if (!headers) goto done;
        if (exclusive && !slist_append(headers, "If-None-Match: *")) goto done;
        struct stat st;
        int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
        if (fd < 0) goto done;
        if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size > (off_t)limit ||
            !(file = fdopen(fd, "rb"))) { close(fd); goto done; }
        TRANSFER_SET(HTTPHEADER, headers);
        TRANSFER_SET(UPLOAD, 1L);
        TRANSFER_SET(READDATA, file);
        TRANSFER_SET(INFILESIZE_LARGE, (curl_off_t)st.st_size);
    } else {
        file = fopen(path, "wbx");
        if (!file) goto done;
        sink.out = file;
    }
    if (easy_perform(handle) == CURLE_OK &&
        easy_getinfo(handle, CURLINFO_RESPONSE_CODE, &status) == CURLE_OK)
        ok = status == 200 || (put && (status == 201 || status == 204));
done:
#undef TRANSFER_SET
    easy_cleanup(handle);
    slist_free_all(headers);
    if (file && fclose(file)) ok = 0;
    if (!ok && !put && file) unlink(path);
    return !ok;
}

int64_t nx_sys_transfer_get(const NaxusString *url, const NaxusString *file, int64_t maximum) {
    return transfer(url, file, maximum, NULL, NULL, 0, 0);
}

int64_t nx_sys_transfer_https(const NaxusString *url, const NaxusString *file, int64_t maximum) {
    return transfer(url, file, maximum, NULL, NULL, 0, 1);
}

int64_t nx_sys_transfer_put(const NaxusString *url, const NaxusString *file, int64_t maximum,
                            const NaxusString *origin, const NaxusString *token, int64_t exclusive) {
    return transfer(url, file, maximum, origin, token, exclusive != 0, 0);
}
