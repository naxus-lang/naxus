const nxObserve = globalThis[Symbol.for("naxus.literal")];
function nxLiteral(c, p, i, t) {
  if (nxObserve) c.off.push(nxObserve(p, i, t));
  else p.append(t);
}
