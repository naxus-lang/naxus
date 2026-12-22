#include "naxus_application.h"
#include <math.h>
#include <stdio.h>

_Static_assert(sizeof(Word) == 8, "LP64 application ABI");
extern Word nx_application_body(Context *);
struct Allocation { void *ptr; void (*drop)(void *); Allocation *next; };

_Noreturn void nx_app_abort(Context *c) { longjmp(c->failure, 1); }
void *nx_app_keep(Context *c, void *p, void (*drop)(void *)) {
    if (!p) nx_app_abort(c);
    Allocation *a = malloc(sizeof *a);
    if (!a) { drop(p); nx_app_abort(c); }
    *a = (Allocation){p, drop, c->owned};
    c->owned = a;
    return p;
}
void *nx_app_alloc(Context *c, size_t n) { return nx_app_keep(c, calloc(1, n), free); }
Word nx_app_string(Context *c, const char *s) {
    return (Word)nx_app_keep(c, naxus_string_from_cstr(s), naxus_string_free);
}
Word nx_app_invoke(const Request *req, Response *out) {
    Context *c = calloc(1, sizeof *c);
    if (!c) return 1;
    c->request = req;
    c->response = out;
    Word result;
    if (setjmp(c->failure)) {
        if (c->transaction && c->rollback) c->rollback(c);
        if (out) out->status = 500;
        result = 1;
    } else result = nx_application_body(c);
    while (c->owned) {
        Allocation *a = c->owned;
        c->owned = a->next;
        a->drop(a->ptr);
        free(a);
    }
    free(c);
    return result;
}

extern void *naxus_list_ptr_new(void);
extern void naxus_list_ptr_free(void *, void (*)(void *));
extern int naxus_list_ptr_push(void *, void *);
static void drop_rows(void *list) { naxus_list_ptr_free(list, NULL); }
Word nx_app_rows(Context *c) {
    return (Word)nx_app_keep(c, naxus_list_ptr_new(), drop_rows);
}
void nx_app_push(Context *c, Word rows, Word *row) {
    if (!row) nx_app_abort(c);
    if (!naxus_list_ptr_push((void *)rows, row)) { free(row); nx_app_abort(c); }
}

Word nx_app_row(Context *c, Word count) { return (Word)nx_app_alloc(c, count * 8); }
Word nx_app_get(Context *c, Word row, Word pos) {
    if (!row) nx_app_abort(c);
    Word value;
    memcpy(&value, (const char *)row + pos * sizeof value, sizeof value);
    return value;
}
Word nx_app_set(Context *c, Word row, Word pos, Word value) {
    if (!row) nx_app_abort(c);
    ((Word *)row)[pos] = value;
    return row;
}
Word nx_app_length(Context *c, Word rows) {
    if (!rows) nx_app_abort(c);
    return naxus_list_ptr_len((void *)rows);
}
Word nx_app_at(Context *c, Word rows, Word pos) {
    void *item = rows ? naxus_list_ptr_get((void *)rows, pos) : NULL;
    if (!item) nx_app_abort(c);
    return (Word)item;
}
Word nx_app_equal(Context *c, Word l, Word r) {
    (void)c;
    return l == r || (l && r && text(l)->len == text(r)->len &&
                       !memcmp(bytes(l), bytes(r), text(l)->len));
}
Word nx_app_lookup(Context *c, Word map, Word key) {
    (void)c;
    return map ? (Word)naxus_map_get_string((void *)map, text(key)) : 0;
}

typedef struct NaxusJsonValue Json;
extern Json *naxus_json_parse(const char *);
extern void naxus_json_free(void *);
extern const Json *naxus_json_object_field(const Json *, const char *);
extern int naxus_json_value_kind(const Json *);
extern const char *naxus_json_value_as_cstr(const Json *);
extern double naxus_json_value_as_number(const Json *);
extern int naxus_json_value_as_bool(const Json *);
extern int naxus_json_fill_map_string(const Json *, void *);
extern void *naxus_map_new(void);
extern long long naxus_json_array_len(const Json *);
extern const Json *naxus_json_array_at(const Json *, long long);
extern Text *naxus_json_encode(void *, int, const Field *, size_t);
extern int naxus_json_object_unknown_key(const Json *, const char *const *, size_t);

Word nx_app_decode(Context *c, Word input, Word schema, Word count) {
    const Field *fields = (const Field *)schema;
    Word *row = nx_app_alloc(c, count * sizeof *row);
    c->valid = 0;
    // TextInput lines are views and need not have a trailing NUL.
    if (!input || text(input)->len == SIZE_MAX ||
        memchr(bytes(input), 0, text(input)->len)) return (Word)row;
    char *data = nx_app_alloc(c, text(input)->len + 1);
    memcpy(data, bytes(input), text(input)->len);
    Json *doc = naxus_json_parse(data);
    if (!doc) return (Word)row;
    nx_app_keep(c, doc, naxus_json_free);
    if (naxus_json_value_kind(doc) != 4) return (Word)row;
    const char **keys = nx_app_alloc(c, count * sizeof *keys);
    for (size_t i = 0; i < count; i++) keys[i] = fields[i].key->data;
    if (naxus_json_object_unknown_key(doc, keys, count)) return (Word)row;
    for (size_t i = 0; i < count; i++) {
        const Json *field = naxus_json_object_field(doc, keys[i]);
        int kind = naxus_json_value_kind(field);
        if (fields[i].kind >= 8 && !kind) continue;
        switch (fields[i].kind & 7) {
            case 0:
                if (kind != 1) return (Word)row;
                row[i] = nx_app_string(c, naxus_json_value_as_cstr(field));
                break;
            case 1: {
                double d = naxus_json_value_as_number(field);
                if (kind != 2 || !isfinite(d) || d < -0x1p63 || d >= 0x1p63 ||
                    trunc(d) != d) return (Word)row;
                row[i] = (int64_t)d;
                break;
            }
            case 2:
                if (kind != 2) return (Word)row;
                row[i] = real(naxus_json_value_as_number(field));
                break;
            case 3:
                if (kind != 3) return (Word)row;
                row[i] = naxus_json_value_as_bool(field);
                break;
            case 4:
                if (kind != 5) return (Word)row;
                row[i] = nx_app_rows(c);
                for (long long j = 0; j < naxus_json_array_len(field); j++) {
                    const Json *v = naxus_json_array_at(field, j);
                    if (naxus_json_value_kind(v) != 1) return (Word)row;
                    // Store a copy of the view, keeping the backing bytes in the request.
                    const Text *s = text(nx_app_string(c, naxus_json_value_as_cstr(v)));
                    Text *copy = malloc(sizeof *copy);
                    if (!copy) nx_app_abort(c);
                    *copy = *s;
                    nx_app_push(c, row[i], (Word *)copy);
                }
                break;
            case 5:
                if (kind != 4) return (Word)row;
                row[i] = (Word)nx_app_keep(c, naxus_map_new(), naxus_map_free);
                if (naxus_json_fill_map_string(field, (void *)row[i]) != 0) return (Word)row;
                break;
            default: return (Word)row;
        }
    }
    c->valid = 1;
    return (Word)row;
}
Word nx_app_valid(Context *c) { return c->valid; }
Word nx_app_encode(Context *c, Word value, Word fields, Word count, Word list) {
    if (!value) nx_app_abort(c);
    return (Word)nx_app_keep(c, naxus_json_encode((void *)value, list, (Field *)fields, count),
                             naxus_string_free);
}
Word nx_app_failure(Context *c) { nx_app_abort(c); }
