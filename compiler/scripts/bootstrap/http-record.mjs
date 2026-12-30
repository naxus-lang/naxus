// Control completion order independently of the network. In particular, a
// transport may fulfill the old promise even after receiving an abort.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {join} from "node:path";

const names = ["nxHttpRequest", "nxHttpStatus", "nxHttpBody", "nxHttpContentType",
               "nxHttpCount", "nxHttpCancel", "nxJsonRecord"];
const helpers = [...names, "nxJsonRecordRules"].map(name => readFileSync(join(process.argv[2], name + ".mjs"), "utf8"));
const pending = [];
const fetch = (_, options) => new Promise(resolve => pending.push({options, resolve}));
const tick = () => new Promise(resolve => setImmediate(resolve));
let parses = 0;
const json = {parse(raw) { ++parses; return JSON.parse(raw); }};
const [request, status, body, mime, count, cancel, decode] =
    Function("fetch", "JSON", helpers.join("\n") + "\nreturn [" + names.join(",") + "]")(fetch, json);
const owner = {live: true, off: [], changes: 0, invalidate() { ++this.changes; }};
let calls = 0;
const start = callback => request("GET", "/demo", "", {owner, invoke() { ++calls; callback(); }});
const clean = ticket => {
  assert.equal(request.pending.size, 0);
  assert.equal(owner.off.length, 0);
  assert.equal(body(ticket), "");
  assert.equal(mime(ticket), "");
  assert.equal(status(ticket), 0);
};
const never = () => assert.fail("cancelled completion");
request.next = 2147483647;
const first = start(never);
assert.equal(first, 1);
request.next = 2147483647;
const second = start(never);
assert.equal(second, 2);
cancel(first);
cancel(second);
const skipped = start(never);
cancel(skipped);
cancel(skipped);
await tick();
assert.equal(pending.length, 0);
clean(skipped);
const old = start(never);
await tick();
const stale = pending.shift();
cancel(old);
assert.ok(stale.options.signal.aborted);
clean(old);
const raw = '{"names":["a","b"]}';
const reply = () => new Response(raw, {headers: {"Content-Type": "Application/JSON ; charset=utf-8"}});
// A delayed response for a cancelled request must not consume a reused ticket.
request.next = old - 1;
let record;
const current = start(() => {
  assert.equal(status(current), 200);
  assert.equal(mime(current), "application/json");
  assert.equal(body(current), raw);
  assert.equal(parses, 0);
  record = decode(body(current), ["names"]).value;
  assert.equal(parses, 1);
});
assert.equal(current, old);
await tick();
stale.resolve(reply());
await tick();
assert.equal(calls, 0);
assert.equal(request.pending.size, 1);
pending.shift().resolve(reply());
await tick();
clean(current);
clean(old);
assert.deepEqual(record, [["a","b"]]);
assert.equal(calls, 1);
assert.equal(owner.changes, 1);
const legacy = start(() => {
  assert.equal(count(legacy), 1);
  assert.equal(count(legacy), 1);
  assert.equal(parses, 2);
});
await tick();
pending.shift().resolve(reply());
await tick();
clean(legacy);
const disposed = start(never);
await tick();
owner.live = false;
owner.off[0]();
pending.shift().resolve(reply());
await tick();
clean(disposed);
assert.equal(start(never), 0);
assert.equal(calls, 2);
assert.equal(owner.changes, 2);
console.log("One parse, lazy rows, ticket cleanup, skipped, repeated and late cancellation OK");

const malformed = '{"names":';
const other = request("GET", "/demo", "", () => {
  assert.equal(status(other), 422);
  assert.equal(body(other), malformed);
  assert.equal(mime(other), "application/json");
  assert.equal(count(other), -1);
  assert.equal(parses, 2);
});
await tick();
pending.shift().resolve(new Response(malformed, {status: 422, headers: {"Content-Type": "application/json"}}));
await tick();
clean(other);
console.log("Error status, media type and raw error body scoped to the callback OK");

// No request is enqueued without a single same-origin CSRF token. A late
// transport completion cannot reach a cancelled writer, even if fetch resolves.
const env = {baseURI: "https://local.invalid/editor", cookie: ""};
const [write, stop, queue, envelope] = Function("fetch", "document", "location",
    ["nxHttpRequest", "nxHttpWrite", "nxHttpCancel", "nxJsonEnvelopeRules", "nxJsonEnvelope"].map(
        name => readFileSync(join(process.argv[2], name + ".mjs"), "utf8")).join("\n") +
    "\nreturn [nxHttpWrite,nxHttpCancel,nxHttpRequest,nxJsonEnvelope];")(
        fetch, env, new URL(env.baseURI));
const shape = ["entry", ["name", "labels"]];
const draft = ['<a>"\n', ["日本語", "𠮷"]];
const payload = envelope(draft, shape);
draft[1].push("later");
assert.deepEqual(JSON.parse(payload), {entry:{name:draft[0], labels:["日本語","𠮷"]}});
for (const cookie of ["", "XSRF-TOKEN=", "XSRF-TOKEN=x; XSRF-TOKEN=y", "XSRF-TOKEN=a\nb"]) {
  env.cookie = cookie;
  assert.equal(write("POST", "/entry", payload, never), 0);
}
env.cookie = "other=x; XSRF-TOKEN=abc=def";
assert.equal(write("GET", "/entry", "", never), 0);
assert.equal(write("POST", "//other.invalid/entry", payload, never), 0);
assert.equal(write("POST", "https://a@local.invalid/entry", payload, never), 0);
const immediate = write("POST", "/entry", payload, never);
stop(immediate);
await tick();
assert.equal(pending.length, 0);
for (const value of [payload, "{}", ""]) {
  const id = write("POST", "/entry", value, never);
  assert.ok(id > 0);
  await tick();
  const {options, resolve} = pending.shift();
  assert.equal(options.method, "POST");
  assert.equal(options.credentials, "same-origin");
  assert.equal(options.redirect, "error");
  assert.equal(options.headers["x-xsrf-token"], "abc=def");
  assert.equal(options.headers["Content-Type"], value ? "application/json" : undefined);
  assert.equal(options.body, value || undefined);
  stop(id);
  stop(id);
  assert.equal(options.signal.aborted, true);
  resolve(new Response(payload, {status:201}));
  await tick();
  assert.equal(queue.pending.size, 0);
}
console.log("Envelope snapshot, XSRF scope, absent body, aborted POST and late completion OK");

const segment = Function(readFileSync(join(process.argv[2], "nxHttpSegment.mjs"), "utf8") +
    "\nreturn nxHttpSegment;")();
assert.equal(segment("\ud800"), "");
assert.equal(segment("日 /+%2F"), "%E6%97%A5%20%2F%2B%252F");
const partial = envelope(["", "ignored"], shape, ["value", "omit"]);
assert.equal(partial, '{"entry":{"name":""}}');
assert.equal(envelope(["a", "b"], shape, ["invalid", "null"]), "");
for (const [method, data] of [["PUT", partial], ["DELETE", ""]]) {
  assert.equal(write(method, "//other.invalid/a", data, never), 0);
  const skipped = write(method, "/a", data, never);
  stop(skipped);
  await tick();
  assert.equal(pending.length, 0);
  const ticket = write(method, "/a", data, never);
  await tick();
  const {options, resolve} = pending.shift();
  assert.equal(options.body, data || undefined);
  assert.equal(options.headers["Content-Type"], data ? "application/json" : undefined);
  stop(ticket);
  stop(ticket);
  assert.ok(options.signal.aborted);
  resolve(new Response(data || null, {status: data ? 200 : 204}));
  await tick();
  assert.equal(queue.pending.size, 0);
}
console.log("PUT/DELETE before send, cross-origin refusal, double cancel and late completion OK");

// Extended writes have the same cancellation and CSRF behavior. Optional
// fields must not override the transport or each other, even in mixed case.
for (const [name, value, second = "", other = ""] of [
  ["X-Test", "a", "x-test", "b"], ["Cookie", "abc"], ["x-Xsrf-token", "other"],
  ["content-type", "text/plain"], ["Host", "elsewhere"], ["Sec-Fetch-Site", "other"],
  ["X-Test", "a\nb"], ["X-Test", ""], ["", "unexpected"], ["X:Test", "x"]
]) {
  assert.equal(write("PUT", "/entry", payload, name, value, second, other, never), 0);
}
assert.equal(write("PUT", "//other.invalid", payload, "X-Test", "yes", "", "", never), 0);
const extended = write("PUT", "/entry", payload, "X-Test", "yes", "X-Number", "2", never);
await tick();
assert.equal(pending.length, 1);
const exchange = pending.shift();
assert.equal(exchange.options.headers["x-test"], "yes");
assert.equal(exchange.options.headers["x-number"], "2");
assert.equal(exchange.options.headers["x-xsrf-token"], "abc=def");
stop(extended);
exchange.resolve(new Response("late"));
await tick();
assert.equal(queue.pending.size, 0);

const memory = new Map();
const tab = {
  getItem: k => memory.get(k) ?? null,
  setItem: (k,v) => memory.set(k,v),
  removeItem: k => memory.delete(k)
};
let clock = 100;
const bindings = ["nxSessionWrite", "nxSessionRead", "nxSessionRemove", "nxRandomUuid"];
const [save, load, remove, uuid] = Function("sessionStorage", "Date",
    bindings.map(name => readFileSync(join(process.argv[2], name + ".mjs"), "utf8")).join("\n") +
    "\nreturn [" + bindings.join(",") + "];")(tab, {now:()=>clock});
assert.notEqual(uuid(), uuid());
assert.equal(save("draft","日本語",0n), false);
assert.equal(save("draft","日本語",10n), true);
clock = 109;
assert.equal(load("draft"), "日本語");
clock = 110;
assert.equal(load("draft"), "");
assert.equal(memory.size, 0);
assert.equal(save("draft","test",10n), true);
remove("draft");
assert.equal(load("draft"), "");
tab.setItem = () => { throw new Error("quota"); };
assert.equal(save("draft","test",1n), false);
console.log("Extra write headers, UUID, tab-local expiry, removal and quota OK");
