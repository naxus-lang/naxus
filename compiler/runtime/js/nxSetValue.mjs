function nxSetValue(id, value) {
  const input = document.getElementById(id);
  if (!(input instanceof HTMLInputElement)) throw new TypeError("Expected input #" + id);
  input.value = value;
}
