// Installed only in the debugger's isolated world. No app objects or callbacks
// cross the boundary. A handle names one node, even if a selector matches again.
(() => {
  if (window !== top || location.origin !== ORIGIN) return;
  const ids = new WeakMap(), nodes = new Map();
  let serial = 0;
  function handle(el) {
    let id = ids.get(el);
    if (!nodes.has(id)) {
      id = ++serial;
      ids.set(el, id);
      nodes.set(id, new WeakRef(el));
      if (nodes.size > 256) nodes.delete(nodes.keys().next().value);
    }
    return id;
  }
  const fail = error => ({error});
  const part = /^(?:[a-zA-Z][\w-]*|[.#][\w-]+)(?:[.#][\w-]+|\[(?:type|role|formcontrolname|data-testid)=[a-zA-Z0-9_-]+\])*$/i;
  function resolve(q) {
    if (q.elementId !== undefined) {
      if (q.selector !== undefined) return fail("invalid-selector");
      const el = nodes.get(q.elementId)?.deref();
      if (!el?.isConnected || el.ownerDocument !== document) return fail("stale-element");
      return [el];
    }
    const sel = q.selector;
    if (typeof sel !== "string" || sel.length > 192 ||
        !sel.trim().split(/\s*>\s*|\s+/).every(x => part.test(x))) return fail("invalid-selector");
    const list = document.querySelectorAll(sel);
    if (q.index === undefined) return list;
    if (!Number.isSafeInteger(q.index)) return fail("invalid-index");
    return list[q.index] ? [list[q.index]] : [];
  }
  function visible(el) {
    return !!el?.getClientRects().length && el.checkVisibility({opacityProperty:true, visibilityProperty:true})
      && [...el.getClientRects()].some(r => r.width && r.height);
  }
  const enabled = el => !el.matches(":disabled") && !el.closest('[inert],[aria-disabled=true]');
  const secret = el => el.matches('input[type=password],input[type=file],input[type=hidden]') ||
    /password|one-time-code|cc-|webauthn/i.test(el.autocomplete || "");
  const editable = el => (el.matches("textarea") || (el.matches("input") && ["text","search"].includes(el.type)))
    && !secret(el) && !el.readOnly && enabled(el);
  function inspect(q) {
    const list = resolve(q);
    if (list.error) return list;
    const el = list[0], count = list.length;
    if (q.command === "wait" || q.command === "assert") {
      if (q.condition === "count") return {matched:count === q.expected, count};
      if (q.condition === "absent") return {matched:!count};
      if (count > 1) return fail("ambiguous-element");
      if (q.condition === "hidden") return {matched:!visible(el)};
      const test = {
        attached: () => true, visible: () => visible(el), enabled: () => enabled(el),
        disabled: () => !enabled(el), focused: () => document.activeElement === el,
        checked: () => el.checked === true, unchecked: () => el.checked === false,
        selected: () => el.matches("select") && el.selectedIndex === q.expected,
        textEquals: () => visible(el) && !el.matches("input,textarea,select") && el.innerText === q.text
      };
      if (!Object.hasOwn(test,q.condition)) return fail("invalid-condition");
      return {matched:!!el && test[q.condition]()};
    }
    if (q.command === "find" && count !== 1) return {count};
    if (!count) return fail("element-not-found");
    if (count > 1) return fail("ambiguous-element");
    if (q.command === "find" || q.command === "inspect") {
      const state = {count,elementId:handle(el), visible:visible(el),enabled:enabled(el),
        editable:editable(el),focused:document.activeElement === el};
      if (el.matches("input[type=checkbox],input[type=radio]")) state.checked = el.checked;
      return state;
    }
    if (!visible(el)) return fail("element-hidden");
    if (!enabled(el)) return fail("element-disabled");
    if (secret(el) || el.closest("iframe,object,embed,[contenteditable],a[download]") ||
        (el.closest("label")?.control && secret(el.closest("label").control))) return fail("restricted-element");
    const link = el.closest("a");
    if (link && (link.origin !== ORIGIN || (link.target && link.target !== "_self"))) return fail("origin-denied");
    if (["fill","compose","commit"].includes(q.command) && !editable(el)) return fail(el.readOnly ? "element-readonly" : "not-editable");
    el.scrollIntoView({block:"center",inline:"nearest",behavior:"instant"});
    const r = el.getBoundingClientRect(), x = r.x + r.width/2, y = r.y + r.height/2;
    const hit = document.elementFromPoint(x,y);
    if (!el.contains(hit)) return fail("element-obscured");
    const control = hit.closest("a,button,input,select,textarea,label,iframe,object,embed,[contenteditable]");
    if (control && control !== el && el.contains(control)) return fail("element-obscured");
    if (q.command === "click") return {x,y,elementId:handle(el)};
    el.focus({preventScroll:true});
    if (!el.isConnected || document.activeElement !== el || !enabled(el) || secret(el)) return fail("focus-lost");
    if (q.command === "fill") {
      if (!editable(el)) return fail("not-editable");
      el.select();
      if (!el.isConnected || document.activeElement !== el || !editable(el)) return fail("focus-lost");
    }
    if (q.command === "select") {
      // Select menus are native widgets. This explicit command emits synthetic form events.
      if (!el.matches("select") || el.multiple || !Number.isSafeInteger(q.option) ||
          !el.options[q.option] || !enabled(el.options[q.option])) return fail("invalid-option");
      if (el.selectedIndex !== q.option) {
        el.selectedIndex = q.option;
        el.dispatchEvent(new Event("input",{bubbles:true}));
        el.dispatchEvent(new Event("change",{bubbles:true}));
      }
    }
    return {elementId:handle(el)};
  }
  let cancelled = 0;
  globalThis.__nxCancel = () => ++cancelled;
  globalThis.__nxInspect = async q => {
    const ticket = cancelled;
    try {
      // The host owns the deadline and suspends it while paused.
      for (;;) {
        if (ticket !== cancelled) return fail("cancelled");
        const state = inspect(q);
        if (q.command !== "wait" || state.error || state.matched) return state;
        await new Promise(done => setTimeout(done, 35));
      }
    } catch { return fail("inspection-failed"); }
  };
})();
