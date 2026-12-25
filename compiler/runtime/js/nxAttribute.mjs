function nxAttribute(last, index, node, key, value, owner) {
  if (last[index] === value) return;
  node.setAttribute(key, value);
  if (nxWatch) nxWatch("attribute", owner.token, index);
  last[index] = value;
}
