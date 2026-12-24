// Installed by the debugger before navigation. Tokens have no reference back
// to the component, its fields, the template, or the DOM.
(() => {
  if (window !== top || location.origin !== ORIGIN) return;
  const send = globalThis.__naxusComponent;
  const ids = new WeakMap();
  let next = 0, seq = 0;
  const now = performance.now.bind(performance);
  const observe = (phase, token, owner, factory, host = "") => {
    if (phase === 0) ids.set(token, ++next);
    const id = ids.get(token);
    const parent = owner ? ids.get(owner) : 0;
    const view = phase === 0 ? factory.slice(4) : 0;
    // Only the last field may contain spaces. CDP quotes the entire packet.
    send(`${++seq} ${Math.floor(now())} ${phase} ${id} ${parent} ${view} ${host}`);
    if (phase === 0) observe.state?.("create", token, id, view);
    if (phase === 1) observe.state?.("ready");
    if (phase === 3 || phase === 5) {
      observe.state?.("destroy", token);
      ids.delete(token);
    }
  };
  if (typeof installStateTrace === "function") observe.state = installStateTrace(send, now);
  Object.defineProperty(globalThis, Symbol.for("naxus.components"), {value: observe});
  send("ready");
})();
