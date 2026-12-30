// Compare the standalone runtime with the same byte lowering as the Naxus unit.
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "naxus_string.h"

extern uintptr_t nx_string_storage(size_t);
extern NaxusString *naxus_string_from_cstr(const char *);
#include "naxus_decimal.h"
