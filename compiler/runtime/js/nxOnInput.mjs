function nxOnInput(id, handler) {
  const input = document.getElementById(id);
  if (!(input instanceof HTMLInputElement)) throw new TypeError("Expected input #" + id);
  if (typeof handler === "function") input.addEventListener("input", handler);
  else handler.listen(input, "input");
}
