#include "naxus_string.h"
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

// Initialized once before user code. argv lives for the process lifetime.
static int count;
static char **args;

void nx_process_init(int argc, char **argv) {
    count = argc > 0 ? argc - 1 : 0;
    args = argc > 0 ? argv + 1 : NULL;
}

int64_t nx_process_count(void) { return count; }

const NaxusString *nx_process_arg(int64_t index) {
    static _Thread_local NaxusString view;
    if (index < 0 || index >= count) exit(2);
    const char *data = args[index];
    size_t len = strlen(data);
    if (!naxus_valid_utf8(data, len)) exit(2);
    view = (NaxusString){data, len};
    return &view;
}
