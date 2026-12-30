#include "naxus_interrupt.h"
#include <stddef.h>
#include <stdint.h>

volatile sig_atomic_t nx_interrupt_pending;

static void interrupted(int signo) {
    (void)signo;
    nx_interrupt_pending = 1;
}

int64_t nx_sys_interrupt_watch(void) {
    struct sigaction action = {.sa_handler = interrupted};
    sigemptyset(&action.sa_mask);
    return signal(SIGPIPE, SIG_IGN) == SIG_ERR ||
           sigaction(SIGINT, &action, NULL) || sigaction(SIGTERM, &action, NULL);
}
