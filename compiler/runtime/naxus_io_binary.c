#include "naxus_io_internal.h"

int64_t nx_io_error(const IoFile *f) { return f->error; }
int64_t nx_io_code(const IoFile *f) { return f->code; }
int64_t nx_io_size(const IoFile *f) { return f->size; }
const NaxusString *nx_io_path(const IoFile *f) { return &f->path; }

IoFile *nx_io_open_read(const NaxusString *path) {
    IoFile *f = operation(path);
    open_file(f, O_RDONLY);
    return f;
}

IoFile *nx_io_open_write(const NaxusString *path) {
    IoFile *f = operation(path);
    open_file(f, O_WRONLY | O_CREAT | O_EXCL);
    return f;
}

void nx_io_close(IoFile *f) {
    f->code = f->error = 0;
    finish(f);
}

void nx_io_release(IoFile *f) {
    finish(f);
    if (f->text) {
        free(f->text->raw.data);
        free(f->text->decoded.data);
        free(f->text);
    }
    if (f->entries) {
        for (int64_t i = 0; i < f->size; ++i) free((void *)f->entries[i].name.data);
        free(f->entries);
    }
    free(f);
}

void nx_io_read(void *out, int64_t len, IoFile *f) {
    if (ready(f)) f->size = (int64_t)read_some(f, out, (size_t)len);
}

void nx_io_write(IoFile *f, const char *bytes, int64_t len) {
    if (ready(f)) write_all(f, bytes, (size_t)len);
}

IoFile *nx_io_mkdir(const NaxusString *path) {
    IoFile *f = operation(path);
    if (!f->error && mkdir(f->path.data, 0777) < 0) os_error(f, errno);
    return f;
}

static int compare_names(const void *a, const void *b) {
    return strcmp(((const Entry *)a)->name.data, ((const Entry *)b)->name.data);
}

IoFile *nx_io_list(const NaxusString *path) {
    IoFile *f = operation(path);
    open_file(f, O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    if (f->error) return f;
    DIR *dir = fdopendir(f->fd);
    if (!dir) { os_error(f, errno); return f; }
    f->fd = -1; // closedir owns the descriptor
    size_t cap = 0;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(dir);
        if (!entry) {
            if (errno) os_error(f, errno);
            break;
        }
        const char *name = entry->d_name;
        if (!strcmp(name, ".") || !strcmp(name, "..")) continue;
        size_t len = strlen(name);
        if (!naxus_valid_utf8(name, len)) { fail(f, ENCODING, 0); break; }
        struct stat st;
        if (fstatat(dirfd(dir), name, &st, AT_SYMLINK_NOFOLLOW) < 0) {
            os_error(f, errno);
            break;
        }
        if ((size_t)f->size == cap) {
            if (cap > SIZE_MAX / sizeof(Entry) / 2) { os_error(f, EOVERFLOW); break; }
            cap = cap ? cap * 2 : 16;
            Entry *entries = realloc(f->entries, cap * sizeof(Entry));
            if (!entries) { os_error(f, ENOMEM); break; }
            f->entries = entries;
        }
        char *copy = malloc(len + 1);
        if (!copy) { os_error(f, ENOMEM); break; }
        memcpy(copy, name, len + 1);
        int kind = S_ISREG(st.st_mode) ? 1 : S_ISDIR(st.st_mode) ? 2 : S_ISLNK(st.st_mode) ? 3 : 0;
        f->entries[f->size++] = (Entry){{copy, len}, kind};
    }
    if (closedir(dir) < 0) os_error(f, errno);
    if (!f->error && f->size > 1) qsort(f->entries, (size_t)f->size, sizeof(Entry), compare_names);
    return f;
}

const NaxusString *nx_io_entry_name(const IoFile *f, int64_t index) {
    if (!f->entries || index < 0 || index >= f->size) return NULL;
    return &f->entries[index].name;
}

int64_t nx_io_entry_kind(const IoFile *f, int64_t index) {
    if (!f->entries || index < 0 || index >= f->size) return 0;
    return f->entries[index].kind;
}
