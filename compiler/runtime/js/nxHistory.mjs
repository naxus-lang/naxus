// One history listener per application, even when the shell has several hosts.
const nxOutlets = new Set();
let nxChanging = false;

function nxLocation(moveFocus) {
  if (nxChanging) throw Error("Reentrant navigation");
  nxChanging = true;
  try {
    const route = nxMatch(location.pathname);
    let focus, failure;
    for (const slot of nxOutlets) {
      if (!slot.parent.live) continue;
      if (slot.current?.live && slot.current.route.path === route.path) continue;
      const old = slot.current;
      slot.current = null;
      try { nxDestroy(old); } catch (error) { failure ??= error; }
      if (!slot.parent.live) continue;
      slot.create = c => {
        c.route = route;
        route.create(c, {}, {});
      };
      try {
        nxCreate(slot, route.create);
        focus ??= slot.host;
      } catch (error) { failure ??= error; }
    }
    if (focus && moveFocus) {
      focus.focus({preventScroll: true});
      window.scrollTo(0, 0);
    }
    if (failure) throw failure;
  } finally { nxChanging = false; }
}

function nxPop() { nxLocation(false); }

function nxOutlet(parent, host) {
  host.tabIndex = -1;
  const slot = {
    parent, host, values: () => ({}), outputs: {},
    dispose() {
      nxOutlets.delete(slot);
      if (!nxOutlets.size) window.removeEventListener("popstate", nxPop);
      nxDestroy(slot.current);
    }
  };
  parent.children.push(slot);
  if (!nxOutlets.size) window.addEventListener("popstate", nxPop);
  nxOutlets.add(slot);
  nxPop();
}

function nxVisit(url, replace) {
  if (url.href === location.href) return;
  if (nxChanging) throw Error("Reentrant navigation");
  if (replace) history.replaceState(history.state, "", url);
  else history.pushState(null, "", url);
  if (url.href !== location.href) throw Error("Browser rejected history update");
  nxLocation(true);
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
