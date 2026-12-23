"use strict";
const $ = id => document.getElementById(id);
const lists = {presets: [], frequent: [], history: [], sessions: []};
let nonce = null, tab = "sessions", current = null, switching = false;
let inputQueue = Promise.resolve(), pendingBytes = 0, resizeTimer, nextRefresh = 0;
let listGeneration = 0, sessionsGeneration = 0;
const encoder = new TextEncoder();

function statusMessage(text, error = false) {
  $("status").textContent = text;
  $("status").classList.toggle("error", error);
}
function controls() {
  $("restart").disabled = !nonce || switching;
  $("detach").disabled = $("stop").disabled = !current || switching;
  $("send").disabled = !current?.ready || switching;
  $("save").disabled = !nonce;
}
function resetScreen() {
  const old = current;
  current = null;
  old?.term.dispose();
  $("terminal").replaceChildren();
  $("current").textContent = "No session selected";
  $("command").value = "";
  controls();
}
function lockPage(message) {
  nonce = null;
  sessionsGeneration++;
  listGeneration++;
  resetScreen();
  for (const key in lists) lists[key] = [];
  $("session-count").textContent = "";
  $("suggestions").replaceChildren();
  $("filter").value = "";
  render();
  statusMessage(message, true);
}
async function callRpc(method, params, updateAccess = false) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 20000);
  try {
    const res = await fetch("/rpc.php", {
      method: "POST", credentials: "same-origin", mode: "same-origin", cache: "no-store",
      signal: controller.signal, headers: {"Content-Type": "application/json"},
      body: JSON.stringify({service: "BrowserTerminal", method, params,
        options: {updatelastaccess: updateAccess}})
    });
    const body = await res.json().catch(() => ({}));
    const detail = String(body.error?.message || "");
    if ([401, 403].includes(res.status) || [401, 403].includes(body.error?.http_status_code)
        || /session (expired|not authenticated)|invalid request token/i.test(detail)) {
      const message = "Sign in to OMV and reload this page. Your shells keep running.";
      lockPage(message);
      throw new Error(message);
    }
    if (!res.ok || body.error || body.response == null) {
      throw new Error(detail || "OMV is unavailable. Check the connection and reload.");
    }
    return body.response;
  } finally { clearTimeout(timer); }
}
async function rpc(op, fields = {}) {
  const credential = nonce;
  if (!credential) throw new Error("Sign in to OMV and reload.");
  const active = !["poll", "list", "listSessions"].includes(op);
  const result = await callRpc("request", {op, ...fields, nonce: credential}, active);
  if (credential !== nonce) throw new Error("Sign in to OMV and reload.");
  return result;
}

function send(bytes, session) {
  if (current !== session || !session?.ready || switching || !bytes.length) return;
  if (pendingBytes + bytes.length > 131072) {
    statusMessage("Input too large. Paste a smaller selection.", true);
    return;
  }
  pendingBytes += bytes.length;
  inputQueue = inputQueue.then(async () => {
    for (let i = 0; i < bytes.length; i += 8192) {
      if (session !== current || session.failed) break;
      const data = btoa(String.fromCharCode(...bytes.subarray(i, i + 8192)));
      await rpc("input", {id: session.id, data});
      session.fastUntil = Date.now() + 1500;
    }
  }).catch(e => {
    // Never retry input. An interrupted reply does not tell us whether it ran.
    session.failed = true;
    if (current === session) {
      session.ready = false;
      controls();
      statusMessage("Input delivery uncertain. Detach and check the session before retyping. " + e.message, true);
    }
  }).finally(() => { pendingBytes -= bytes.length; });
}

async function refreshLists() {
  const generation = ++listGeneration;
  const first = await rpc("list");
  let offset = first.nextPresetOffset;
  while (Number.isInteger(offset)) {
    const page = await rpc("list", {presetOffset: offset});
    first.presets.push(...page.presets);
    if (page.nextPresetOffset !== null && page.nextPresetOffset <= offset) {
      throw new Error("Invalid preset page.");
    }
    offset = page.nextPresetOffset;
  }
  if (generation !== listGeneration) return;
  for (const key of ["presets", "frequent", "history"]) lists[key] = first[key];
  const options = $("suggestions");
  options.replaceChildren();
  const unique = new Set([...lists.frequent, ...lists.history].map(x => x.command));
  for (const command of unique) {
    const opt = document.createElement("option");
    opt.value = command;
    options.append(opt);
  }
  if (tab !== "sessions") render();
}
async function refreshSessions() {
  const generation = ++sessionsGeneration;
  const result = await rpc("listSessions");
  if (generation !== sessionsGeneration) return;
  lists.sessions = result.sessions;
  $("session-count").textContent = "(" + lists.sessions.length + ")";
  if (tab === "sessions") render();
}

function render() {
  const filter = $("filter").value.toLowerCase();
  const root = $("items");
  const sessions = tab === "sessions";
  root.replaceChildren();
  $("clear").hidden = tab !== "history";
  $("panel-hint").textContent = sessions
    ? "Select your session to reconnect. Sessions have no idle timeout. Only their owners can control them."
    : "Choose a command to review it before sending. Avoid storing secrets.";
  for (const item of lists[tab]) {
    const label = sessions ? item.owner + " PID " + item.pid : (item.name || "") + " " + item.command;
    if (!label.toLowerCase().includes(filter)) continue;
    const row = document.createElement("div");
    row.className = "item";
    const pick = document.createElement("button");
    pick.className = "pick";
    const title = document.createElement("strong");
    const meta = document.createElement("small");
    if (sessions) {
      const here = item.id === current?.id;
      title.textContent = item.owner + " · PID " + item.pid;
      pick.classList.toggle("current", here);
      pick.disabled = !item.mine;
      meta.textContent = (here ? "Current" : item.mine ? "Resume" : "Owner only")
        + " · " + new Date(item.created * 1000).toLocaleString();
      pick.append(title, meta);
      pick.onclick = () => switchSession(item.id);
    } else {
      if (item.name) {
        title.textContent = item.name;
        pick.append(title);
      }
      const code = document.createElement("code");
      code.textContent = item.command;
      pick.append(code);
      if (item.count) meta.textContent = item.count + " uses";
      if (item.created) meta.textContent = new Date(item.created * 1000).toLocaleString();
      if (meta.textContent) pick.append(meta);
      pick.onclick = () => { $("command").value = item.command; $("command").focus(); };
    }
    row.append(pick);
    if (tab === "presets") {
      const del = document.createElement("button");
      del.textContent = "×";
      del.title = "Delete preset";
      del.onclick = async () => {
        if (!confirm("Delete this preset?")) return;
        try { await rpc("presetDelete", {id: item.id}); await refreshLists(); }
        catch (e) { statusMessage(e.message, true); }
      };
      row.append(del);
    }
    root.append(row);
  }
  if (!root.childElementCount) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent = sessions ? (filter ? "No matching sessions." : "No open sessions.")
      : "No matching commands.";
    root.append(empty);
  }
}
function showTab(name) {
  if (tab !== name) $("filter").value = "";
  tab = name;
  $("filter").placeholder = tab === "sessions" ? "Filter sessions" : "Filter commands";
  document.querySelectorAll("[data-tab]").forEach(b => b.classList.toggle("active", b.dataset.tab === name));
  render();
}
document.querySelectorAll("[data-tab]").forEach(button => {
  button.onclick = () => {
    showTab(button.dataset.tab);
    if (nonce) (tab === "sessions" ? refreshSessions() : refreshLists()).catch(e => statusMessage(e.message, true));
  };
});
$("filter").oninput = render;
$("command-form").onsubmit = e => {
  e.preventDefault();
  const command = $("command").value;
  if (!current?.ready || switching || !command.trim()) return;
  if (/[\x00-\x1f\x7f]/.test(command)) { statusMessage("Use a single line without control characters.", true); return; }
  send(encoder.encode(command + "\r"), current);
  $("command").value = "";
  current.term.focus();
};
$("save").onclick = async () => {
  const command = $("command").value;
  if (!command.trim()) { statusMessage("Enter a command first.", true); return; }
  const name = prompt("Preset name (an existing name will be updated)");
  if (!name) return;
  try { await rpc("presetSave", {name, command}); await refreshLists(); statusMessage("Preset saved"); }
  catch (e) { statusMessage(e.message, true); }
};
$("clear").onclick = async () => {
  if (!confirm("Clear the stored command history for this account?")) return;
  try { await rpc("historyClear"); await refreshLists(); }
  catch (e) { statusMessage(e.message, true); }
};

async function changeSession(action, id = null) {
  if (switching || !nonce) return;
  if (id && id === current?.id) { current.term.focus(); return; }
  const previous = current;
  if (action === "terminate" && (!previous ||
      !confirm("End PID " + previous.pid + " and stop its jobs, including active transfers? Use Detach to keep them running."))) return;
  switching = true;
  controls();
  try {
    await inputQueue;
    if (!nonce) return;
    if (action === "terminate" || action === "detach") {
      if (action === "terminate") await rpc("terminate", {id: previous.id});
      resetScreen();
      showTab("sessions");
      statusMessage(action === "detach" ? "Detached. Jobs keep running." : "Session ended.");
    } else {
      statusMessage("Connecting…");
      const r = id ? await rpc("attach", {id}) : await rpc("open", {cols: 100, rows: 30});
      resetScreen();
      const term = new Terminal({cursorBlink: true, scrollback: 5000, fontSize: 14,
        fontFamily: "ui-monospace, SFMono-Regular, Consolas, monospace",
        theme: {background: "#111820", foreground: "#e5edf5"}});
      const fit = new FitAddon.FitAddon();
      const s = current = {id: r.id, pid: r.pid, term, fit, pos: 0, ready: false, fastUntil: 0};
      term.loadAddon(fit);
      term.open($("terminal"));
      fit.fit();
      term.onData(text => send(encoder.encode(text), s));
      term.onBinary(text => send(Uint8Array.from(text, c => c.charCodeAt(0)), s));
      $("current").textContent = "PID " + s.pid + " · root";
      statusMessage("Restoring terminal…");
      await rpc("resize", {id: s.id, cols: term.cols, rows: term.rows});
      term.focus();
    }
    await refreshSessions();
  } catch (e) { statusMessage(e.message, true); }
  finally { switching = false; controls(); }
}
function switchSession(id = null) { return changeSession("connect", id); }
$("restart").onclick = () => switchSession();
$("detach").onclick = () => changeSession("detach");
$("stop").onclick = () => changeSession("terminate");

async function poll() {
  const s = current;
  let delay = 400;
  try {
    if (s && nonce && !switching) {
      const r = await rpc("poll", {id: s.id, pos: s.pos});
      if (current !== s) return;
      if (r.dropped) s.term.write("\r\n[Showing the most recent 1 MiB of output]\r\n");
      if (r.data) {
        const bytes = Uint8Array.from(atob(r.data), c => c.charCodeAt(0));
        s.term.write(bytes);
      }
      s.pos = r.pos;
      // Ignore historical terminal replies during the initial replay.
      if (s.replayEnd === undefined) s.replayEnd = r.end;
      if (!s.ready && !s.failed && s.pos >= s.replayEnd) {
        s.term.write("", () => {
          if (current !== s || s.failed) return;
          s.ready = true;
          controls();
          statusMessage("Connected · no idle timeout");
        });
      } else if (s.retrying && !s.failed) {
        statusMessage("Reconnected");
      }
      s.retrying = false;
      delay = r.pos < r.end ? 5 : Date.now() < s.fastUntil ? 100 : r.data ? 250 : 550;
    }
    if (nonce && Date.now() >= nextRefresh) {
      nextRefresh = Date.now() + 5000;
      if (tab === "sessions") await refreshSessions();
      else if (tab !== "presets") await refreshLists();
    }
  } catch (e) {
    delay = 2500;
    if (nonce && s === current) {
      if (s) s.retrying = true;
      statusMessage(e.message, true);
      if (s) {
        try {
          await refreshSessions();
          if (nonce && s === current && !lists.sessions.some(item => item.id === s.id)) {
            resetScreen();
            showTab("sessions");
            statusMessage("Shell ended.");
          }
        } catch (_) { /* A temporary outage must never terminate a shell. */ }
      }
    }
  } finally {
    if (nonce) setTimeout(poll, document.hidden ? Math.max(delay, 2000) : delay);
  }
}
new ResizeObserver(() => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    const s = current;
    if (!s || switching) return;
    s.fit.fit();
    rpc("resize", {id: s.id, cols: s.term.cols, rows: s.term.rows})
      .catch(e => { if (s === current) statusMessage(e.message, true); });
  }, 150);
}).observe($("terminal"));
window.addEventListener("pagehide", () => lockPage("Reload to reconnect."));
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });

async function initialize() {
  controls();
  try {
    nonce = (await callRpc("getNonce", {})).nonce;
    await refreshSessions();
    showTab("sessions");
    statusMessage("Select a session or start a new one");
    nextRefresh = Date.now() + 5000;
    controls();
    await refreshLists();
  } catch (e) { statusMessage(e.message, true); }
  finally { if (nonce) poll(); }
}
initialize();
