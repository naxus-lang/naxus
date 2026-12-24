// Loaded only by measure-site.py after the unmodified module body.
// A sample includes the microtask applying each edit but excludes painting.
const one = selector => document.querySelector(selector);
const input = () => one("input");
const list = () => document.querySelectorAll("li");
const steps = {
  search(i) {
    input().value = i % 2 ? "一覧 Store" : "Store 一覧";
    input().dispatchEvent(new Event("input"));
  },
  theme() { one("app-appearance button").click(); },
  example(i) { one(".choices").children[i % 2 ? 0 : 2].click(); },
  mount() {
    nxDestroy(nxRoots.get("app"));
    nxRoots.delete("app");
    nxMount("app");
  },
  visit() {
    document.links[1].click();
    document.links[0].click();
  }
};

window.sample = async (kind, n) => {
  window.result = null;
  try {
    const step = steps[kind];
    const start = performance.now();
    for (let i = 0; i < n; i++) {
      step(i);
      await 0;
    }
    const elapsed = performance.now() - start;
    if (kind === "search" && (list().length !== 2 || !list()[0].textContent.includes("テンプレート")))
      throw Error("wrong result order");
    if (kind === "example" && !one("code").textContent.includes("answer")) throw Error("wrong selection");
    if (kind === "theme" && one("[data-theme]").dataset.theme !== "dark") throw Error("wrong theme");
    if (kind === "visit" && list().length !== 6) throw Error("failed to return");
    window.result = elapsed * 1000 / n;
  } catch (e) { window.result = String(e); }
};
