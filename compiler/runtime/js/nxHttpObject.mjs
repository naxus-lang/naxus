function nxHttpObject(index) {
  const data = nxHttpRequest.frame.data;
  const item = index < 0 ? data : data[index];
  return !!item && typeof item === "object" && !Array.isArray(item);
}
