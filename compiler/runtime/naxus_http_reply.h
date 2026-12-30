#pragma once
#include "naxus_string.h"
#include <stdio.h>
#include <string.h>

#ifdef NX_HTTP_PACKAGE
// The package supplies immutable admission metadata before the first read.
extern const NaxusString *const nx_http_fields[9];
extern const int nx_http_codes[6];
#define NX_INVALID_REQUEST nx_http_codes[0]
#define NX_TOO_LARGE nx_http_codes[1]
#define NX_EXPECTATION nx_http_codes[2]
#define NX_LARGE_HEADERS nx_http_codes[3]
#define NX_DISPATCH_FAILED nx_http_codes[4]
#define NX_UNAVAILABLE nx_http_codes[5]
#endif

// The two listeners own these slots until the last write completes.
// Direct ABI callers without storage keep the original owning convention.
typedef struct {
    NaxusString body, type;
    char media[64];
    int head;
} NxHttpStorage;

enum NxHttpState { NX_HTTP_RAW, NX_HTTP_PREPARED, NX_HTTP_FAILED, NX_HTTP_STREAM };
typedef struct {
    double status;
    NaxusString *body;
    union { NaxusString *type; NaxusString *content_type; };
    struct {
        size_t length;
        enum NxHttpState state;
        int has_length, send_fields;
        char reason[32];
        int rejection_fields;  // Survives the failure handler's separate reply.
        char *fields;
        size_t field_bytes;
        NxHttpStorage *storage;
    } frame;
} NxHttpResponse;

// The package already chose the media type, length and field presence.
// Format bounded bytes only. HEAD suppression happens after this step.
static inline int nx_http_header(char *buf, size_t cap, const NxHttpResponse *out,
                                 const char *connection) {
    const NaxusString *type = out->type;
    if (out->frame.has_length)
        return snprintf(buf, cap, "HTTP/1.1 %d %s\r\n%s%.*s%sContent-Length: %zu\r\nConnection: %s\r\n\r\n",
                        (int)out->status, out->frame.reason, type ? "Content-Type: " : "",
                        type ? (int)type->len : 0, type ? type->data : "", type ? "\r\n" : "",
                        out->frame.length, connection);
    return snprintf(buf, cap, "HTTP/1.1 %d %s\r\n%s%.*s%sConnection: %s\r\n\r\n",
                    (int)out->status, out->frame.reason, type ? "Content-Type: " : "",
                    type ? (int)type->len : 0, type ? type->data : "", type ? "\r\n" : "", connection);
}

// A rejected request has no HttpWire. Borrow only the package metadata.
#ifdef NX_HTTP_PACKAGE
static inline NxHttpResponse nx_http_rejection(int code) {
    NxHttpResponse view = {0};
    view.status = code;
    const NaxusString *type = nx_http_fields[3];
    if (type && type->len <= 1024 && !memchr(type->data, '\r', type->len) &&
        !memchr(type->data, '\n', type->len) && !memchr(type->data, 0, type->len))
        view.type = (NaxusString *)type;
    view.body = (NaxusString *)nx_http_fields[8];
    view.frame.length = view.body->len;
    view.frame.has_length = 1;
    return view;
}
#endif

#ifndef NX_HTTP_PACKAGE
// Rust callbacks have only the three prefix fields.
enum {
    NX_INVALID_REQUEST = 400, NX_TOO_LARGE = 413, NX_EXPECTATION = 417,
    NX_LARGE_HEADERS = 431, NX_DISPATCH_FAILED = 500, NX_UNAVAILABLE = 503
};
static inline NxHttpResponse nx_http_unframed(const NxHttpResponse *raw, int web) {
    static NaxusString plain = {"text/plain", sizeof("text/plain") - 1};
    NxHttpResponse view = {0};
    int code = 0;
    if (raw && raw->status >= (web ? 200 : 100) && raw->status < 600) {
        code = (int)raw->status;
        view.type = raw->type;
        view.body = raw->body;
    }
    if (!code) code = web ? 500 : 404;
    if (!view.type || !view.type->len) view.type = &plain;
    if (view.type->len > 1024 || memchr(view.type->data, '\r', view.type->len) ||
        memchr(view.type->data, '\n', view.type->len)) {
        code = 500;
        view.type = &plain;
        view.body = NULL;
    }
    const char *reason = web ? (code == 200 ? "OK" : "") : (code == 404 ? "Not Found" : "OK");
    view.status = code;
    view.frame.send_fields = code < 500;
    view.frame.has_length = !(web && (code == 204 || code == 304));
    if (!view.frame.has_length) view.body = NULL;
    if (web && code == 204) {
        reason = "No Content";
        view.type = NULL;
    }
    view.frame.length = view.body ? view.body->len : 0;
    snprintf(view.frame.reason, sizeof view.frame.reason, "%s", reason);
    return view;
}

static inline NxHttpResponse nx_http_rejection(int code) {
    NxHttpResponse raw = {.status = code};
    return nx_http_unframed(&raw, 1);
}
#endif
