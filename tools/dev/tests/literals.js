// Run inside Chrome with the private development client in a fresh document.
(() => {
  const {mount, apply} = literalTable();
  const check = ok => { if (!ok) throw new Error("unexpected text state"); };
  function reject(changes) {
    try { apply(changes); } catch { return; }
    throw new Error("invalid update accepted");
  }
  const host = () => document.body.appendChild(document.createElement("h1"));
  const a = host(), b = host(), c = host(), input = document.body.appendChild(document.createElement("input"));
  const offA = mount(a, 1, "old"), offB = mount(b, 1, "old");
  const node = a.firstChild;
  input.value = "Store 一覧";
  input.focus();
  input.setSelectionRange(2, 5);
  apply([[1, "old", "new"], [2, "about", "紹介"]]);
  check(node === a.firstChild && node.data === "new" && b.textContent === "new");
  check(document.activeElement === input && input.selectionStart === 2 && input.selectionEnd === 5);
  mount(c, 2, "about");
  check(c.textContent === "紹介");
  reject([[1, "new", "other"], [2, "stale", "x"]]);
  reject([[1, "new", "other"], [1, "new", "x"]]);
  check(node.data === "new");
  const fail = b.firstChild;
  Object.defineProperty(fail, "data", {configurable: true, get: () => "new",
    set: () => { throw new Error("simulated write failure"); }});
  reject([[1, "new", "partial"]]);
  delete fail.data;
  check(node.data === "new" && b.textContent === "new");
  b.remove();
  reject([[1, "new", "detached"]]);
  offB();
  let text = "new";
  for (let i = 0; i < 100; i++) {
    const next = "記事 " + i;
    apply([[1, text, next]]);
    text = next;
  }
  check(node.data === text && fail.data === "new");
  offA();
  a.remove();
  const next = host();
  mount(next, 1, "old");
  check(next.textContent === text);
  apply([[1, text, "<strong>text</strong>"]]);
  check(next.firstChild.nodeType === 3 && next.textContent === "<strong>text</strong>");
  return true;
})()
