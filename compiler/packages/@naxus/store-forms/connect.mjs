// The selector delivers the committed tuple synchronously, including on
// subscription. Only an edit/command dispatches. Delivery never writes back.
function nxConnect(owner, group, store, selector, action) {
  if (group.send) throw Error("Form already connected");
  const component = owner.component ?? owner;
  store.select(selector).subscribe(owner, values => {
    group.accept(values);
    nxInvalidate(component);
  }, (index, value) => {
    group.controls[index].accept(value);
    nxInvalidate(component);
  });
  if (store.patch) group.patch = (index, value) => store.dispatch(action, value, index);
  group.send = values => {
    if (!group.controls.some((control, i) => !Object.is(control.value, values[i]))) return;
    store.dispatch(action, values);
  };
  owner.off.push(() => { group.send = group.patch = null; });
}

// The compiler proved the single Action and Selector are inverses over all
// scalar slots. Ordinary observers still receive independent snapshots.
function nxProductStore(initial, [[key, project]]) {
  let current = project(initial);
  const subscriptions = new Set();
  let busy = false;
  return {
    snapshot() { return current.slice(); },
    select() {
      return {subscribe(owner, send, patch) {
        if (!owner.live) return;
        const entry = {key, send, patch};
        const nested = busy;
        busy = true;
        try {
          nxOwnSubscription(owner, subscriptions, entry);
          send(current.slice());
        } catch (error) {
          subscriptions.delete(entry);
          throw error;
        } finally { busy = nested; }
      }};
    },
    dispatch(action, values, index = -1) {
      if (busy) throw Error("Reentrant Store dispatch");
      if (index < 0) {
        if (nxValueEqual(current, values)) return;
        current = values.slice();
      } else {
        if (Object.is(current[index], values)) return;
        current[index] = values;
      }
      busy = true;
      try {
        for (const entry of [...subscriptions]) {
          if (!subscriptions.has(entry)) continue;
          if (index >= 0 && entry.patch) entry.patch(index, values);
          else entry.send(current.slice());
        }
      } finally { busy = false; }
    },
    patch: true
  };
}
