#pragma once
#include <stdint.h>
#include <stddef.h>

// Four words per field in an LLVM application descriptor. The slot index
// is the declaration position. Children are immutable and shared.
typedef struct WireField {
    const struct NaxusString *key;
    uintptr_t kind;
    size_t count;
    const struct WireField *child;
} WireField;
enum { NX_TEXT, NX_INT, NX_DOUBLE, NX_BOOL, NX_STRINGS, NX_MAP, NX_RECORD, NX_ROWS, NX_NULLABLE_TEXT,
       NX_WIDE = 16, NX_I64 = NX_INT | NX_WIDE };
