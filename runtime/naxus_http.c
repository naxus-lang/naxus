#include <stdio.h>
#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <unistd.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <netinet/in.h>
#include <arpa/inet.h>

typedef struct NaxusString {
    const char *data;
    unsigned long len;
} NaxusString;

typedef struct {
    const NaxusString *method;
    const NaxusString *path;
    const NaxusString *query;
    const NaxusString *body;
    void *headers;
} NaxusHttpRequest;

extern void *naxus_map_new(void);
extern void naxus_map_free(void *);
extern void naxus_string_free(NaxusString *);
extern double naxus_map_set_string(void *inst, const NaxusString *key, const NaxusString *val);

typedef struct {
    double status;
    const NaxusString *body;
    const NaxusString *content_type;
} NaxusHttpResponse;

extern NaxusString *naxus_string_from_cstr(const char *s);

typedef const NaxusHttpResponse *(*NaxusHttpHandleFn)(void *inst, NaxusHttpResponse *out, const NaxusHttpRequest *req);

static int parse_request_line(
    const char *buf,
    size_t n,
    char *method_buf,
    size_t method_cap,
    char *path_buf,
    size_t path_cap) {
    const char *line_end = buf;
    while ((size_t)(line_end - buf) < n && *line_end != '\r' && *line_end != '\n') {
        line_end++;
    }
    size_t line_len = (size_t)(line_end - buf);
    if (line_len == 0) {
        return 0;
    }

    size_t i = 0;
    while (i < line_len && buf[i] != ' ') {
        if (i + 1 >= method_cap) {
            return 0;
        }
        method_buf[i] = buf[i];
        i++;
    }
    method_buf[i] = '\0';
    if (i >= line_len || buf[i] != ' ') {
        return 0;
    }
    i++;

    size_t p = 0;
    while (i < line_len && buf[i] != ' ' && buf[i] != '\r' && buf[i] != '\n') {
        if (p + 1 >= path_cap) {
            return 0;
        }
        path_buf[p++] = buf[i++];
    }
    path_buf[p] = '\0';
    if (p == 0) {
        return 0;
    }
    return 1;
}

static void split_path_query(char *path_buf, char *query_buf, size_t query_cap) {
    if (query_cap > 0) {
        query_buf[0] = '\0';
    }
    char *q = strchr(path_buf, '?');
    if (q == NULL) {
        return;
    }
    if (query_cap > 1) {
        snprintf(query_buf, query_cap, "%s", q + 1);
    }
    *q = '\0';
}

static void header_name_lower(char *dst, size_t cap, const char *src, size_t src_len) {
    size_t n = src_len;
    if (n >= cap) {
        n = cap - 1;
    }
    for (size_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)src[i];
        if (c >= 'A' && c <= 'Z') {
            dst[i] = (char)(c - 'A' + 'a');
        } else {
            dst[i] = (char)c;
        }
    }
    dst[n] = '\0';
}

static void fill_headers_from_block(void *map, const char *hdr, size_t hdr_len) {
    if (map == NULL || hdr == NULL || hdr_len == 0) {
        return;
    }
    const char *p = hdr;
    const char *end = hdr + hdr_len;
    while (p < end && (*p == '\r' || *p == '\n')) {
        p++;
    }
    const char *line = p;
    while (line < end) {
        const char *eol = line;
        while (eol < end && *eol != '\n') {
            eol++;
        }
        size_t line_len = (size_t)(eol - line);
        if (line_len > 0 && line[line_len - 1] == '\r') {
            line_len--;
        }
        if (line_len == 0) {
            break;
        }
        const char *colon = memchr(line, ':', line_len);
        if (colon != NULL && colon > line) {
            size_t key_len = (size_t)(colon - line);
            const char *val = colon + 1;
            size_t val_len = line_len - key_len - 1;
            while (val_len > 0 && (*val == ' ' || *val == '\t')) {
                val++;
                val_len--;
            }
            char key_buf[256];
            header_name_lower(key_buf, sizeof(key_buf), line, key_len);
            NaxusString key = { key_buf, strlen(key_buf) };
            NaxusString valstr = { "", 0 };
            char val_buf[1024];
            if (val_len >= sizeof(val_buf)) {
                val_len = sizeof(val_buf) - 1;
            }
            if (val_len > 0) {
                memcpy(val_buf, val, val_len);
                val_buf[val_len] = '\0';
                valstr.data = val_buf;
                valstr.len = val_len;
            }
            naxus_map_set_string(map, &key, &valstr);
        }
        line = eol + 1;
    }
}

static const char *header_body_sep(const char *buf, size_t n) {
    for (size_t i = 0; i + 3 < n; i++) {
        if (buf[i] == '\r' && buf[i + 1] == '\n' && buf[i + 2] == '\r' && buf[i + 3] == '\n') {
            return buf + i + 4;
        }
    }
    return NULL;
}

static int parse_content_length(const char *hdr, size_t hdr_len, size_t *out) {
    const char *key = "Content-Length:";
    const char *p = hdr;
    while ((size_t)(p - hdr) + strlen(key) <= hdr_len) {
        if (strncasecmp(p, key, strlen(key)) == 0) {
            p += strlen(key);
            while (p < hdr + hdr_len && (*p == ' ' || *p == '\t')) {
                p++;
            }
            char *end = NULL;
            long v = strtol(p, &end, 10);
            if (end == p || v < 0) {
                return 0;
            }
            *out = (size_t)v;
            return 1;
        }
        const char *nl = memchr(p, '\n', (size_t)(hdr + hdr_len - p));
        if (nl == NULL) {
            break;
        }
        p = nl + 1;
    }
    return 0;
}

static long long route_param_int_cstr(const char *pattern, const char *path) {
    if (pattern == NULL || path == NULL) {
        return -1;
    }
    const char *colon = strrchr(pattern, ':');
    if (colon == NULL || colon <= pattern || colon[-1] != '/') {
        return strcmp(pattern, path) == 0 ? 0 : -1;
    }
    size_t prefix_len = (size_t)(colon - pattern);
    if (strncmp(pattern, path, prefix_len) != 0) {
        return -1;
    }
    const char *param = path + prefix_len;
    if (*param == '\0') {
        return -1;
    }
    if (strchr(param, '/') != NULL) {
        return -1;
    }
    char *end = NULL;
    long long v = strtoll(param, &end, 10);
    if (end == param || *end != '\0') {
        return -1;
    }
    return v;
}

long long naxus_http_route_param_int(const NaxusString *pattern, const NaxusString *path) {
    if (pattern == NULL || path == NULL || pattern->data == NULL || path->data == NULL) {
        return -1;
    }
    return route_param_int_cstr(pattern->data, path->data);
}

static int route_param_segment_ok(const char *pattern, const char *path) {
    if (pattern == NULL || path == NULL) {
        return 0;
    }
    const char *colon = strrchr(pattern, ':');
    if (colon == NULL || colon <= pattern || colon[-1] != '/') {
        return strcmp(pattern, path) == 0;
    }
    size_t prefix_len = (size_t)(colon - pattern);
    if (strncmp(pattern, path, prefix_len) != 0) {
        return 0;
    }
    const char *param = path + prefix_len;
    if (*param == '\0' || strchr(param, '/') != NULL) {
        return 0;
    }
    return 1;
}

static int route_param_segment_copy(const char *pattern, const char *path, char *buf, size_t cap) {
    if (buf == NULL || cap == 0 || !route_param_segment_ok(pattern, path)) {
        if (cap > 0) {
            buf[0] = '\0';
        }
        return 0;
    }
    const char *colon = strrchr(pattern, ':');
    const char *param = path + (size_t)(colon - pattern);
    size_t n = strlen(param);
    if (n >= cap) {
        n = cap - 1;
    }
    memcpy(buf, param, n);
    buf[n] = '\0';
    return 1;
}

double naxus_http_route_param_match(const NaxusString *pattern, const NaxusString *path) {
    if (pattern == NULL || path == NULL || pattern->data == NULL || path->data == NULL) {
        return 0.0;
    }
    return route_param_segment_ok(pattern->data, path->data) ? 1.0 : 0.0;
}

double naxus_http_route_param_match_int(const NaxusString *pattern, const NaxusString *path) {
    if (pattern == NULL || path == NULL || pattern->data == NULL || path->data == NULL) {
        return 0.0;
    }
    return route_param_int_cstr(pattern->data, path->data) >= 0 ? 1.0 : 0.0;
}

NaxusString *naxus_http_route_param_string(const NaxusString *pattern, const NaxusString *path) {
    static char buf[512];
    if (pattern == NULL || path == NULL || pattern->data == NULL || path->data == NULL) {
        return naxus_string_from_cstr("");
    }
    if (!route_param_segment_copy(pattern->data, path->data, buf, sizeof(buf))) {
        return naxus_string_from_cstr("");
    }
    return naxus_string_from_cstr(buf);
}

void *naxus_http_parse_query(const NaxusString *query) {
    void *map = naxus_map_new();
    if (query == NULL || query->data == NULL || query->len == 0) {
        return map;
    }
    char work[1024];
    size_t n = query->len;
    if (n >= sizeof(work)) {
        n = sizeof(work) - 1;
    }
    memcpy(work, query->data, n);
    work[n] = '\0';
    char *p = work;
    while (p != NULL && *p != '\0') {
        char *amp = strchr(p, '&');
        if (amp != NULL) {
            *amp = '\0';
        }
        char *eq = strchr(p, '=');
        char key_buf[256];
        char val_buf[512];
        if (eq == NULL) {
            snprintf(key_buf, sizeof(key_buf), "%s", p);
            val_buf[0] = '\0';
        } else {
            *eq = '\0';
            snprintf(key_buf, sizeof(key_buf), "%s", p);
            snprintf(val_buf, sizeof(val_buf), "%s", eq + 1);
        }
        NaxusString key = { key_buf, strlen(key_buf) };
        NaxusString val = { val_buf, strlen(val_buf) };
        naxus_map_set_string(map, &key, &val);
        if (amp == NULL) {
            break;
        }
        p = amp + 1;
    }
    return map;
}

static int parse_http_url(
    const char *url,
    char *host,
    size_t host_cap,
    uint16_t *port,
    char *path,
    size_t path_cap) {
    const char *p = url;
    if (strncmp(p, "http://", 7) != 0) {
        return 0;
    }
    p += 7;
    const char *slash = strchr(p, '/');
    const char *host_end = slash != NULL ? slash : p + strlen(p);
    const char *colon = memchr(p, ':', (size_t)(host_end - p));
    size_t host_len;
    if (colon != NULL && colon < host_end) {
        host_len = (size_t)(colon - p);
        char port_buf[8];
        size_t plen = (size_t)(host_end - colon - 1);
        if (plen >= sizeof(port_buf)) {
            return 0;
        }
        memcpy(port_buf, colon + 1, plen);
        port_buf[plen] = '\0';
        *port = (uint16_t)atoi(port_buf);
    } else {
        host_len = (size_t)(host_end - p);
        *port = 80;
    }
    if (host_len == 0 || host_len >= host_cap) {
        return 0;
    }
    memcpy(host, p, host_len);
    host[host_len] = '\0';
    if (slash == NULL || slash[1] == '\0') {
        snprintf(path, path_cap, "/");
    } else {
        snprintf(path, path_cap, "%s", slash);
    }
    return 1;
}

NaxusString *naxus_http_get(const NaxusString *url) {
    if (url == NULL || url->data == NULL) {
        return naxus_string_from_cstr("");
    }
    char host[256];
    char path[512];
    uint16_t port = 80;
    if (!parse_http_url(url->data, host, sizeof(host), &port, path, sizeof(path))) {
        return naxus_string_from_cstr("");
    }
    int sock = socket(AF_INET, SOCK_STREAM, 0);
    if (sock < 0) {
        return naxus_string_from_cstr("");
    }
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    if (inet_pton(AF_INET, host, &addr.sin_addr) != 1) {
        close(sock);
        return naxus_string_from_cstr("");
    }
    if (connect(sock, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        close(sock);
        return naxus_string_from_cstr("");
    }
    char req[768];
    int req_len = snprintf(
        req,
        sizeof(req),
        "GET %s HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n\r\n",
        path,
        host);
    if (req_len <= 0 || (size_t)req_len >= sizeof(req)) {
        close(sock);
        return naxus_string_from_cstr("");
    }
    if (send(sock, req, (size_t)req_len, 0) < 0) {
        close(sock);
        return naxus_string_from_cstr("");
    }
    static char resp[4096];
    ssize_t n = recv(sock, resp, sizeof(resp) - 1, 0);
    close(sock);
    if (n <= 0) {
        return naxus_string_from_cstr("");
    }
    resp[n] = '\0';
    const char *sep = strstr(resp, "\r\n\r\n");
    if (sep == NULL) {
        return naxus_string_from_cstr("");
    }
    return naxus_string_from_cstr(sep + 4);
}

// A disconnected peer must not bypass response cleanup.
static int send_all(int fd, const char *data, size_t n) {
    int flags = 0;
#ifdef MSG_NOSIGNAL
    flags = MSG_NOSIGNAL;
#endif
    while (n) {
        ssize_t written = send(fd, data, n, flags);
        if (written < 0 && errno == EINTR) continue;
        if (written <= 0) return 0;
        data += written;
        n -= (size_t)written;
    }
    return 1;
}

static void send_response(
    int fd,
    int code,
    const char *status,
    const char *content_type,
    const char *body,
    size_t body_len) {
    const char *ctype = content_type;
    if (ctype == NULL || ctype[0] == '\0') {
        ctype = "text/plain";
    }
    char hdr[384];
    int hlen = snprintf(
        hdr,
        sizeof(hdr),
        "HTTP/1.1 %d %s\r\nContent-Type: %s\r\nContent-Length: %zu\r\nConnection: close\r\n\r\n",
        code,
        status,
        ctype,
        body_len);
    if (hlen <= 0 || (size_t)hlen >= sizeof hdr) return;
    if (send_all(fd, hdr, (size_t)hlen) && body) send_all(fd, body, body_len);
}

double naxus_http_serve(double port, void *inst, NaxusHttpHandleFn handle) {
    if (handle == NULL || inst == NULL) {
        fprintf(stderr, "naxus_http_serve: handler または instance が NULL です\n");
        return 1.0;
    }
    int srv = socket(AF_INET, SOCK_STREAM, 0);
    if (srv < 0) {
        perror("socket");
        return 1.0;
    }
    int opt = 1;
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons((uint16_t)(int)port);

    if (bind(srv, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        perror("bind");
        close(srv);
        return 1.0;
    }
    if (listen(srv, 8) < 0) {
        perror("listen");
        close(srv);
        return 1.0;
    }

    for (;;) {
        int cli = accept(srv, NULL, NULL);
        if (cli < 0) {
            perror("accept");
            continue;
        }
#ifdef SO_NOSIGPIPE
        int suppress_pipe = 1;
        setsockopt(cli, SOL_SOCKET, SO_NOSIGPIPE, &suppress_pipe, sizeof suppress_pipe);
#endif
        // TCP may split the headers and body across several reads.
        struct timeval timeout = { .tv_sec = 5 };
        setsockopt(cli, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
        char buf[2048 + 4096];
        size_t n = 0;
        const char *sep = NULL;
        while (n < 2047 && sep == NULL) {
            ssize_t count = recv(cli, buf + n, 2047 - n, 0);
            if (count <= 0) break;
            n += (size_t)count;
            sep = header_body_sep(buf, n);
        }
        if (sep == NULL) {
            close(cli);
            continue;
        }
        buf[n] = '\0';
        size_t hdr_len = (size_t)(sep - buf);
        size_t content_len = n - hdr_len;
        parse_content_length(buf, hdr_len, &content_len);
        if (content_len > 4095) {
            send_response(cli, 413, "Content Too Large", NULL, "", 0);
            close(cli);
            continue;
        }
        while (n < hdr_len + content_len) {
            ssize_t count = recv(cli, buf + n, hdr_len + content_len - n, 0);
            if (count <= 0) break;
            n += (size_t)count;
        }
        if (n < hdr_len + content_len) {
            close(cli);
            continue;
        }
        buf[hdr_len + content_len] = '\0';

        char method_buf[32];
        char path_buf[512];
        char query_buf[512];
        if (!parse_request_line(buf, (size_t)n, method_buf, sizeof(method_buf), path_buf, sizeof(path_buf))) {
            static const char bad[] = "Bad Request";
            send_response(cli, 400, "Bad Request", NULL, bad, sizeof(bad) - 1);
            close(cli);
            continue;
        }

        split_path_query(path_buf, query_buf, sizeof(query_buf));
        NaxusString method_str = { method_buf, strlen(method_buf) };
        NaxusString path_str = { path_buf, strlen(path_buf) };
        NaxusString query_str = { query_buf, strlen(query_buf) };
        NaxusString body_str = { sep, content_len };
        void *headers_map = naxus_map_new();
        const char *first_nl = memchr(buf, '\n', hdr_len);
        if (first_nl != NULL) {
            const char *hdr_start = first_nl + 1;
            fill_headers_from_block(headers_map, hdr_start, (size_t)(sep - hdr_start));
        }
        NaxusHttpRequest req = {
            &method_str,
            &path_str,
            &query_str,
            &body_str,
            headers_map,
        };

        NaxusHttpResponse response = {0};
        const NaxusHttpResponse *resp = handle(inst, &response, &req);
        int code = 404;
        const char *status = "Not Found";
        const char *body = "";
        size_t body_len = 0;
        const char *content_type = NULL;
        if (resp != NULL) {
            code = (int)resp->status;
            if (code >= 100 && code < 600) {
                if (code == 200) {
                    status = "OK";
                } else if (code == 404) {
                    status = "Not Found";
                } else {
                    status = "OK";
                }
            }
            if (resp->body != NULL && resp->body->data != NULL) {
                body = resp->body->data;
                body_len = resp->body->len;
            }
            if (resp->content_type != NULL && resp->content_type->data != NULL) {
                content_type = resp->content_type->data;
            }
        }
        send_response(cli, code, status, content_type, body, body_len);
        naxus_string_free((NaxusString *)response.body);
        naxus_string_free((NaxusString *)response.content_type);
        naxus_map_free(headers_map);
        close(cli);
    }
    close(srv);
    return 0.0;
}