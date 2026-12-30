function nxHttpCurrent() {
  return typeof nxHttpRequest === "function" ? nxHttpRequest.frame?.job.visible ?? 0 : 0;
}
