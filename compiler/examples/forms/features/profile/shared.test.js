await (async () => {
  const [a, b] = document.querySelectorAll("form");
  const edit = (form, value) => {
    const box = form.querySelector("input");
    box.value = value;
    box.dispatchEvent(new Event("input"));
  };
  edit(a, "東京");
  await Promise.resolve();
  const counter = document.querySelector("output").firstChild;
  const descriptor = Object.getOwnPropertyDescriptor(CharacterData.prototype, "data");
  let writes = 0;
  Object.defineProperty(counter, "data", {...descriptor, set(value) {
    writes++;
    descriptor.set.call(this, value);
  }});
  edit(a, "大阪");
  await Promise.resolve();
  if (b.elements[0].value !== "大阪" || counter.data !== "1" || writes) throw Error("count or peer");
  edit(a, "大阪市");
  if (a.elements[0].value !== "大阪" || writes) throw Error("rejected change");
  edit(b, "東京");
  edit(a, "大阪市");
  if (b.elements[0].value !== "大阪" || a.nxGroup.value[0] !== "大阪") throw Error("normalization");
  nxDestroy(nxRoots.get("profile"));
  edit(b, "東京");
  await Promise.resolve();
  if (writes || b.nxGroup.value[0] !== "東京") throw Error("stale update");
  window.finished = true;
})();
