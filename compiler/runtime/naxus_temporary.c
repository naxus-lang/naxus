#include "naxus_file_kind.h"
#include <pthread.h>
#include <removefile.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

// Remember the directory we created, never recursively remove a new
// occupant of the same name. Do not inherit ownership across fork.
typedef struct Folder {
    char path[PATH_MAX];
    dev_t device;
    ino_t inode;
    pid_t owner;
    struct Folder *next;
} Folder;

static Folder *folders;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;

static void cleanup(void) {
    while (folders) {
        Folder *item = folders;
        folders = item->next;
        struct stat st;
        for (int i = 0; i < 10 && item->owner == getpid(); i++) {
            if (lstat(item->path, &st) || !S_ISDIR(st.st_mode) || item->device != st.st_dev ||
                item->inode != st.st_ino || !removefile(item->path, NULL, REMOVEFILE_RECURSIVE)) break;
            usleep(20000);
        }
        free(item);
    }
}

const NaxusString *nx_sys_temporary_directory(const NaxusString *parent, const NaxusString *prefix) {
    static const NaxusString empty = {"", 0};
    static _Thread_local NaxusString view;
    char base[PATH_MAX], name[PATH_MAX];
    if (!nx_copy_path(name, prefix) || strchr(name, '/')) return &empty;
    if (parent->len && !nx_copy_path(base, parent)) return &empty;
    const char *dir = parent->len ? base : getenv("TMPDIR");
    if (!dir || !*dir) dir = "/tmp";
    Folder *item = malloc(sizeof *item);
    if (!item) return &empty;
    int n = snprintf(item->path, PATH_MAX, "%s/%sXXXXXX", dir, name);
    if (n <= 0 || n >= PATH_MAX || !naxus_valid_utf8(item->path, n) || !mkdtemp(item->path)) {
        free(item);
        return &empty;
    }
    struct stat st;
    pthread_mutex_lock(&lock);
    if (lstat(item->path, &st) || !S_ISDIR(st.st_mode) || (!folders && atexit(cleanup))) {
        pthread_mutex_unlock(&lock);
        rmdir(item->path);
        free(item);
        return &empty;
    }
    item->owner = getpid();
    item->device = st.st_dev;
    item->inode = st.st_ino;
    item->next = folders;
    folders = item;
    pthread_mutex_unlock(&lock);
    view = (NaxusString){item->path, (size_t)n};
    return &view;
}
