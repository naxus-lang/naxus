// Exercise the generated callback in a single process without opening a port.
#define naxus_http_serve unused_serve
#include "../runtime/naxus_http.c"
#undef naxus_http_serve

static void request(void *ctx, NaxusHttpHandleFn handle, const char *method,
                    const char *path, const char *body) {
    NaxusString verb = {method, strlen(method)}, url = {path, strlen(path)};
    NaxusString data = {body, strlen(body)}, empty = {"", 0};
    NaxusHttpRequest req = {&verb, &url, &empty, &data, NULL};
    const NaxusHttpResponse *res = handle(ctx, &req);
    printf("%.0f %.*s\n", res->status, (int)res->body->len, res->body->data);
}

double naxus_http_serve(double port, void *ctx, NaxusHttpHandleFn handle) {
    (void)port;
    request(ctx, handle, "POST", "/articles/pair", "reject");
    request(ctx, handle, "GET", "/articles/status", "");
    request(ctx, handle, "POST", "/articles/pair", "accept");
    request(ctx, handle, "GET", "/articles/status", "");
    return 0;
}
