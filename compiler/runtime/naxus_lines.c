#include "naxus_string.h"

const NaxusString *nx_sys_lines_lf(void) {
    static const NaxusString lf = {"\n", 1};
    return &lf;
}

const NaxusString *nx_sys_lines_crlf(void) {
    static const NaxusString crlf = {"\r\n", 2};
    return &crlf;
}
