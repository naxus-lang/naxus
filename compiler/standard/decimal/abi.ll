; No arithmetic here. Adapt the private LP64 Naxus calls to the existing
; decimal ABI. Results 0..4 are null + status, other values are owned.
%failure = type { i1, ptr, i64, i32, i1 }

define internal ptr @unpack(i64 %result, ptr %error) {
  %missing = icmp ule i64 %result, 4
  %code = trunc i64 %result to i32
  %status = select i1 %missing, i32 %code, i32 0
  store i32 %status, ptr %error
  %ptr = inttoptr i64 %result to ptr
  %out = select i1 %missing, ptr null, ptr %ptr
  ret ptr %out
}

; Keep the two public compatibility wrappers as calls. Inlining their
; callees duplicates the scanners in Debug and can cost a full text page.
define ptr @naxus_decimal_read(ptr %s, ptr %error) noinline {
  %failed = alloca %failure
  store i1 false, ptr %failed
  %p = ptrtoint ptr %s to i64
  %r = call i64 @DecimalStorage.parse$.u64(ptr null, i64 %p, ptr %failed)
  %out = call ptr @unpack(i64 %r, ptr %error)
  ret ptr %out
}

define ptr @naxus_decimal_parse(ptr %s) {
  %code = alloca i32
  %r = call ptr @naxus_decimal_read(ptr %s, ptr %code)
  ret ptr %r
}

define ptr @naxus_decimal_from_int(i64 %n, i32 %signed) {
  %failed = alloca %failure
  store i1 false, ptr %failed
  %flag = zext i32 %signed to i64
  %r = call i64 @DecimalStorage.integer$.u64.u64(ptr null, i64 %n, i64 %flag, ptr %failed)
  %out = inttoptr i64 %r to ptr
  ret ptr %out
}

define i32 @naxus_decimal_try_cmp(ptr %a, ptr %b) noinline {
  %failed = alloca %failure
  store i1 false, ptr %failed
  %x = ptrtoint ptr %a to i64
  %y = ptrtoint ptr %b to i64
  %r = call i32 @DecimalStorage.compare$.u64.u64(ptr null, i64 %x, i64 %y, ptr %failed)
  ret i32 %r
}

define i32 @naxus_decimal_cmp(ptr %a, ptr %b) {
  %r = call i32 @naxus_decimal_try_cmp(ptr %a, ptr %b)
  ret i32 %r
}

define ptr @naxus_decimal_calc(i32 %op, ptr %a, ptr %b, i64 %places, i32 %mode, ptr %error) {
  %failed = alloca %failure
  store i1 false, ptr %failed
  %o = zext i32 %op to i64
  %x = ptrtoint ptr %a to i64
  %y = ptrtoint ptr %b to i64
  %m = zext i32 %mode to i64
  %r = call i64 @DecimalStorage.calculate$.u64.u64.u64.u64.u64(ptr null, i64 %o, i64 %x, i64 %y, i64 %places, i64 %m, ptr %failed)
  %bad = load i1, ptr %failed
  %result = select i1 %bad, i64 0, i64 %r
  %legacy = icmp eq ptr %error, null
  %status = alloca i32
  %slot = select i1 %legacy, ptr %status, ptr %error
  %out = call ptr @unpack(i64 %result, ptr %slot)
  ret ptr %out
}
