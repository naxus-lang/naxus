// Private stdio transport. Only linked into the development SDK daemon.
// A frame is "NX1 id revision argc\n" then argc NUL-terminated UTF-8 strings.
// Compiler stdout is text. NUL introduces the response trailer.
#pragma once
extern void nx_process_init(int, char **);
extern int main(int, char **);
static char frame[1024 * 1024], *request_args[4098];
static unsigned long long sequence, revision;
static int pending, allow_build, hits, misses, budget;

static int next_request(void) {
    char header[128], extra;
    unsigned long long id;
    unsigned count;
    if (!fgets(header, sizeof header, stdin)) return 1;
    if (sscanf(header, "NX1 %20llu %20llu %5u%c", &id, &revision, &count, &extra) != 4 ||
        extra != '\n' || id <= sequence || !count || count > 4096) exit(2);
    sequence = id;
    size_t pos = 0;
    for (unsigned i = 1; i <= count; i++) {
        request_args[i] = frame + pos;
        int c;
        do {
            c = getchar();
            if (c == EOF || pos == sizeof frame) exit(2);
            frame[pos++] = (char)c;
        } while (c);
    }
    request_args[count + 1] = NULL;
    const char *cmd = request_args[1];
    if (strcmp(cmd, "editor") &&
        (!allow_build || (strcmp(cmd, "check") && strcmp(cmd, "compile") && strcmp(cmd, "build"))))
        exit(2);
    nx_process_init(count + 1, request_args);
    hits = misses = 0;
    pending = 1;
    return 0;
}

static void reply(int status) {
    printf("%cNX1 %llu %llu %d %d %d\n", 0, sequence, revision, status, hits, misses);
    if (fflush(stdout)) exit(1);
    pending = 0;
}

// Re-enter the generated entry after its exception handler has printed a
// syntax/IO diagnostic and unwound the generation. No partial tree survives.
int nx_daemon_main(int argc, char **argv) {
    request_args[0] = argv[0];
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--reuse")) budget = 32 * 1024 * 1024;
        else if (!strcmp(argv[i], "--cli")) allow_build = 1;
        else return 2;
    }
    for (;;) {
        int status = main(argc, argv);
        if (!pending) return status;
        reply(status);
    }
}
