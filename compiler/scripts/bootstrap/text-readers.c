// Inject borrowed, length-delimited inputs that source and argv reject.
#include "../../runtime/naxus_string.h"
#include <assert.h>
#include <stdio.h>

extern int verify_views(const NaxusString *, const NaxusString *);
#define VIEW(s) (&(NaxusString){(s), sizeof(s) - 1})

__attribute__((constructor)) static void check_views(void) {
    int before = live;
    assert(!verify_views(VIEW("A\0日𐐀"), VIEW("\0日")));
    assert(!verify_views(VIEW("01234567"), VIEW("01234567")));
    assert(!verify_views(VIEW("01234567a"), VIEW("01234567b")));
    assert(!verify_views(VIEW("01234567012345670123456701234567"), VIEW("01234567012345670123456701234567")));
    assert(!verify_views(VIEW("01234567012345670123456701234567"), VIEW("01234567012345670123456701234566")));
    assert(!verify_views(VIEW("𐐀01234567012345670123456701234567z"), VIEW("7z")));
    assert(!verify_views(VIEW("0123456701234567012345670123456\x80z"), VIEW("6z")));
    assert(!verify_views(VIEW("a\0\xff" "ba"), VIEW("ba")));
    assert(!verify_views(VIEW("aba"), VIEW("aa")));
    assert(!verify_views(VIEW("𐐀0123456789日"), VIEW("89日")));
    assert(!verify_views(VIEW("1234567\x80" "ab"), VIEW("1234567�ab")));
    assert(!verify_views(VIEW("abc0123456789xyz"), VIEW("0123456789")));
    assert(!verify_views(VIEW("\xff"), VIEW("�")));
    assert(!verify_views(VIEW("�"), VIEW("\x80")));
    assert(!verify_views(VIEW("\xed\xa0\x80"), VIEW("���")));
    assert(!verify_views(VIEW("\xe0\x80\xaf"), VIEW("���")));
    assert(!verify_views(VIEW("\xf4\x90\x80\x80"), VIEW("����")));
    assert(!verify_views(VIEW("\xf4\x8f\xbf\xbf"), VIEW("\xf4\x8f\xbf\xbf")));
    char sequence[] = "A𐐀z";
    for (int i = 1; i <= 4; ++i) {
        for (int byte = 0; byte < 256; ++byte) {
            sequence[i] = (char)byte;
            NaxusString input = {sequence, sizeof sequence - 1}, truncated = {sequence + 1, i};
            int result = verify_views(&input, &truncated);
            if (result) fprintf(stderr, "byte %d at %d failed check %d\n", byte, i, result);
            assert(!result);
            assert(!verify_views(&truncated, VIEW("�")));
            assert(live == before);
        }
        sequence[i] = "A𐐀z"[i];
    }
    assert(live == before);
}
