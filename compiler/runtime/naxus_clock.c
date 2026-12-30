#include <errno.h>
#include <stdint.h>
#include <time.h>

int64_t nx_sys_clock_now(void) {
    return (int64_t)clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
}

int64_t nx_sys_clock_sleep(int64_t millis) {
    if (millis < 0) return 1;
    struct timespec delay = {millis / 1000, (millis % 1000) * 1000000};
    while (nanosleep(&delay, &delay)) if (errno != EINTR) return 1;
    return 0;
}
