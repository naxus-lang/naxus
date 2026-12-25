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
