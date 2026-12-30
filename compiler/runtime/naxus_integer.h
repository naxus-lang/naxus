#pragma once
#include <stdint.h>
#include <stddef.h>

// Input is a decimal lexeme. JSON grammar is checked by the parser, while
// queries also allow a leading +, leading zeroes, .5 and 1. forms.
typedef enum {
    NX_EXACT, NX_INVALID, NX_FRACTION, NX_NEG_FRACTION, NX_HIGH, NX_LOW, NX_HUGE, NX_SUBUNIT
} NxIntegerStatus;

// Language int has a narrower domain than the LP64 transport slot.
static inline NxIntegerStatus nx_int32_status(int64_t value) {
    if (value < INT32_MIN) return NX_LOW;
    if (value > INT32_MAX) return NX_HIGH;
    return NX_EXACT;
}

static inline int nx_digit(char c) { return c >= '0' && c <= '9'; }

static inline NxIntegerStatus nx_decimal(const char *s, size_t n, int64_t *out) {
    if (!n || n > INT64_MAX / 4) return NX_INVALID;
    int negative = s[0] == '-';
    size_t i = negative || s[0] == '+';
    int point = 0, any = 0;
    int64_t fraction = 0, significant = 0, last = 0, power = 0;
    uint64_t head = 0;
    for (; i < n; ++i) {
        if (s[i] == '.' && !point) { point = 1; continue; }
        if (!nx_digit(s[i])) break;
        any = 1;
        fraction += point;
        if (s[i] == '0' && !significant) continue;
        if (++significant <= 19) head = head * 10 + (s[i] - '0');
        if (s[i] != '0') last = significant;
    }
    if (!any) return NX_INVALID;
    if (i < n && (s[i] == 'e' || s[i] == 'E')) {
        ++i;
        int minus = i < n && s[i] == '-';
        if (minus || (i < n && s[i] == '+')) ++i;
        if (i == n) return NX_INVALID;
        for (; i < n; ++i) {
            if (!nx_digit(s[i])) return NX_INVALID;
            if (power <= ((int64_t)n + 310) / 10)
                power = power * 10 + (s[i] - '0');
            else power = (int64_t)n + 310;
        }
        if (minus) power = -power;
    }
    if (i != n) return NX_INVALID;
    if (!significant) { *out = 0; return NX_EXACT; }
    int64_t width = significant + power - fraction;
    if (width < last) return negative ? NX_NEG_FRACTION : width <= 0 ? NX_SUBUNIT : NX_FRACTION;
    if (width > 309) return negative ? NX_NEG_FRACTION : NX_HUGE;
    if (width > 19) return negative ? NX_LOW : NX_HIGH;
    int64_t kept = significant < 19 ? significant : 19;
    while (kept > width) { head /= 10; --kept; }
    while (kept < width) { head *= 10; ++kept; }
    if (head > (uint64_t)INT64_MAX + negative) return negative ? NX_LOW : NX_HIGH;
    *out = head > INT64_MAX ? INT64_MIN : negative ? -(int64_t)head : (int64_t)head;
    return NX_EXACT;
}
