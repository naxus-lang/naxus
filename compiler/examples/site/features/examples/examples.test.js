async function testExamples() {
  const before = queries.length;
  writes.length = 0;
  choose(3);
  await 0;
  const code = get("code");
  check(code.textContent.includes("List<int>") && !code.childElementCount, "code must be plain text");
  same(other.querySelector("code").textContent, code.textContent);
  same([queries.length, inside(get("app-search")), inside(get("header")), inside(code)], [before, 0, 0, 3]);
  writes.length = 0;
  // The temporary fixture adds two out-of-range buttons. Force an event
  // even on the already selected button to exercise Store equality.
  for (const n of [3, 4, 5]) {
    get(".choices").children[n - 1].dispatchEvent(new Event("click"));
    await 0;
    same(writes.length, 0);
    check(get(".choices").children[2].disabled, "selection changed");
  }
  choose(2);
  await 0;
  check(code.textContent.startsWith("class App"), "selection recovery");
}
