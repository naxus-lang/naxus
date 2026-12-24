// Indices of the longest increasing subsequence of surviving rows.
// New rows have no previous index and never participate in the sequence.
function nxStable(order) {
  const tails = [], previous = new Int32Array(order.length);
  for (let i = 0; i < order.length; i++) {
    const view = order[i];
    if (!view) continue;
    let lo = 0, hi = tails.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (order[tails[mid]].index < view.index) lo = mid + 1;
      else hi = mid;
    }
    previous[i] = lo ? tails[lo - 1] : -1;
    tails[lo] = i;
  }
  const stable = new Uint8Array(order.length);
  for (let i = tails[tails.length - 1]; i >= 0; i = previous[i]) stable[i] = 1;
  return stable;
}

// A block owns only its embedded views. The component owns the scheduler
// and DI scope. A fragment is used only while creating a range.
function nxRegion(parent, before, create, row) {
  const host = document.createDocumentFragment();
  const v = {
    live: true, host, children: [], off: [], scopes: parent.scopes,
    component: parent.component ?? parent, row,
    attach() {
      const single = host.childNodes.length === 1 && host.firstChild.nodeType !== 8;
      if (!single) {
        host.prepend(document.createComment(""));
        host.append(document.createComment(""));
      }
      v.first = host.firstChild;
      v.last = host.lastChild;
      before.before(host);
      if (nxWatch) nxWatch("attach", v.token);
      v.off.push(() => {
        let node = v.first;
        while (node) {
          const next = node.nextSibling;
          node.remove();
          if (node === v.last) break;
          node = next;
        }
        if (nxWatch) nxWatch("remove", v.token);
      });
    }
  };
  if (nxWatch) v.token = nxWatch("region", parent.token, !!row);
  try {
    create(v, row);
    return v;
  } catch (error) {
    nxDestroy(v);
    throw error;
  }
}

function nxBranch(parent, before, test, yes, no) {
  let active, view;
  parent.children.push({
    prepare() { if (view && active === test()) nxPropagate(view); },
    dispose() { nxDestroy(view); }
  });
  return () => {
    const value = test();
    if (active === value) return view?.render?.();
    active = undefined;
    nxDestroy(view);
    const create = value ? yes : no;
    view = create && nxRegion(parent, before, create);
    active = value;
  };
}

// Moving a focused subtree with insertBefore interrupts IME even if we
// restore focus afterwards. Keep that entire range fixed instead.
function nxFocused(order, parent) {
  if (parent.moveBefore) return;
  const focus = document.activeElement;
  if (!focus || !parent.contains(focus)) return;
  for (const view of order) {
    if (!view) continue;
    for (let node = view.first; node; node = node.nextSibling) {
      if (node.contains(focus)) return view;
      if (node === view.last) break;
    }
  }
}

function nxMove(view, before) {
  if (view.last.nextSibling === before) return;
  const parent = before.parentNode;
  let node = view.first;
  while (node) {
    const next = node.nextSibling;
    if (parent.moveBefore) parent.moveBefore(node, before);
    else parent.insertBefore(node, before);
    if (node === view.last) break;
    node = next;
  }
  if (nxWatch) nxWatch("move", view.token);
}

function nxRelease(rows) {
  let failure;
  for (const view of [...rows.values()].reverse()) {
    try { nxDestroy(view); } catch (error) { failure ??= error; }
  }
  rows.clear();
  if (failure) throw failure;
}

function nxRepeat(parent, before, site, read, track, create, empty) {
  const rows = new Map();
  let placeholder, pending;
  function prepare() {
    const values = read();
    const keys = new Map();
    const item = {};
    for (let i = 0; i < values.length; i++) {
      item.value = values[i];
      const key = track(item);
      if (keys.has(key)) {
        pending = {error: new Error("Duplicate track key " + key + " at indices " + keys.get(key) + " and " + i + " (@for " + site + ")")};
        return;
      }
      keys.set(key, i);
    }
    pending = {values, keys};
    if (!values.length && placeholder) nxPropagate(placeholder);
    for (const [key, index] of keys) {
      const view = rows.get(key);
      if (view) {
        view.row.value = values[index];
        nxPropagate(view);
      }
    }
  }
  parent.children.push({
    prepare,
    dispose() {
      try { nxRelease(rows); } finally { nxDestroy(placeholder); }
    }
  });
  return () => {
    if (!pending) prepare();
    const {values, keys, error} = pending;
    pending = null;
    if (error) throw error;
    if (!values.length) {
      nxRelease(rows);
      if (placeholder) placeholder.render?.();
      else if (empty) placeholder = nxRegion(parent, before, empty);
      return;
    }
    nxDestroy(placeholder);
    placeholder = null;
    for (const [key, view] of rows) {
      if (!keys.has(key)) {
        rows.delete(key);
        nxDestroy(view);
      }
    }
    // Move surviving ranges first. Build new children in template order
    // before the next survivor, including when the entire list is new.
    const order = new Array(values.length);
    let prior = -1, reordered = false;
    for (const [key, index] of keys) {
      const view = order[index] = rows.get(key);
      if (view) {
        if (view.index < prior) reordered = true;
        prior = view.index;
      }
    }
    if (reordered) {
      const focused = nxFocused(order, before.parentNode);
      const stable = !focused && nxStable(order);
      let cursor = before;
      for (let i = order.length - 1; i >= 0; i--) {
        const view = order[i];
        if (!view) continue;
        if (focused ? view !== focused : !stable[i]) nxMove(view, cursor);
        cursor = view.first;
      }
    }
    // Record the committed order before invoking any fallible child hooks.
    for (let i = 0; i < order.length; i++) {
      if (order[i]) order[i].index = i;
    }
    let next = 0;
    const added = [];
    try {
      for (const [key, index] of keys) {
        let view = order[index];
        if (view) {
          if (nxWatch) nxWatch("reuse", view.token);
          view.render?.();
        } else {
          if (next < index) next = index;
          while (next < order.length && !order[next]) next++;
          view = nxRegion(parent, order[next]?.first ?? before, create, {value: values[index]});
          view.index = index;
          added.push(key);
          rows.set(key, view);
        }
      }
    } catch (failure) {
      for (const key of added) {
        const view = rows.get(key);
        rows.delete(key);
        try { nxDestroy(view); } catch { /* retain the original failure */ }
      }
      throw failure;
    }
  };
}
