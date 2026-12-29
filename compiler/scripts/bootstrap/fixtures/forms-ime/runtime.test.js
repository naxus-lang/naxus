// Synthetic sequences that the Chrome input protocol cannot schedule.
await (async () => {
  const form = document.querySelector("form"), group = form.nxGroup;
  const name = group.controls[0], box = form.querySelector("input");
  const note = document.querySelector("textarea");
  const click = id => document.getElementById(id).click();
  const fire = (el, type, data) => el.dispatchEvent(new CompositionEvent(type, {data}));
  const edit = (el, value, isComposing = false) => {
    el.value = value;
    el.dispatchEvent(new InputEvent("input", {isComposing}));
  };
  const begin = (el, value) => {
    fire(el, "compositionstart", "");
    edit(el, value, true);
  };
  let edits = 0, notifications = 0;
  const original = name.edit;
  name.edit = value => { edits++; original.call(name, value); };
  subscriber?.(() => notifications++);
  function same(actual, expected) {
    if (JSON.stringify(actual) !== JSON.stringify(expected))
      throw Error(JSON.stringify({actual, expected}));
  }
  const counts = () => [edits, dispatches, notifications];
  function check(before, count, value) {
    const writes = subscriber ? count : 0;
    same(counts(), [before[0] + count, before[1] + writes, before[2] + writes]);
    same([box.value, name.value, group.value[0]], [value, value, value]);
    if (snapshot) same(snapshot(), group.value);
  }

  for (const cancel of ["disable", "reset"]) {
    for (const end of ["missing", "late", "immediate", "restart"]) {
      group.reset();
      click("load");
      const loaded = counts();
      begin(box, "とう");
      edit(box, "とうきょう");
      form.requestSubmit();
      same([name.composing(), name.value, saved.length], [true, "東京", 0]);
      same(counts(), loaded);
      if (cancel === "disable") {
        group.disable();
        edit(box, "禁止");
        group.enable();
        same(counts(), loaded);
      } else group.reset();
      const before = counts();
      const restored = cancel === "disable" ? "東京" : "";
      edit(box, "とう", true);
      check(before, 0, restored);
      same([name.composing(), name.dirty, name.touched], [false, false, false]);
      if (end === "restart") {
        begin(box, "おお");
        // Deliver an end created before this new composition started.
        const old = new CompositionEvent("compositionend", {data:"とう"});
        Object.defineProperty(old, "timeStamp", {value:0});
        box.dispatchEvent(old);
        same([name.composing(), box.value, name.value], [true, "おお", restored]);
        same(counts(), before);
        box.value = "大阪";
        fire(box, "compositionend", "大阪");
        edit(box, "大阪");
        check(before, 1, "大阪");
      } else {
        if (end === "immediate") {
          box.value = "とう";
          fire(box, "compositionend", "とう");
          check(before, 0, restored);
        }
        edit(box, "a");
        if (end === "late") fire(box, "compositionend", "とう");
        check(before, 1, "a");
        edit(box, "ab");
        edit(box, "ab");
        check(before, 2, "ab");
      }
      same([name.composing(), name.dirty, name.invalid], [false, true, false]);
    }
  }

  // Cancelling another field must leave the first composition intact.
  const before = counts();
  begin(box, "きょ");
  begin(note, "め");
  click("clear");
  edit(note, "メモ");
  fire(note, "compositionend", "め");
  await Promise.resolve();
  same([name.composing(), box.value, note.value, document.getElementById("note").textContent],
       [true, "きょ", "メモ", "メモ"]);
  same(counts(), before);
  const composing = name.composing;
  click("hide");
  await Promise.resolve();
  same([composing(), name.composing, box.isConnected], [false, null, false]);
  click("show");
  await Promise.resolve();
  const next = form.querySelector("input");
  begin(next, "きょ");
  edit(box, "古い");
  fire(box, "compositionend", "古い");
  same([name.composing(), next.value, next === box], [true, "きょ", false]);
  same(counts(), before);
  next.value = "京都";
  fire(next, "compositionend", "京都");
  edit(next, "京都");
  same([name.value, edits, name.composing()], ["京都", before[0] + 1, false]);

  // A fresh binding on the identical DOM node has a separate lifetime.
  const field = document.createElement("input");
  function bind(control) {
    const owner = {live: true, children: [], off: [], host: document.createElement("div")};
    owner.host.append(field);
    nxControl(owner, field, control, 0);
    return () => nxDestroy(owner);
  }
  const first = new NxControl("先");
  const detach = bind(first);
  begin(field, "と");
  first.reset();
  detach();
  const second = new NxControl("次");
  const release = bind(second);
  edit(field, "ab");
  fire(field, "compositionend", "と");
  same([first.value, second.value, field.value], ["先", "ab", "ab"]);
  release();
  edit(field, "破棄");
  same([first.value, second.value], ["先", "ab"]);
  window.finished = true;
})();
