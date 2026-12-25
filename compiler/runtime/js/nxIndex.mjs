function nxIndex(list, index) {
  if (index < 0n || index >= list.length) throw new RangeError("List index out of bounds");
  return index;
}
