// Private LP64 unit. No container, growth, bounds or ownership policy.
// Fixed-size byte copies are LLVM intrinsics, even without optimization.
// No aliasing or alignment requirement is added to the untyped storage.
#include "naxus_memory.h"

_Static_assert(sizeof(uintptr_t) == 8 && sizeof(size_t) == 8, "LP64 storage");
#define PRIMITIVE __attribute__((always_inline))

PRIMITIVE uint64_t nx_load_word(uintptr_t address) {
    uint64_t value;
    __builtin_memcpy(&value, (void *)address, sizeof(value));
    return value;
}
PRIMITIVE void nx_store_word(uintptr_t address, uint64_t value) {
    __builtin_memcpy((void *)address, &value, sizeof(value));
}
PRIMITIVE uint64_t nx_load_byte(uintptr_t address) {
    return *(unsigned char *)address;
}
PRIMITIVE void nx_store_byte(uintptr_t address, uint64_t value) {
    *(unsigned char *)address = (unsigned char)value;
}
PRIMITIVE double nx_float_value(uint64_t bits) {
    double value;
    __builtin_memcpy(&value, &bits, sizeof(value));
    return value;
}
PRIMITIVE uintptr_t nx_zero_bytes(uintptr_t region, size_t bytes) {
    return (uintptr_t)nx_zero((NxRegion *)region, bytes);
}
PRIMITIVE uintptr_t nx_alloc_bytes(uintptr_t region, size_t bytes, size_t align) {
    return (uintptr_t)nx_storage((NxRegion *)region, bytes, align);
}
PRIMITIVE uintptr_t nx_realloc_bytes(uintptr_t address, size_t bytes) {
    return (uintptr_t)realloc((void *)address, bytes);
}
PRIMITIVE void nx_release_bytes(uintptr_t region, uintptr_t address) {
    nx_release((NxRegion *)region, (void *)address);
}
PRIMITIVE void nx_copy_bytes(uintptr_t dest, uintptr_t src, size_t bytes) {
    memcpy((void *)dest, (void *)src, bytes);
}
PRIMITIVE void nx_move_bytes(uintptr_t dest, uintptr_t src, size_t bytes) {
    memmove((void *)dest, (void *)src, bytes);
}
PRIMITIVE int nx_equal_bytes(uintptr_t left, uintptr_t right, size_t bytes) {
    return !memcmp((const void *)left, (const void *)right, bytes);
}
PRIMITIVE size_t nx_cstring_length(uintptr_t address) {
    return strlen((const char *)address);
}
PRIMITIVE uintptr_t nx_empty_cstring(void) {
    return (uintptr_t)"";
}
PRIMITIVE int nx_contains_byte(uintptr_t address, uint64_t value, size_t bytes) {
    return memchr((const void *)address, (unsigned char)value, bytes) != NULL;
}
// Adapt an explicit byte range to the existing owned-string ABI.
typedef struct { const char *data; size_t len; } NxTextView;
extern void *naxus_string_dup(const NxTextView *);
PRIMITIVE uintptr_t nx_owned_string(uintptr_t address, size_t bytes) {
    NxTextView text = {(const char *)address, bytes};
    return (uintptr_t)naxus_string_dup(&text);
}
PRIMITIVE void nx_invoke_drop(uintptr_t callback, uintptr_t address) {
    ((void (*)(void *))callback)((void *)address);
}
PRIMITIVE uintptr_t nx_invoke_clone(uintptr_t callback, uintptr_t address) {
    return (uintptr_t)((void *(*)(void *))callback)((void *)address);
}
PRIMITIVE void nx_abort(void) { abort(); }

// Keep the offset separate so LLVM can use base-relative addressing.
// The caller has already checked that the byte range is in this allocation.
PRIMITIVE uint64_t nx_load_word_at(uintptr_t base, size_t offset) {
    uint64_t value;
    __builtin_memcpy(&value, (const unsigned char *)base + offset, sizeof(value));
    return value;
}
PRIMITIVE void nx_store_word_at(uintptr_t base, size_t offset, uint64_t value) {
    __builtin_memcpy((unsigned char *)base + offset, &value, sizeof(value));
}
