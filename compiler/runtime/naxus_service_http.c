#include "naxus_application.h"
extern double naxus_http_route_param_match(const Text *, const Text *);
extern double naxus_http_route_param_match_int(const Text *, const Text *);
extern Text *naxus_http_route_param_string(const Text *, const Text *);
extern int64_t naxus_http_route_param_int(const Text *, const Text *);
extern void *naxus_http_parse_query(const Text *);
extern Word nx_app_equal(Context *, Word, Word);
extern Word nx_app_lookup(Context *, Word, Word);

const Response *nx_app_dispatch(void *unused, Response *out, const Request *req) {
    (void)unused;
    *out = (Response){404, NULL, NULL};
    nx_app_invoke(req, out);
    return out;
}
Word nx_app_match(Context *c, Word method, Word path, Word binding) {
    if (!nx_app_equal(c, method, (Word)c->request->method)) return 0;
    if (binding == 1) return naxus_http_route_param_match_int(text(path), c->request->path);
    if (binding == 2) return naxus_http_route_param_match(text(path), c->request->path);
    return nx_app_equal(c, path, (Word)c->request->path);
}
Word nx_app_parameter(Context *c, Word path, Word binding) {
    if (binding == 1) return naxus_http_route_param_int(text(path), c->request->path);
    return (Word)nx_app_keep(c, naxus_http_route_param_string(text(path), c->request->path),
                             naxus_string_free);
}
Word nx_app_request(Context *c) { return (Word)c->request; }
Word nx_app_query(Context *c, Word raw) {
    return (Word)nx_app_keep(c, naxus_http_parse_query(text(raw)), naxus_map_free);
}
Word nx_app_reply(Context *c, Word status, Word body, Word type) {
    c->response->status = number(status);
    if (body && !(c->response->body = naxus_string_dup(text(body)))) nx_app_abort(c);
    if (type && !(c->response->type = naxus_string_dup(text(type)))) nx_app_abort(c);
    return (Word)c->response;
}
