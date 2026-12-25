function nxValueCopy(value) {
  return Array.isArray(value) ? value.map(nxValueCopy) : value;
}
