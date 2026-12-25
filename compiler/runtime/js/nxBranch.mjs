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
