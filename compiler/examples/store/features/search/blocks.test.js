// The server appends this only to the in-memory response.
{
  const check = (ok, label) => { if (!ok) throw Error(label); };
  const root = nxRoots.get("search"), host = root.host;
  const field = Object.keys(root).find(k => /^v\d+$/.test(k) && Array.isArray(root[k]));
  const buttons = () => [...host.querySelectorAll(":scope > button")];
  const children = () => [...host.querySelectorAll("app-search-input")];
  const initial = root[field], [a,b,c] = initial, d = [4n,"神戸"];
  const fixed = [...host.querySelectorAll("h1")];
  const update = async rows => {
    root[field] = rows;
    nxInvalidate(root);
    await Promise.resolve();
    const names = rows.map(row => row[1]).join();
    check(buttons().map(n => n.textContent).join() === names, "row order");
    check([...host.querySelectorAll("li")].map(n => n.textContent).join() === names, "string keys");
    check(children().length === rows.length && observed[0].active.size === 3 + rows.length, "subscriptions");
    check(window.listeners === rows.length * 3, "listeners " + window.listeners);
    check(fixed.every(n => n.isConnected), "fixed siblings");
  };
  const native = Element.prototype.moveBefore;
  for (const move of [native, undefined]) {
    Element.prototype.moveBefore = move;
    const old = buttons(), slots = children(), input = slots[2].querySelector("input");
    const entry = [...observed[0].active][5];
    input.value = "入力中";
    input.focus();
    input.setSelectionRange(1, 2);
    input.dispatchEvent(new CompositionEvent("compositionstart", {data:"入"}));
    let blurs = 0;
    input.addEventListener("blur", () => blurs++);
    window.trace.length = 0;
    await update([c,a,b]);
    check(!blurs, "focused row was detached");
    check(children()[0] === slots[2] && buttons()[0] === old[2], "retained keyed nodes");
    check([...observed[0].active][5] === entry && !window.trace.length, "retained instance");
    check(document.activeElement === input && input.selectionStart === 1 && input.selectionEnd === 2 &&
      input.value === "入力中", "focus and selection");
    input.dispatchEvent(new CompositionEvent("compositionend", {data:"入力中"}));
    await update([c,d,b]);
    check(!slots[0].isConnected && !old[0].isConnected && window.trace.join() === "destroy", "deleted child");
    window.trace.length = 0;
    old[0].click();
    slots[0].click();
    check(!window.trace.length, "stale listener");
    const changed = [3n,"大阪市"];
    const text = old[2].firstChild;
    calls.delete(text);
    await update([changed,d,b]);
    check(old[2].firstChild === text && calls.get(text) === 1 && input.value === changed[1], "changed fields");
    await update([changed.slice(),d.slice(),b.slice()]);
    check(calls.get(text) === 1 && input === children()[0].querySelector("input"), "equal rows");
    old[2].click();
    input.dispatchEvent(new Event("input"));
    check(window.trace.join() === "大阪市,大阪市", "latest event values");
    await Promise.resolve();
    root[field] = [a,b,b];
    let message;
    nxInvalidate(root);
    try { nxFlush(); } catch (e) { message = e.message; }
    check(message?.includes("Duplicate track key 2 at indices 1 and 2") && buttons()[0] === old[2], "duplicate");
    await update([a,b,c]);
    check(buttons()[0] !== old[0], "new lifetime");
    await update([]);
    const blank = host.querySelector("p");
    await update([]);
    check(blank === host.querySelector("p") && blank.textContent === "empty", "persistent empty");
    await update(initial);
    check(!blank.isConnected && !observed[0].active.has(entry), "destroyed empty");
  }
  Element.prototype.moveBefore = native;
  for (let i = 0; i < 100; i++) {
    await update([]);
    await update(initial);
  }
  // A failing initial render must not retain an earlier row or its child.
  const broken = {host:document.createElement("div"), values:() => ({}), outputs:{},
    create(c) {
      const before = c.host.appendChild(document.createComment(""));
      const render = nxRepeat(c, before, 7, () => [1n, 2n], row => row.value, (v,row) => {
        const button = nxElement(v.host, "button");
        v.attach();
        nxListen(v, button, "click", () => {});
        nxChild(v, button, child => {
          child.off.push(() => released++);
          if (row.value === 2n) throw Error("init failed");
        }, () => ({}), {});
      });
      render();
    }};
  const listenersBefore = window.listeners;
  let released = 0, failure;
  try { nxCreate(broken); } catch (e) { failure = e.message; }
  check(failure === "init failed" && released === 2 && !broken.host.childNodes.length &&
    window.listeners === listenersBefore, "partial creation cleanup");
  // Integer keys on opposite sides of the JS safe-integer boundary stay distinct.
  await update([[9007199254740992n, "A"], [9007199254740993n, "B"]]);
  nxInvalidate(root);
  nxUnmount("search");
  await Promise.resolve();
  check(!observed[0].active.size && !window.listeners && !nxPending.size, "release");
  window.finished = true;
}
