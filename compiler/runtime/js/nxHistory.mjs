// One match per transition. Only root outlets listen to the URL. A layout
// registers its child slot as part of creation, never as another root.
const nxOutlets = new Set();
let nxChanging = false;
let nxActive, nxLoad;
let nxTicket = 0;

function nxSelection(route) {
  const leaf = nxRoutes[route.index ?? nxRoutes.length - 1];
  const steps = [];
  if (leaf.page) {
    const parts = route.path.split("/");
    for (let page = leaf.page; page; page = page.parent) {
      steps.push({page, path: parts.slice(0, page.segments + 1).join("/") || "/"});
    }
    steps.reverse();
  } else if (leaf.create) steps.push({page: leaf, path: route.path});
  return {route, steps};
}

function nxInitialRoute() {
  return nxActive ??= nxTransition(undefined, false, true);
}

function nxPosition() {
  return globalThis.navigation?.currentEntry?.index ?? history.state?.nxPosition;
}

function nxRestore() {
  const distance = nxActive.position - nxPosition();
  if (Number.isInteger(distance) && distance) {
    nxActive.restoring = true;
    history.go(distance);
  } else {
    history.replaceState(history.state, "", nxActive.href);
    nxActive.position = nxPosition();
  }
}

function nxCommit(url, replace, state) {
  if (replace) history.replaceState(history.state, "", url);
  else history.pushState(state, "", url);
  if (url.href !== location.href) throw Error("Browser rejected history update");
}

function nxSwitch(root, selection) {
  let slot = root, focus, failure;
  for (const step of selection.steps) {
    if (!step.page.create) continue;
    if (!slot.parent.live) break;
    const old = slot.current;
    if (!old?.live || old.route.page !== step.page || old.route.path !== step.path) {
      slot.current = null;
      try { nxDestroy(old); } catch (error) { failure ??= error; }
      if (!slot.parent.live) break;
      slot.create = c => {
        c.route = {...selection.route, ...step};
        step.page.create(c, {}, {});
      };
      nxCreate(slot, step.page.create);
      focus ??= slot.host;
    }
    slot = slot.current.outlet;
  }
  // A pages table does not require a fallback component.
  if (slot?.current) {
    const old = slot.current;
    slot.current = null;
    nxDestroy(old);
  }
  if (failure) throw failure;
  return focus;
}

function nxDisplay(next, moveFocus, url, replace) {
  nxAccept(next, url, replace);
  nxActive = next;
  let focus, failure;
  for (const slot of nxOutlets) {
    if (!slot.parent.live) continue;
    try {
      const host = nxSwitch(slot, next);
      focus ??= host;
    } catch (error) { failure ??= error; }
  }
  if (focus && moveFocus) {
    focus.focus({preventScroll: true});
    window.scrollTo(0, 0);
  }
  if (failure) throw failure;
}

function nxLocation(moveFocus, url, replace) {
  if (nxChanging) throw Error("Reentrant navigation");
  if (nxActive?.restoring) {
    if (url) return;
    nxActive.restoring = false;
    if (nxActive.href === location.href) return;
  }
  const ticket = ++nxTicket;
  nxChanging = true;
  try {
    const next = nxTransition(url, replace, false);
    if (!next) return;
    const ready = nxLoad?.(next, false);
    if (!ready) return nxDisplay(next, moveFocus, url, replace);
    const from = location.href;
    return ready.then(() => {
      if (ticket !== nxTicket || from !== location.href) return;
      nxChanging = true;
      try { nxDisplay(next, moveFocus, url, replace); }
      finally { nxChanging = false; }
    }, error => {
      if (ticket !== nxTicket || from !== location.href) return;
      if (!url && nxActive?.href) nxRestore();
      throw error;
    });
  } finally { nxChanging = false; }
}

function nxPop() { return nxLocation(false); }

function nxOutlet(parent, host) {
  host.tabIndex = -1;
  const slot = {parent, host, values: () => ({}), outputs: {}};
  parent.children.push(slot);
  if (parent.route) {
    parent.outlet = slot;
    return;
  }
  slot.dispose = () => {
    nxOutlets.delete(slot);
    if (!nxOutlets.size) {
      window.removeEventListener("popstate", nxPop);
      nxTicket++;
      nxActive = undefined;
    }
    nxDestroy(slot.current);
  };
  if (!nxOutlets.size) window.addEventListener("popstate", nxPop);
  nxOutlets.add(slot);
  if (nxChanging) throw Error("Reentrant navigation");
  nxChanging = true;
  try { nxSwitch(slot, nxInitialRoute()); }
  finally { nxChanging = false; }
}

function nxVisit(url, replace) {
  if (url.href !== location.href) return nxLocation(true, url, replace);
  else nxTicket++;
}

function nxLink(owner, node) {
  function click(e) {
    if (!owner.live || e.defaultPrevented || e.button !== 0 ||
        e.shiftKey || e.ctrlKey || e.metaKey || e.altKey ||
        node.hasAttribute("download") || (node.target && node.target !== "_self")) return;
    const url = new URL(node.href);
    if (url.origin !== location.origin) return;
    e.preventDefault();
    nxVisit(url, false);
  }
  node.addEventListener("click", click);
  owner.off.push(() => node.removeEventListener("click", click));
}
