// Exercise the web worker's per-request field buffer without opening sockets.
#define _XOPEN_SOURCE 700
#define _DARWIN_C_SOURCE 1
#define _DEFAULT_SOURCE 1
#include "../track-alloc.h"
#include "naxus_web.c"
#include <assert.h>

#define TEXT(s) {s, sizeof(s) - 1}

int main(void) {
  Client client = {0};
  Worker worker = {.current = &client};
  thread = &worker;
  const NaxusString site = TEXT("Lax"), clear = TEXT("Thu, 01 Jan 1970 00:00:00 GMT"), empty = TEXT("");
  char sample[] = "original";
  NaxusString value = TEXT(sample);
  const NaxusString name = TEXT("sid"), path = TEXT("/a"), domain = TEXT("example.invalid");
  const NaxusString target = TEXT("/?a=%2B");
  const char *fail = getenv("NX_FAIL_AT");
  int point = fail ? atoi(fail) : 0;
  size_t previous = 0;
  for (int i = 1; i <= 3; ++i) {
    int ok = i == 1 ? nx_web_cookie(&name, &value, &path, &domain, 99, 1, 1, &site, &empty)
             : i == 2 ? nx_web_cookie(&name, NULL, &path, &domain, 99, 1, 1, &site, &clear)
                      : nx_web_location(&target);
    if (point == i) {
      assert(!ok && client.field_bytes == previous && !client.redirect);
      break;
    }
    assert(ok && client.field_bytes > previous);
    sample[0] = 'x';
    assert(!memcmp(client.fields, "Set-Cookie: sid=original;", sizeof("Set-Cookie: sid=original;") - 1));
    previous = client.field_bytes;
  }
  if (!point) {
    assert(client.redirect && !nx_web_location(&target));
    assert(!nx_web_cookie(&name, &value, &path, &domain, -1, 0, 0, &site, &empty));
    assert(!nx_web_cookie(&name, &value, &path, &domain, INT64_C(2147483648), 0, 0, &site, &empty));
    assert(!nx_web_cookie(&name, &value, &path, &domain, INT64_MAX, 0, 0, &site, &empty));
    assert(client.field_bytes == previous);
  }
  drop_fields(&client);
  assert(!client.fields && !client.field_bytes && !client.redirect && live == 0);
  return 0;
}
