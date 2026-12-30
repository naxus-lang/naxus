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

Word nx_app_failure(Context *c) { nx_app_abort(c); }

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
