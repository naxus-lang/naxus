// In-memory test response only. Observe the generated selectors and the
// real component callbacks, without exposing handles on the application.
{
  const json = value => JSON.stringify(value, (_, v) => typeof v === "bigint" ? Number(v) : v);
  const same = (actual, expected) => {
    if (json(actual) !== json(expected)) throw Error(json({actual, expected}));
  };
  const throws = (action, message) => {
    try { action(); } catch (error) {
      if (error.message === message) return;
      throw error;
    }
    throw Error("missing failure " + message);
  };
  const root = nxRoots.get("search");
  const other = nxRoots.get("other");
  const child = root.children[0];
  const send = (slot, value) => {
    const input = slot.host.querySelector("input");
    typeValue.call(input, value);
    input.dispatchEvent(new Event("input"));
  };
  const report = slot => slot.host.querySelector("button").click();
  const clear = () => root.host.lastElementChild.click();
  const trace = () => window.trace.splice(0);
  const initial = ["", "1", "東京", "2", "京都", "3", "大阪", "3"];
  same(trace(), [...initial, ...initial]);
  const a = observed[0];
  const b = observed[1];
  same(observed.length, 2);
  same(a.active.size, 4);
  same(b.active.size, 4);
  const original = [...a.active][3];
  const search = value => send(child, value);
  const steps = [
    ["京", [1,2], ["京","1","東京","2","京都","2"]],
    ["京", [1,2], []],
    ["東京", [1], ["東京","1","東京","1"]],
    ["大阪", [3], ["大阪","3","大阪"]],
    ["札幌", [], ["札幌","0"]],
    ["名古屋", [], ["名古屋"]],
    ["", [1,2,3], initial]
  ];
  const targets = () => {
    const [term, total] = root.host.querySelectorAll("p");
    return [root.host.querySelector("input"), term.childNodes[1], total.childNodes[1], term];
  };
  const nodes = targets();
  const [box, term, total, paragraph] = nodes;
  const takeWrites = () => nodes.map(node => {
    const count = calls.get(node) || 0;
    calls.delete(node);
    return count;
  });
  const metrics = [["initial", takeWrites()]];
  same(metrics[0][1], [0,1,1,1]);
  // Positive control for same-value assignments.
  box.value = box.value;
  term.data = term.data;
  total.data = total.data;
  paragraph.setAttribute("data-query", "");
  same(takeWrites(), [1,1,1,1]);
  let mutations = [];
  const observer = new MutationObserver(records => mutations.push(...records));
  observer.observe(root.host, {subtree:true, characterData:true, childList:true, attributes:true});
  const checkView = (q, n, expected) => {
    same(targets().every((node, i) => node === nodes[i]), true);
    same([box.value, term.data, total.data, paragraph.dataset.query], [q,q,String(n),q]);
    const actual = takeWrites();
    same(actual, expected);
    mutations.push(...observer.takeRecords());
    same(mutations.some(r => r.type === "childList" && nodes.some(n => n === r.target ||
      [...r.removedNodes, ...r.addedNodes].includes(n))), false);
    same(mutations.filter(r => r.target === total).length, expected[2]);
    mutations = [];
    return actual;
  };
  box.focus();
  const countWrites = [1,0,1,0,1,0,1];
  const diff = (values, old) => values.map((v,j) => v - old[j]);
  const names = ["", "東京", "京都", "大阪"];
  const list = () => root.host.querySelector("ul");
  const items = () => [...root.host.querySelectorAll("li")];
  same(items().map(n => n.textContent), names.slice(1));
  for (const [i, [q, ids, expected]] of steps.entries()) {
    const before = [a.evaluations.slice(), a.notifications.slice(), a.snapshot()];
    const prior = items(), container = list(), blank = root.host.querySelectorAll("p")[2];
    if (q) search(q); else clear();
    if (q) box.setSelectionRange(0, 1);
    await Promise.resolve();
    const actual = checkView(q, ids.length, [q ? 0 : 1, Number(q !== before[2][0]), countWrites[i], Number(q !== before[2][0])]);
    if (q) same([document.activeElement === box, box.selectionStart, box.selectionEnd], [true,0,1]);
    same(items().map(n => n.textContent), ids.map(id => names[id]));
    if (container && ids.length) same(list() === container, true);
    if (!ids.length) {
      same(list(), null);
      const message = root.host.querySelectorAll("p")[2];
      same(message.textContent, "該当する都市はありません。");
      if (blank) same(message === blank, true);
    }
    for (const [j, id] of before[2][1].entries()) {
      const index = ids.indexOf(Number(id));
      same(index < 0 ? !prior[j].isConnected : items()[index] === prior[j], true);
    }
    for (const li of items()) same(calls.get(li.firstChild), 1);
    const evaluated = diff(a.evaluations, before[0]);
    const changed = a.snapshot().map((v,j) => +(json(v) !== json(before[2][j])));
    const notified = diff(a.notifications, before[1]);
    metrics.push([q, actual, evaluated, changed, notified]);
    if (q === "大阪") same([evaluated, changed, notified], [[1,1,1],[1,1,0],[1,1,0]]);
    same(trace(), expected);
    same(a.snapshot(), [q, ids, ids.length]);
    report(child);
    report(other.children[0]);
    same(trace(), [q, String(ids.length), "", "3"]);
  }
  same([a.actions, a.changes, a.evaluations, a.notifications], [7, 6, [7,7,6], [7,6,5]]);
  same([b.actions, b.changes, b.evaluations, b.notifications], [0, 0, [1,1,1], [1,1,1]]);
  // Every callback sees the entire newly committed version, even the first.
  same(a.seen, [["",[1,2,3],3], ...steps.filter(s => s[2].length).map(([q, ids]) => [q,ids,ids.length])]);

  document.body.appendChild(document.createComment("DOM metrics " + json(metrics)));
  search("東京");
  search("京");
  search("大阪");
  await Promise.resolve();
  checkView("大阪", 1, [0,1,1,1]);
  search("京");
  search("大阪");
  await Promise.resolve();
  checkView("大阪", 1, [0,0,0,0]);
  const special = '<b>"&𠮷</b>';
  search(special);
  await Promise.resolve();
  checkView(special, 0, [0,1,1,1]);
  clear();
  await Promise.resolve();
  checkView("", 3, [1,1,1,1]);
  observer.disconnect();
  trace();
  const priorCalls = original.calls;
  const otherBox = other.host.querySelector("input");
  same([otherBox.value, other.host.querySelector("p").dataset.query, calls.get(otherBox)], ["","",undefined]);
  for (let i = 0; i < 100; i++) {
    const old = child.current;
    const input = child.host.querySelector("input");
    const previous = [...a.active][3];
    const writesBefore = calls.get(input);
    nxDestroy(old);
    nxDestroy(old);
    same(a.active.size, 3);
    same(a.active.has(previous), false);
    input.dispatchEvent(new Event("input"));
    same(trace(), []);
    const before = a.actions;
    clear();
    same(a.actions, before + 1);
    same(trace(), i ? initial : []);
    nxCreate(child);
    await Promise.resolve();
    same(calls.get(input), writesBefore);
    same([old.render, old.invalidate, child.host.querySelector("input").value], [null,null,""]);
    same(a.active.size, 4);
    same(a.active.has(original), false);
    report(child);
    same(trace(), ["", "3"]);
    search("京");
    same(trace(), steps[0][2]);
    report(child);
    same(trace(), ["京", "2"]);
    same([...a.active][3].calls, 2);
  }
  same(original.calls, priorCalls);
  same(b.actions, 0);
  const detached = [term, total, paragraph].map(node => calls.get(node));
  nxUnmount("search");
  await Promise.resolve();
  same([term, total, paragraph].map(node => calls.get(node)), detached);
  same(nxPending.size, 0);
  same(a.active.size, 0);
  nxMount("search");
  same(trace(), initial);
  nxUnmount("search");
  nxUnmount("other");
  same([observed[2].active.size, b.active.size, window.listeners], [0,0,0]);

  // Failed initial render releases its subscriptions and queued work.
  const broken = {host:document.createElement("div"), values:() => ({}), outputs:{},
    create(c) {
      c.render = () => { throw Error("stale render"); };
      nxListen(c, c.host, "click", () => {});
      c.invalidate();
      throw Error("initialization");
    }};
  throws(() => nxCreate(broken), "initialization");
  await Promise.resolve();
  same([broken.current.live, broken.current.render, nxPending.size, window.listeners], [false,null,0,0]);

  // Exercise the same library independently of generated component methods.
  const make = realStore;
  const state = make({q:0}, [
    ["list", s => {
      if (s.q === 5) throw Error("projection");
      const rows = [[1,"東京"],[2,"京都"]];
      if (s.q === 2) rows.reverse();
      if (s.q === 3) rows[0][1] = "東京市";
      return rows;
    }, ["q"]],
    ["size", s => BigInt(s.list.length), ["list"]]
  ]);
  const owner = () => ({live:true, off:[]});
  const first = owner(), second = owner(), late = owner();
  const set = q => state.dispatch((s, n) => s.q = n, q);
  const log = [];
  const subscribe = (who, fn) => state.select("list").subscribe(who, fn);
  subscribe(first, rows => {
    log.push("first");
    throws(() => set(0), "Reentrant Store dispatch");
    if (rows[0][0] === 2) {
      second.off.pop()();
      subscribe(late, () => log.push("late"));
    }
    rows[0][1] = "mutated";
  });
  subscribe(second, rows => log.push(rows[0][1]));
  set(1);
  same(log.splice(0), ["first","東京"]);
  set(2);
  same(log.splice(0), ["first","late"]);
  set(3);
  same(log.splice(0), ["first","late"]);
  const copy = state.snapshot("list");
  copy.length = 0;
  same(state.snapshot("list"), [[1,"東京市"],[2,"京都"]]);
  throws(() => state.dispatch(s => { s.q = 4; throw Error("action"); }), "action");
  throws(() => set(5), "projection");
  same(state.snapshot("list")[0], [1,"東京市"]);
  same(log, []);
  const failing = owner();
  subscribe(failing, rows => { if (rows[0][1] === "東京") throw Error("observer"); });
  throws(() => set(4), "observer");
  same(state.snapshot("list")[0], [1,"東京"]);
  failing.off.pop()();
  set(3);
  same(state.snapshot("list")[0], [1,"東京市"]);
  window.finished = true;
}
