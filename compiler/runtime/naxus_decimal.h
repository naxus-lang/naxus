// Compatibility for standalone compilation without the development archive.
// The external representation is an immutable,
// canonical base-ten string. The same copy/drop ABI works for collections.
#include <limits.h>
#include <stdint.h>

#ifndef NX_DECIMAL_MEMBER
typedef struct {
    unsigned char *digits; // little endian coefficient, one digit per byte
    size_t n, scale;
    int negative;
} NxDec;

static size_t dec_size(size_t a, size_t b) {
    return a > SIZE_MAX - b ? SIZE_MAX : a + b;
}

static NxDec dec_new(size_t cap) {
    NxDec a = {calloc(cap, 1), 1, 0, 0};
    return a;
}

static void dec_trim(NxDec *a) {
    while (a->n > 1 && !a->digits[a->n - 1])
        --a->n;
}

static int dec_zero(NxDec a) { return a.n == 1 && a.digits[0] == 0; }

// Return 1 for success, 0 for malformed input and -1 for allocation failure.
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
    if (!a->digits)
        return -1;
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
        return naxus_string_from_cstr("0");
    while (a.scale && !a.digits[0]) {
        ++a.digits;
        --a.scale;
        --a.n;
    }
    size_t n = a.n > a.scale ? a.n : dec_size(a.scale, 1);
    NaxusString *out = (NaxusString *)nx_string_storage(dec_size(n, (size_t)a.negative + (a.scale != 0)));
    if (!out)
        return NULL;
    char *buf = (char *)out->data;
    size_t len = 0;
    if (a.negative)
        buf[len++] = '-';
    for (size_t i = n; i; --i) {
        if (i == a.scale)
            buf[len++] = '.';
        buf[len++] = i <= a.n ? '0' + a.digits[i - 1] : '0';
    }
    return out;
}

// Null with no decimal error propagates the ordinary allocation failure.
NaxusString *naxus_decimal_read(const NaxusString *s, int *error) {
    NxDec a;
    int state = dec_read(s, &a);
    *error = state == 0 ? 3 : 0;
    if (state != 1)
        return NULL;
    NaxusString *out = dec_text(a);
    free(a.digits);
    return out;
}

NaxusString *naxus_decimal_parse(const NaxusString *s) {
    int error;
    return naxus_decimal_read(s, &error);
}
#endif

NaxusString *naxus_decimal_from_int(uint64_t value, int is_signed) {
    char buf[32];
    if (is_signed)
        snprintf(buf, sizeof buf, "%lld", (long long)value);
    else
        snprintf(buf, sizeof buf, "%llu", (unsigned long long)value);
    return naxus_string_from_cstr(buf);
}

#ifndef NX_DECIMAL_MEMBER
static int dec_shift(NxDec *a, size_t places) {
    if (!places || dec_zero(*a))
        return 1;
    size_t n = dec_size(a->n, places);
    unsigned char *expanded = realloc(a->digits, n);
    if (!expanded)
        return 0;
    a->digits = expanded;
    memmove(a->digits + places, a->digits, a->n);
    memset(a->digits, 0, places);
    a->n = n;
    return 1;
}

static int dec_align(NxDec *a, NxDec *b) {
    size_t scale = a->scale > b->scale ? a->scale : b->scale;
    if (!dec_shift(a, scale - a->scale) || !dec_shift(b, scale - b->scale))
        return 0;
    a->scale = b->scale = scale;
    return 1;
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

static int dec_pair(const NaxusString *left, const NaxusString *right,
                    NxDec *a, NxDec *b, int align) {
    if (dec_read(left, a) != 1)
        return 0;
    if (dec_read(right, b) == 1) {
        if (!align || dec_align(a, b))
            return 1;
        free(b->digits);
    }
    free(a->digits);
    return 0;
}

int naxus_decimal_try_cmp(const NaxusString *left, const NaxusString *right) {
    // Canonical operands of equal width, sign and scale can be compared
    // in place, even if no temporary storage is available.
    if (left && right && left->len == right->len && left->len &&
        (left->data[0] == '-') == (right->data[0] == '-')) {
        size_t n = left->len;
        const char *x = memchr(left->data, '.', n), *y = memchr(right->data, '.', n);
        if ((!x && !y) || (x && y && x - left->data == y - right->data)) {
            int order = memcmp(left->data, right->data, n);
            int result = (order > 0) - (order < 0);
            return left->data[0] == '-' ? -result : result;
        }
    }
    NxDec a, b;
    if (!dec_pair(left, right, &a, &b, 1))
        return INT_MIN;
    int cmp = a.negative != b.negative ? 1 : dec_mag(a, b);
    if (a.negative)
        cmp = -cmp;
    free(a.digits);
    free(b.digits);
    return cmp;
}

// Preserve the historical compiler's three-way comparison ABI.
int naxus_decimal_cmp(const NaxusString *left, const NaxusString *right) {
    int result = naxus_decimal_try_cmp(left, right);
    if (result == INT_MIN)
        abort();
    return result;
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
    if (!sum.digits)
        return NULL;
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
    if (!product.digits)
        return NULL;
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
        return NULL;
    size_t bound = 4 * b.n;
    size_t limit = mode && (uint64_t)places < bound ? (size_t)places : bound;
    NxDec rem = dec_new(dec_size(b.n, 1));
    if (!rem.digits)
        return NULL;
    NxDec q = dec_new(dec_size(dec_size(a.n, limit), 1));
    if (!q.digits) {
        free(rem.digits);
        return NULL;
    }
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
            free(q.digits);
            free(rem.digits);
            return NULL;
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
    if (error)
        *error = 0;
    if (op == '/' && right && right->len == 1 && right->data[0] == '0' && error) {
        *error = 1;
        return NULL;
    }
    if (!dec_pair(left, right, &a, &b, op != '*')) {
        if (!error)
            abort();
        return NULL;
    }
    NaxusString *out;
    if (op == '*')
        out = dec_mul(a, b);
    else {
        if (op == '/') {
            out = dec_div(a, b, places, mode, error);
        } else {
            if (op == '-')
                b.negative = !b.negative;
            out = dec_sum(a, b);
        }
    }
    free(a.digits);
    free(b.digits);
    if (!out && !error)
        abort();
    return out;
}
#endif
