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
// Use a normal call so allocation instrumentation also observes the drop.
static void drop_buffer(void *p) { free(p); }
void *nx_app_alloc(Context *c, size_t n) { return nx_app_keep(c, calloc(1, n), drop_buffer); }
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
        result = 1;
    } else result = nx_application_body(c);
    if (c->unsubscribe) {
        c->unsubscribe(c->subscriptions);
        c->subscriptions = NULL;
        c->unsubscribe = NULL;
    }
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

// Literals and request-owned strings outlive every access to these views.
// The list releases each Text header. The request retains the backing bytes.
Word nx_app_push_text(Context *c, Word list, Word value) {
    if (!list || !value) nx_app_abort(c);
    Text *copy = malloc(sizeof *copy);
    if (!copy) nx_app_abort(c);
    *copy = *text(value);
    nx_app_push(c, list, (Word *)copy);
    return 0;
}

extern long long naxus_string_length(const Text *, size_t *);
extern long long naxus_string_code_point_at(const Text *, long long, size_t *);
extern NaxusString *naxus_string_concat(const Text *, const Text *);
extern long long naxus_string_byte_offset(const Text *, long long, size_t *);
Word nx_app_text_concat(Context *c, Word a, Word b) {
    if (!a || !b) nx_app_abort(c);
    return (Word)nx_app_keep(c, naxus_string_concat(text(a), text(b)), naxus_string_free);
}
Word nx_app_text_slice(Context *c, Word value, Word begin, Word end) {
    if (!value) nx_app_abort(c);
    // Keep allocation failure on the request's normal abort path.
    long long first = naxus_string_byte_offset(text(value), (int64_t)begin, NULL);
    long long last = naxus_string_byte_offset(text(value), (int64_t)end, NULL);
    if (first < 0 || last < first) nx_app_abort(c);
    Text view = {bytes(value) + first, (size_t)(last - first)};
    return (Word)nx_app_keep(c, naxus_string_dup(&view), naxus_string_free);
}
Word nx_app_text_length(Context *c, Word value) {
    if (!value) nx_app_abort(c);
    return naxus_string_length(text(value), NULL);
}
Word nx_app_code_point(Context *c, Word value, Word index) {
    if (!value) nx_app_abort(c);
    return naxus_string_code_point_at(text(value), (int64_t)index, NULL);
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

#include "naxus_wire.h"
#include "naxus_integer.h"
typedef struct NaxusJsonValue Json;
extern int naxus_json_exact_int(const Json *, int64_t *);
extern Text *naxus_json_encode_tree(void *, const WireField *, size_t);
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
    c->decode_error = NULL;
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
        if ((fields[i].kind & 8) && !kind) continue;
        switch (fields[i].kind & 7) {
            case 0:
                if (kind != 1) return (Word)row;
                row[i] = nx_app_string(c, naxus_json_value_as_cstr(field));
                break;
            case 1: {
                int64_t integer;
                if (!naxus_json_exact_int(field, &integer)) return (Word)row;
                // Bit 4 selects the explicit i64 field. Bit 3 remains optionality.
                if (!(fields[i].kind & NX_WIDE) && nx_int32_status(integer) != NX_EXACT)
                    return (Word)row;
                row[i] = (Word)integer;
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
                    nx_app_push_text(c, row[i], nx_app_string(c, naxus_json_value_as_cstr(v)));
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
extern Json *naxus_json_parse_value(const char *);
extern int naxus_json_duplicate_key(const Json *, const char *);

// Guard the recursive parser before allocating a DOM. Only JSON whitespace
// is permitted outside strings. Embedded NUL cannot enter C string views.
static int input_bytes(const Text *in) {
    if (!in || !in->len || in->len == SIZE_MAX || !naxus_valid_utf8(in->data, in->len)) return 0;
    unsigned depth = 0;
    int quoted = 0, escape = 0;
    for (size_t i = 0; i < in->len; i++) {
        unsigned char ch = in->data[i];
        if (ch < 32 && (quoted || (ch != '\n' && ch != '\r' && ch != '\t'))) return 0;
        if (escape) { escape = 0; continue; }
        if (quoted && ch == '\\') { escape = 1; continue; }
        if (ch == '"') quoted = !quoted;
        if (quoted) continue;
        if ((ch == '[' || ch == '{') && ++depth > 32) return 0;
        if ((ch == ']' || ch == '}') && !depth--) return 0;
    }
    return !depth && !quoted;
}

static Json *parse_input(Context *c, const Text *input) {
    if (!input_bytes(input)) return NULL;
    char *data = nx_app_alloc(c, input->len + 1);
    memcpy(data, input->data, input->len);
    return naxus_json_parse_value(data);
}

// Some routes consume no fields but still reject malformed JSON. Keep
// the last typed decoder status intact and release this temporary tree now.
Word nx_app_json_container(Context *c, Word raw) {
    Json *doc = parse_input(c, text(raw));
    if (!doc) return 0;
    int kind = naxus_json_value_kind(doc);
    naxus_json_free(doc);
    return kind == 4 || kind == 5;
}

// Omitted text is distinct from JSON null (zero) and a decoded empty
// string (an owned Text). Copies of immutable fields preserve the marker.
static const Text omitted = {"", 0};
Word nx_app_input_state(Context *c, Word value) {
    return nx_app_string(c, value == (Word)&omitted ? "omit" : value ? "value" : "null");
}

// A rule points at a checked JSON literal. An empty descriptor marks
// @Required(), distinct from an encoded empty string (two quotation marks).
// The JSON parser represents explicit null by a real node.
static const Json *input_value(Context *c, const Json *v, const Text *rule) {
    if (v || !rule || !rule->len) return v;
    Json *initial = parse_input(c, rule);
    return nx_app_keep(c, initial, naxus_json_free);
}

static char *input_path(Context *c, const Text *outer, const Text *field) {
    size_t n = outer->len, m = field->len;
    char *path = nx_app_alloc(c, n + m + 2);
    memcpy(path, outer->data, n);
    path[n] = '.';
    memcpy(path+n+1, field->data, m);
    path[n+m+1] = 0;
    return path;
}

// Flat requests and single-level envelopes share the response writer's
// field layout. Only request decoding uses the parallel rule table.
static Word decode_input(Context *c, Word input, Word schema, Word count, Word optional,
                         const Text *const *rules) {
    const WireField *fields = (const WireField *)schema;
    Word *row = nx_app_alloc(c, count * sizeof *row);
    c->valid = 0;
    c->decode_error = "$json";
    Json *doc = parse_input(c, text(input));
    if (!doc) return (Word)row;
    nx_app_keep(c, doc, naxus_json_free);
    if (count && fields[0].kind == NX_TEXT) {
        int kind = naxus_json_value_kind(doc);
        if (kind != 4 && kind != 5) return (Word)row;
    }
    c->decode_error = "$duplicate";
    for (size_t i = 0; i < count; ++i) {
        const WireField *outer = fields + i;
        if (naxus_json_duplicate_key(doc, outer->key->data)) return (Word)row;
        const Json *obj = naxus_json_object_field(doc, outer->key->data);
        for (size_t j = 0; j < outer->count; ++j)
            if (naxus_json_duplicate_key(obj, outer->child[j].key->data)) return (Word)row;
    }
    // Check presence on the original input before materializing defaults.
    if (rules) {
        size_t k = 0;
        for (size_t i = 0; i < count; ++i) {
            const WireField *outer = fields + i;
            const Json *obj = naxus_json_object_field(doc, outer->key->data);
            const Text *rule = rules[k++];
            if (!obj && rule && !rule->len) {
                c->decode_error = outer->key->data;
                return (Word)row;
            }
            for (size_t j = 0; j < outer->count; ++j) {
                const Text *key = outer->child[j].key;
                rule = rules[k++];
                if (rule && !rule->len && !naxus_json_object_field(obj, key->data)) {
                    c->decode_error = input_path(c, outer->key, key);
                    return (Word)row;
                }
            }
        }
    }
    for (size_t i = 0; i < count; ++i) {
        const WireField *outer = fields + i;
        c->decode_error = outer->key->data;
        const Json *obj = naxus_json_object_field(doc, outer->key->data);
        if (rules) obj = input_value(c, obj, *rules++);
        if (outer->kind == NX_TEXT) {
            int kind = naxus_json_value_kind(obj);
            if (!kind) return (Word)row;
            if (kind != 1) {
                char *reason = nx_app_alloc(c, outer->key->len + 7);
                memcpy(reason, "$type.", 6);
                memcpy(reason + 6, outer->key->data, outer->key->len);
                c->decode_error = reason;
                return (Word)row;
            }
            row[i] = nx_app_string(c, naxus_json_value_as_cstr(obj));
            continue;
        }
        if (naxus_json_value_kind(obj) != 4) return (Word)row;
        Word *child = nx_app_alloc(c, outer->count * sizeof *child);
        row[i] = (Word)child;
        for (size_t j = 0; j < outer->count; ++j) {
            const WireField *field = outer->child + j;
            const Json *v = naxus_json_object_field(obj, field->key->data);
            if (rules) v = input_value(c, v, *rules++);
            int kind = naxus_json_value_kind(v);
            char *path = input_path(c, outer->key, field->key);
            c->decode_error = path;
            if (field->kind == NX_NULLABLE_TEXT && !kind) {
                child[j] = v ? 0 : (Word)&omitted;
            } else if (field->kind == NX_TEXT || field->kind == NX_NULLABLE_TEXT) {
                if (kind != 1) return (Word)row;
                child[j] = nx_app_string(c, naxus_json_value_as_cstr(v));
            } else if (field->kind == NX_STRINGS) {
                child[j] = nx_app_rows(c);
                if (!v && optional && !strcmp(path, bytes(optional))) continue;
                if (kind != 5) return (Word)row;
                for (long long k = 0; k < naxus_json_array_len(v); ++k) {
                    const Json *item = naxus_json_array_at(v, k);
                    if (naxus_json_value_kind(item) != 1) return (Word)row;
                    nx_app_push_text(c, child[j], nx_app_string(c, naxus_json_value_as_cstr(item)));
                }
            } else nx_app_abort(c);
        }
    }
    c->valid = 1;
    c->decode_error = NULL;
    return (Word)row;
}

Word nx_app_decode_input(Context *c, Word input, Word schema, Word count, Word optional) {
    return decode_input(c, input, schema, count, optional, NULL);
}

Word nx_app_decode_input_rules(Context *c, Word input, Word schema, Word count, Word optional, Word rules) {
    return decode_input(c, input, schema, count, optional, (const Text *const *)rules);
}

Word nx_app_decode_error(Context *c) {
    return nx_app_string(c, c->decode_error ? c->decode_error : (c->valid ? "" : "$json"));
}

Word nx_app_valid(Context *c) { return c->valid; }
Word nx_app_encode(Context *c, Word value, Word fields, Word count, Word list) {
    if (!value) nx_app_abort(c);
    return (Word)nx_app_keep(c, naxus_json_encode((void *)value, list, (Field *)fields, count),
                             naxus_string_free);
}
Word nx_app_failure(Context *c) { nx_app_abort(c); }

Word nx_app_encode_tree(Context *c, Word value, Word fields, Word count) {
    Text *result = naxus_json_encode_tree((void *)value, (const WireField *)fields, count);
    return (Word)nx_app_keep(c, result, naxus_string_free);
}

// Only the outer slot array belongs to the list. Register each mutable
// child with the request before the next fallible allocation. Immutable
// strings remain valid until the response has been copied.
static void copy_record(Context *c, const Word *source, const WireField *fields,
                        size_t count, Word *row) {
    for (size_t i = 0; i < count; ++i) {
        const WireField *field = fields + i;
        Word value = source[i];
        if (field->kind == NX_RECORD) {
            Word *child = nx_app_alloc(c, field->count * sizeof(Word));
            if (!value) nx_app_abort(c);
            copy_record(c, (Word *)value, field->child, field->count, child);
            value = (Word)child;
        } else if (field->kind == NX_STRINGS || field->kind == NX_ROWS) {
            Word items = nx_app_rows(c);
            Word n = nx_app_length(c, value);
            for (Word j = 0; j < n; ++j) {
                Word item = nx_app_at(c, value, j);
                if (field->kind == NX_STRINGS) nx_app_push_text(c, items, item);
                else nx_app_push_record(c, items, item, (Word)field->child, field->count);
            }
            value = items;
        }
        row[i] = value;
    }
}

Word nx_app_push_record(Context *c, Word list, Word value, Word fields, Word count) {
    if (!value || !list) nx_app_abort(c);
    Word *row = calloc(count, sizeof(Word));
    if (!row) nx_app_abort(c);
    // Hand ownership to the list before copying. A failure aborts the
    // request, so a partially populated row never reaches the caller.
    nx_app_push(c, list, row);
    copy_record(c, (Word *)value, (WireField *)fields, count, row);
    return 0;
}

Word nx_app_copy_record(Context *c, Word value, Word fields, Word count) {
    if (!value) nx_app_abort(c);
    Word *row = nx_app_alloc(c, count * sizeof(Word));
    copy_record(c, (Word *)value, (WireField *)fields, count, row);
    return (Word)row;
}

Word nx_app_replace_record(Context *c, Word list, Word pos, Word value, Word fields, Word count) {
    Word dest = nx_app_at(c, list, pos);
    Word copy = nx_app_copy_record(c, value, fields, count);
    memcpy((void *)dest, (void *)copy, count * sizeof(Word));
    return 0;
}
