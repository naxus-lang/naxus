// Private to the development client. A definition outlives its mounted nodes.
// The server maps checked template locations to slots in the running module.
function literalTable() {
  const definitions = new Map();

  function mount(parent, slot, initial) {
    let def = definitions.get(slot);
    if (!def) {
      def = {initial, value: initial, nodes: new Map()};
      definitions.set(slot, def);
    }
    if (initial !== def.initial) {
      throw new Error("Inconsistent text definition");
    }
    const node = parent.appendChild(document.createTextNode(def.value));
    def.nodes.set(node, parent);
    return () => def.nodes.delete(node);
  }

  function apply(changes) {
    const pending = new Map();
    // Check every live host before changing the first one. A screen may be
    // absent, or may never have been opened in this document.
    for (const [slot, before, after] of changes) {
      if (!Number.isSafeInteger(slot) || slot < 0 || pending.has(slot) ||
          typeof before !== "string" || typeof after !== "string") {
        throw new Error("Invalid text update");
      }
      const def = definitions.get(slot);
      if (def) {
        if (def.value !== before) throw new Error("Stale text definition");
        for (const [node, parent] of def.nodes) {
          if (!node.isConnected || node.parentNode !== parent || node.data !== before ||
              parent.childNodes.length !== 1) throw new Error("Unexpected text target");
        }
      }
      pending.set(slot, {def, before, after});
    }

    const written = [];
    try {
      for (const {def, before, after} of pending.values()) {
        if (!def) continue;
        for (const node of def.nodes.keys()) {
          written.push([node, before]);
          node.data = after;
        }
      }
    } catch (error) {
      for (const [node, value] of written.reverse()) {
        try { node.data = value; } catch { /* The client will reload. */ }
      }
      throw error;
    }
    for (const [slot, {def, before, after}] of pending) {
      if (def) def.value = after;
      else definitions.set(slot, {initial: before, value: after, nodes: new Map()});
    }
  }

  return {mount, apply};
}
