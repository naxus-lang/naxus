// The compiler proved the single Action and Selector are inverses over all
// scalar slots. Ordinary observers still receive independent snapshots.
function nxProductStore(initial, [[key, project]], declaration, owner) {
  const trace = nxWatch && nxWatch("product", declaration, owner);
  if (trace) nxWatch("project", trace, key);
  let current = project(initial);
  if (trace) nxWatch("initial", trace, key);
  const subscriptions = new Set();
  let busy = false;
  return {
    snapshot() {
      if (trace) nxWatch("snapshot", trace, key);
      return current.slice();
    },
    select() {
      return {subscribe(owner, send, patch) {
        if (!owner.live) return;
        const entry = {key, send, patch};
        const nested = busy;
        busy = true;
        try {
          nxOwnSubscription(owner, subscriptions, entry);
          if (trace) entry.trace = nxWatch("subscribe", trace, owner.token, key);
          send(current.slice());
        } catch (error) {
          if (trace) nxWatch("initialFailed", entry.trace);
          subscriptions.delete(entry);
          throw error;
        } finally { busy = nested; }
      }};
    },
    dispatch(action, values, index = -1) {
      if (trace) nxWatch("dispatch", trace, action.name, busy);
      if (busy) throw Error("Reentrant Store dispatch");
      if (index < 0) {
        if (nxValueEqual(current, values)) {
          if (trace) nxWatch("unchanged", trace);
          return;
        }
        if (trace) for (let i = 0; i < current.length; i++) {
          if (!nxValueEqual(current[i], values[i])) nxWatch("slot", trace, i);
        }
        current = values.slice();
      } else {
        if (Object.is(current[index], values)) {
          if (trace) nxWatch("unchanged", trace);
          return;
        }
        if (trace) nxWatch("slot", trace, index);
        current[index] = values;
      }
      if (trace) nxWatch("direct", trace, key, index >= 0);
      busy = true;
      try {
        // Keep the single linked control on a direct path. Capture its
        // subscription before invoking it, just like a one-entry snapshot.
        if (!trace && index >= 0 && subscriptions.size === 1) {
          const entry = subscriptions.values().next().value;
          if (entry.patch) entry.patch(index, values);
          else entry.send(current.slice());
          return;
        }
        for (const entry of [...subscriptions]) {
          if (!subscriptions.has(entry)) continue;
          if (trace) nxWatch("notify", entry.trace, index >= 0 && !!entry.patch);
          if (index >= 0 && entry.patch) entry.patch(index, values);
          else entry.send(current.slice());
        }
        if (trace) nxWatch("done", trace);
      } finally {
        busy = false;
        if (trace) nxWatch("end", trace);
      }
    },
    patch: true
  };
}
