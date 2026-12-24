// Loaded only into the isolated debugger tab. All keys are compiler slots.
// No component, DOM, application closure, payload or snapshot enters this code.
function installStateTrace(send, now) {
  const views = new WeakMap(), actions = [], events = [];
  let stores = 0, subscriptions = 0, dispatches = 0, regions = 0, inputs = 0;
  let seq = 0, flush = 0, lastFlush = 0, painting = false, broken = false, packet = "";
  const active = () => actions.at(-1);
  const target = () => painting || !flush ? lastFlush + 1 : flush;
  let scheduled = false, writes = 0, structures = 0;

  function drain() {
    if (packet) send("!" + packet);
    packet = "";
  }
  function emit(kind, store, view, key = 0, detail = 0, batch = flush, action = active()?.id) {
    // Fixed arity. Both counters and decoded event kinds are checked by the CLI.
    const nums = [++seq, Math.floor(now()), action || 0, store?.id || 0,
      view?.id || 0, store?.decl ?? view?.decl ?? 0, key, detail, batch,
      view?.region || 0, events.at(-1)?.id || 0];
    packet += kind + " " + nums.join(" ") + ";";
    if (packet.length >= 3000) drain();
    // Include isolated reads, composition suppression and owner-only changes.
    if (!scheduled && !flush && !actions.length && !events.length) {
      scheduled = true;
      queueMicrotask(() => {
        scheduled = false;
        try { drain(); } catch { broken = true; }
      });
    }
  }
  const slot = key => Number(key.slice(1));
  function observe(op, a, b, c) {
    const current = active();
    switch (op) {
      case "create":
        views.set(a, {id:b, decl:Number(c), scopes:[]});
        break;
      case "destroy":
        for (const store of views.get(a).scopes) emit("release", store, views.get(a));
        // Keep the weak key resolvable for an already detached flush batch.
        views.get(a).scopes.length = 0;
        drain();
        break;
      case "ready": drain(); break;
      case "region": {
        const token = {}, parent = views.get(a);
        const view = {id:parent.id, decl:parent.decl, region:++regions};
        views.set(token, view);
        emit(b ? "row" : "branch", null, view);
        return token;
      }
      case "store": case "product": {
        const owner = views.get(b);
        const store = {id:++stores, decl:a, revision:0};
        owner?.scopes.push(store);
        emit(op, store, owner);
        return store;
      }
      case "subscribe": {
        const sub = {id:++subscriptions, store:a, view:views.get(b), key:slot(c)};
        emit("subscribe", a, sub.view, sub.key, sub.id);
        emit("initialNotify", a, sub.view, sub.key, sub.id);
        return sub;
      }
      case "initialFailed": case "unsubscribe": case "notify":
        emit(b ? "patchNotify" : op, a.store, a.view, a.key, a.id);
        if (op === "initialFailed") drain();
        break;
      case "dispatch": {
        const id = ++dispatches;
        if (!current && events.length) events.at(-1).dispatches.push(id);
        actions.push({id, store:a.id, stage:"actionFailed", committed:false});
        emit(op, a, events.at(-1)?.view, slot(b), current?.id || 0);
        if (c) finish(a, "reentrantRejected");
        else drain();
        break;
      }
      case "field": case "slot": case "initial": case "equal":
      case "skipped": case "changed": case "snapshot":
        emit(op, a, null, op === "slot" ? b : slot(b));
        break;
      case "project":
        if (current?.store === a.id) current.stage = "selectorFailed";
        emit("evaluate", a, null, slot(b));
        break;
      case "direct":
        emit(c ? "patch" : "direct", a, null, slot(b));
        // fall through
      case "commit":
        if (current) {
          current.committed = true;
          current.stage = "deliveryFailed";
          emit("commit", a, null, 0, ++a.revision);
          drain();
        }
        break;
      case "unchanged": finish(a, "unchanged"); break;
      case "done": current.stage = current.committed ? "committed" : "unchanged"; break;
      case "end": finish(a, current.stage); break;
      case "event":
        events.push({id:++inputs, view:views.get(a), dispatches:[]});
        emit(op, null, views.get(a));
        break;
      case "eventEnd":
        // An unchanged Action may still share its handler's render. Such
        // links are context only, never reported as subscription deliveries.
        const event = events.at(-1);
        if (event.batch) for (const id of event.dispatches) emit("eventBatch", null, event.view, 0, 0, event.batch, id);
        events.pop();
        if (!events.length) drain();
        break;
      case "input":
        emit("input", null, views.get(a), 0, views.get(b)?.id || 0, target());
        break;
      case "queue":
        if (!current && events.length) events.at(-1).batch = target();
        emit(b ? "merged" : "invalidate", null, views.get(a), 0, 0, target());
        break;
      case "cancel": emit("cancelled", null, views.get(a), 0, 0, target()); break;
      case "flush":
        writes = structures = 0;
        flush = ++lastFlush;
        emit(op);
        break;
      case "paint": painting = !!flush; break;
      case "flushed": case "unstable":
        emit(op, null, null, writes, structures);
        flush = 0;
        painting = false;
        drain();
        break;
      default:
        if (flush) {
          if (op === "text" || op === "attribute" || op === "property") writes++;
          if (op === "attach" || op === "move" || op === "remove") structures++;
        }
        emit(op, null, views.get(a), b);
    }
  }
  function finish(store, result) {
    emit(result, store, null, 0, store.revision);
    actions.pop();
    drain();
  }
  return (op, a, b, c) => {
    if (broken) return;
    try { return observe(op, a, b, c); }
    catch {
      broken = true;
      try { send("!broken"); } catch {}
    }
  };
}
