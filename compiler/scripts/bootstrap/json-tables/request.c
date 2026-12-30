// Link the generated SDK reader to the request arena without a listener.
// Only the caller and storage layout are supplied by this test.
#include "naxus_application.h"
#include "naxus_wire.h"
#include <stdio.h>

extern int tested_reader(const Text *, size_t, int, int64_t *);

typedef struct NaxusJsonValue Json;
extern Json *naxus_json_parse_value(const char *);
extern void naxus_json_free(Json *);
extern int naxus_json_fill_list_int(const Json *, void *);
extern int naxus_json_fill_map_int(const Json *, void *);
extern void *naxus_list_int_new(void);
extern long long naxus_list_int_get(void *, long long);
extern void naxus_list_int_free(void *);
extern void *naxus_map_new(void);
extern long long naxus_map_get_int(void *, const Text *);

static void collection(const char *raw) {
    Json *doc = naxus_json_parse_value(raw);
    const Text key = {"n", 1};
    int map = raw[0] == '{';
    void *dest = map ? naxus_map_new() : naxus_list_int_new();
    int status = map ? naxus_json_fill_map_int(doc, dest) : naxus_json_fill_list_int(doc, dest);
    if (status) puts("invalid");
    else printf("%lld\n", map ? naxus_map_get_int(dest, &key) : naxus_list_int_get(dest, 1));
    if (map) naxus_map_free(dest);
    else naxus_list_int_free(dest);
    naxus_json_free(doc);
}

Word nx_application_body(Context *c) {
    static const Text list = {"tags", 4}, number = {"n", 1};
    static const Field fields[] = {{&list, 0, NX_STRINGS}, {&number, sizeof(Word), NX_INT}};
    static const Text initial = {"7e1", 3};
    static const Text *const rules[] = {NULL, &initial};
    Word *row = (Word *)nx_app_decode_checked(c, (Word)c->request->body,
        (Word)fields, 2, (Word)tested_reader, (Word)rules);
    if (c->valid) printf("%lld\n", (long long)row[1]);
    else puts("invalid");
    return 0;
}

int main(int argc, char **argv) {
    if (argc > 1 && !strcmp(argv[1], "--parse")) {
        for (int i = 2; i < argc; ++i) {
            Json *doc = naxus_json_parse_value(argv[i]);
            puts(doc ? "ok" : "invalid");
            naxus_json_free(doc);
        }
        return 0;
    }
    if (argc > 1 && !strcmp(argv[1], "--collections")) {
        for (int i = 2; i < argc; ++i) collection(argv[i]);
        return 0;
    }
    for (int i = 1; i < argc; ++i) {
        Text json = {argv[i], strlen(argv[i])};
        Request req = {.body = &json};
        if (nx_app_invoke(&req, NULL)) return 1;
    }
    return 0;
}
