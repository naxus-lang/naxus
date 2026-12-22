// Included by naxus_rt.c. The external representation is an immutable,
// canonical base-ten string. The same copy/drop ABI works for collections.
#include <limits.h>
#include <stdint.h>

typedef struct {
    unsigned char *digits; // little endian coefficient, one digit per byte
    size_t n, scale;
    int negative;
} NxDec;

static size_t dec_size(size_t a, size_t b) {
    if (a > SIZE_MAX - b)
        abort();
    return a + b;
}

static NxDec dec_new(size_t cap) {
    NxDec a = {calloc(cap, 1), 1, 0, 0};
    if (!a.digits)
        abort();
    return a;
}

static void dec_trim(NxDec *a) {
    while (a->n > 1 && !a->digits[a->n - 1])
        --a->n;
}

static int dec_zero(NxDec a) { return a.n == 1 && a.digits[0] == 0; }

// Reject non-decimal strings before any arithmetic. No strtod or binary float.
static int dec_read(const NaxusString *s, NxDec *a) {
    if (!s || !s->len || !s->data)
        return 0;
    const char *p = s->data;
    size_t start = p[0] == '-' || p[0] == '+';
    if (start == s->len)
        return 0;
    size_t scale = 0;
    for (size_t i = start; i < s->len; ++i) {
        if (p[i] == '.' && !scale && i > start && i + 1 < s->len) {
            scale = s->len - i - 1;
        } else if (p[i] < '0' || p[i] > '9')
            return 0;
    }
    *a = dec_new(s->len);
    a->scale = scale;
    a->n = 0;
    for (size_t i = s->len; i > start; --i) {
        if (p[i - 1] != '.')
            a->digits[a->n++] = p[i - 1] - '0';
    }
    dec_trim(a);
    a->negative = p[0] == '-' && !dec_zero(*a);
    return 1;
}

static NaxusString *dec_text(NxDec a) {
    dec_trim(&a);
    if (dec_zero(a))
        return copy_string("0", 1);
    while (a.scale && !a.digits[0]) {
        ++a.digits;
        --a.scale;
        --a.n;
    }
    size_t n = a.n > a.scale ? a.n : dec_size(a.scale, 1);
    char *buf = malloc(dec_size(n, 2));
    if (!buf)
        abort();
    size_t len = 0;
    if (a.negative)
        buf[len++] = '-';
    for (size_t i = n; i; --i) {
        if (i == a.scale)
            buf[len++] = '.';
        buf[len++] = i <= a.n ? '0' + a.digits[i - 1] : '0';
    }
    NaxusString *result = copy_string(buf, len);
    free(buf);
    return result;
}

NaxusString *naxus_decimal_parse(const NaxusString *s) {
    NxDec a;
    if (!dec_read(s, &a))
        return NULL;
    NaxusString *out = dec_text(a);
    free(a.digits);
    return out;
}

NaxusString *naxus_decimal_from_int(uint64_t value, int is_signed) {
    char buf[32];
    if (is_signed)
        snprintf(buf, sizeof buf, "%lld", (long long)value);
    else
        snprintf(buf, sizeof buf, "%llu", (unsigned long long)value);
    return naxus_string_from_cstr(buf);
}

static void dec_shift(NxDec *a, size_t places) {
    if (!places || dec_zero(*a))
        return;
    size_t n = dec_size(a->n, places);
    a->digits = realloc(a->digits, n);
    if (!a->digits)
        abort();
    memmove(a->digits + places, a->digits, a->n);
    memset(a->digits, 0, places);
    a->n = n;
}

static void dec_align(NxDec *a, NxDec *b) {
    size_t scale = a->scale > b->scale ? a->scale : b->scale;
    dec_shift(a, scale - a->scale);
    dec_shift(b, scale - b->scale);
    a->scale = b->scale = scale;
}

static int dec_mag(NxDec a, NxDec b) {
    if (a.n != b.n)
        return a.n > b.n ? 1 : -1;
    for (size_t i = a.n; i; --i) {
        if (a.digits[i - 1] != b.digits[i - 1])
            return a.digits[i - 1] > b.digits[i - 1] ? 1 : -1;
    }
    return 0;
}

int naxus_decimal_cmp(const NaxusString *left, const NaxusString *right) {
    NxDec a, b;
    if (!dec_read(left, &a) || !dec_read(right, &b))
        abort();
    dec_align(&a, &b);
    int cmp = a.negative != b.negative ? 1 : dec_mag(a, b);
    if (a.negative)
        cmp = -cmp;
    free(a.digits);
    free(b.digits);
    return cmp;
}

// Subtract magnitudes in place, with a >= b.
static void dec_sub(NxDec *a, NxDec b) {
    int borrow = 0;
    for (size_t i = 0; i < a->n; ++i) {
        int v = a->digits[i] - borrow - (i < b.n ? b.digits[i] : 0);
        borrow = v < 0;
        a->digits[i] = v + 10 * borrow;
    }
    dec_trim(a);
}

static NaxusString *dec_sum(NxDec a, NxDec b) {
    if (dec_mag(a, b) < 0) {
        NxDec tmp = a;
        a = b;
        b = tmp;
    }
    if (a.negative != b.negative) {
        dec_sub(&a, b);
        return dec_text(a);
    }
    NxDec sum = dec_new(dec_size(a.n, 1));
    sum.negative = a.negative;
    sum.scale = a.scale;
    int carry = 0;
    for (size_t i = 0; i < a.n; ++i) {
        int v = a.digits[i] + (i < b.n ? b.digits[i] : 0) + carry;
        sum.digits[i] = v % 10;
        carry = v / 10;
    }
    sum.n = a.n;
    if (carry)
        sum.digits[sum.n++] = carry;
    NaxusString *out = dec_text(sum);
    free(sum.digits);
    return out;
}

static NaxusString *dec_mul(NxDec a, NxDec b) {
    NxDec product = dec_new(dec_size(a.n, b.n));
    product.n = a.n + b.n;
    product.scale = dec_size(a.scale, b.scale);
    product.negative = a.negative != b.negative;
    for (size_t i = 0; i < a.n; ++i) {
        int carry = 0;
        for (size_t j = 0; j < b.n; ++j) {
            int v = product.digits[i + j] + carry + a.digits[i] * b.digits[j];
            product.digits[i + j] = v % 10;
            carry = v / 10;
        }
        product.digits[i + b.n] = carry;
    }
    NaxusString *out = dec_text(product);
    free(product.digits);
    return out;
}

// The remainder has room for one more digit than the divisor.
static int dec_next(NxDec *rem, NxDec divisor, int digit) {
    if (!dec_zero(*rem)) {
        memmove(rem->digits + 1, rem->digits, rem->n);
        ++rem->n;
    }
    rem->digits[0] = digit;
    int n = 0;
    while (dec_mag(*rem, divisor) >= 0) {
        dec_sub(rem, divisor);
        ++n;
    }
    return n;
}

static int dec_increment(int mode, int negative, int odd, int next, int tail) {
    // Same mode identifiers as naxus_syntax::rounding_mode.
    switch (mode) {
    case 1:
        return next >= 5;
    case 2:
        return next > 5 || (next == 5 && (tail || odd));
    case 3:
        return 0;
    case 4:
        return 1;
    case 5:
        return negative;
    case 6:
        return !negative;
    case 7:
        return next > 5 || (next == 5 && tail);
    default:
        abort();
    }
}

static NaxusString *dec_div(NxDec a, NxDec b, int64_t places, int mode, int *error) {
    if (dec_zero(b)) {
        *error = 1;
        return NULL;
    }
    if (places < 0) {
        *error = 4;
        return NULL;
    }
    // After scale alignment a finite quotient has reduced denominator 2^i*5^j.
    // Both exponents are < 4 * digits(b). A nonzero remainder beyond this
    // bound proves the decimal expansion repeats, without a precision cutoff.
    if (b.n > SIZE_MAX / 4)
        abort();
    size_t bound = 4 * b.n;
    size_t limit = mode && (uint64_t)places < bound ? (size_t)places : bound;
    NxDec rem = dec_new(dec_size(b.n, 1));
    NxDec q = dec_new(dec_size(dec_size(a.n, limit), 1));
    q.negative = a.negative != b.negative;
    q.n = 0;
    for (size_t i = a.n; i; --i)
        q.digits[q.n++] = dec_next(&rem, b, a.digits[i - 1]);
    while (!dec_zero(rem) && q.scale < limit) {
        q.digits[q.n++] = dec_next(&rem, b, 0);
        ++q.scale;
    }
    if (!dec_zero(rem) && mode && (uint64_t)places > bound) {
        size_t size = dec_size(dec_size(a.n, (size_t)places), 1);
        unsigned char *expanded = realloc(q.digits, size);
        if (!expanded) {
            *error = 4;
            goto done;
        }
        q.digits = expanded;
        while (q.scale < (size_t)places) {
            q.digits[q.n++] = dec_next(&rem, b, 0);
            ++q.scale;
        }
    }
    // Long division produces the most significant digit first.
    for (size_t i = 0; i < q.n / 2; ++i) {
        unsigned char tmp = q.digits[i];
        q.digits[i] = q.digits[q.n - 1 - i];
        q.digits[q.n - 1 - i] = tmp;
    }
    if (!dec_zero(rem)) {
        if (!mode) {
            *error = 2;
            goto done;
        }
        int next = dec_next(&rem, b, 0);
        if (dec_increment(mode, q.negative, q.digits[0] % 2, next, !dec_zero(rem))) {
            size_t i = 0;
            while (i < q.n && q.digits[i] == 9)
                q.digits[i++] = 0;
            if (i == q.n)
                q.digits[q.n++] = 1;
            else
                ++q.digits[i];
        }
    }
done:
    free(rem.digits);
    NaxusString *out = *error ? NULL : dec_text(q);
    free(q.digits);
    return out;
}

NaxusString *naxus_decimal_calc(int op, const NaxusString *left, const NaxusString *right,
                                int64_t places, int mode, int *error) {
    NxDec a, b;
    if (!dec_read(left, &a) || !dec_read(right, &b))
        abort();
    NaxusString *out;
    if (op == '*')
        out = dec_mul(a, b);
    else {
        dec_align(&a, &b);
        if (op == '/') {
            *error = 0;
            out = dec_div(a, b, places, mode, error);
        } else {
            if (op == '-')
                b.negative = !b.negative;
            out = dec_sum(a, b);
        }
    }
    free(a.digits);
    free(b.digits);
    return out;
}
