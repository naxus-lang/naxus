// Appended only to the test server's in-memory response. This exercises
// generated factories and disposers without exposing a public control API.
{
  const same = (value, expected) => {
    if (JSON.stringify(value) !== JSON.stringify(expected)) {
      throw new Error(JSON.stringify({value, expected}));
    }
  };
  const first = nxRoots.get("search");
  const second = nxRoots.get("other");
  const [a, b] = first.children;
  const [x, y] = second.children;
  const box = slot => slot.host.querySelector("input");
  const send = (element, value) => {
    element.value = value;
    element.dispatchEvent(new Event("input", {bubbles: true}));
  };
  const report = slot => slot.host.querySelector("button").click();
  const outside = () => document.getElementById("outside").click();
  const counts = () => send(document.getElementById("observer"), "");
  const take = () => window.trace.splice(0);
  const initial = ["parent", "change", "", "init", "change", "大阪", "init"];
  same(take(), [...initial, ...initial]);
  same([first.host.querySelector("h1").textContent, first.host.querySelector("h1").dataset.city],
    ["検索 大阪", "大阪"]);
  first.host.querySelector("button").click();
  same(take(), ["true", "click"]);
  same([box(a).value, box(b).value, box(x).value, box(y).value], ["", "大阪", "", "大阪"]);
  outside();
  same(take(), ["", "大阪", "", "大阪"]);
  same([window.listeners, window.subscribers], [16, 8]);
  const other = b.current;
  const oldInputs = [];
  const oldButtons = [];
  for (let i = 0; i < 100; i++) {
    const old = a.current;
    const input = box(a);
    oldInputs.push(input);
    oldButtons.push(a.host.querySelector("button"));
    send(input, "京" + i);
    same(take(), ["input", "京" + i, "tick", "tick", "tick", "tick", "change", "京" + i]);
    report(a);
    report(b);
    report(x);
    same(take(), [String(i * 2 + 1), "京" + i, "1",
      String(i * 2 + 1), i ? "東京" : "大阪", String(i * 2 + 1),
      "0", "", String(i * 2 + 1)]);
    nxDestroy(old);
    nxDestroy(old);
    same(take(), ["destroy", "京" + i]);
    same([window.listeners, window.subscribers], [13, 6]);
    outside();
    counts();
    same(take(), [i ? "東京" : "大阪", "", "大阪", String(i * 2 + 1), "0"]);
    send(input, "old");
    oldButtons[i].click();
    same(take(), []);
    send(box(b), "東京");
    const expected = ["input", "東京", "tick", "tick", "tick"];
    if (i === 0) expected.push("change", "東京");
    same(take(), expected);
    nxCreate(a);
    same(take(), ["change", "京" + i, "init"]);
    same([window.listeners, window.subscribers], [16, 8]);
    outside();
    same(take(), ["東京", "", "大阪", "京" + i]);
    same([a.current !== old, b.current === other, box(a).value], [true, true, "京" + i]);
  }
  nxUnmount("search");
  nxUnmount("search");
  same(take(), ["destroy", "東京", "destroy", "京99", "parent destroyed"]);
  same([window.listeners, window.subscribers], [8, 4]);
  outside();
  counts();
  same(take(), ["", "大阪", "0"]);
  for (const input of oldInputs) send(input, "old");
  for (const button of oldButtons) button.click();
  same(take(), []);
  send(box(x), "京都");
  report(y);
  same(take(), ["input", "京都", "tick", "tick", "change", "京都", "1", "大阪", "201"]);
  nxUnmount("other");
  same(take(), ["destroy", "大阪", "destroy", "京都", "parent destroyed"]);
  for (const source of window.channels) source.next(42n);
  outside();
  counts();
  same([window.listeners, window.subscribers, nxRoots.size, take()], [0, 0, 0, []]);
  window.finished = true;
}

// Roll back a partly created tree. The second input fails after its
// subscriptions and the first child's listeners have already been attached.
{
  const create = document.createElement.bind(document);
  let count = 0;
  document.createElement = function(tag, ...args) {
    if (tag === "input" && ++count === 2) throw Error("planned creation failure");
    return create(tag, ...args);
  };
  let failed = false;
  try { nxMount("search"); } catch (e) {
    if (e.message !== "planned creation failure") throw e;
    failed = true;
  } finally {
    document.createElement = create;
  }
  if (!failed || nxRoots.size || window.listeners || window.subscribers ||
      document.getElementById("search").childNodes.length) throw Error("partial creation leaked");
  nxMount("search");
  nxUnmount("search");
  if (window.listeners || window.subscribers || nxRoots.size) throw Error("remount leaked");
}
