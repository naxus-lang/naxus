function nxProperty(node, key, value, index, owner) {
  if (!Object.is(node[key], value)) {
    node[key] = value;
    if (nxWatch) nxWatch("property", owner.token, index);
  }
}
