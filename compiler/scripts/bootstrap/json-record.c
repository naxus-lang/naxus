// Exercise the request lifetime and failure path without binding an HTTP port.
#include "naxus_application.h"
#include "naxus_wire.h"
#include <assert.h>
#include <stdio.h>

#define TEXT(s) {s, sizeof(s) - 1}

extern Word nx_app_text_concat(Context *, Word, Word);
extern Word nx_app_text_slice(Context *, Word, Word, Word);
extern Word nx_app_find(Context *, Word, Word, Word, Word);

Word nx_application_body(Context *c) {
    static const Text first = TEXT("first"), second = TEXT("second");
    static const Field fields[] = {{&first, 0, 4}, {&second, sizeof(Word), 4}};
    static const Text sample = TEXT("日𠮷\"\\\n\0");
    Word row[] = {nx_app_rows(c), nx_app_rows(c)};
    nx_app_push_text(c, row[1], (Word)&sample);
    Word tag = nx_app_string(c, "repeat");
    for (int i = 0; i < 32; i++) nx_app_push_text(c, row[1], tag);
    const Text *result = text(nx_app_encode(c, (Word)row, (Word)fields, 2, 0));
    char expected[512] = "{\"first\":[],\"second\":[\"日𠮷\\\"\\\\\\u000a\\u0000\"";
    for (int i = 0; i < 32; i++) strcat(expected, ",\"repeat\"");
    strcat(expected, "]}");
    assert(result->len == strlen(expected) && !memcmp(result->data, expected, result->len));

    // Nested list insertion and replacement must copy the child lists.
    static const Text entries = TEXT("entries"), detail = TEXT("detail"), name = TEXT("name");
    static const WireField details[] = {{&name, NX_NULLABLE_TEXT, 0, NULL}};
    static const WireField item[] = {{&first, NX_STRINGS, 0, NULL}, {&detail, NX_RECORD, 1, details}};
    static const WireField page[] = {{&entries, NX_ROWS, 2, item}, {&second, NX_I64, 0, NULL}};
    Word child[] = {0}, original[] = {nx_app_rows(c), (Word)child};
    Word data[] = {nx_app_rows(c), INT64_C(9007199254740993)};
    nx_app_push_record(c, data[0], (Word)original, (Word)item, 2);
    nx_app_push_record(c, data[0], (Word)original, (Word)item, 2);
    child[0] = nx_app_string(c, "");
    nx_app_push_text(c, original[0], tag);
    nx_app_replace_record(c, data[0], 0, (Word)original, (Word)item, 2);
    nx_app_push_text(c, original[0], tag);
    Word *copy = (Word *)nx_app_copy_record(c, nx_app_at(c, data[0], 1), (Word)item, 2);
    nx_app_push_text(c, copy[0], tag);
    const Text *encoded = text(nx_app_encode_tree(c, (Word)data, (Word)page, 2));
    const char *wanted = "{\"entries\":[{\"first\":[\"repeat\"],\"detail\":{\"name\":\"\"}},"
                         "{\"first\":[],\"detail\":{\"name\":null}}],\"second\":9007199254740993}";
    assert(encoded->len == strlen(wanted) && !memcmp(encoded->data, wanted, encoded->len));
    static const Text raw = TEXT("a=x+y&%61=x%2By&empty=&count=100e-2&lo=-2147483648&hi=0x7fffffff&under=-2147483649&over=0x80000000&exp=2147483648e0"), a = TEXT("a"), count = TEXT("count");
    nx_app_pairs_begin(c, (Word)&raw, 1, '&');
    for (size_t i = 0; i < raw.len; ) {
        size_t end = nx_app_find(c, (Word)&raw, i, raw.len, '&');
        size_t key = nx_app_find(c, (Word)&raw, i, end, '=');
        assert(nx_app_pair(c, (Word)&raw, i, key, key + 1, end, 1));
        i = end + 1;
    }
    Word query = nx_app_query_values(c);
    assert(nx_app_query_valid(c, query) && nx_app_query_count(c, query, (Word)&a) == 2);
    assert(!strcmp(bytes(nx_app_query_at(c, query, (Word)&a, 0)), "x y"));
    assert(!strcmp(bytes(nx_app_query_at(c, query, (Word)&a, 1)), "x+y"));
    assert(nx_app_query_int(c, query, (Word)&count) == 1);
    static const Text lo = TEXT("lo"), hi = TEXT("hi"), under = TEXT("under"), over = TEXT("over"), exp = TEXT("exp");
    assert((int64_t)nx_app_query_int(c, query, (Word)&lo) == INT32_MIN);
    assert(nx_app_query_int(c, query, (Word)&hi) == INT32_MAX);
    assert(!strcmp(bytes(nx_app_query_status(c, query, (Word)&lo)), "integer"));
    assert(!strcmp(bytes(nx_app_query_status(c, query, (Word)&under)), "underflow"));
    assert(!strcmp(bytes(nx_app_query_status(c, query, (Word)&over)), "overflow"));
    assert(!strcmp(bytes(nx_app_query_status(c, query, (Word)&exp)), "overflow"));
    static const Field one[] = {{&first, 0, NX_I64}};
    static const Text exact = TEXT("{\"first\":9223372036854775807.0}");
    Word *decoded = (Word *)nx_app_decode(c, (Word)&exact, (Word)one, 1);
    if (!c->valid) nx_app_abort(c);
    assert(decoded[0] == INT64_MAX);

    static const Text optional = TEXT("detail.second");
    static const WireField input_fields[] = {{&name, NX_TEXT, 0, NULL}, {&second, NX_STRINGS, 0, NULL}};
    static const WireField envelope[] = {{&detail, NX_RECORD, 2, input_fields}};
    static const Text payload = TEXT("{\"detail\":{\"name\":\"\\ud842\\udfb7\",\"second\":[\"a\",\"a\",\"日\"]}}");
    Word *input = (Word *)nx_app_decode_input(c, (Word)&payload, (Word)envelope, 1, (Word)&optional);
    if (!c->valid) nx_app_abort(c);
    Word *nested = (Word *)input[0];
    assert(!strcmp(bytes(nested[0]), "𠮷"));
    assert(nx_app_length(c, nested[1]) == 3);
    assert(!strcmp(bytes(nx_app_at(c, nested[1], 2)), "日"));
    assert(text(nx_app_decode_error(c))->len == 0);

    static const Text required = TEXT(""), fallback = TEXT("[\"日本語\"]");
    static const Text *const rules[] = {NULL, &required, &fallback};
    static const Text absent = TEXT("{\"detail\":{}}");
    static const Text defaults = TEXT("{\"detail\":{\"name\":\"\"}}");
    static const Text supplied = TEXT("{\"detail\":{\"name\":\"x\",\"second\":[]}}");
    static const Text explicit_null = TEXT("{\"detail\":{\"name\":\"x\",\"second\":null}}");
    nx_app_decode_input_rules(c, (Word)&absent, (Word)envelope, 1, (Word)&optional, (Word)rules);
    if (c->valid || strcmp(c->decode_error, "detail.name")) nx_app_abort(c);
    nx_app_decode_input_rules(c, (Word)&explicit_null, (Word)envelope, 1, (Word)&optional, (Word)rules);
    if (c->valid || strcmp(c->decode_error, "detail.second")) nx_app_abort(c);
    Word *given = (Word *)nx_app_decode_input_rules(c, (Word)&supplied, (Word)envelope, 1, (Word)&optional, (Word)rules);
    if (!c->valid) nx_app_abort(c);
    assert(nx_app_length(c, ((Word *)given[0])[1]) == 0);
    for (int attempt = 0; attempt < 2; ++attempt) {
        Word *record = (Word *)nx_app_decode_input_rules(c, (Word)&defaults, (Word)envelope, 1, (Word)&optional, (Word)rules);
        if (!c->valid) nx_app_abort(c);
        Word *entry = (Word *)record[0];
        assert(!text(entry[0])->len);
        assert(nx_app_length(c, entry[1]) == 1);
        assert(!strcmp(bytes(nx_app_at(c, entry[1], 0)), "日本語"));
        nx_app_push_text(c, entry[1], entry[0]);
    }

    static const WireField flat[] = {{&name, NX_TEXT, 0, NULL}, {&first, NX_TEXT, 0, NULL}};
    static const Text flat_body = TEXT("{\"first\":\"next\",\"extra\":1,\"name\":\"日𠮷\"}");
    Word *values = (Word *)nx_app_decode_input(c, (Word)&flat_body, (Word)flat, 2, 0);
    if (!c->valid) nx_app_abort(c);
    Word joined = nx_app_text_concat(c, values[0], values[1]);
    assert(!strcmp(bytes(joined), "日𠮷next"));
    assert(!strcmp(bytes(nx_app_text_slice(c, joined, 1, 3)), "𠮷n"));
    assert(!strcmp(bytes(nx_app_text_slice(c, joined, 6, 6)), ""));
    static const Text wrong = TEXT("{\"name\":42}"), missing = TEXT("{\"name\":null}");
    static const Text duplicate = TEXT("{\"name\":\"a\",\"\\u006eame\":\"b\"}");
    nx_app_decode_input(c, (Word)&wrong, (Word)flat, 2, 0);
    if (c->valid || strcmp(c->decode_error, "$type.name")) nx_app_abort(c);
    nx_app_decode_input(c, (Word)&missing, (Word)flat, 2, 0);
    if (c->valid || strcmp(c->decode_error, "name")) nx_app_abort(c);
    nx_app_decode_input(c, (Word)&duplicate, (Word)flat, 2, 0);
    if (c->valid || strcmp(c->decode_error, "$duplicate")) nx_app_abort(c);
    assert(!strcmp(bytes(values[0]), "日𠮷"));

    static const WireField patch_fields[] = {
        {&name, NX_NULLABLE_TEXT, 0, NULL}, {&first, NX_NULLABLE_TEXT, 0, NULL},
        {&second, NX_NULLABLE_TEXT, 0, NULL}
    };
    static const WireField patch[] = {{&detail, NX_RECORD, 3, patch_fields}};
    static const Text update = TEXT("{\"detail\":{\"name\":\"\",\"first\":null}}");
    static const Text *const required_first[] = {NULL, NULL, &required, NULL};
    nx_app_decode_input_rules(c, (Word)&absent, (Word)patch, 1, 0, (Word)required_first);
    if (c->valid || strcmp(c->decode_error, "detail.first")) nx_app_abort(c);
    Word *present = (Word *)nx_app_decode_input_rules(c, (Word)&update, (Word)patch, 1, 0, (Word)required_first);
    if (!c->valid) nx_app_abort(c);
    assert(!strcmp(bytes(nx_app_input_state(c, ((Word *)present[0])[1])), "null"));
    assert(!strcmp(bytes(nx_app_input_state(c, ((Word *)present[0])[2])), "omit"));
    Word *delta = (Word *)nx_app_decode_input(c, (Word)&update, (Word)patch, 1, (Word)&optional);
    if (!c->valid) nx_app_abort(c);
    Word *saved = (Word *)nx_app_copy_record(c, delta[0], (Word)patch_fields, 3);
    assert(!strcmp(bytes(nx_app_input_state(c, saved[0])), "value"));
    assert(!strcmp(bytes(nx_app_input_state(c, saved[1])), "null"));
    assert(!strcmp(bytes(nx_app_input_state(c, saved[2])), "omit"));
    assert(saved[0] && !text(saved[0])->len && !saved[1]);

    static const Text object = TEXT("{\"unused\":[false,1]}"), array = TEXT("[{}]");
    if (!nx_app_json_container(c, (Word)&object) || !nx_app_json_container(c, (Word)&array)) nx_app_abort(c);
    assert(c->valid && !c->decode_error);

    static const Text method = TEXT("PUT"), route = TEXT("/users/:first/entries/:second");
    static const Text path = TEXT("/users/a+b%2Fc/entries/%252F"), bad = TEXT("/users/a/entries/%00");
    Request req = {&method, &path, NULL, NULL, NULL};
    c->request = &req;
    nx_app_path_begin(c);
    assert(nx_app_capture(c, (Word)&route, 8, 13, (Word)&path, 7, 14));
    assert(nx_app_capture(c, (Word)&route, 23, 29, (Word)&path, 23, 28));
    assert(!text(nx_app_path_param(c, (Word)&first))->len);
    nx_app_path_commit(c);
    assert(!strcmp(bytes(nx_app_path_param(c, (Word)&first)), "a+b/c"));
    assert(!strcmp(bytes(nx_app_path_param(c, (Word)&second)), "%2F"));
    req.path = &bad;
    nx_app_path_begin(c);
    assert(nx_app_capture(c, (Word)&route, 8, 13, (Word)&bad, 7, 8));
    Word nul = nx_app_capture(c, (Word)&route, 23, 29, (Word)&bad, 17, 20);
    assert(nul && text(nul)->len == 1 && bytes(nul)[0] == 0);
    assert(!text(nx_app_path_param(c, (Word)&first))->len);
    return 0;
}

int main(void) {
    Response response = {0};
    int failed = nx_app_invoke(NULL, &response);
    assert(!response.body && !response.type);
    assert(!failed || response.status == 500 || response.status == 0);
    return failed;
}
