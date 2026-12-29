// These checks use internal controls. Template code cannot call methods on a group slot.
await (async () => {
  const form = document.querySelector("form");
  const group = form.nxGroup, name = group.controls[0];
  const input = () => form.querySelector("input");
  const click = id => document.getElementById(id).click();
  const fire = (node, type) => node.dispatchEvent(new Event(type));
  let step, notifications = 0;
  subscriber?.(() => notifications++);
  const counts = () => [dispatches, notifications];
  function same(actual, expected) {
    if (JSON.stringify(actual) !== JSON.stringify(expected))
      throw Error(JSON.stringify({step, actual, expected}));
  }

  // Walk all combinations on one model. Reset values and edit flags, not the reasons.
  for (const parent of [false, true]) {
    for (const own of [false, true]) {
      for (const fixed of [false, true]) {
        step = {parent, own, fixed};
        group.reset();
        const before = counts();
        for (let i = 0; i < 2; i++) {
          parent ? group.disable() : group.enable();
          own ? name.disable() : name.enable();
          click(fixed ? "pin" : "unpin");
          await Promise.resolve();
        }
        const node = input(), disabled = parent || own || fixed;
        same([group.disabled, name.disabled, node.disabled], [parent, disabled, disabled]);
        same([name.errors, group.failures, group.invalid, group.valid],
             [disabled ? [] : ["required"], disabled ? 0 : 1, !disabled, !parent && disabled]);
        same([name.dirty, name.touched, group.dirty, group.touched], [false, false, false, false]);
        node.focus();
        same(document.activeElement === node, !disabled);
        node.blur();
        const prior = saved.length;
        form.requestSubmit();
        same(saved.slice(prior), !parent && disabled ? [["", "", false]] : []);
        same([name.touched, group.touched], [!disabled, !parent]);
        same(counts(), before);

        group.setValue(["東京", "13", true]);
        const loaded = counts();
        same(loaded, before.map(n => n + (subscriber ? 1 : 0)));
        same([node.value, group.failures, group.valid], ["東京", 0, !parent]);
        if (disabled) {
          // Even a direct call or a stray input event cannot edit a disabled field.
          name.edit("拒否");
          fire(node, "input");
          fire(node, "blur");
        } else {
          node.value = "大阪";
          fire(node, "input");
        }
        const expected = [disabled ? "東京" : "大阪", "13", true];
        const writes = subscriber && !disabled ? 1 : 0;
        same([name.dirty, group.dirty, name.touched], [!disabled, !disabled, !disabled]);
        same([node.value, group.value], [expected[0], expected]);
        if (snapshot) same(snapshot(), expected);
        const loadedPrior = saved.length;
        form.requestSubmit();
        same(saved.slice(loadedPrior), parent ? [] : [expected]);
        same(counts(), loaded.map(n => n + writes));
      }
    }
  }

  step = "masked changes, detach and reattach";
  const before = counts();
  name.enable();
  click("unpin");
  await Promise.resolve();
  const stale = input();
  same([group.disabled, name.disabled, stale.disabled], [true, true, true]);
  click("hide");
  await Promise.resolve();
  same([name.paint, name.composing, stale.isConnected], [null, null, false]);
  name.disable();
  group.enable();
  click("show");
  await Promise.resolve();
  stale.value = "古い入力";
  fire(stale, "input");
  group.disable();
  group.enable();
  same([name.disabled, input().disabled, name.value, name.dirty], [true, true, "東京", false]);
  group.disable();
  name.enable();
  same(input().disabled, true);
  group.enable();
  same([input().disabled, input().value], [false, "東京"]);
  same(counts(), before);

  step = "effective transition during composition";
  const box = input();
  fire(box, "compositionstart");
  box.value = "とう";
  fire(box, "input");
  same(name.composing(), true);
  group.disable();
  name.enable();
  same([box.disabled, name.composing(), box.value], [true, false, "東京"]);
  group.enable();
  fire(box, "compositionend");
  same([box.disabled, name.value, name.dirty], [false, "東京", false]);
  same(counts(), before);

  step = "preserve prior editing state";
  box.value = "京都";
  fire(box, "input");
  fire(box, "blur");
  const edited = counts();
  name.disable();
  group.disable();
  click("pin");
  await Promise.resolve();
  group.enable();
  click("unpin");
  await Promise.resolve();
  same([input().disabled, input().value, name.value], [true, "京都", "京都"]);
  same([name.dirty, name.touched, group.dirty, group.touched], [true, true, true, true]);
  same(counts(), edited);
  window.finished = true;
})();
