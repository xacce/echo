// echo studio: the runners of this machine, or of another machine's Studio through this one (the header's switcher,
// studios_view.js); a project's overview, tasks, task graph, backlog, tests and problems. Read only, except start /
// stop / forget a runner and adding / removing a remote Studio.
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const url = new URLSearchParams(location.search);

const firstStudio = studioFromUrl(url.get("studio"), localStorage.getItem("studio"));  // null: this machine's

const S = {
  studio: firstStudio, remotes: [], remotesStale: false, adding: null, note: "", listText: "",
  runners: [], selected: url.get("root") || localStorage.getItem(runnerKey(firstStudio)), tab: url.get("tab") || "pipeline",
  task: Number(url.get("task")) || null, busy: false, output: "", gen: 0, shell: -1, begun: new Set(), errors: {},
  detail: null, data: null, dataKey: "", running: new Map(), log: null, scale: null, tests: null, testSort: null,
  pipeline: null,
  f: {text: "", statuses: new Set(), type: "", label: "", area: "", ready: false},
};

const COLORS = {passed: "#22c55e", failed: "#ef4444", "too-slow": "#f59e0b", skipped: "#a8a29e", missing: "#a855f7",
                stale: "#eab308", never: "#78716c", draft: "#a8a29e", open: "#3b82f6", work: "#f59e0b", repeat: "#a855f7", blocked: "#ef4444",
                done: "#22c55e", dropped: "#57534e", closed: "#14b8a6"};
function color(status) {
  if (COLORS[status]) return COLORS[status];
  let h = 0;
  for (const c of String(status)) h = (h * 31 + c.charCodeAt(0)) % 360;
  return `hsl(${h} 55% 52%)`;
}
const pill = (s) => `<span class="status" style="--c:${color(s)}"><i></i>${esc(s)}</span>`;
// a task of a suspended chain: the runner starts nothing of it (t.suspended: roots of those chains)
const held = (t) => (t.suspended || []).length > 0;
// priority: the more, the likelier the runner takes the task among the ready ones (0, the default, is not shown)
const prioTag = (t) => t.priority ? `<span class="tag prio" title="priority ${t.priority}: the runner takes it ${t.priority > 0 ? "more" : "less"} often among the ready tasks">p${t.priority}</span>` : "";
// a chain suspended for a sync (`run tasks chain ID sync`): t.sync maps its root to the sync task pulling dev into it
const syncOf = (t, r) => (t.sync || {})[String(r)];
const heldTag = (t) => held(t) ? `<span class="tag held" title="chain ${t.suspended.map((r) => "#" + r + (syncOf(t, r) ? " (for sync #" + syncOf(t, r) + ")" : "")).join(", ")} is suspended: the runner starts nothing of it">${t.suspended.some((r) => syncOf(t, r)) ? "suspended for sync" : "suspended"}</span>` : "";
const waitTag = (t) => t.exclusive && t.exclusive.waits ? `<span class="tag held" title="${esc(t.exclusive.waits.text)}: the runner starts it when the key is free">waits for ${esc(t.exclusive.waits.key)}</span>` : "";

function ago(iso) {
  if (!iso) return "never";
  return dur(Math.max(0, (Date.now() - Date.parse(iso)) / 1000)) + " ago";
}
function dur(sec) {
  if (sec < 60) return Math.round(sec) + "s";
  if (sec < 3600) return Math.round(sec / 60) + "m";
  if (sec < 86400) { const m = Math.round(sec / 60); return Math.floor(m / 60) + "h" + String(m % 60).padStart(2, "0") + "m"; }
  return Math.round(sec / 86400) + "d";
}
const runnerState = (r) => r.missing ? ["gone", "folder gone"] : r.alive ? ["on", "running"] : ["", "not running"];

// This Studio's own API (its remotes); `api`: the API of the Studio shown, a remote one's through the proxy
async function here(path, body, signal) {
  const r = await fetch(path, body ? {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)} : {signal});
  return r.json();
}
const api = (path, body, signal) => here(apiPath(path, S.studio), body, signal);
const q = (path, signal) => api(path + (path.includes("?") ? "&" : "?") + "root=" + encodeURIComponent(S.selected), undefined, signal);
const NO_ANSWER = "Studio does not answer";  // this one: a remote's answers come through it

// The reads in flight, one of a kind at most: asked again meanwhile, a kind asks nothing, its answer is on the way (a
// slow machine is never asked twice at once). `drop` where its answer would no longer be true of what is shown:
// another runner, Studio or task picked, a change made. The next read of the kind is asked at once, the one dropped
// never lands, and its connection is freed (a browser keeps six to a host, and a remote's read may take 90 s).
const READING = new Map();
// undefined: dropped, or one of the kind is in flight. A failure is an answer ({error}).
async function readOne(kind, ask) {
  if (READING.has(kind)) return undefined;
  const mine = new AbortController();
  READING.set(kind, mine);
  S.begun.add(kind);
  let d;
  try { d = await ask(mine.signal); } catch { d = {error: NO_ANSWER}; }
  if (READING.get(kind) !== mine) return undefined;
  READING.delete(kind);
  pause(kind);
  return d;
}
function drop(...kinds) {
  for (const k of kinds) {
    const r = READING.get(k);
    READING.delete(k);
    if (r) r.abort();
  }
}
// Polling, by kind: a turn every `ms`, and the whole of it again from the end of every read of the kind, whoever asked
// it (a turn, the page's first read, a click) and however it ended: a slow machine always gets its pause.
const POLLS = new Map();
function every(ms, kind, load) {
  POLLS.set(kind, {ms, load, timer: null});
  pause(kind);
}
function pause(kind) {
  const p = POLLS.get(kind);
  if (!p) return;  // read on demand only
  clearTimeout(p.timer);
  p.timer = setTimeout(() => { pause(kind); p.load(); }, p.ms);
}
// why an answer is no read: its error, or the error of its one part that matters (`inner`: the runner's command
// failed, e.g. tasks timed out); "" for a read
function failure(d, inner) {
  if (!d || typeof d !== "object") return NO_ANSWER;
  if (d.error) return String(d.error);
  const part = inner && d[inner];
  return part && !Array.isArray(part) && part.error ? `${inner}: ${part.error}` : "";
}
// an error of the Studio shown, with its name (the proxy's "<name> does not answer: ..." has it already)
const said = (error) => {
  const name = studioName(S.remotes, S.studio);
  return !S.studio || String(error).startsWith(name) ? String(error) : `${name}: ${error}`;
};

// The reads that failed (S.errors, by kind), kept apart from the last data read, which stays shown, marked; each is
// cleared by its next read or when the page moves on (another runner, tab, task)
const READS = {details: "runner", tasks: "tasks", action: "action", status: "pipeline", tests: "tests", log: "task log"};
const named = (e) => (e === NO_ANSWER ? e : said(e));
// the failing reads of what the page shows now, one line per error with the reads it broke
function failing(kinds) {
  const by = new Map();
  for (const k of kinds) if (S.errors[k]) by.set(named(S.errors[k]), [...(by.get(named(S.errors[k])) || []), READS[k]]);
  return [...by].map(([e, ks]) => `${e} (${ks.join(", ")})`);
}
const shownReads = () => (S.selected ? ["details", "tasks", "action", S.tab === "pipeline" && "status",
                                        S.tab === "tests" && "tests", S.task && "log"].filter(Boolean) : []);
function setError(kind, error) {
  if ((S.errors[kind] || "") === error) return false;
  S.errors[kind] = error;
  renderSummary();
  return true;
}

// the header's line: the runners of the Studio shown (or why they are not read), then every read of what it shows
// that failed
function renderSummary() {
  $("summary").textContent = [S.listText, ...failing(shownReads())].filter(Boolean).join(" · ");
}

function saveUrl() {
  const u = new URLSearchParams();
  u.set("studio", studioParam(S.studio));
  if (S.selected) u.set("root", S.selected);
  if (S.selected && S.tab !== "pipeline") u.set("tab", S.tab);
  if (S.task) u.set("task", S.task);
  history.replaceState(null, "", "?" + u);
}

// --- runners ---

// the runners of the Studio shown; the first list that has the runner picked (later than the page when its Studio
// did not answer at first) draws and reads it
async function loadList() {
  if (document.hidden && S.runners.length) return;
  const list = await readOne("runners", (signal) => api("/api/runners", undefined, signal));
  if (list === undefined) return;
  if (!Array.isArray(list)) {
    S.listText = named(failure(list) || NO_ANSWER);
    renderSummary();
    if (!S.runners.length) $("list").innerHTML = `<div class="empty dim">${esc(S.listText)}</div>`;
    return;
  }
  S.runners = list;
  const where = S.studio ? `on ${esc(studioName(S.remotes, S.studio))}` : "on this machine";
  S.listText = `${S.runners.filter((r) => r.alive).length} running · ${S.runners.length} known`;
  renderSummary();
  $("list").innerHTML = S.runners.length ? S.runners.map((r) => {
    const [cls, word] = runnerState(r);
    const extra = r.alive ? `${r.busy ?? 0}/${r.threads ?? "?"} busy` : `seen ${ago(r.last_beat)}`;
    return `<div class="runner ${r.root === S.selected ? "sel" : ""}" data-root="${esc(r.root)}">
      <span class="dot ${cls}"></span><span class="name">${esc(r.name || r.root)}</span>
      <span class="sub dim">${esc(word)} · ${esc(extra)}</span><span class="sub dim mono">${esc(r.root)}</span></div>`;
  }).join("") : `<div class="empty dim">No runner has started ${where} yet.<br>Start one in a project:
      <span class="mono">python _echo/echo.py run runner start</span></div>`;
  for (const el of document.querySelectorAll(".runner")) el.onclick = () => select(el.dataset.root);
  if (S.selected && !S.runners.some((r) => r.root === S.selected)) return select(null);
  if (S.selected && S.shell !== S.gen) return openRunner();
  renderHead();
}

// the runner shown, everything read of the one before dropped (S.gen: every reset is a new one, the same runner's too)
function reset(root) {
  drop("details", "tasks", "status", "tests", "log");
  Object.assign(S, {selected: root, gen: S.gen + 1, begun: new Set(), output: "", busy: false, errors: {}, detail: null, data: null, dataKey: "", task: null, log: null,
                    scale: null, tests: null, testSort: null, pipeline: null, running: new Map()});
  S.f = {text: "", statuses: new Set(), type: "", label: "", area: "", ready: false};
}

function select(root) {
  if (root === S.selected && S.shell === S.gen) return;
  reset(root);
  root ? localStorage.setItem(runnerKey(S.studio), root) : localStorage.removeItem(runnerKey(S.studio));
  closeTask();
  for (const el of document.querySelectorAll(".runner")) el.classList.toggle("sel", el.dataset.root === root);
  renderSummary();
  openRunner();
}

// the runner picked drawn, once its Studio's list has it
function openRunner() {
  renderShell();
  if (S.shell !== S.gen) return;
  openReads();
  if (S.task) renderTask();
}

// the first reads of the runner picked: at the pick, also before its Studio's list has it (a list without it drops
// them: select). Each kind once in a view (S.begun, a poll's turn counts), so the list, however late, asks nothing
// again and the polls keep their pause; only the pipeline, which has no poll, is asked again when it was not read
function openReads() {
  for (const [kind, load] of [["details", loadDetail], ["tasks", loadTasks], ["tests", loadTests]]) if (!S.begun.has(kind)) load();
  if (S.tab === "pipeline" && !S.pipeline) loadPipeline();
}

// start / stop / forget the runner shown; the answer belongs to the Studio and runner it was asked of: dropped when
// another one is shown meanwhile (reset clears busy)
async function act(action) {
  if (action === "forget" && !confirm("Forget this runner? It comes back when it starts again.")) return;
  const at = S.gen;
  S.busy = true; renderHead();
  let r;
  try { r = await api("/api/runners/" + action, {root: S.selected}); } catch { r = {error: NO_ANSWER}; }
  if (S.gen !== at) return;
  drop("runners", "details");  // asked before it was done
  S.busy = false;
  S.output = r.output || (r.error ? named(r.error) : "");
  setError("action", failure(r));
  if (action === "forget" && r.ok) { select(null); return loadList(); }  // a failed forget keeps it, with the error
  setTimeout(() => { loadList(); loadDetail(); }, 1500);
  renderHead();
}

// --- the project ---

function renderShell() {
  const r = S.runners.find((x) => x.root === S.selected);
  saveUrl();
  S.shell = r ? S.gen : -1;
  if (!r) { $("detail").innerHTML = `<div class="empty dim">${S.selected ? "Waiting for its Studio's list of runners…" : "Pick a runner."}</div>`; return; }
  $("detail").innerHTML = `<section class="part" id="head"></section>
    <nav class="tabs">${["pipeline", "overview", "tasks", "graph", "backlog", "tests", "problems"].map((t) =>
      `<button data-tab="${t}" class="${S.tab === t ? "on" : ""}">${t[0].toUpperCase() + t.slice(1)}<span class="dim" data-count="${t}"></span></button>`).join("")}</nav>
    <div id="body"></div>`;
  for (const b of document.querySelectorAll(".tabs button")) b.onclick = () => setTab(b.dataset.tab);
  renderHead();
  renderBody(true);
}

function renderCounts() {
  const open = backlog().filter((t) => !GONE.includes(t.status)).length;
  const el = document.querySelector("[data-count=backlog]");
  if (el) el.textContent = open ? ` ${open}` : "";
  const n = problemList().length, p = document.querySelector("[data-count=problems]");
  if (p) { p.textContent = n ? ` ${n}` : ""; p.classList.toggle("bad", n > 0); }
}

function setTab(tab) {
  S.tab = tab;
  for (const b of document.querySelectorAll(".tabs button")) b.classList.toggle("on", b.dataset.tab === tab);
  saveUrl();
  renderSummary();  // the reads of the tab left no longer count
  renderBody(true);
  if (tab === "tests") loadTests();
  if (tab === "pipeline") { S.pipeline = null; loadPipeline(); }  // each visit is a load, never a poll
}

function renderHead() {
  const r = S.runners.find((x) => x.root === S.selected), el = $("head");
  if (!r || !el) return;
  const [cls, word] = runnerState(r);
  el.innerHTML = `<h2><span class="dot ${cls}"></span>${esc(r.name || r.root)}</h2>
    <div class="dim mono">${esc(r.root)}</div>
    <div class="dim">${esc(word)}${r.alive ? ` · pid ${esc(r.pid)}${r.started ? ` · started ${esc(ago(r.started))}` : ""}` : ` · last seen ${esc(ago(r.last_beat))}`}
      · echo ${esc(r.version || "?")} · known since ${esc(ago(r.first_seen))}</div>
    <div class="actions">
      <button class="primary" ${S.busy || r.alive || r.missing ? "disabled" : ""} data-act="start">Start</button>
      <button ${S.busy || !r.alive ? "disabled" : ""} data-act="stop">Stop</button>
      <button ${S.busy ? "disabled" : ""} data-act="forget">Forget</button></div>
    <div class="out dim mono">${esc(S.output)}</div>`;
  for (const b of el.querySelectorAll("[data-act]")) b.onclick = () => act(b.dataset.act);
}

async function loadDetail() {
  if (!S.selected || document.hidden && S.detail) return;
  const d = await readOne("details", (signal) => q("/api/runners/details", signal));
  if (d === undefined) return;
  const failed = failure(d), changed = setError("details", failed), before = [...S.running.keys()].join();
  if (!failed) {
    S.detail = d;
    S.running = new Map(((d.status || {}).runs || []).map((x) => [x.task, x]));
  }
  if (S.tab === "overview" || S.tab === "problems") renderBody(false);
  else if (S.tab !== "pipeline" && (changed || S.data && before !== [...S.running.keys()].join())) renderBody(false);
  else renderCounts();
}

// the tasks of the runner shown; a failed read (also the runner's tasks command failing inside a good answer) never
// replaces the last tasks read
async function loadTasks() {
  if (!S.selected || document.hidden && S.data) return;
  const d = await readOne("tasks", (signal) => q("/api/tasks", signal));
  if (d === undefined) return;
  const failed = failure(d, "tasks"), key = failed ? S.dataKey : JSON.stringify(d);
  if (!setError("tasks", failed) && key === S.dataKey) return;
  if (!failed) { S.data = d; S.dataKey = key; }
  if (S.tab === "pipeline") renderCounts();  // the pipeline is not polled: never rewrite it under the reader
  else renderBody(S.tab !== "overview" && !$("filters"));
  if (S.task) renderTask();
}

const everyTask = () => (S.data && Array.isArray(S.data.tasks) ? S.data.tasks : []);
const GONE = ["closed", "done", "dropped"];  // a backlog item in one of these no longer lies there
const isBacklog = (t) => t.backlog === true;
const allTasks = () => everyTask().filter((t) => !isBacklog(t));  // the backlog has its own tab
const backlog = () => everyTask().filter(isBacklog).sort((a, b) => b.id - a.id);
const byId = () => new Map(everyTask().map((t) => [t.id, t]));
const suspendedRoots = () => [...new Set(allTasks().flatMap((t) => t.suspended || []))].sort((a, b) => a - b);
function statusOrder() {
  const st = S.data && S.data.statuses && Array.isArray(S.data.statuses.statuses) ? S.data.statuses.statuses : [];
  const seen = new Set(st);
  return [...st, ...[...new Set(allTasks().map((t) => t.status))].filter((s) => !seen.has(s))];
}

// what stands in place of "nothing": the last read, else why there is none yet
const tasksWord = (empty) => (S.data ? empty : S.errors.tasks ? "The tasks could not be read." : "Loading…");
const detailWord = (empty) => (S.detail ? empty : S.errors.details ? "Not read: the runner does not answer." : "Loading…");
// a read that failed while an older one is shown
const lastRead = (kind, have) => (S.errors[kind] && have ? " The last read is shown." : "");

function errors() {
  const out = failing(["details", "tasks"]);
  if (S.errors.details && S.detail || S.errors.tasks && S.data) out.push("What was read before is shown.");
  for (const [k, v] of [["status", S.detail && S.detail.status], ["events", S.detail && S.detail.events]]) if (v && v.error) out.push(`${k}: ${v.error}`);
  if ((S.detail && S.detail.missing) || (S.data && S.data.missing)) out.push("The project folder is gone.");
  return out.length ? `<section class="part err">${esc(out.join("\n"))}</section>` : "";
}

// --- problems: red flags of echo's machinery (`run problems`), on their own tab only ---

const problemList = () => (S.detail && Array.isArray(S.detail.problems) ? S.detail.problems : []);

function renderProblems(body) {
  const list = problemList();
  const none = !S.detail ? detailWord("") : Array.isArray(S.detail.problems) ? "No problems." : "The problems bundle is not installed.";
  body.innerHTML = `${errors()}
    <section class="part ${list.length ? "problems" : ""}"><h3>Problems (${list.length})</h3>${list.length ? list.map((p) =>
    `<div><span class="dim">${esc(ago(p.time))} · ${esc(p.source)}</span>${p.echo ? ` <span class="echo-mark${p.sent ? " sent" : ""}">echo's${p.sent ? ", sent" : ""}</span>` : ""}${p.task ? ` <a class="links" data-task="${p.task}">#${esc(p.task)}</a>` : ""}
      ${esc(p.text)}</div>`).join("") : `<span class="dim">${none}</span>`}
      <div class="dim mono" style="margin-top:8px">python _echo/echo.py run problems close ID | --all</div></section>`;
  for (const el of body.querySelectorAll("[data-task]")) el.onclick = () => openTask(Number(el.dataset.task));
}

function renderBody(full) {
  const body = $("body");
  if (!body) return;
  renderCounts();
  if (S.tab === "pipeline") return renderPipeline(body);
  if (S.tab === "overview") return renderOverview(body);
  if (S.tab === "backlog") return renderBacklog(body);
  if (S.tab === "tests") return renderTests(body);
  if (S.tab === "problems") return renderProblems(body);
  if (full || !$("filters")) {
    body.innerHTML = `<div id="errs"></div><div class="filters" id="filters"></div><div id="view"></div>`;
    renderFilters();
  } else {
    renderStatusChips();
  }
  $("errs").innerHTML = errors();  // on every redraw, whatever the filters
  S.tab === "tasks" ? renderTable() : renderGraph();
}

// --- pipeline: `versions status --json` in its three blocks; a load when the tab opens and on Refresh, no polling ---

async function loadPipeline() {
  if (!S.selected) return;
  const d = await readOne("status", (signal) => q("/api/status", signal));
  if (d === undefined) return;
  const failed = failure(d);
  setError("status", failed);
  if (!failed) S.pipeline = d;
  if (S.tab === "pipeline") renderBody(false);
}

function renderPipeline(body) {
  const err = S.errors.status ? `<section class="part err">${esc(named(S.errors.status) + lastRead("status", S.pipeline))}</section>` : "";
  if (!S.pipeline) {
    body.innerHTML = err ? err.replace("</section>", ` <button data-pipe-refresh>Refresh</button></section>`)
      : `<div class="empty dim">Loading the pipeline…</div>`;
    return bindRefresh(body);
  }
  body.innerHTML = `${err}<section class="part" id="pipe-live">${pipelinePage(pipelineModel(S.pipeline), {esc, ago})}</section>`;
  bindRefresh(body);
}

function bindRefresh(body) {
  const b = body.querySelector("[data-pipe-refresh]");
  if (b) b.onclick = () => { S.pipeline = null; renderBody(false); loadPipeline(); };
}

function renderOverview(body) {
  const d = S.detail || {}, st = d.status || {}, events = Array.isArray(d.events) ? d.events : [], runs = st.runs || [];
  const counts = {};
  for (const t of allTasks()) counts[t.status] = (counts[t.status] || 0) + 1;
  body.innerHTML = `${errors()}
    <section class="part"><h3>In work</h3>${runs.length ? `<table><tr><th>Task</th><th>Agent</th><th>For</th><th>Last activity</th></tr>
      ${runs.map((x) => `<tr class="t" data-task="${x.task}"><td class="links"><a>#${esc(x.task)} ${esc(x.title)}</a></td>
        <td>${esc(x.backend)} ${esc(x.model || "")}</td><td>${dur(x.seconds)}</td><td>${esc(ago(x.last_activity))}</td></tr>`).join("")}</table>`
      : `<span class="dim">${detailWord("Nothing runs.")}</span>`}</section>
    <section class="part"><h3>Tasks</h3>${allTasks().length ? `<div class="chips">${statusOrder().filter((s) => counts[s]).map((s) =>
      `<button class="chip" data-status="${esc(s)}">${pill(s)} <b>${counts[s]}</b></button>`).join("")}</div>`
      : `<span class="dim">${tasksWord("No tasks.")}</span>`}
      ${suspendedRoots().map((r) => {
        const members = allTasks().filter((t) => (t.suspended || []).includes(r));
        const sync = members.map((t) => syncOf(t, r)).find((x) => x);
        return `<div class="dim held-note"><span class="tag held">${sync ? "suspended for sync" : "suspended"}</span> chain <a class="links" data-task="${r}">#${r}</a> (${members.length} tasks): the runner starts nothing of it${sync ? `; sync <a class="links" data-task="${sync}">#${sync}</a> pulls dev into it, then it resumes` : ""}</div>`;
      }).join("")}</section>
    <section class="part"><h3>Last events</h3>${events.length ? `<table>${events.slice().reverse().map((e) => {
      const rest = Object.entries(e).filter(([k, v]) => !["time", "task", "run", "event"].includes(k) && v !== null && v !== "")
        .map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : v}`).join(" ");
      return `<tr><td class="dim" style="white-space:nowrap">${esc(ago(e.time))}</td><td>${esc(e.event)}${e.task ? ` <a class="links" data-task="${e.task}">#${esc(e.task)}</a>` : ""}</td>
        <td class="dim mono">${esc(rest)}</td></tr>`;
    }).join("")}</table>` : `<span class="dim">${detailWord("No events.")}</span>`}</section>`;
  for (const el of body.querySelectorAll("[data-task]")) el.onclick = () => openTask(Number(el.dataset.task));
  for (const el of body.querySelectorAll("[data-status]")) el.onclick = () => {
    S.f.statuses = new Set([el.dataset.status]); setTab("tasks");
  };
}

// --- backlog: items nobody has sorted out yet, newest first; closed ones below, with the chain they went into ---

function renderBacklog(body) {
  const items = backlog(), open = items.filter((t) => !GONE.includes(t.status)), gone = items.filter((t) => !open.includes(t));
  const all = byId();
  const row = (t) => {
    const text = (t.sections.find((x) => x.name === "description") || {}).text || "";
    const by = (t.fields || {}).closed_by;
    return `<tr class="t" data-task="${t.id}"><td>${t.id}</td>
      <td>${esc(t.title)}${text ? `<div class="dim" style="font-size:12px;white-space:pre-wrap">${esc(text.length > 300 ? text.slice(0, 300) + "…" : text)}</div>` : ""}</td>
      <td class="dim" style="white-space:nowrap">${by ? `<a class="links" data-task="${esc(by)}">chain #${esc(by)}</a>${(all.get(by) || {}).status === "dropped" ? " (dropped)" : ""}` : t.status === "dropped" ? "dropped" : esc(ago(t.created))}</td></tr>`;
  };
  const table = (list) => `<table class="tasks"><tr><th>#</th><th>Item</th><th>${list === open ? "Added" : "Closed"}</th></tr>${list.map(row).join("")}</table>`;
  body.innerHTML = `${errors()}
    <section class="part"><h3>Backlog (${open.length})</h3>${open.length ? table(open)
      : `<span class="dim">${tasksWord("The backlog is empty.")}</span>`}
      <div class="dim mono" style="margin-top:8px">python _echo/echo.py run tasks backlog "title" [--body TEXT]</div></section>
    ${gone.length ? `<section class="part"><h3>Closed (${gone.length})</h3>${table(gone)}</section>` : ""}`;
  for (const el of body.querySelectorAll("[data-task]")) el.onclick = (e) => { e.stopPropagation(); openTask(Number(el.dataset.task)); };
}

// --- filters ---

function values(key) {
  const out = new Set();
  for (const t of allTasks()) for (const v of [].concat(t[key] ?? [])) out.add(v);
  return [...out].sort();
}

function renderFilters() {
  const el = $("filters");
  const sel = (key, list, label) => `<label>${label} <select data-f="${key}"><option value="">any</option>${list.map((v) =>
    `<option ${S.f[key] === v ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>`;
  el.innerHTML = `<input type="search" data-f="text" placeholder="Search: #id, title, label…" value="${esc(S.f.text)}">
    ${sel("type", values("type"), "Type")}${sel("label", values("labels"), "Label")}${sel("area", values("areas"), "Area")}
    <label><input type="checkbox" data-f="ready" ${S.f.ready ? "checked" : ""}> ready to run</label>
    <button data-reset>Reset</button>
    <div class="chips" id="status-chips"></div>`;
  el.querySelector("[data-f=text]").oninput = (e) => { S.f.text = e.target.value; refilter(); };
  for (const s of el.querySelectorAll("select")) s.onchange = (e) => { S.f[e.target.dataset.f] = e.target.value; refilter(); };
  el.querySelector("[data-f=ready]").onchange = (e) => { S.f.ready = e.target.checked; refilter(); };
  el.querySelector("[data-reset]").onclick = () => {
    S.f = {text: "", statuses: new Set(), type: "", label: "", area: "", ready: false};
    renderFilters(); refilter();
  };
  renderStatusChips();
}

function renderStatusChips() {
  const el = $("status-chips");
  if (!el) return;
  const counts = {};
  for (const t of allTasks()) counts[t.status] = (counts[t.status] || 0) + 1;
  el.innerHTML = statusOrder().filter((s) => counts[s]).map((s) =>
    `<button class="chip ${S.f.statuses.has(s) ? "on" : ""}" data-status="${esc(s)}">${pill(s)} <b>${counts[s]}</b></button>`).join("");
  for (const b of el.querySelectorAll("button")) b.onclick = () => {
    const s = b.dataset.status;
    S.f.statuses.has(s) ? S.f.statuses.delete(s) : S.f.statuses.add(s);
    renderStatusChips(); refilter();
  };
}

function refilter() { S.tab === "tasks" ? renderTable() : renderGraph(); }

function isReady(t, ids) {
  return t.status === "open" && t.deps.every((d) => (ids.get(d) || {}).status === "done");
}

function filtered() {
  const ids = byId(), f = S.f, words = f.text.trim().toLowerCase().split(/\s+/).filter(Boolean);
  return allTasks().filter((t) => {
    if (f.statuses.size && !f.statuses.has(t.status)) return false;
    if (f.type && t.type !== f.type) return false;
    if (f.label && !t.labels.includes(f.label)) return false;
    if (f.area && !t.areas.includes(f.area)) return false;
    if (f.ready && !isReady(t, ids)) return false;
    const hay = `#${t.id} ${t.title} ${t.type} ${t.labels.join(" ")} ${t.areas.join(" ")}`.toLowerCase();
    return words.every((w) => hay.includes(w));
  });
}

// --- table ---

function renderTable() {
  const view = $("view");
  if (!view) return;
  const list = filtered(), total = allTasks().length;
  if (!total) { view.innerHTML = `<div class="empty dim">${tasksWord("No tasks in this project.")}</div>`; return; }
  view.innerHTML = `<div class="count dim">${list.length} of ${total}</div>
    <table class="tasks"><tr><th>#</th><th>Status</th><th>Title</th><th>Type</th><th>Depends on</th><th>Updated</th></tr>
    ${list.map((t) => {
      const run = S.running.get(t.id);
      return `<tr class="t" data-task="${t.id}"><td>${t.id}</td>
        <td class="${run ? "running" : ""}">${pill(t.status)}${heldTag(t)}${waitTag(t)}${prioTag(t)}</td>
        <td>${esc(t.title)}${t.labels.map((l) => `<span class="tag">${esc(l)}</span>`).join("")}
          ${run ? `<div class="dim" style="font-size:12px">${esc(run.backend)} ${esc(run.model || "")} · ${dur(run.seconds)}</div>` : ""}</td>
        <td class="dim">${esc(t.type)}</td><td class="dim">${t.deps.map((d) => "#" + d).join(" ")}</td>
        <td class="dim" style="white-space:nowrap">${esc(ago(t.updated))}</td></tr>`;
    }).join("")}</table>`;
  for (const tr of view.querySelectorAll("tr.t")) tr.onclick = () => openTask(Number(tr.dataset.task));
}

// --- graph: layers by the longest chain of dependencies, left to right; order in a layer by barycenters ---

const NODE_W = 210, NODE_H = 46, GAP_X = 70, GAP_Y = 18, PAD = 16;

function layout(tasks) {
  const ids = new Set(tasks.map((t) => t.id)), by = new Map(tasks.map((t) => [t.id, t]));
  const deps = (t) => t.deps.filter((d) => ids.has(d));
  const layer = new Map(), visiting = new Set();
  const depth = (t) => {
    if (layer.has(t.id)) return layer.get(t.id);
    if (visiting.has(t.id)) return 0;  // a cycle: should not happen
    visiting.add(t.id);
    const l = Math.max(-1, ...deps(t).map((d) => depth(by.get(d)))) + 1;
    visiting.delete(t.id);
    layer.set(t.id, l);
    return l;
  };
  tasks.forEach(depth);
  const layers = [];
  for (const t of tasks) (layers[layer.get(t.id)] ||= []).push(t.id);
  const pos = new Map();
  const index = () => layers.forEach((ids) => ids.forEach((id, i) => pos.set(id, i)));
  index();
  const after = new Map(tasks.map((t) => [t.id, []]));
  for (const t of tasks) for (const d of deps(t)) after.get(d).push(t.id);
  const center = (list, fallback) => list.length ? list.reduce((a, x) => a + pos.get(x), 0) / list.length : fallback;
  for (let pass = 0; pass < 4; pass++) {
    const order = pass % 2 ? [...layers.keys()].reverse() : [...layers.keys()];
    for (const l of order) {
      const ids = layers[l];
      if (!ids) continue;
      const near = (id) => (pass % 2 ? after.get(id) : deps(by.get(id)));
      const key = new Map(ids.map((id) => [id, center(near(id), pos.get(id))]));
      ids.sort((a, b) => key.get(a) - key.get(b) || a - b);
      ids.forEach((id, i) => pos.set(id, i));
    }
  }
  const at = new Map();
  layers.forEach((ids, l) => (ids || []).forEach((id, i) =>
    at.set(id, {x: PAD + l * (NODE_W + GAP_X), y: PAD + i * (NODE_H + GAP_Y)})));
  const rows = Math.max(1, ...layers.map((ids) => (ids || []).length));
  return {at, deps, width: PAD * 2 + layers.length * (NODE_W + GAP_X) - GAP_X, height: PAD * 2 + rows * (NODE_H + GAP_Y) - GAP_Y};
}

function renderGraph() {
  const view = $("view");
  if (!view) return;
  const tasks = filtered(), all = byId();
  if (!tasks.length) { view.innerHTML = `<div class="empty dim">${allTasks().length ? "No task matches the filters." : tasksWord("No tasks in this project.")}</div>`; return; }
  const old = view.querySelector(".graph"), scroll = old ? [old.scrollLeft, old.scrollTop] : [0, 0];
  const {at, deps, width, height} = layout(tasks);
  if (S.scale === null) S.scale = Math.min(1, Math.max(0.5, (view.clientWidth - 24) / width));  // fit the width once
  const cut = (s, n) => (s.length > n ? s.slice(0, n - 1) + "…" : s);
  const edges = [];
  for (const t of tasks) for (const d of deps(t)) {
    const a = at.get(d), b = at.get(t.id), x1 = a.x + NODE_W, y1 = a.y + NODE_H / 2, x2 = b.x, y2 = b.y + NODE_H / 2, m = (x1 + x2) / 2;
    const wait = (all.get(d) || {}).status !== "done";
    edges.push(`<path class="edge ${wait ? "wait" : ""}" marker-end="url(#arrow)" d="M${x1},${y1} C${m},${y1} ${m},${y2} ${x2 - 2},${y2}"/>`);
  }
  const nodes = tasks.map((t) => {
    const p = at.get(t.id), run = S.running.get(t.id);
    return `<g class="node ${run ? "running" : ""} ${held(t) ? "held" : ""}" data-task="${t.id}" transform="translate(${p.x},${p.y})">
      <title>#${t.id} ${esc(t.title)}\n${esc(t.status)} · ${esc(t.type)}${held(t) ? " · suspended" : ""}</title>
      <rect class="box" width="${NODE_W}" height="${NODE_H}" rx="6"/>
      <rect width="5" height="${NODE_H}" rx="2" fill="${color(t.status)}"/>
      <text x="13" y="19">#${t.id} ${esc(cut(t.title, 25))}</text>
      <text class="meta" x="13" y="36">${esc(t.status)} · ${esc(cut(t.type, 14))}${held(t) ? " · suspended" : ""}${run ? " · " + esc(run.backend) + " " + dur(run.seconds) : ""}</text></g>`;
  }).join("");
  const s = S.scale;
  const shown = new Set(tasks.map((t) => t.status));
  view.innerHTML = `<div class="graph-bar">
      <button data-z="-">−</button><span class="dim" style="min-width:44px;text-align:center">${Math.round(s * 100)}%</span>
      <button data-z="+">+</button><button data-z="1">100%</button>
      <span class="dim">${tasks.length} tasks · dashed: waits for a task not done</span>
      <span class="legend">${statusOrder().filter((x) => shown.has(x)).map(pill).join("")}</span></div>
    <div class="graph"><svg width="${width * s}" height="${height * s}" viewBox="0 0 ${width} ${height}">
      <defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
        <path d="M0,0 L10,5 L0,10 z" fill="var(--off)"/></marker></defs>
      ${edges.join("")}${nodes}</svg></div>`;
  const g = view.querySelector(".graph");
  [g.scrollLeft, g.scrollTop] = scroll;
  for (const n of view.querySelectorAll(".node")) n.onclick = () => openTask(Number(n.dataset.task));
  for (const b of view.querySelectorAll("[data-z]")) b.onclick = () => {
    const z = b.dataset.z;
    S.scale = z === "1" ? 1 : Math.min(2, Math.max(0.3, S.scale * (z === "+" ? 1.25 : 0.8)));
    renderGraph();
  };
}

// --- a task's card ---

function openTask(id) {
  drop("log");
  S.task = id; S.log = null;
  setError("log", "");
  saveUrl();
  renderTask();
}

function closeTask() {
  drop("log");
  S.task = null;
  setError("log", "");
  $("drawer").hidden = true;
  saveUrl();
}

async function loadLog() {
  const id = S.task;
  S.log = "loading";
  renderTask();
  const log = await readOne("log", (signal) => q("/api/tasks/log?id=" + id, signal));
  if (log === undefined) return;
  const failed = failure(log);
  S.log = failed ? {error: named(failed)} : log;
  setError("log", failed);
  renderTask();
}

function renderTask() {
  const d = $("drawer"), all = byId(), t = all.get(S.task);
  if (!S.task) { d.hidden = true; return; }
  const top = d.hidden ? 0 : d.scrollTop;
  d.hidden = false;
  if (!t) {
    d.innerHTML = `<div class="top"><h2>#${S.task}<button class="close" data-close>×</button></h2></div>
      <section class="part dim">${tasksWord("No such task in this project.")}</section>`;
    d.querySelector("[data-close]").onclick = closeTask;
    return;
  }
  const run = S.running.get(t.id);
  const link = (id) => { const x = all.get(id); return `<div><a data-task="${id}">#${id} ${esc(x ? x.title : "")}</a> ${x ? pill(x.status) : ""}</div>`; };
  const fmt = (v) => (typeof v === "string" ? v : JSON.stringify(v, null, 1));
  const times = Object.entries(t.times || {}).filter(([, v]) => v >= 1);
  const most = Math.max(1, ...times.map(([, v]) => v));
  let log = "";
  if (S.log === null) log = `<button data-log>Show the log</button>`;
  else if (S.log === "loading") log = `<span class="dim">Loading…</span>`;
  else if (S.log.error) log = `<div class="err">${esc(S.log.error)}</div>`;
  else log = `<table>${S.log.map((e) => {
    const rest = Object.entries(e).filter(([k]) => !["time", "event"].includes(k)).map(([k, v]) => `${k}=${fmt(v)}`).join(" ");
    return `<tr><td class="dim" style="white-space:nowrap">${esc(ago(e.time))}</td><td>${esc(e.event)}</td><td class="dim mono">${esc(rest)}</td></tr>`;
  }).join("")}</table>`;
  d.innerHTML = `<div class="top"><h2><span>#${t.id} ${esc(t.title)}</span><button class="close" data-close title="Close (Esc)">×</button></h2>
      <div class="meta">${pill(t.status)}${heldTag(t)}${waitTag(t)}${prioTag(t)}<span class="tag">${esc(t.type)}</span>
        ${t.labels.map((l) => `<span class="tag">label ${esc(l)}</span>`).join("")}${t.areas.map((a) => `<span class="tag">area ${esc(a)}</span>`).join("")}
        <span class="dim" style="font-size:12px">created ${esc(ago(t.created))} · updated ${esc(ago(t.updated))}</span></div></div>
    ${run ? `<section class="part running"><h3>Running now</h3>${esc(run.backend)} ${esc(run.model || "")} · ${dur(run.seconds)}
      · last activity ${esc(ago(run.last_activity))}<div class="dim mono">session ${esc(run.session || "-")}</div></section>` : ""}
    ${t.deps.length || t.dependents.length ? `<section class="part links">
      ${t.deps.length ? `<h3>Depends on</h3>${t.deps.map(link).join("")}` : ""}
      ${t.dependents.length ? `<h3 style="margin-top:10px">Needed by</h3>${t.dependents.map(link).join("")}` : ""}</section>` : ""}
    ${t.sections.length ? `<section class="part">${t.sections.map((s) => `<h3>${esc(s.name)}${s.opens_at ? ` <span class="tag">opens at ${esc(s.opens_at)}</span>` : ""}</h3>
      <div class="text">${esc(s.text)}</div>`).join("")}</section>` : ""}
    ${Object.keys(t.fields).length ? `<section class="part"><h3>Fields</h3><table class="kv">${Object.entries(t.fields).map(([k, v]) =>
      `<tr><td>${esc(k)}</td><td class="mono" style="white-space:pre-wrap;overflow-wrap:anywhere">${esc(fmt(v))}</td></tr>`).join("")}</table></section>` : ""}
    ${t.findings.length ? `<section class="part"><h3>Findings</h3>${t.findings.map((f) =>
      `<div class="text">${esc(f.text)}<div class="dim" style="font-size:11px">${esc(ago(f.time))}</div></div>`).join("")}</section>` : ""}
    ${times.length ? `<section class="part"><h3>Time per status</h3><table class="kv">${times.map(([s, v]) =>
      `<tr><td>${pill(s)}</td><td style="width:100%"><div class="bar" style="--c:${color(s)};width:${(v / most) * 100}%"></div></td>
        <td class="dim" style="white-space:nowrap">${dur(v)}</td></tr>`).join("")}</table></section>` : ""}
    <section class="part"><h3>Log</h3>${log}</section>`;
  d.querySelector("[data-close]").onclick = closeTask;
  for (const a of d.querySelectorAll("[data-task]")) a.onclick = () => openTask(Number(a.dataset.task));
  const b = d.querySelector("[data-log]");
  if (b) b.onclick = loadLog;
  d.scrollTop = top;
}

// --- tests: group, measured speed, state on HEAD, actuality on dev, last run and its commit; sortable. The
// sorting and the page's HTML are in tests_view.js ---

async function loadTests() {
  if (!S.selected || S.tab !== "tests" || document.hidden && S.tests) return;
  const d = await readOne("tests", (signal) => q("/api/tests", signal));
  if (d === undefined) return;
  const failed = failure(d, "tests");
  setError("tests", failed);
  if (!failed) S.tests = d;
  if (S.tab === "tests") renderBody(false);
}

function renderTests(body) {
  const d = S.tests;
  const err = S.errors.tests ? `<section class="part err">${esc(named(S.errors.tests) + lastRead("tests", d))}</section>` : "";
  if (!d) { body.innerHTML = err || `<div class="empty dim">Loading…</div>`; if (!err) loadTests(); return; }
  const list = Array.isArray(d.tests) ? d.tests : [];
  if (!list.length) { body.innerHTML = `${err}<div class="empty dim">No tests in this project.</div>`; return; }
  const [key, dir] = S.testSort || autoSort(list);
  body.innerHTML = err + testsPage(list, [key, dir], {esc, pill, ago});
  for (const th of body.querySelectorAll("th.sort")) th.onclick = () => {
    const k = th.dataset.sort;
    S.testSort = [k, k === key ? -dir : 1];
    renderBody(false);
  };
}

// --- studios: this machine's and other machines' (`studio share` there), switched in the header ---

// the saved remotes; false when this Studio did not answer (the list kept, never taken for empty, read again every
// 3 s until it is)
async function loadRemotes() {
  const list = await readOne("remotes", (signal) => here("/api/remotes", undefined, signal));
  if (list === undefined) return undefined;  // on its way already, or a change came first
  const read = Array.isArray(list);
  if (read) S.remotes = list;
  S.remotesStale = !read;
  S.note = read ? "" : "The saved studios could not be read: " + NO_ANSWER;
  renderStudios();
  return read;
}

// the Studio shown is not among the saved ones read (removed meanwhile, in another tab): this machine's instead
function dropUnknown() {
  if (!S.studio || S.remotes.some((r) => String(r.id) === String(S.studio))) return false;
  switchStudio(null);
  return true;
}

// the switcher, redrawn from S: the add form's draft lives in S.adding as it is typed, so a redraw (a list read)
// keeps it, and the field typed in keeps the focus
function renderStudios() {
  const el = $("studios"), typing = document.activeElement, field = typing && el.contains && el.contains(typing) ? typing.name : "";
  el.innerHTML = studioBar(S.remotes, S.studio, S.adding, {esc}, S.note);
  for (const b of el.querySelectorAll("[data-studio]")) b.onclick = () => switchStudio(b.dataset.studio || null);
  for (const b of el.querySelectorAll("[data-remove]")) b.onclick = () => removeStudio(b.dataset.remove);
  el.querySelector("[data-add]").onclick = () => { S.adding = {}; renderStudios(); el.querySelector("[name=url]").focus(); };
  const form = el.querySelector("[data-add-form]");
  if (!form) return;
  form.onsubmit = (e) => { e.preventDefault(); addStudio(form); };
  form.querySelector("[data-add-cancel]").onclick = () => { S.adding = null; renderStudios(); };
  for (const i of form.querySelectorAll("input[name]")) i.oninput = () => { if (S.adding) S.adding[i.name] = i.value; };
  const again = field && form.querySelector(`[name=${field}]`);
  if (again) { again.focus(); again.setSelectionRange && again.setSelectionRange(again.value.length, again.value.length); }
}

// a remote added once it answers; the form and the page follow only while this submission is still the form's (not
// cancelled, not submitted again, not left by a switch, which closes the form) and the page shows the Studio it was
// submitted from
async function addStudio(form) {
  const typed = Object.fromEntries(new FormData(form)), from = S.studio;
  const mine = S.adding = {...typed, busy: true};
  renderStudios();
  let r;
  try { r = await here("/api/remotes/add", typed); } catch { r = {error: NO_ANSWER}; }
  const ok = r && !r.error && r.id;
  if (ok) drop("remotes");  // a list asked before the add would leave it out
  if (ok && !(await loadRemotes()) && !S.remotes.some((x) => x.id === r.id)) {
    S.remotes = [...S.remotes, {id: r.id, name: r.name, url: r.url}];  // saved: shown under its own name anyway
  }
  if (S.adding !== mine) return ok ? renderStudios() : undefined;
  const {busy, ...draft} = mine;  // what is in the fields now, typed on during the check too
  S.adding = ok ? null : {...draft, error: (r && r.error) || NO_ANSWER};
  renderStudios();
  if (ok && S.studio === from) switchStudio(String(r.id));
}

async function removeStudio(id) {
  const name = studioName(S.remotes, id);
  if (!confirm(`Remove ${name} from this Studio? It can be added again with its token.`)) return;
  let r;
  try { r = await here("/api/remotes/remove", {id: Number(id)}); } catch { r = {error: NO_ANSWER}; }
  if (!r || r.error) { S.note = `${name} was not removed: ${(r && r.error) || NO_ANSWER}`; return renderStudios(); }
  localStorage.removeItem(runnerKey(id));  // removed (or gone already): nothing of it stays, listed or not
  drop("remotes");  // a list asked before the removal would bring it back
  S.remotes = S.remotes.filter((x) => String(x.id) !== String(id));
  if (String(S.studio) === String(id)) switchStudio(null);
  await loadRemotes();
}

// another Studio shown: its runner picked last there, nothing of the one before kept
function switchStudio(id) {
  if (String(id || "") === String(S.studio || "")) return;
  S.studio = id || null;
  drop("runners");
  S.studio ? localStorage.setItem("studio", S.studio) : localStorage.removeItem("studio");
  S.adding = null;  // an add under way is the Studio left's: its answer moves nothing now
  closeTask();
  reset(localStorage.getItem(runnerKey(S.studio)));
  S.runners = []; S.listText = "";
  renderStudios();
  renderSummary();
  $("list").innerHTML = `<div class="empty dim">Loading…</div>`;
  renderShell();
  loadList();
  openReads();
}

document.addEventListener("keydown", (e) => { if (e.key === "Escape" && S.task) closeTask(); });

// an unread list proves nothing: the Studio shown stays until a list read says it is gone
loadRemotes().then((read) => { if (!(read && dropUnknown())) { saveUrl(); loadList(); openReads(); } });
every(3000, "remotes", () => S.remotesStale && loadRemotes().then((read) => read && dropUnknown()));
every(3000, "runners", loadList);
every(5000, "details", loadDetail);
every(8000, "tasks", loadTasks);
every(30000, "tests", loadTests);
