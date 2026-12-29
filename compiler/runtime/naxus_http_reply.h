#pragma once
#include "naxus_string.h"
#include <stdio.h>
#include <string.h>

// Both listeners own the output. The old callback writes only the prefix.
// Never read a frame from a pointer returned by that ABI.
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
        char *fields;
        size_t field_bytes;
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

// Pre-dispatch errors and the Rust compiler's three-field callbacks do not
// run the Native application entry point. Adapt borrowed values only here,
// never replace a prepared response, even when its type or body is absent.
static inline NxHttpResponse nx_http_unframed(const NxHttpResponse *raw, int error, int web) {
    static NaxusString plain = {"text/plain", sizeof("text/plain") - 1};
    NxHttpResponse view = {0};
    int code = error;
    if (!code && raw && raw->status >= (web ? 200 : 100) && raw->status < 600) {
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
