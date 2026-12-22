#include "../include/naxus_llvm.h"
// One host target per SDK. Do not expose LLVM handles across the driver ABI.
#include <llvm-c/Analysis.h>
#include <llvm-c/Core.h>
#include <llvm-c/IRReader.h>
#include <llvm-c/TargetMachine.h>
#include <llvm-c/Transforms/PassBuilder.h>
#include <stdio.h>

const char *nx_llvm_version_v1(void) {
    static char version[48];
    unsigned major, minor, patch;
    LLVMGetVersion(&major, &minor, &patch);
    snprintf(version, sizeof(version), "%u.%u.%u", major, minor, patch);
    return version;
}

int nx_llvm_emit_v2(const char *input, const char *output, int level) {
    const char *passes[] = {"default<O0>", "default<O1>", "default<O2>", "default<O3>"};
    const LLVMCodeGenOptLevel levels[] = {LLVMCodeGenLevelNone, LLVMCodeGenLevelLess,
        LLVMCodeGenLevelDefault, LLVMCodeGenLevelAggressive};
    if (level < 0 || level > 3) return 1;
    LLVMInitializeAArch64TargetInfo();
    LLVMInitializeAArch64Target();
    LLVMInitializeAArch64TargetMC();
    LLVMInitializeAArch64AsmPrinter();
    LLVMInitializeAArch64AsmParser();

    LLVMContextRef ctx = LLVMContextCreate();
    LLVMMemoryBufferRef buf = NULL;
    LLVMModuleRef mod = NULL;
    LLVMTargetMachineRef machine = NULL;
    LLVMTargetRef target;
    char *error = NULL;
    int status = 1;
    const char *triple = "arm64-apple-macosx11.0.0";
    // ParseIR takes ownership of the buffer, including on parse failure.
    if (LLVMCreateMemoryBufferWithContentsOfFile(input, &buf, &error) ||
        LLVMParseIRInContext(ctx, buf, &mod, &error) ||
        LLVMGetTargetFromTriple(triple, &target, &error))
        goto done;
    machine = LLVMCreateTargetMachine(target, triple, "apple-m1", "",
        levels[level],
        LLVMRelocPIC, LLVMCodeModelDefault);
    if (!machine) goto done;
    LLVMSetTarget(mod, triple);
    LLVMTargetDataRef layout = LLVMCreateTargetDataLayout(machine);
    LLVMSetModuleDataLayout(mod, layout);
    LLVMDisposeTargetData(layout);
    if (LLVMVerifyModule(mod, LLVMReturnStatusAction, &error)) goto done;
    LLVMDisposeMessage(error);
    error = NULL;
    LLVMPassBuilderOptionsRef opts = LLVMCreatePassBuilderOptions();
    LLVMErrorRef failed = LLVMRunPasses(mod, passes[level], machine, opts);
    LLVMDisposePassBuilderOptions(opts);
    if (failed) {
        char *message = LLVMGetErrorMessage(failed);
        fprintf(stderr, "LLVM passes: %s\n", message);
        LLVMDisposeErrorMessage(message);
        goto done;
    }
    status = LLVMTargetMachineEmitToFile(machine, mod, (char *)output, LLVMObjectFile, &error);
done:
    if (error) {
        fprintf(stderr, "LLVM: %s\n", error);
        LLVMDisposeMessage(error);
    }
    if (machine) LLVMDisposeTargetMachine(machine);
    if (mod) LLVMDisposeModule(mod);
    LLVMContextDispose(ctx);
    return status;
}
