// Included only when the route table registers a guard.
function nxAllows(guards, view, page, url) {
  // The checked RouteSnapshot struct has two scalar slots, path and url.
  // Allocate a fresh value per call. Never pass the live route to user code.
  return !guards || guards.every(guard => guard(view, [page.pattern, url]));
}

function nxGuardedRoute(url) {
  const relative = url.pathname + url.search + url.hash;
  const checks = new Map();
  function eligible(page) {
    if (!page) return true;
    if (!checks.has(page)) {
      checks.set(page, eligible(page.parent) && nxAllows(page.canMatch, null, page, relative));
    }
    return checks.get(page);
  }
  // Evaluate matching candidates by specificity and then declaration order.
  const candidates = [];
  const missing = nxMatch(url.pathname, candidates);
  candidates.sort((a, b) => {
    const x = nxRoutes[a.index].rank, y = nxRoutes[b.index].rank;
    return x === y ? a.index - b.index : x > y ? -1 : 1;
  });
  const route = candidates.find(candidate => eligible(nxRoutes[candidate.index].page));
  const next = nxSelection(route ?? missing);
  next.relative = relative;
  next.href = url.href;
  return next;
}

// A transition affects every mounted root. Finish all checks while each
// departing view, its subscriptions and its scoped services are still live.
function nxPermitted(next) {
  const before = nxActive?.steps ?? [], after = next.steps;
  let keep = 0;
  while (keep < before.length && keep < after.length &&
         before[keep].page === after[keep].page && before[keep].path === after[keep].path) keep++;
  for (const slot of nxOutlets) {
    if (!slot.parent.live) continue;
    const leaving = [];
    let child = slot;
    for (let i = 0; i < before.length; i++) {
      const page = before[i].page;
      if (!page.create) continue;
      const view = child?.current;
      if (!view?.live) break;
      if (i >= keep && page.canDeactivate) leaving.push(view);
      child = view.outlet;
    }
    for (let i = leaving.length - 1; i >= 0; i--) {
      const view = leaving[i];
      if (!nxAllows(view.route.page.canDeactivate, view, view.route.page, nxActive.relative)) return false;
    }
  }
  for (let i = keep; i < after.length; i++) {
    for (let j = 0; j < i; j++) {
      if (!nxAllows(after[j].page.canActivateChild, null, after[i].page, next.relative)) return false;
    }
    if (!nxAllows(after[i].page.canActivate, null, after[i].page, next.relative)) return false;
  }
  return true;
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

function nxTransition(url, replace, initial) {
  if (nxActive?.restoring) {
    if (url) return;
    nxActive.restoring = false;
    if (nxActive.href === location.href) return;
  }
  const next = nxGuardedRoute(url ?? location);
  if (!nxPermitted(next)) {
    if (!initial) {
      if (!url) nxRestore();
      return;
    }
    // No previous view exists. Do not attach the rejected server snapshot.
    next.steps = [];
    next.route = {path: location.pathname, params: []};
  }
  if (initial && nxPosition() == null) {
    const state = history.state;
    if (state == null || Object.getPrototypeOf(state) === Object.prototype)
      history.replaceState({...state, nxPosition: 0}, "", location.href);
  }
  if (url) {
    const state = globalThis.navigation?.currentEntry ? null : {nxPosition: (nxActive.position ?? 0) + 1};
    nxCommit(url, replace, state);
  }
  next.position = nxPosition();
  return next;
}
