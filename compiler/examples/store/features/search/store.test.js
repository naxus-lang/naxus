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
    input.value = value;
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
  for (const [q, ids, expected] of steps) {
    if (q) search(q); else clear();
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

  for (let i = 0; i < 100; i++) {
    const old = child.current;
    const input = child.host.querySelector("input");
    const previous = [...a.active][3];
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
  same(original.calls, 5);
  same(b.actions, 0);
  nxUnmount("search");
  same(a.active.size, 0);
  nxMount("search");
  same(trace(), initial);
  nxUnmount("search");
  nxUnmount("other");
  same([observed[2].active.size, b.active.size, window.listeners], [0,0,0]);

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
