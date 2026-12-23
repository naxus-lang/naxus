function nxSetText(id, value) {
  const element = document.getElementById(id);
  if (!element) throw new Error("Missing element #" + id);
  element.textContent = String(value);
}
