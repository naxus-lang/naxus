function nxOnClick(id, handler) {
  const element = document.getElementById(id);
  if (!(element instanceof HTMLElement)) throw new TypeError("Expected HTML element #" + id);
  if (typeof handler === "function") element.addEventListener("click", handler);
  else handler.listen(element, "click");
}
