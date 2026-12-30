function nxHttpWrite(url, part) {
  try { return part === "location" ? location.origin : new URL(url, document.baseURI)[part]; }
  catch { return ""; }
}
