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

// Safari without moveBefore spends most of a list reversal updating markers
// when rows are detached from the front. Firefox has the opposite cost.
function nxSafariReverse(order, before, focused) {
  const parent = before.parentNode;
  if (parent.localName !== "ul" || globalThis.navigator?.vendor !== "Apple Computer, Inc." ||
      !/Version\/[\d.]+ Safari\//.test(navigator.userAgent)) return false;

  // No new rows, multi-node ranges or custom-element lifecycle callbacks.
  for (let i = 0; i < order.length; i++) {
    const view = order[i];
    if (!view || view.index !== order.length - 1 - i || view.first !== view.last ||
        view.first.localName !== "li") return false;
    const row = view.first;
    if (row.hasAttribute("is") || row.querySelector("[is],iframe,object,embed")) return false;
    for (const child of row.getElementsByTagName("*")) {
      if (child.localName.includes("-") && customElements.get(child.localName)) return false;
    }
  }

  // Keep the same LIS anchor (old row zero) unless an input owns focus.
  // Defer the prefix so it cannot inflate marker work on the other side.
  const pin = focused ? order.indexOf(focused) : order.length - 1;
  const anchor = order[pin].first;
  if (!focused) {
    for (let i = 0; i < pin; i++) nxMove(order[i], anchor);
    return true;
  }
  for (let i = 0; i < pin; i++) parent.removeChild(order[i].first);
  try {
    for (let i = pin + 1; i < order.length; i++) nxMove(order[i], before);
  } finally {
    for (let i = 0; i < pin; i++) nxMove(order[i], anchor);
  }
  return true;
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
    const sameSize = rows.size === values.length;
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
      if (before.parentNode.moveBefore || !sameSize ||
          !nxSafariReverse(order, before, focused)) {
        const stable = !focused && nxStable(order);
        let cursor = before;
        for (let i = order.length - 1; i >= 0; i--) {
          const view = order[i];
          if (!view) continue;
          if (focused ? view !== focused : !stable[i]) nxMove(view, cursor);
          cursor = view.first;
        }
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
