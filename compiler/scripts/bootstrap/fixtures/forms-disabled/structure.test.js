// Drive the forms module without the application, template handlers or Store.
{
  const group = new NxGroup([""]);
  const child = group.controls[0];
  const element = document.createElement("input");
  element.required = true;
  function attach() {
    const owner = {live: true, children: [], off: [], host: document.createElement("div")};
    owner.host.append(element);
    nxControl(owner, element, child, 0);
    return () => nxDestroy(owner);
  }
  function check(disabled, dom, failures) {
    if (child.disabled !== disabled || element.disabled !== dom || group.failures !== failures)
      throw Error(JSON.stringify([child.disabled, element.disabled, group.failures]));
  }

  // The group and adapters must never issue individual enable/disable commands.
  const enable = child.enable.bind(child), disable = child.disable.bind(child);
  child.enable = child.disable = () => { throw Error("overwrote child setting"); };
  let detach = attach();
  const paint = child.paint, validate = child.validate.bind(child);
  let forced = 0, validations = 0;
  child.paint = force => { if (force) forced++; paint(force); };
  child.validate = () => { validations++; validate(); };
  group.disable();
  disable();
  group.disable();
  group.enable();
  check(true, true, 0);
  if (forced !== 1 || validations !== 1) throw Error("redundant disabled notification");
  enable();
  check(false, false, 1);
  if (forced !== 2 || validations !== 2) throw Error("missing enabled notification");

  // Reuse the identical node. A reflected disabled property is not a new fixed reason.
  group.disable();
  detach();
  detach = attach();
  group.enable();
  check(false, false, 1);
  detach();
  element.disabled = true;
  detach = attach();
  group.disable();
  group.enable();
  check(true, true, 0);
  detach();
  check(false, true, 1);
  window.finished = true;
}
