function nxOnClick(id, handler) {
  const element = document.getElementById(id);
  if (!(element instanceof HTMLElement)) throw new TypeError("Expected HTML element #" + id);
  element.addEventListener("click", handler);
}
