; ABI-only glue for the comparison build. The same Naxus source supplies
; the operations in both targets. The caller owns non-null results.
%decimal.failure = type { i1, ptr, i64, i32, i1 }
declare i64 @naxus_string_bytes(ptr)

define i32 @naxus_decimal_try_cmp(ptr %a, ptr %b) {
  ; The comparison is a checked, allocation-free leaf.
  %result = call i32 @DecimalDigits.compare$.string.string.boolean(ptr null, ptr %a, ptr %b, i1 true, ptr null)
  ret i32 %result
}

define ptr @naxus_decimal_read(ptr %input, ptr %error) {
  store i32 0, ptr %error
  %failed = alloca %decimal.failure
  store %decimal.failure zeroinitializer, ptr %failed
  %absent = icmp eq ptr %input, null
  br i1 %absent, label %bad, label %parse
parse:
  %result = call ptr @DecimalDigits.parse$.string(ptr null, ptr %input, ptr %failed)
  %missing = icmp eq ptr %result, null
  br i1 %missing, label %bad, label %present
present:
  %len = call i64 @naxus_string_bytes(ptr %result)
  %empty = icmp eq i64 %len, 0
  br i1 %empty, label %release, label %ok
release:
  store i32 3, ptr %error
  call void @naxus_string_free(ptr %result)
  br label %bad
bad:
  ret ptr null
ok:
  ret ptr %result
}

define ptr @naxus_decimal_calc(i32 %op, ptr %a, ptr %b, i64 %scale, i32 %mode, ptr %error) {
  %failed = alloca %decimal.failure
  store %decimal.failure zeroinitializer, ptr %failed
  %slot = alloca %row.DecimalQuotient
  store %row.DecimalQuotient zeroinitializer, ptr %slot
  %places = trunc i64 %scale to i32
  %back = sext i32 %places to i64
  %valid = icmp eq i64 %back, %scale
  br i1 %valid, label %calc, label %bad
calc:
  %pair = call %row.DecimalQuotient @App.calculate$.int.string.string.int.int(ptr null, i32 %op, ptr %a, ptr %b, i32 %places, i32 %mode, ptr %slot, ptr %failed)
  %failure = load i1, ptr %failed
  br i1 %failure, label %bad, label %read
read:
  %text = extractvalue %row.DecimalQuotient %pair, 0
  %code = extractvalue %row.DecimalQuotient %pair, 1
  store i32 %code, ptr %error
  %success = icmp eq i32 %code, 0
  br i1 %success, label %ok, label %release
release:
  call void @naxus_string_free(ptr %text)
  ret ptr null
bad:
  store i32 0, ptr %error
  ret ptr null
ok:
  ret ptr %text
}
