function nxInputValue(id) {
  const input = document.getElementById(id);
  if (!(input instanceof HTMLInputElement)) throw new TypeError("Expected input #" + id);
  return input.value;
}
