const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
class Element {
  constructor() {
    this.children = [];
    this.value = "";
    this.dataset = {};
    this.classList = {toggle() {}};
  }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  get childElementCount() { return this.children.length; }
  focus() {}
}
const elements = new Map();
const element = id => {
  if (!elements.has(id)) elements.set(id, new Element());
  return elements.get(id);
};
const tabs = ["presets", "frequent", "history", "sessions"].map(name => {
  const el = new Element();
  el.dataset.tab = name;
  return el;
});
class Terminal {
  constructor() { this.cols = 80; this.rows = 24; this.text = ""; }
  loadAddon() {}
  open() {}
  onData(fn) { this.data = fn; }
  onBinary() {}
  dispose() {}
  focus() {}
  write(data, cb) {
    this.text += typeof data === "string" ? data : new TextDecoder().decode(data);
    cb?.();
  }
}
let sessions = [{id: "existing", mine: true, owner: "admin", pid: 123, created: 1000},
                {id: "other", mine: false, owner: "other", pid: 124, created: 1001}];
const calls = [], events = {}, timers = [];
let failOpen = false, pausePoll = false, finishPoll, expired = false, confirmStop = false;
async function fetchMock(url, options) {
  assert.equal(url, "/rpc.php");
  const body = JSON.parse(options.body);
  calls.push(body);
  if (expired) return {ok: false, status: 401, json: async () => ({})};
  let response;
  if (body.method === "getNonce") response = {nonce: "test-nonce"};
  else {
    assert.equal(body.params.nonce, "test-nonce");
    const {op, id, presetOffset} = body.params;
    if (op === "listSessions") response = {sessions: [...sessions]};
    else if (op === "list") response = presetOffset
      ? {presets: [{id: 2, name: "B", command: "pwd"}], nextPresetOffset: null}
      : {presets: [{id: 1, name: "A", command: "ls"}], frequent: [], history: [], nextPresetOffset: 100};
    else if (op === "attach") response = {id, pid: 123};
    else if (op === "poll") {
      assert.equal(body.options.updatelastaccess, false);
      if (pausePoll) await new Promise(resolve => { finishPoll = resolve; });
      response = {data: btoa(id), pos: id.length, end: id.length};
    } else if (op === "open") {
      if (failOpen) return {ok: true, json: async () => ({error: {message: "Open failed"}})};
      sessions.push({id: "new", owner: "admin", pid: 456, created: 2000, mine: true});
      response = {id: "new", pid: 456};
    } else if (op === "terminate") {
      sessions = sessions.filter(s => s.id !== id);
      response = {};
    } else if (op === "resize" || op === "input") response = {};
    else throw new Error("Unexpected operation " + op);
  }
  return {ok: true, json: async () => ({response})};
}
const context = vm.createContext({
  document: {getElementById: element, createElement: () => new Element(),
    querySelectorAll: () => tabs, hidden: false},
  window: {addEventListener(type, fn) { events[type] = fn; }},
  Terminal, FitAddon: {FitAddon: class {fit() {}}},
  ResizeObserver: class {observe() {}}, fetch: fetchMock,
  TextEncoder, Uint8Array, AbortController, atob, btoa,
  setTimeout(fn) { if (fn.name === "poll") timers.push(fn); }, clearTimeout() {},
  confirm: () => confirmStop, Date, console
});
vm.runInContext(fs.readFileSync("web/app.js", "utf8"), context);
const run = code => vm.runInContext(code, context);
const settle = () => new Promise(resolve => setImmediate(resolve));
const count = op => calls.filter(c => c.params?.op === op).length;
(async () => {
  await settle();
  assert.equal(run("tab"), "sessions");
  assert.equal(run("lists.sessions.length"), 2);
  assert.equal(element("items").children[1].children[0].disabled, true);
  assert.equal(run("lists.presets.length"), 2);
  await run("refreshLists()");
  assert.equal(run("lists.sessions.length"), 2);
  await run('switchSession("existing")');
  await run("poll()");
  assert.equal(run("current.ready"), true);
  assert.equal(run("current.term.text"), "existing");
  run('current.term.data("pwd\\r")');
  await settle();
  assert.equal(count("input"), 1);
  pausePoll = true;
  const pending = run("poll()");
  await settle();
  failOpen = true;
  await run("switchSession()");
  assert.equal(run("current.id"), "existing");
  failOpen = false;
  await run("switchSession()");
  const before = timers.length;
  finishPoll();
  await pending;
  assert.equal(timers.length, before + 1);
  assert.equal(run("current.term.text"), "", "stale terminal output must be discarded");
  pausePoll = false;
  await element("detach").onclick();
  assert.equal(run("current"), null);
  assert.equal(count("terminate"), 0);
  await run('switchSession("existing")');
  await element("stop").onclick();
  assert.equal(count("terminate"), 0);
  confirmStop = true;
  await element("stop").onclick();
  assert.equal(count("terminate"), 1);
  assert.equal(sessions.find(s => s.id === "existing"), undefined);
  await run('switchSession("new")');
  events.pagehide();
  assert.equal(count("terminate"), 1);
  assert.equal(run("current"), null);
  await run("initialize()");
  await run('switchSession("new")');
  expired = true;
  await run("poll()");
  assert.equal(run("nonce"), null);
  assert.equal(run("current"), null);
  assert.equal(run("lists.presets.length"), 0);
  assert.equal(count("terminate"), 1);
  console.log("UI tests passed: reconnect, switching, stale replies, detach, explicit stop, page exit and expired login");
})().catch(error => { console.error(error); process.exitCode = 1; });
