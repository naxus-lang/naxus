#include "naxus_integer.h"
#include "naxus_wire.h"
#include "naxus_string.h"
#include "naxus_json_tables.h"
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct NaxusJsonValue NaxusJsonValue;

typedef enum {
    NX_JSON_NULL = 0,
    NX_JSON_STRING,
    NX_JSON_NUMBER,
    NX_JSON_BOOL,
    NX_JSON_OBJECT,
    NX_JSON_ARRAY,
} NaxusJsonKind;

extern int naxus_list_string_push_cstr(void *list, const char *cstr);
extern int naxus_list_int_push(void *list, long long value);
extern double naxus_map_set_string(void *inst, const NaxusString *key, const NaxusString *val);
extern double naxus_map_set_int(void *inst, const NaxusString *key, long long val);

// Elements live in their parent array. Never store pointers into that array
// while it can grow. The public accessors borrow the completed tree.
typedef struct JsonMember JsonMember;
typedef struct {
    char *heap;
    char small[8];
} JsonText;

static const char *json_text(const JsonText *text) {
    return text->heap ? text->heap : text->small;
}

static int copy_token(JsonText *out, const char *data, size_t len) {
    char *dst = out->small;
    if (len >= sizeof(out->small)) {
        if (len == SIZE_MAX) return 0;
        out->heap = malloc(len + 1);
        if (!out->heap) return 0;
        dst = out->heap;
    }
    memcpy(dst, data, len);
    dst[len] = 0;
    return 1;
}

struct NaxusJsonValue {
    NaxusJsonKind kind;
    int embedded;
    union {
        JsonText text;
        int boolean;
        struct {
            JsonMember *members;
            size_t len;
        } obj;
        struct {
            NaxusJsonValue *values;
            size_t len;
        } arr;
    } as;
};

struct JsonMember {
    JsonText key;
    NaxusJsonValue value;
};

#ifndef NX_JSON_DECIMAL_ONLY
static const char *skip_ws(const char *p) {
    while ((unsigned char)*p < 128 && nx_json_space[(unsigned char)*p]) {
        p++;
    }
    return p;
}

static void json_clear(NaxusJsonValue *v) {
    switch (v->kind) {
    case NX_JSON_STRING:
    case NX_JSON_NUMBER:
        if (v->as.text.heap) free(v->as.text.heap);
        break;
    case NX_JSON_OBJECT:
        for (size_t i = 0; i < v->as.obj.len; i++) {
            if (v->as.obj.members[i].key.heap) free(v->as.obj.members[i].key.heap);
            json_clear(&v->as.obj.members[i].value);
        }
        if (!v->embedded) free(v->as.obj.members);
        break;
    case NX_JSON_ARRAY:
        for (size_t i = 0; i < v->as.arr.len; i++) {
            json_clear(&v->as.arr.values[i]);
        }
        if (!v->embedded) free(v->as.arr.values);
        break;
    default:
        break;
    }
}

void naxus_json_free(NaxusJsonValue *v) {
    if (v) json_clear(v);
    free(v);
}

static int read_hex_unit(const char **input, unsigned *unit) {
    unsigned code = 0;
    for (int i = 0; i < 4; ++i) {
        unsigned char d = (unsigned char)**input;
        if (d >= 128 || nx_json_hex[d] < 0) return 0;
        code = code * 16 + nx_json_hex[d];
        (*input)++;
    }
    *unit = code;
    return 1;
}

static int parse_string(const char **inp, JsonText *out) {
    const char *p = *inp;
    if (*p != '"') {
        return 0;
    }
    p++;
    // Most short keys and string values need no escape buffer.
    const char *end = p;
    while (*end && ((unsigned char)*end >= 128 || !nx_json_escape[(unsigned char)*end])) end++;
    if (*end == '"') {
        if (!copy_token(out, p, (size_t)(end - p))) return 0;
        *inp = end + 1;
        return 1;
    }
    size_t cap = 32;
    size_t len = 0;
    char *buf = (char *)malloc(cap);
    if (buf == NULL) {
        return 0;
    }
    while (*p && *p != '"') {
        char c = *p++;
        if ((unsigned char)c < 128 && nx_json_escape[(unsigned char)c] == 2) { free(buf); return 0; }
        if (c == '\\') {
            unsigned char next = (unsigned char)*p++;
            int decoded = next < 128 ? nx_json_unescape[next] : -1;
            if (decoded < 0) { free(buf); return 0; }
            if (!decoded) {
                unsigned code;
                if (!read_hex_unit(&p, &code) || !code) { free(buf); return 0; }
                if (code >= 0xd800 && code <= 0xdbff) {
                    if (p[0] != '\\' || p[1] != 'u') { free(buf); return 0; }
                    p += 2;
                    unsigned low;
                    if (!read_hex_unit(&p, &low) || low < 0xdc00 || low > 0xdfff) {
                        free(buf);
                        return 0;
                    }
                    code = 0x10000 + ((code - 0xd800) << 10) + low - 0xdc00;
                } else if (code >= 0xdc00 && code <= 0xdfff) { free(buf); return 0; }
                if (len + 4 >= cap) {
                    cap *= 2;
                    char *next = realloc(buf, cap);
                    if (!next) { free(buf); return 0; }
                    buf = next;
                }
                if (code >= 65536) buf[len++] = 0xf0 | (code >> 18);
                if (code >= 2048) buf[len++] = (code >= 65536 ? 0x80 : 0xe0) | ((code >> 12) & 63);
                if (code >= 128) {
                    buf[len++] = (code >= 2048 ? 0x80 : 0xc0) | ((code >> 6) & 63);
                    c = 0x80 | (code & 63);
                } else c = (char)code;
            } else c = (char)decoded;
        }
        if (len + 1 >= cap) {
            cap *= 2;
            char *nb = (char *)realloc(buf, cap);
            if (nb == NULL) {
                free(buf);
                return 0;
            }
            buf = nb;
        }
        buf[len++] = c;
    }
    if (*p != '"') {
        free(buf);
        return 0;
    }
    p++;
    buf[len] = '\0';
    out->heap = buf;
    *inp = p;
    return 1;
}

// Retain the original digits until the destination type is known.
static int parse_number(const char **inp, JsonText *out) {
    const char *p = *inp;
    unsigned state = 1;
    for (;;) {
        // A run of self-transitions can use one row of the SDK table.
        // No character depends on the preceding table load within a run.
        const signed char *row = &nx_json_edges[state * 7];
        unsigned next;
        do {
            unsigned char ch = (unsigned char)*p++;
            next = row[ch < 128 ? nx_json_numeric[ch] : 0];
        } while (next == state);
        if (!next) break;
        state = next;
    }
    --p; // The stop character still belongs to the enclosing reader.
    if (!nx_json_final[state]) return 0;
    if (!copy_token(out, *inp, (size_t)(p - *inp))) return 0;
    *inp = p;
    return 1;
}

static int parse_value(const char **inp, NaxusJsonValue *value, size_t reserved);

// Only storage within the root is immovable. On the first resize transfer
// ownership of all initialized children, keeping the old slots on failure.
static void *grow_slots(NaxusJsonValue *owner, void *slots, size_t n, size_t next, size_t width) {
    if (next <= n || next > SIZE_MAX / width) return NULL;
    if (!owner->embedded) return realloc(slots, next * width);
    void *grown = malloc(next * width);
    if (!grown) return NULL;
    memcpy(grown, slots, n * width);
    owner->embedded = 0;
    return grown;
}

// Count each initialized slot before descending. A single cleanup at the
// root then includes the unfinished member on every parse or allocation error.
static int parse_container(const char **inp, NaxusJsonValue *parent, const char *syntax, size_t reserved) {
    const char *p = skip_ws(*inp + 1);
    if (*p == syntax[1]) {
        *inp = p + 1;
        return 1;
    }
    size_t capacity = 0;
    size_t child_bytes = 0;
    if (syntax[3] && reserved >= 2 * sizeof(JsonMember)) {
        capacity = 2;
        parent->as.obj.members = (JsonMember *)(parent + 1);
        parent->embedded = 1;
    } else if (!syntax[3] && reserved >= sizeof(*parent)) {
        capacity = 1;
        parent->as.arr.values = parent + 1;
        parent->embedded = 1;
        child_bytes = reserved - sizeof(*parent);
    }
    for (;;) {
        NaxusJsonValue *slot;
        if (syntax[3]) {
            size_t n = parent->as.obj.len;
            if (n == capacity) {
                size_t next = n ? 2 * n : 2;
                JsonMember *members = grow_slots(parent, parent->as.obj.members, n, next, sizeof(*members));
                if (!members) return 0;
                parent->as.obj.members = members;
                capacity = next;
            }
            JsonMember *member = &parent->as.obj.members[n];
            *member = (JsonMember){0};
            parent->as.obj.len = n + 1;
            if (!parse_string(&p, &member->key)) return 0;
            p = skip_ws(p);
            if (*p != syntax[3]) return 0;
            p = skip_ws(p + 1);
            slot = &member->value;
        } else {
            size_t n = parent->as.arr.len;
            if (n == capacity) {
                size_t next = n ? 2 * n : 1;
                NaxusJsonValue *values = grow_slots(parent, parent->as.arr.values, n, next, sizeof(*values));
                if (!values) return 0;
                parent->as.arr.values = values;
                capacity = next;
            }
            parent->as.arr.len = n + 1;
            slot = &parent->as.arr.values[n];
        }
        if (!parse_value(&p, slot, child_bytes)) return 0;
        child_bytes = 0;
        p = skip_ws(p);
        if (*p == syntax[1]) {
            *inp = p + 1;
            return 1;
        }
        if (*p != syntax[2]) return 0;
        p = skip_ws(p + 1);
    }
}

static int parse_value(const char **inp, NaxusJsonValue *v, size_t reserved) {
    *v = (NaxusJsonValue){0};
    const char *p = *inp;
    unsigned char first = (unsigned char)*p;
    if (first >= 128 || nx_json_token[first] < 0) return 0;
    v->kind = (NaxusJsonKind)nx_json_token[first];
    const char *literal;
    switch (v->kind) {
        case NX_JSON_STRING: return parse_string(inp, &v->as.text);
        case NX_JSON_NUMBER: return parse_number(inp, &v->as.text);
        case NX_JSON_OBJECT: return parse_container(inp, v, NX_JSON_OBJECT_SYNTAX, reserved);
        case NX_JSON_ARRAY: return parse_container(inp, v, NX_JSON_ARRAY_SYNTAX, reserved);
        case NX_JSON_BOOL:
            v->as.boolean = *p == NX_JSON_TRUE[0];
            literal = v->as.boolean ? NX_JSON_TRUE : NX_JSON_FALSE;
            break;
        case NX_JSON_NULL: literal = NX_JSON_NIL; break;
        default: return 0;
    }
    size_t length = strlen(literal);
    if (strncmp(p, literal, length)) return 0;
    *inp = p + length;
    return 1;
}

NaxusJsonValue *naxus_json_parse_value(const char *text) {
    if (!text) return NULL;
    // Keep the normal initial capacity (one element, two members) but
    // allocate it together with the root. This bounded lookahead only
    // sizes storage. The reader still checks every token from the start.
    text = skip_ws(text);
    const char *head = text;
    size_t reserved = 0;
    if (*head == NX_JSON_ARRAY_SYNTAX[0]) {
        head = skip_ws(head + 1);
        if (*head != NX_JSON_ARRAY_SYNTAX[1]) reserved = sizeof(NaxusJsonValue);
    }
    if (*head == NX_JSON_OBJECT_SYNTAX[0] && *skip_ws(head + 1) != NX_JSON_OBJECT_SYNTAX[1])
        reserved += 2 * sizeof(JsonMember);
    NaxusJsonValue *v = malloc(sizeof(*v) + reserved);
    if (!v) return NULL;
    if (!parse_value(&text, v, reserved) || *skip_ws(text)) {
        naxus_json_free(v);
        return NULL;
    }
    return v;
}

NaxusJsonValue *naxus_json_parse(const char *text) {
    NaxusJsonValue *v = naxus_json_parse_value(text);
    if (v && v->kind != NX_JSON_OBJECT) {
        naxus_json_free(v);
        return NULL;
    }
    return v;
}

int naxus_json_duplicate_key(const NaxusJsonValue *obj, const char *key) {
    if (!obj || obj->kind != NX_JSON_OBJECT) return 0;
    int seen = 0;
    for (size_t i = 0; i < obj->as.obj.len; i++) {
        if (!strcmp(json_text(&obj->as.obj.members[i].key), key) && seen++) return 1;
    }
    return 0;
}

static const NaxusJsonValue *object_get(const NaxusJsonValue *obj, const char *key) {
    if (obj == NULL || obj->kind != NX_JSON_OBJECT || key == NULL) {
        return NULL;
    }
    for (size_t i = 0; i < obj->as.obj.len; i++) {
        if (strcmp(json_text(&obj->as.obj.members[i].key), key) == 0) {
            return &obj->as.obj.members[i].value;
        }
    }
    return NULL;
}

int naxus_json_object_unknown_key(
    const NaxusJsonValue *obj,
    const char *const *allowed,
    size_t allowed_len) {
    if (obj == NULL || obj->kind != NX_JSON_OBJECT) {
        return 1;
    }
    for (size_t i = 0; i < obj->as.obj.len; i++) {
        const char *k = json_text(&obj->as.obj.members[i].key);
        int ok = 0;
        for (size_t j = 0; j < allowed_len; j++) {
            if (strcmp(k, allowed[j]) == 0) {
                ok = 1;
                break;
            }
        }
        if (!ok) {
            return 1;
        }
    }
    return 0;
}

int naxus_json_value_kind(const NaxusJsonValue *v) {
    if (v == NULL) {
        return NX_JSON_NULL;
    }
    return (int)v->kind;
}

// Guard the recursive parser before allocating a DOM. Only JSON whitespace
// is permitted outside strings. Embedded NUL cannot enter C string views.
int naxus_json_input_bytes(const NaxusString *in) {
    if (!in || !in->len || in->len == SIZE_MAX || !naxus_valid_utf8(in->data, in->len)) return 0;
    unsigned depth = 0;
    int quoted = 0, escape = 0;
    for (size_t i = 0; i < in->len; i++) {
        unsigned char ch = in->data[i];
        // The parser checks control characters and whitespace. Only a
        // literal NUL could hide a suffix at the byte-string boundary.
        if (!ch) return 0;
        if (escape) { escape = 0; continue; }
        if (quoted && ch == '\\') { escape = 1; continue; }
        if (ch == '"') quoted = !quoted;
        if (quoted) continue;
        if ((ch == NX_JSON_ARRAY_SYNTAX[0] || ch == NX_JSON_OBJECT_SYNTAX[0]) && ++depth > NX_INPUT_DEPTH) return 0;
        if ((ch == NX_JSON_ARRAY_SYNTAX[1] || ch == NX_JSON_OBJECT_SYNTAX[1]) && !depth--) return 0;
    }
    return !depth && !quoted;
}

// Some routes consume no fields but still reject malformed JSON. Keep
// the last typed decoder status intact and release this temporary tree now.
int naxus_json_consume_container(NaxusJsonValue *doc) {
    if (!doc) return 0;
    int kind = naxus_json_value_kind(doc);
    naxus_json_free(doc);
    return kind == nx_json_kind[NX_RECORD] || kind == nx_json_kind[NX_ROWS];
}

// A complete, NUL-terminated UTF-8 frame owned by the caller. Use the same
// input guard and parser as a handler without retaining any request state.
int nx_json_container_text(const char *value) {
    if (!value) return 0;
    NaxusString in = {value, strlen(value)};
    return naxus_json_input_bytes(&in) && naxus_json_consume_container(naxus_json_parse_value(value));
}

#endif

// In the development SDK these three functions are a separate archive
// member. Reading integer tokens alone must not link decimal arithmetic.
#ifndef NX_SPLIT_DECIMAL
extern void naxus_string_free(NaxusString *s);
extern NaxusString *naxus_decimal_parse(const NaxusString *s);

NaxusString *naxus_json_decimal(const NaxusJsonValue *v) {
    if (!v || (v->kind != NX_JSON_STRING && v->kind != NX_JSON_NUMBER)) return NULL;
    const char *text = json_text(&v->as.text);
    NaxusString raw = {text, strlen(text)};
    return naxus_decimal_parse(&raw);
}

int naxus_json_fill_list_decimal(const NaxusJsonValue *arr, void *list) {
    if (!arr || !list || arr->kind != NX_JSON_ARRAY) return -1;
    for (size_t i = 0; i < arr->as.arr.len; ++i) {
        NaxusString *val = naxus_json_decimal(&arr->as.arr.values[i]);
        if (!val) return -1;
        int ok = naxus_list_string_push_cstr(list,val->data);
        naxus_string_free(val);
        if (!ok) return -1;
    }
    return 0;
}

int naxus_json_fill_map_decimal(const NaxusJsonValue *obj, void *map) {
    if (!obj || !map || obj->kind != NX_JSON_OBJECT) return -1;
    for (size_t i = 0; i < obj->as.obj.len; ++i) {
        const char *name = json_text(&obj->as.obj.members[i].key);
        NaxusString key = {name,strlen(name)};
        NaxusString *val = naxus_json_decimal(&obj->as.obj.members[i].value);
        if (!val) return -1;
        double status = naxus_map_set_string(map,&key,val);
        naxus_string_free(val);
        if (status != 0.0) return -1;
    }
    return 0;
}

#endif

#ifndef NX_JSON_DECIMAL_ONLY
// Borrow the complete ASCII token held by the tree. The caller checks
// the JSON tag and must finish reading before naxus_json_free.
const char *naxus_json_number_token(const NaxusJsonValue *v) {
    return v && v->kind == NX_JSON_NUMBER ? json_text(&v->as.text) : NULL;
}

double naxus_json_value_as_number(const NaxusJsonValue *v) {
    if (v != NULL && v->kind == NX_JSON_NUMBER) {
        return strtod(json_text(&v->as.text), NULL);
    }
    return 0.0;
}

int naxus_json_value_as_bool(const NaxusJsonValue *v) {
    if (v != NULL && v->kind == NX_JSON_BOOL) {
        return v->as.boolean;
    }
    return 0;
}

const char *naxus_json_value_as_cstr(const NaxusJsonValue *v) {
    if (v != NULL && v->kind == NX_JSON_STRING) {
        return json_text(&v->as.text);
    }
    return NULL;
}

const NaxusJsonValue *naxus_json_value_as_object(const NaxusJsonValue *v) {
    if (v != NULL && v->kind == NX_JSON_OBJECT) {
        return v;
    }
    return NULL;
}

const NaxusJsonValue *naxus_json_object_field(const NaxusJsonValue *obj, const char *key) {
    return object_get(obj, key);
}

const NaxusJsonValue *naxus_json_value_as_array(const NaxusJsonValue *v) {
    if (v != NULL && v->kind == NX_JSON_ARRAY) {
        return v;
    }
    return NULL;
}

long long naxus_json_array_len(const NaxusJsonValue *arr) {
    if (arr == NULL || arr->kind != NX_JSON_ARRAY) {
        return 0;
    }
    return (long long)arr->as.arr.len;
}

const NaxusJsonValue *naxus_json_array_at(const NaxusJsonValue *arr, long long index) {
    if (arr == NULL || arr->kind != NX_JSON_ARRAY || index < 0) {
        return NULL;
    }
    if ((size_t)index >= arr->as.arr.len) {
        return NULL;
    }
    return &arr->as.arr.values[(size_t)index];
}

/* 0 = ok, -1 = 型不正 */
int naxus_json_fill_list_string(const NaxusJsonValue *arr, void *list) {
    if (arr == NULL || arr->kind != NX_JSON_ARRAY || list == NULL) {
        return -1;
    }
    for (size_t i = 0; i < arr->as.arr.len; i++) {
        const char *s = naxus_json_value_as_cstr(&arr->as.arr.values[i]);
        if (s == NULL) {
            return -1;
        }
        if (!naxus_list_string_push_cstr(list, s)) return -1;
    }
    return 0;
}

// These two collection entry points retain the original signed 64-bit ABI.
// Never round their tokens through a double before checking the range.
int naxus_json_exact_int(const NaxusJsonValue *, int64_t *);

int naxus_json_fill_list_int(const NaxusJsonValue *arr, void *list) {
    if (arr == NULL || arr->kind != NX_JSON_ARRAY || list == NULL) {
        return -1;
    }
    for (size_t i = 0; i < arr->as.arr.len; i++) {
        int64_t n;
        if (!naxus_json_exact_int(&arr->as.arr.values[i], &n)) {
            return -1;
        }
        if (!naxus_list_int_push(list, n)) return -1;
    }
    return 0;
}

int naxus_json_fill_map_int(const NaxusJsonValue *obj, void *map_inst) {
    if (obj == NULL || obj->kind != NX_JSON_OBJECT || map_inst == NULL) {
        return -1;
    }
    for (size_t k = 0; k < obj->as.obj.len; k++) {
        size_t i = NX_MAP_LAST ? k : obj->as.obj.len - k - 1;
        const char *key = json_text(&obj->as.obj.members[i].key);
        int64_t n;
        if (key == NULL || !naxus_json_exact_int(&obj->as.obj.members[i].value, &n)) {
            return -1;
        }
        NaxusString k;
        k.data = key;
        k.len = strlen(key);
        if (naxus_map_set_int(map_inst, &k, n) != 0.0) {
            return -1;
        }
    }
    return 0;
}

int naxus_json_fill_map_string(const NaxusJsonValue *obj, void *map_inst) {
    if (obj == NULL || obj->kind != NX_JSON_OBJECT || map_inst == NULL) {
        return -1;
    }
    // Map.set overwrites. Traverse in the direction selected by the SDK.
    for (size_t k = 0; k < obj->as.obj.len; k++) {
        size_t i = NX_MAP_LAST ? k : obj->as.obj.len - k - 1;
        const char *key = json_text(&obj->as.obj.members[i].key);
        const char *val = naxus_json_value_as_cstr(&obj->as.obj.members[i].value);
        if (key == NULL || val == NULL) {
            return -1;
        }
        NaxusString k;
        NaxusString v;
        k.data = key;
        k.len = strlen(key);
        v.data = val;
        v.len = strlen(val);
        if (naxus_map_set_string(map_inst, &k, &v) != 0.0) {
            return -1;
        }
    }
    return 0;
}
// Offsets are computed by LLVM from the target layout. Encoding borrows rows.
#include <stdio.h>
#include <math.h>
typedef struct { const NaxusString *key; size_t offset; int kind; } JsonField;
typedef struct { char *data; size_t len, cap; } JsonWriter;
extern long long naxus_list_ptr_len(void *);
extern void *naxus_list_ptr_get(void *, long long);
extern NaxusString *naxus_string_from_owned_cstr(char *);

static void write_byte(JsonWriter *w, char byte) {
    if (w->len == w->cap) {
        // Keep the old buffer until growth succeeds. A failed writer stays
        // failed, so an allocation failure can never publish a JSON prefix.
        if (w->cap > SIZE_MAX / 2) { w->len = SIZE_MAX; return; }
        size_t capacity = w->cap ? 2 * w->cap : 128;
        char *next = realloc(w->data, capacity);
        if (!next) { w->len = SIZE_MAX; return; }
        w->data = next;
        w->cap = capacity;
    }
    if (w->len != SIZE_MAX) w->data[w->len++] = byte;
}

static void write_text(JsonWriter *w, const char *text) {
    while (*text) write_byte(w, *text++);
}

static void write_quoted(JsonWriter *w, const NaxusString *s) {
    write_byte(w, '"');
    for (size_t i = 0; s && i < s->len; ++i) {
        unsigned char ch = s->data[i];
        int action = ch < 128 ? nx_json_escape[ch] : 0;
        if (action == 2) {
            char escape[7];
            snprintf(escape, sizeof escape, "\\u%04x", ch);
            write_text(w, escape);
        } else {
            if (action == 1) write_byte(w, '\\');
            write_byte(w, ch);
        }
    }
    write_byte(w, '"');
}

// The standalone C entry has no linked SDK method. Generated programs
// pass their own reader and never fall back to this compatibility ABI.
int naxus_json_legacy_reader(const NaxusString *token, size_t length, int kind, int64_t *out) {
    if (nx_decimal(token->data, length, out) != NX_EXACT) return 0;
    return (kind & NX_WIDE) || nx_int32_status(*out) == NX_EXACT;
}

int naxus_json_exact_int(const NaxusJsonValue *v, int64_t *out) {
    const char *raw = naxus_json_number_token(v);
    if (!raw) return 0;
    NaxusString token = {raw, strlen(raw)};
    return naxus_json_legacy_reader(&token, token.len, NX_I64, out);
}

static int write_record(JsonWriter *w, const char *row, const JsonField *flat,
                        const WireField *tree, size_t count) {
    if (!row) return 0;
    write_byte(w, NX_JSON_OBJECT_SYNTAX[0]);
    for (size_t i = 0; i < count; ++i) {
        if (i) write_byte(w, NX_JSON_OBJECT_SYNTAX[2]);
        write_quoted(w, tree ? tree[i].key : flat[i].key);
        write_byte(w, NX_JSON_OBJECT_SYNTAX[3]);
        const void *slot = row + (tree ? i * sizeof(uintptr_t) : flat[i].offset);
        int kind = tree ? (int)tree[i].kind : flat[i].kind;
        char number[64];
        switch (kind) {
        case NX_INT:
        case NX_I64: {
            int64_t v;
            memcpy(&v, slot, sizeof v);
            snprintf(number, sizeof number, "%lld", (long long)v);
            write_text(w, number);
            break;
        }
        case NX_DOUBLE: {
            double v;
            memcpy(&v, slot, sizeof v);
            snprintf(number, sizeof number, "%.17g", v);
            write_text(w, isfinite(v) ? number : NX_JSON_NIL);
            break;
        }
        case NX_BOOL:
            write_text(w, *(const unsigned char *)slot ? NX_JSON_TRUE : NX_JSON_FALSE);
            break;
        default: {
            void *ptr;
            memcpy(&ptr, slot, sizeof ptr);
            if (!ptr && kind == NX_NULLABLE_TEXT) { write_text(w, NX_JSON_NIL); break; }
            if (!ptr) return 0;
            if (kind == NX_TEXT || kind == NX_NULLABLE_TEXT) write_quoted(w, ptr);
            else if (tree && kind == NX_RECORD) {
                if (!write_record(w, ptr, NULL, tree[i].child, tree[i].count)) return 0;
            } else if (kind == NX_STRINGS || (tree && kind == NX_ROWS)) {
                long long n = naxus_list_ptr_len(ptr);
                write_byte(w, NX_JSON_ARRAY_SYNTAX[0]);
                for (long long k = 0; k < n; ++k) {
                    void *item = naxus_list_ptr_get(ptr, k);
                    if (!item) return 0;
                    if (k) write_byte(w, NX_JSON_ARRAY_SYNTAX[2]);
                    if (kind == NX_STRINGS) write_quoted(w, item);
                    else if (!write_record(w, item, NULL, tree[i].child, tree[i].count)) return 0;
                }
                write_byte(w, NX_JSON_ARRAY_SYNTAX[1]);
            } else return 0;
        }
        }
    }
    write_byte(w, NX_JSON_OBJECT_SYNTAX[1]);
    return w->len != SIZE_MAX;
}

static NaxusString *encode_records(void *value, int list, const JsonField *flat,
                                   const WireField *tree, size_t n) {
    JsonWriter w = {0};
    long long len = list ? naxus_list_ptr_len(value) : 1;
    if (list) write_byte(&w, NX_JSON_ARRAY_SYNTAX[0]);
    for (long long i = 0; i < len; ++i) {
        if (i) write_byte(&w, NX_JSON_ARRAY_SYNTAX[2]);
        const char *row = list ? naxus_list_ptr_get(value, i) : value;
        if (!write_record(&w, row, flat, tree, n)) { free(w.data); return NULL; }
    }
    if (list) write_byte(&w, NX_JSON_ARRAY_SYNTAX[1]);
    write_byte(&w, 0);
    if (w.len == SIZE_MAX) { free(w.data); return NULL; }
    return naxus_string_from_owned_cstr(w.data);
}

NaxusString *naxus_json_encode(void *value, int list, const JsonField *fields, size_t n) {
    return encode_records(value, list, fields, NULL, n);
}

NaxusString *naxus_json_encode_tree(void *value, const WireField *tree, size_t n) {
    return encode_records(value, 0, NULL, tree, n);
}

NaxusString *naxus_json_quote(const NaxusString *s) {
    // At most six output bytes per byte, plus two quotes and the terminator.
    if (!s || s->len > (SIZE_MAX - 3) / 6) return NULL;
    size_t capacity = 6 * s->len + 3;
    JsonWriter w = {malloc(capacity), 0, capacity};
    if (!w.data) return NULL;
    write_quoted(&w, s);
    write_byte(&w, 0);
    return naxus_string_from_owned_cstr(w.data);
}
#endif
