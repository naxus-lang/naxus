function nxIndex(list, index) {
  if (index < 0 || index >= list.length) throw new RangeError("List index out of bounds");
  return index;
}
