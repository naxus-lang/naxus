// A slot belongs to its containing template. Recreating the view keeps the
// host position but none of the previous instance's fields or callbacks.
const nxRoots = new Map();

const nxTrace = globalThis[Symbol.for("naxus.components")];
// The debugger side receives only empty tokens, slot IDs and decisions.
const nxWatch = typeof nxTrace?.state === "function" ? nxTrace.state : null;
function nxMark(c, phase, slot, factory) {
  try {
    if (slot) {
      const p = slot.parent;
      nxTrace(phase, c.token = {}, (p?.component ?? p)?.token, (factory ?? slot.create).name, p ? "" : c.host.id);
    } else if (c.token && !c.component) nxTrace(phase, c.token);
  } catch {}
}

// Resolve input changes before writing. A nested output can invalidate an
// earlier owner again, but each surviving view writes only its final values.
const nxPending = new Set();
let nxScheduled = false;

function nxInvalidate(c) {
  // Before the first render there is nothing to refresh. Once a child is
  // attached its initialization can already change a parent's shared State.
  if (!c.live || (!c.render && !c.children.length)) return;
  if (nxWatch) nxWatch("queue", c.token, nxPending.has(c));
  nxPending.add(c);
  if (!nxScheduled) {
    nxScheduled = true;
    queueMicrotask(nxFlush);
  }
}

function nxPropagate(c) {
  for (const slot of c.children) {
    if (slot.prepare) slot.prepare();
    else if (slot.current?.live) nxInputs(slot.current, slot.values(), false, c);
  }
}

function nxFlush() {
  if (nxWatch) nxWatch("flush");
  const views = new Set();
  let failure;
  try {
    let repeated = 0;
    while (nxPending.size) {
      if (repeated === 100) {
        if (nxWatch) nxWatch("unstable");
        nxPending.clear();
        throw new Error("Unstable component inputs");
      }
      const batch = [...nxPending];
      nxPending.clear();
      let revisited = false;
      for (const c of batch) {
        if (!c.live) {
          if (nxWatch) nxWatch("skippedView", c.token);
          continue;
        }
        if (views.has(c)) revisited = true;
        views.add(c);
        try { nxPropagate(c); } catch (error) {
          if (nxWatch) nxWatch("propagationFailed", c.token);
          failure ??= error;
        }
      }
      if (revisited) repeated++;
    }
  } finally {
    nxScheduled = false;
    if (nxWatch) nxWatch("paint");
  }
  for (const c of views) {
    if (!c.live) {
      if (nxWatch) nxWatch("skippedView", c.token);
      continue;
    }
    if (nxWatch) nxWatch("render", c.token);
    try { c.render?.(); } catch (error) {
      if (nxWatch) nxWatch("renderFailed", c.token);
      failure ??= error;
    }
  }
  if (nxWatch) nxWatch("flushed");
  if (failure) throw failure;
}

function nxText(last, index, node, value, owner) {
  if (last[index] === value) return;
  node.data = value;
  if (nxWatch) nxWatch("text", owner.token, index);
  last[index] = value;
}

function nxAttribute(last, index, node, key, value, owner) {
  if (last[index] === value) return;
  node.setAttribute(key, value);
  if (nxWatch) nxWatch("attribute", owner.token, index);
  last[index] = value;
}

function nxProperty(node, key, value, index, owner) {
  if (!Object.is(node[key], value)) {
    node[key] = value;
    if (nxWatch) nxWatch("property", owner.token, index);
  }
}

function nxDestroy(c) {
  if (!c || !c.live) return;
  c.live = false;
  if (nxTrace) nxMark(c, 2);
  if (nxWatch && !c.component && nxPending.has(c)) nxWatch("cancel", c.token);
  nxPending.delete(c);
  c.render = c.invalidate = null;
  let failure;
  function release(fn) {
    try { fn(); } catch (error) { failure ??= error; }
  }
  for (let i = c.children.length - 1; i >= 0; i--) {
    const slot = c.children[i];
    release(slot.dispose ?? (() => nxDestroy(slot.current)));
  }
  c.children.length = 0;
  while (c.off.length) release(c.off.pop());
  if (c.destroy) release(() => c.destroy(c));
  try { c.host.replaceChildren(); } catch (e) { if (nxTrace) nxMark(c, 5); throw e; }
  c.host = c.scopes = c.change = c.destroy = c.bound = null;
  if (nxTrace) nxMark(c, failure ? 5 : 3);
  if (failure) throw failure;
}

function nxInputs(c, values, initial, parent) {
  if (!c.live) return;
  let changed = false;
  for (const key of Object.keys(values)) {
    if (initial || !Object.is(c[key], values[key])) {
      c[key] = values[key];
      changed = true;
    }
  }
  if (changed) {
    if (nxWatch && !initial) nxWatch("input", c.token, parent?.token);
    nxInvalidate(c);
    if (c.change) c.change(c);
  }
}

function nxCreate(slot, factory) {
  if (slot.current?.live || (slot.parent && !slot.parent.live)) return;
  const c = slot.current = {
    live: true, host: slot.host, children: [], off: [],
    scopes: slot.parent?.scopes ?? {}
  };
  c.invalidate = () => nxInvalidate(c);
  if (nxTrace) nxMark(c, 0, slot, factory);
  try {
    slot.create(c, slot.values(), slot.outputs);
    if (nxTrace && c.live) nxMark(c, 1);
  } catch (error) {
    if (nxTrace && c.live) nxMark(c, 4);
    nxDestroy(c);
    throw error;
  }
}

function nxChild(parent, host, create, values, outputs) {
  const slot = {parent, host, create, values, outputs};
  parent.children.push(slot);
  nxCreate(slot);
}

function nxHandle(c, action) {
  return event => {
    if (!c.live) return;
    if (nxWatch) nxWatch("event", c.token);
    try {
      action(event);
      nxPropagate(c.component ?? c);
    } finally {
      nxInvalidate(c.component ?? c);
      if (nxWatch) nxWatch("eventEnd");
    }
  };
}

function nxListen(c, node, type, action) {
  const listener = nxHandle(c, action);
  node.addEventListener(type, listener);
  c.off.push(() => node.removeEventListener(type, listener));
}

// Keep the DOM's (target, type, callback) identity rule per instance,
// including when several instances listen to one external element.
function nxBound(c, method) {
  return {listen(node, type) {
    if (!c.live) return;
    const bound = c.bound ??= [];
    if (bound.some(b => b.node === node && b.type === type && b.method === method)) return;
    nxListen(c, node, type, () => method(c));
    bound.push({node, type, method});
  }};
}

function nxElement(parent, tag) {
  const element = document.createElement(tag);
  parent.appendChild(element);
  return element;
}

function nxMount(id) {
  const host = document.getElementById(id);
  if (!host) throw new Error("Missing element #" + id);
  if (nxRoots.has(id)) throw new Error("Already mounted #" + id);
  const slot = {host, create: nxRoot, values: () => ({}), outputs: {}};
  host.replaceChildren();
  nxCreate(slot);
  nxRoots.set(id, slot.current);
}
