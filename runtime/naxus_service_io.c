#include "naxus_application.h"
extern void *nx_io_open_text(const Text *, int64_t);
extern void *nx_io_open_write(const Text *);
extern void nx_io_release(void *), nx_io_close(void *), nx_io_write_line(void *, const Text *);
extern const Text *nx_io_text(void *, uint8_t);
extern int64_t nx_io_size(void *), nx_io_error(void *);
Word nx_app_open(Context *c, Word path, Word writing) {
    void *f = writing ? nx_io_open_write(text(path)) : nx_io_open_text(text(path), 0);
    nx_app_keep(c, f, nx_io_release);
    if (nx_io_error(f)) nx_app_abort(c);
    return (Word)f;
}
Word nx_app_close(Context *c, Word file) {
    nx_io_close((void *)file);
    if (nx_io_error((void *)file)) nx_app_abort(c);
    return 0;
}
Word nx_app_write(Context *c, Word file, Word line) {
    nx_io_write_line((void *)file, text(line));
    if (nx_io_error((void *)file)) nx_app_abort(c);
    return 0;
}
Word nx_app_read(Context *c, Word file) {
    const Text *line = nx_io_text((void *)file, 1);
    if (nx_io_error((void *)file)) nx_app_abort(c);
    return nx_io_size((void *)file) ? (Word)line : 0;
}
