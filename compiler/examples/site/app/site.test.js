// Prepended only to the test server response. Count real setter calls,
// including assignments which leave the displayed text unchanged.
let listeners = 0, subscriptions = 0, duplicate = false;
const queries = [], writes = [], rows = new WeakMap();
const add = EventTarget.prototype.addEventListener;
const remove = EventTarget.prototype.removeEventListener;
EventTarget.prototype.addEventListener = function(...args) {
  listeners++;
  return add.apply(this, args);
};
EventTarget.prototype.removeEventListener = function(...args) {
  listeners--;
  return remove.apply(this, args);
};
const subscribe = nxOwnSubscription;
nxOwnSubscription = (owner, entries, entry) => {
  subscribe(owner, entries, entry);
  subscriptions++;
  owner.off.push(() => subscriptions--);
};
const repeat = nxRepeat;
nxRepeat = (owner, anchor, site, read, key, ...rest) => repeat(owner, anchor, site, () => {
  const items = read();
  if (anchor.parentNode.localName !== "ul") return items;
  rows.set(anchor.parentNode, items.map(row => String(row[0])));
  return duplicate ? [items[0], items[0]] : items;
}, key, ...rest);
console.log = value => queries.push(value);
for (const [proto, field] of [[CharacterData.prototype, "data"],
    [HTMLInputElement.prototype, "value"], [HTMLButtonElement.prototype, "disabled"]]) {
  const d = Object.getOwnPropertyDescriptor(proto, field);
  Object.defineProperty(proto, field, {...d, set(value) {
    writes.push(this);
    d.set.call(this, value);
  }});
}
const attribute = Element.prototype.setAttribute;
Element.prototype.setAttribute = function(...args) {
  writes.push(this);
  return attribute.apply(this, args);
};
const root = document.getElementById("app");
const other = document.getElementById("other");
const get = selector => root.querySelector(selector);
const input = () => get("input");
const theme = () => get("app-appearance button").click();
const choose = n => get(".choices").children[n - 1].click();
const edit = value => {
  input().value = value;
  writes.length = 0;
  input().dispatchEvent(new Event("input"));
};
const probe = () => [listeners, subscriptions, nxPending.size, nxOutlets.size, nxRoots.size];
const inside = node => writes.filter(n => node.contains(n)).length;
function check(value, why) {
  if (!value) throw Error(why);
}
function same(actual, expected) {
  check(JSON.stringify(actual) === JSON.stringify(expected), JSON.stringify({actual, expected}));
}
