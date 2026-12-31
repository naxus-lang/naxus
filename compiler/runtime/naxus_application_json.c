// Request-local storage for JSON. The same translation unit is compiled
// once per SDK profile, or linked from source by a source-only SDK.
#include "naxus_application.h"
#include "naxus_wire.h"
#include "naxus_json_tables.h"
typedef struct NaxusJsonValue Json;
extern int naxus_json_legacy_reader(const Text *, size_t, int, int64_t *);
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
extern int naxus_json_duplicate_key(const Json *, const char *);
extern int naxus_json_object_unknown_key(const Json *, const char *const *, size_t);

static const Json *input_value(Context *, const Json *, const Text *);

extern const char *naxus_json_number_token(const Json *);
typedef int (*IntegerReader)(const Text *, size_t, int, int64_t *);

// Fields and WireFields have distinct strides. Only the wire layout
// supplies child descriptors. Each child applies the same flat JSON policy.
static int decode_fields(Context *c, const Json *doc, const Field *fields, const WireField *tree,
                         size_t count, const Text *const *rules, IntegerReader reader, Word *row) {
    if (naxus_json_value_kind(doc) != nx_json_kind[NX_RECORD]) return 0;
    const char **keys = nx_app_alloc(c, count * sizeof *keys);
    for (size_t i = 0; i < count; i++) keys[i] = (tree ? tree[i].key : fields[i].key)->data;
    if (NX_FLAT_UNKNOWN && naxus_json_object_unknown_key(doc, keys, count)) return 0;
    if (rules) {
        for (size_t i = 0; i < count; ++i)
            if (rules[i] && !rules[i]->len && !naxus_json_object_field(doc, keys[i])) return 0;
    }
    for (size_t i = 0; i < count; i++) {
        if (NX_FLAT_DUPLICATE && naxus_json_duplicate_key(doc, keys[i])) return 0;
        const Json *field = naxus_json_object_field(doc, keys[i]);
        if (rules) field = input_value(c, field, rules[i]);
        int kind = naxus_json_value_kind(field);
        int code = tree ? tree[i].kind : fields[i].kind;
        int slot = code & 7;
        if (NX_FLAT_NULL && (code & 8) && !kind) continue;
        if (kind != nx_json_kind[slot]) return 0;
        switch (slot) {
            case 0:
                row[i] = nx_app_string(c, naxus_json_value_as_cstr(field));
                break;
            case 1: {
                int64_t integer;
                const char *raw = naxus_json_number_token(field);
                if (!reader || !raw) return 0;
                Text token = {raw, strlen(raw)};
                if (!reader(&token, token.len, code, &integer)) return 0;
                row[i] = (Word)integer;
                break;
            }
            case 2:
                row[i] = real(naxus_json_value_as_number(field));
                break;
            case 3:
                row[i] = naxus_json_value_as_bool(field);
                break;
            case 4:
                row[i] = nx_app_rows(c);
                for (long long j = 0; j < naxus_json_array_len(field); j++) {
                    const Json *v = naxus_json_array_at(field, j);
                    if (naxus_json_value_kind(v) != nx_json_kind[NX_TEXT]) return 0;
                    nx_app_push_text(c, row[i], nx_app_string(c, naxus_json_value_as_cstr(v)));
                }
                break;
            case 5:
                row[i] = (Word)nx_app_keep(c, naxus_map_new(), naxus_map_free);
                if (naxus_json_fill_map_string(field, (void *)row[i]) != 0) return 0;
                break;
            case NX_RECORD:
            case NX_ROWS: {
                if (!tree) return 0;
                const WireField *desc = &tree[i];
                if (slot == NX_ROWS) row[i] = nx_app_rows(c);
                long long length = slot == NX_ROWS ? naxus_json_array_len(field) : 1;
                for (long long k = 0; k < length; ++k) {
                    const Json *item = slot == NX_ROWS ? naxus_json_array_at(field, k) : field;
                    // Lists own their row buffers. A singular record belongs to the request.
                    Word *child;
                    if (slot == NX_ROWS) {
                        child = calloc(desc->count, sizeof *child);
                        if (!child) nx_app_abort(c);
                        nx_app_push(c, row[i], child);
                    } else {
                        child = nx_app_alloc(c, desc->count * sizeof *child);
                        row[i] = (Word)child;
                    }
                    if (!decode_fields(c, item, NULL, desc->child, desc->count,
                                       NULL, reader, child)) return 0;
                }
                break;
            }
            default: return 0;
        }
    }
    return 1;
}

static Word decode_record(Context *c, Word input, const Field *fields, const WireField *tree,
                          Word count, const Text *const *rules, IntegerReader reader) {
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
    c->valid = decode_fields(c, doc, fields, tree, count, rules, reader, row);
    return (Word)row;
}

Word nx_app_decode_tree(Context *c, Word input, Word schema, Word count, Word reader, Word rules) {
    return decode_record(c, input, NULL, (const WireField *)schema, count,
                         (const Text *const *)rules, (IntegerReader)reader);
}

Word nx_app_decode(Context *c, Word input, Word schema, Word count) {
    // Compatibility ABI for the standalone C callers only.
    return decode_record(c, input, (const Field *)schema, NULL, count, NULL, naxus_json_legacy_reader);
}

Word nx_app_decode_checked(Context *c, Word input, Word schema, Word count, Word reader, Word rules) {
    return decode_record(c, input, (const Field *)schema, NULL, count, (const Text *const *)rules, (IntegerReader)reader);
}

extern Json *naxus_json_parse_value(const char *);

extern int naxus_json_input_bytes(const Text *in);
extern int naxus_json_consume_container(Json *doc);

static Json *parse_input(Context *c, const Text *input) {
    if (!naxus_json_input_bytes(input)) return NULL;
    char *data = nx_app_alloc(c, input->len + 1);
    memcpy(data, input->data, input->len);
    return naxus_json_parse_value(data);
}

Word nx_app_json_container(Context *c, Word raw) {
    return naxus_json_consume_container(parse_input(c, text(raw)));
}

// Omitted text is distinct from JSON null (zero) and a decoded empty
// string (an owned Text). Copies of immutable fields preserve the marker.
static const Text omitted = {"", 0};
Word nx_app_input_state(Context *c, Word value) {
    return nx_app_string(c, value == (Word)&omitted ? NX_OMIT : value ? NX_VALUE : NX_NULL);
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
    c->decode_error = NX_JSON_ERROR;
    Json *doc = parse_input(c, text(input));
    if (!doc) return (Word)row;
    nx_app_keep(c, doc, naxus_json_free);
    if (count && fields[0].kind == NX_TEXT) {
        int kind = naxus_json_value_kind(doc);
        if (kind != nx_json_kind[NX_RECORD] && kind != nx_json_kind[NX_ROWS]) return (Word)row;
    }
    c->decode_error = NX_DUPLICATE_ERROR;
    for (size_t i = 0; NX_INPUT_DUPLICATE && i < count; ++i) {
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
            if (kind != nx_json_kind[NX_TEXT]) {
                char *reason = nx_app_alloc(c, outer->key->len + sizeof NX_TYPE_ERROR);
                memcpy(reason, NX_TYPE_ERROR, sizeof NX_TYPE_ERROR - 1);
                memcpy(reason + sizeof NX_TYPE_ERROR - 1, outer->key->data, outer->key->len);
                c->decode_error = reason;
                return (Word)row;
            }
            row[i] = nx_app_string(c, naxus_json_value_as_cstr(obj));
            continue;
        }
        if (naxus_json_value_kind(obj) != nx_json_kind[NX_RECORD]) return (Word)row;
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
                if (kind != nx_json_kind[NX_TEXT]) return (Word)row;
                child[j] = nx_app_string(c, naxus_json_value_as_cstr(v));
            } else if (field->kind == NX_STRINGS) {
                child[j] = nx_app_rows(c);
                if (NX_EMPTY_LIST && !v && optional && !strcmp(path, bytes(optional))) continue;
                if (kind != nx_json_kind[NX_STRINGS]) return (Word)row;
                for (long long k = 0; k < naxus_json_array_len(v); ++k) {
                    const Json *item = naxus_json_array_at(v, k);
                    if (naxus_json_value_kind(item) != nx_json_kind[NX_TEXT]) return (Word)row;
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
    return nx_app_string(c, c->decode_error ? c->decode_error : (c->valid ? "" : NX_JSON_ERROR));
}

Word nx_app_valid(Context *c) { return c->valid; }
Word nx_app_encode(Context *c, Word value, Word fields, Word count, Word list) {
    if (!value) nx_app_abort(c);
    return (Word)nx_app_keep(c, naxus_json_encode((void *)value, list, (Field *)fields, count),
                             naxus_string_free);
}

Word nx_app_encode_tree(Context *c, Word value, Word fields, Word count) {
    Text *result = naxus_json_encode_tree((void *)value, (const WireField *)fields, count);
    return (Word)nx_app_keep(c, result, naxus_string_free);
}
