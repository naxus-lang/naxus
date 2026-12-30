// The module cache is shared, but each generated application binds its own
// helpers, stores and callbacks. A route link never calls load().
function nxLazy(digest, bind) {
  let factory, pending;
  const create = (c, inputs, outputs) => factory(c, inputs, outputs);
  create.load = () => pending ??= import("./screen-" + digest + ".mjs").then(module => {
    factory = module.default(nxShared, bind?.() ?? {});
    Object.defineProperty(create, "name", {value: factory.name});
    delete create.load;
  }).finally(() => { pending = undefined; });
  return create;
}

function nxPage(parent, create, segments, eager = false) {
  nxPages.push({parent, create, segments, eager});
}

// A false child joins the closest deferred ancestor, including a grouping
// route with no component. Top-level eager screens join the initial request.
function nxScreens(pages) {
  const initial = [];
  for (const page of pages) {
    page.group = page.eager ? (page.parent?.group ?? initial) : [];
    if (page.create?.load) page.group.push(page.create);
  }
  nxLoad = (selection, first) => {
    const pending = new Set();
    function collect(group) {
      if (group) for (const create of group) {
        if (create.load) pending.add(create.load());
      }
    }
    if (first) collect(initial);
    for (const {page} of selection.steps) collect(page.group);
    if (pending.size) return Promise.all(pending);
  };
  return nxLoad(nxInitialRoute(), true);
}
