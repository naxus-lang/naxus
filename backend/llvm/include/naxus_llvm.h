#pragma once

// Private SDK ABI. Paths are borrowed for the duration of the call.
const char *nx_llvm_version_v1(void);
int nx_llvm_emit_v2(const char *input, const char *output, int level);
