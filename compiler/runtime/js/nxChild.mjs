function nxChild(parent, host, create, values, outputs) {
  const slot = {parent, host, create, values, outputs};
  parent.children.push(slot);
  nxCreate(slot);
}
