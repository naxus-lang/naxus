async function testAppearance() {
  const before = queries.length;
  input().focus();
  input().setSelectionRange(1, 3, "backward");
  writes.length = 0;
  theme();
  await 0;
  same(get("[data-theme]").dataset.theme, "light");
  same(other.querySelector("[data-theme]").dataset.theme, "light");
  same(other.querySelector("input").value, "");
  same([queries.length, inside(get("app-search")), inside(get("app-examples"))], [before, 0, 0]);
  same([document.activeElement === input(), input().selectionStart, input().selectionEnd,
    input().selectionDirection], [true, 1, 3, "backward"]);
}
