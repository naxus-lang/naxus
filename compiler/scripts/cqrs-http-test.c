// Exercise the generated callback in a single process without opening a port.
#define naxus_http_serve unused_serve
#include "../runtime/naxus_http.c"
#undef naxus_http_serve

static void request(void *ctx, NaxusHttpHandleFn handle, const char *method,
                    const char *path, const char *body) {
    NaxusString verb = {method, strlen(method)}, url = {path, strlen(path)};
    NaxusString data = {body, strlen(body)}, empty = {"", 0};
    NaxusHttpRequest req = {&verb, &url, &empty, &data, NULL};
    NaxusHttpResponse out = {0};
    const NaxusHttpResponse *res = handle(ctx, &out, &req);
    printf("%.0f %.*s\n", res->status, res->body ? (int)res->body->len : 0, res->body ? res->body->data : "");
    naxus_string_free((NaxusString *)out.body);
    naxus_string_free((NaxusString *)out.content_type);
}

double naxus_http_serve(double port, void *ctx, NaxusHttpHandleFn handle) {
    (void)port;
    request(ctx, handle, "POST", "/articles/pair", "reject");
    request(ctx, handle, "GET", "/articles/status", "");
    request(ctx, handle, "POST", "/articles/pair", "accept");
    request(ctx, handle, "GET", "/articles/status", "");
    const char *create = "{\"slug\":\"nx\",\"title\":\"123\",\"description\":\"test\",\"body\":\"text\"}";
    const char *update = "{\"slug\":\"nx\",\"title\":\"Naxus's \\\"記事\\\"\",\"description\":\"test\",\"body\":\"a\\nb\",\"version\":1}";
    request(ctx, handle, "POST", "/articles", create);
    request(ctx, handle, "POST", "/articles/update", update);
    request(ctx, handle, "POST", "/articles/update", update);
    request(ctx, handle, "GET", "/articles/missing", "");
    request(ctx, handle, "POST", "/articles", create); // duplicate slug
    request(ctx, handle, "GET", "/articles/nx", "");
    request(ctx, handle, "GET", "/articles", "");
    request(ctx, handle, "POST", "/articles", "{}");
    request(ctx, handle, "POST", "/articles",
            "{\"slug\":\"utf8\",\"title\":\"A日𐐀\",\"description\":\"test\",\"body\":\"text\"}");
    request(ctx, handle, "GET", "/articles/utf8", "");
    return 0;
}
