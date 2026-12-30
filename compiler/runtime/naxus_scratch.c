#include <stdint.h>

extern void nx_text_scratch_open(void);
extern void nx_text_scratch_close(void);

__attribute__((destructor)) static void release_pool(void) { nx_text_scratch_close(); }

int64_t nx_sys_scratch_open(void) {
    nx_text_scratch_open();
    return 0;
}
