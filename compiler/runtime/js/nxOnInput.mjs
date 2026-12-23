function nxOnInput(id, handler) {
  const input = document.getElementById(id);
  if (!(input instanceof HTMLInputElement)) throw new TypeError("Expected input #" + id);
  input.addEventListener("input", handler);
}
