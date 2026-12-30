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
    // Identical trailing continuation bytes can straddle the key boundary.
    assert(!verify_views(VIEW("a𐐀"), VIEW("\x90\x90\x80")));
    assert(!verify_views(VIEW("\xc2\x80"), VIEW("\x80")));
    assert(!verify_views(VIEW("\xc2\x80"), VIEW("\xc3\x80")));
    assert(!verify_views(VIEW("\xe1\x80\x80"), VIEW("\xe2\x80\x80")));
    assert(!verify_views(VIEW("\xf0\x90\x80\x80"), VIEW("\xf1\x90\x80\x80")));
    assert(!verify_views(VIEW("a\xff日\xf0\x80"), VIEW("��")));
    assert(!verify_views(VIEW("a日��"), VIEW("\xf0\x80")));
    assert(!verify_views(VIEW("a\x80\x80\x80\x80"), VIEW("\x80\x80\x80\x80")));
    // The first equal scalar can have different input widths. Exercise
    // both sides of the small-key limit, a failed first hit and NUL.
    assert(!verify_views(VIEW("x\xffq\xff\0日z"), VIEW("�\0日z")));
    assert(!verify_views(VIEW("x�q�\0日z"), VIEW("\xff\0日z")));
    assert(!verify_views(VIEW("x\xffq\xff\0日zz"), VIEW("�\0日zz")));
    assert(!verify_views(VIEW("𐐀aaa𐐀aaaa"), VIEW("𐐀aaaa")));
    assert(!verify_views(VIEW("aaaaaaaaaaaaz"), VIEW("aaaaaaaz")));
    assert(!verify_views(VIEW("aaaaaaaaaaaaz"), VIEW("aaaaaaaaz")));
    assert(!verify_views(VIEW("aaaaaaz"), VIEW("aaaaaaaz")));
    assert(!verify_views(VIEW("àààààààé"), VIEW("àààé")));
    assert(!verify_views(VIEW("àààààààé"), VIEW("àààè")));
    assert(!verify_views(VIEW("!a\xff" "bcd"), VIEW("a\0bcd")));
    assert(!verify_views(VIEW("\0a\0\0b"), VIEW("\0\0b")));
    assert(!verify_views(VIEW("\x80" "01234567"), VIEW("01234567")));
    // An eight-byte suffix hit is insufficient to establish a longer match.
    assert(!verify_views(VIEW("X12345678"), VIEW("Y12345678")));
    assert(!verify_views(VIEW("01234567X1234567"), VIEW("0123456781234567")));
    assert(!verify_views(VIEW("x𐐀0123456789abcdef"), VIEW("0123456789abcdef")));
    assert(!verify_views(VIEW("x𐐀0123456789abcdefg"), VIEW("0123456789abcdefg")));
    assert(!verify_views(VIEW("1234567\0abcdefgh"), VIEW("1234567\0abcdefgh")));
    assert(!verify_views(VIEW("𐐀abcdefgh"), VIEW("zabcdefgh")));
    assert(!verify_views(VIEW("àxàyàzàqà!"), VIEW("à!")));
    assert(!verify_views(VIEW("\xff" "1\xff" "2\xff" "3\xff" "4\xff" "5"), VIEW("�5")));
    // Equal leading and trailing words hide a mismatch at byte 8.
    // After repeated failed hits the search must still find a later
    // match in scalar coordinates, including after a malformed byte.
    assert(!verify_views(VIEW("aaaaaaaaaaaaaaaaaaaaaaaaaaaa"), VIEW("aaaaaaaabaaaaaaaa")));
    assert(!verify_views(VIEW("𐐀\xff" "aaaaaaaaaaaaaaaaaaaaaaaaaaaabaaaaaaaa"), VIEW("aaaaaaaabaaaaaaaa")));
    assert(!verify_views(VIEW("aaaaaaaa\0aaaaaaaa"), VIEW("aaaaaaaa\0aaaaaaaa")));
    assert(!verify_views(VIEW("aaaaaaaa日aaaaaaaa"), VIEW("aaaaaaaaaaaaaaaa")));
    assert(!verify_views(VIEW("𐐀" "aaaaaaaaaaaaaaaaaaaaaaaaaaaa"), VIEW("aaaaaaaaaaaaaaaaa")));
    char sequence[] = "A𐐀z";
    for (int i = 1; i <= 4; ++i) {
        for (int byte = 0; byte < 256; ++byte) {
            sequence[i] = (char)byte;
            NaxusString input = {sequence, sizeof sequence - 1}, truncated = {sequence + 1, i};
            int result = verify_views(&input, &truncated);
            if (result) fprintf(stderr, "byte %d at %d failed check %d\n", byte, i, result);
            assert(!result);
            assert(!verify_views(&truncated, VIEW("�")));
            // One suffix may start inside a valid scalar in the other view.
            NaxusString body = {sequence + 1, 4}, suffix = {sequence + i, 5 - i};
            assert(!verify_views(&body, &suffix));
            assert(!verify_views(&suffix, &body));
            assert(live == before);
        }
        sequence[i] = "A𐐀z"[i];
    }
    assert(live == before);
}
