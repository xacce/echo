// The page itself (static/*.js) in a node vm with a stand-in DOM, fetch and storage, driven through one scenario
// named on the command line; prints what the scenario saw as JSON (tests/test_studio.py asserts it).
const vm = require("vm"), fs = require("fs"), path = require("path");
const STATIC = path.join(__dirname, "..", "src", "static");
const FILES = ["pipeline_view.js", "tests_view.js", "studios_view.js", "studio.js"];

function element() {
  const own = {classList: {toggle() {}}, dataset: {}, style: {}, innerHTML: "", textContent: "", hidden: false};
  return new Proxy(own, {
    get(t, k) {
      if (k in t) return t[k];
      if (k === "querySelector") return () => element();
      if (k === "querySelectorAll") return () => [];
      return () => {};
    },
    set(t, k, v) { t[k] = v; return true; },
  });
}

// a gate: a fetch answer held until the scenario opens it
function gate() {
  let open;
  const p = new Promise((r) => { open = r; });
  return {p, open: (value) => open(value)};
}

const REMOTES = [{id: 3, name: "B", url: "http://b:4747"}, {id: 4, name: "C", url: "http://c:4747"}];
const RUNNERS = {"": [{root: "/a", name: "a", alive: true}], 3: [{root: "/b", name: "b", alive: true}],
                 4: [{root: "/c", name: "c", alive: true}]};

// the page with `search` and `storage`; `routes(path, body)`: an answer, a promise of one, or a thrown error. Its clock
// stands still until the scenario moves it (`tick`); a fetch aborted rejects at once, as in a browser
async function page({search = "", storage = {}, routes = () => undefined}) {
  const store = {...storage}, calls = [], timers = [];
  let clock = 0;
  const ctx = {
    document: {getElementById: (() => { const els = {}; return (id) => (els[id] ||= element()); })(),
               querySelectorAll: () => [], querySelector: () => null, addEventListener() {}, hidden: false},
    location: {search, pathname: "/"},
    history: {replaceState(a, b, u) { ctx.lastUrl = u; }},
    localStorage: {getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); },
                   removeItem: (k) => { delete store[k]; }},
    URLSearchParams, AbortController, console, confirm: () => true,
    setTimeout: (run, ms) => { const t = {at: clock + ms, run}; timers.push(t); return t; },
    clearTimeout: (t) => { if (timers.includes(t)) timers.splice(timers.indexOf(t), 1); },
    FormData: class { constructor(form) { this.values = form.values; } [Symbol.iterator]() { return Object.entries(this.values)[Symbol.iterator](); } },
    fetch: async (url, init) => {
      const body = init && init.body ? JSON.parse(init.body) : undefined;
      calls.push(url);
      const remote = url.match(/^\/api\/remote\/(\d+)\/runners(\?|$)/);
      let answer = routes(url, body);
      if (answer === undefined) {
        if (url === "/api/remotes") answer = REMOTES;
        else if (url === "/api/runners") answer = RUNNERS[""];
        else if (remote) answer = RUNNERS[remote[1]] || [];
        else answer = {};
      }
      const signal = init && init.signal;
      const value = await Promise.race([answer, new Promise((_, no) => signal && signal.addEventListener("abort", () => no(new Error("aborted"))))]);
      if (value instanceof Error) throw value;
      return {json: async () => value};
    },
  };
  vm.createContext(ctx);
  for (const f of FILES) vm.runInContext(fs.readFileSync(path.join(STATIC, f), "utf8"), ctx, {filename: f});
  await flush();
  async function tick(ms) {  // every timer due by then, in its order, each with what follows from it
    const end = clock + ms;
    for (;;) {
      const next = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at)[0];
      if (!next) break;
      timers.splice(timers.indexOf(next), 1);
      clock = next.at;
      next.run();
      await flush();
    }
    clock = end;
  }
  return {ctx, store, calls, tick, run: (code) => vm.runInContext(code, ctx)};
}

const flush = async () => { for (let i = 0; i < 30; i++) await new Promise((r) => setImmediate(r)); };
const state = (p) => p.run("({studio: S.studio, selected: S.selected, busy: S.busy, output: S.output, note: S.note, " +
                           "adding: S.adding, remotes: S.remotes.map((r) => r.id), name: studioName(S.remotes, S.studio), " +
                           "shown: S.shell === S.gen, pipeline: S.pipeline, stale: S.remotesStale, " +
                           "summary: $('summary').textContent})");
const html = (p, id) => p.ctx.document.getElementById(id).innerHTML;
const asked = (p, path) => p.calls.filter((u) => u.split("?")[0] === path).length;

const SCENARIOS = {
  // the URL names the Studio a tab shows: storage (another tab's pick) only when it names none
  async url() {
    const local = await page({search: "?studio=local", storage: {studio: "3", runner: "/a", "runner@3": "/b"}});
    const none = await page({storage: {studio: "3", "runner@3": "/b"}});
    return {local: {...state(local), url: local.ctx.lastUrl}, none: {...state(none), url: none.ctx.lastUrl}};
  },

  // the saved list not read: the remote shown stays, the failure is said; read and gone: this machine's
  async unread() {
    const p = await page({search: "?studio=3", routes: (u) => (u === "/api/remotes" ? new Error("down") : undefined)});
    const gone = await page({search: "?studio=9"});
    return {unread: {...state(p), url: p.ctx.lastUrl}, gone: state(gone)};
  },

  // an action's late answer from B never lands on C: busy, output, selection and C's runner stay C's
  async late() {
    const forget = gate(), start = gate();
    const p = await page({search: "?studio=3", storage: {"runner@3": "/b", "runner@4": "/c"},
                          routes: (u) => (u === "/api/remote/3/runners/forget" ? forget.p
                                          : u === "/api/remote/3/runners/start" ? start.p : undefined)});
    const before = state(p);
    p.run('act("start"); act("forget")');
    await flush();
    const asked = state(p);
    p.run('switchStudio("4")');
    await flush();
    forget.open({ok: true});
    start.open({ok: true, output: "started on B"});
    await flush();
    return {before, asked, after: state(p), runnerOfC: p.store["runner@4"]};
  },

  // a forget that fails keeps the runner and says why
  async failedForget() {
    const p = await page({search: "?studio=3", storage: {"runner@3": "/b"},
                          routes: (u) => (u === "/api/remote/3/runners/forget" ? {error: "unknown runner"} : undefined)});
    p.run('act("forget")');
    await flush();
    return {...state(p), runnerOfB: p.store["runner@3"]};
  },

  // a submission cancelled, submitted from another Studio than the one shown now, or saved while the list fails
  async add() {
    const out = {};
    const form = {values: {url: "e:4747", token: "t", name: ""}};
    const added = {id: 5, name: "E", url: "http://e:4747"};
    const listed = (extra) => [...REMOTES, ...extra];
    const refused = {error: "e:4747 refuses: not this machine: wrong token"};
    for (const [name, answer, act] of [["cancelled", added, "S.adding = null"], ["cancelledFailing", {error: "nope"}, "S.adding = null"],
                                       ["switched", added, 'switchStudio("4")'], ["plain", added, ""], ["failing", refused, ""],
                                       ["switchedFailing", refused, 'switchStudio("4")'],
                                       ["switchedBack", added, 'switchStudio("4"); switchStudio(null)'],
                                       ["draftKept", added, 'S.adding = null; S.adding = {url: "f:1"}'],
                                       ["typedOn", refused, 'S.adding.url = "e:4748"']]) {
      const g = gate();
      let saved = false;
      const p = await page({routes: (u) => (u === "/api/remotes/add" ? g.p.then((v) => { saved = !v.error; return v; })
                                            : u === "/api/remotes" ? listed(saved ? [added] : []) : undefined)});
      p.ctx.form = form;
      p.run("addStudio(form)");
      await flush();
      if (act) p.run(act);
      await flush();
      g.open(answer);
      await flush();
      out[name] = state(p);
    }
    let adding = false;
    const p = await page({routes: (u) => (u === "/api/remotes/add" ? added
                                          : u === "/api/remotes" && adding ? new Error("down") : undefined)});
    p.ctx.form = form;
    adding = true;
    p.run("addStudio(form)");
    await flush();
    out.listFails = state(p);
    return out;
  },

  // a removal that fails keeps the remote, its runner and the page on it; one done whose list read fails is gone
  // from the list all the same, and the list is read again
  async remove() {
    const p = await page({search: "?studio=3", storage: {"runner@3": "/b"},
                          routes: (u) => (u === "/api/remotes/remove" ? new Error("down") : undefined)});
    p.run('removeStudio("3")');
    await flush();
    let removed = false;
    const done = await page({search: "?studio=3", storage: {"runner@3": "/b"},
                             routes: (u) => (u === "/api/remotes/remove" ? (removed = true, {ok: true})
                                             : u === "/api/remotes" && removed ? new Error("down") : undefined)});
    done.run('removeStudio("3")');
    await flush();
    return {failed: {...state(p), runnerOfB: p.store["runner@3"]}, done: {...state(done), runnerOfB: done.store["runner@3"] ?? null}};
  },

  // the runner picked, its Studio not answering when the page opens: drawn on the first list that has it
  async offline() {
    let down = true;
    const p = await page({search: "?studio=3", storage: {"runner@3": "/b"},
                          routes: (u) => (!u.startsWith("/api/remote/3/") ? undefined : down ? new Error("down")
                                          : u.startsWith("/api/remote/3/status?") ? {read: true} : undefined)});
    const now = () => ({...state(p), asked: [asked(p, "/api/remote/3/status"), asked(p, "/api/remote/3/runners/details")]});
    const before = now();
    down = false;
    p.run("loadList()");
    await flush();
    return {before, after: now()};
  },

  // a Studio whose saved runner is read before its list answers (switched to, or the page opened on it): the list draws
  // it and asks nothing again, the next read is a poll's, a whole interval after the answer; a list without the runner
  // drops what is on its way
  async saved() {
    const task = {tasks: [{id: 7, status: "open", deps: [], labels: [], areas: [], type: "t", title: "seven"}]};
    const start = async (search, storage, answer) => {
      const list = gate();
      const p = await page({search, storage, routes: (u) => (u === "/api/remote/3/runners" ? list.p
                                                             : u.startsWith("/api/remote/3/tasks?") ? answer : undefined)});
      return {p, list, tasks: () => asked(p, "/api/remote/3/tasks")};
    };
    const follow = async ({p, list, tasks}, atOnce) => {
      await flush();  // the tasks answered, the list still held
      await p.tick(1);
      const out = {atOnce, beforeList: tasks()};
      list.open([{root: "/b", name: "b", alive: true}]);
      await flush();
      Object.assign(out, {drawn: state(p).shown, tasksShown: p.run("everyTask().map((t) => t.id)"), afterList: tasks()});
      await p.tick(7998);
      out.pause = tasks();
      await p.tick(1);
      return {...out, next: tasks()};
    };
    const local = "?studio=local&tab=tasks", b = {"runner@3": "/b"};
    const switched = await start(local, {...b, runner: "/a"}, task);
    await switched.p.tick(7999);
    switched.p.calls.length = 0;
    switched.p.run('switchStudio("3")');
    const out = {switched: await follow(switched, switched.p.calls.slice())};
    const opened = await start("?studio=3&tab=tasks", b, task);
    out.opened = await follow(opened, opened.p.calls.filter((u) => u.startsWith("/api/remote/3/")));
    const held = gate(), gone = await start(local, b, held.p);
    gone.p.run('switchStudio("3")');
    await flush();
    gone.list.open([{root: "/other", name: "other", alive: true}]);
    await flush();
    held.open(task);
    await gone.p.tick(20000);
    out.gone = {selected: state(gone.p).selected, tasks: gone.p.run("everyTask().length"), asked: gone.tasks()};
    return out;
  },

  // B left and shown again, the same runner: answers asked before never overwrite newer ones, an old action never
  // clears the busy of a newer one
  async again() {
    const gates = {status: [], start: []};
    const p = await page({search: "?studio=3", storage: {"runner@3": "/b"},
                          routes: (u) => {
                            const k = u.startsWith("/api/remote/3/status") ? "status" : u === "/api/remote/3/runners/start" ? "start" : null;
                            if (!k) return undefined;
                            const g = gate();
                            gates[k].push(g);
                            return g.p;
                          }});
    p.run('act("start")');
    await flush();
    p.run('switchStudio("4"); switchStudio("3")');
    await flush();
    p.run('act("start")');
    await flush();
    gates.status[1].open({fresh: true});
    await flush();
    gates.status[0].open({old: true});
    gates.start[0].open({ok: true, output: "the old start"});
    await flush();
    return {...state(p), statusAsked: gates.status.length, startAsked: gates.start.length};
  },

  // a remotes read asked before a removal, answered after it and after the list read for it, never brings it back
  async remotesOrder() {
    let n = 0, removed = false;
    const old = gate();
    const p = await page({search: "?studio=4", routes: (u) => {
      if (u === "/api/remotes/remove") { removed = true; return {ok: true}; }
      if (u !== "/api/remotes") return undefined;
      n += 1;
      return n === 2 ? old.p : removed ? [REMOTES[1]] : REMOTES;
    }});
    p.run("loadRemotes()");
    await flush();
    p.run('removeStudio("3")');
    await flush();
    const removedNow = state(p);
    old.open(REMOTES);
    await flush();
    return {removedNow, after: state(p)};
  },

  // every feed slower than its poll: one read of a kind in flight, the next only after the answer or the failure;
  // another runner, Studio or the same runner again is asked at once and the reads left are let go
  async slow() {
    const FEEDS = ["runners", "runners/details", "tasks", "tests"];
    const open = {}, most = {}, held = [];
    let hold = false;
    const p = await page({search: "?studio=3&tab=tests", storage: {"runner@3": "/b"}, routes: (u) => {
      const [path, query] = u.split("?"), kind = path.replace(/^\/api\/(remote\/\d+\/)?/, "");
      if (!hold || !FEEDS.includes(kind)) return kind === "runners" ? [{root: "/b", alive: true}, {root: "/b2", alive: true}] : undefined;
      const g = gate(), key = u;
      open[key] = (open[key] || 0) + 1;
      most[key] = Math.max(most[key] || 0, open[key]);
      held.push({kind, open: (v) => { open[key] -= 1; g.open(v); }});
      return g.p;
    }});
    const count = () => Object.fromEntries(FEEDS.map((k) => [k, held.filter((h) => h.kind === k).length]));
    const list = [{root: "/b", alive: true}, {root: "/b2", alive: true}];
    hold = true;
    await p.tick(120000);
    const out = {waiting: count()};
    for (const h of held.slice()) h.open(h.kind === "runners" ? list : h.kind === "tasks" ? new Error("down") : {});
    await flush();
    out.answered = count();  // the answers alone ask nothing
    await p.tick(2999);
    out.pause = count();
    await p.tick(60000);
    out.next = count();
    out.most = Math.max(...Object.values(most));
    p.calls.length = 0;
    p.run('select("/b2")');
    out.picked = p.calls.slice();
    p.calls.length = 0;
    p.run('select("/b")');  // back again, the first reads of /b still held by their Studio
    out.back = p.calls.slice();
    p.calls.length = 0;
    p.run('switchStudio("4")');
    out.studio = p.calls.slice();
    p.calls.length = 0;
    hold = false;
    for (const h of held) h.open(h.kind === "runners" ? [] : {tasks: [{id: 1}]});  // too late for all of them
    await p.tick(8000);
    return {...out, studio_shown: state(p).studio, tasks: p.run("everyTask().length"), polled: asked(p, "/api/remote/4/runners")};
  },

  // the page's first read, then one a click asks, each answered (or failed) just before a turn of the poll: the next
  // one is asked a whole interval after the answer, no sooner
  async pace() {
    const out = {};
    for (const [name, answer] of [["answered", {tasks: []}], ["failed", new Error("down")]]) {
      const gates = [];
      const p = await page({search: "?studio=3&tab=tasks", storage: {"runner@3": "/b"}, routes: (u) => {
        if (!u.startsWith("/api/remote/3/tasks?")) return undefined;
        gates.push(gate());
        return gates[gates.length - 1].p;
      }});
      const asked = [gates.length];
      const step = async (ms) => { await p.tick(ms); asked.push(gates.length); };
      await step(15999);
      gates[0].open(answer);
      await flush();
      await step(7999);
      await step(1);
      gates[1].open(answer);
      await flush();
      await step(7000);
      p.run("loadTasks()");  // between two turns, answered at once
      gates[2].open(answer);
      await flush();
      await step(7999);
      await step(1);
      out[name] = asked;
    }
    return out;
  },

  // reads asked before a stop was done never land after it: they are asked anew, though the old ones never answered
  async change() {
    let n = 0, alive = true;
    const p = await page({search: "?studio=3&tab=overview", storage: {"runner@3": "/b"}, routes: (u) => {
      if (u === "/api/remote/3/runners/stop") { alive = false; return {ok: true, output: "stopped"}; }
      if (u === "/api/remote/3/runners") return ++n === 2 ? gate().p : [{root: "/b", alive}];
      if (u.startsWith("/api/remote/3/runners/details?") && alive && n > 1) return gate().p;
      return undefined;
    }});
    await p.tick(6000);  // both polls are on their way
    const before = {runners: asked(p, "/api/remote/3/runners"), details: asked(p, "/api/remote/3/runners/details")};
    p.run('act("stop")');
    await flush();
    await p.tick(1500);
    return {before, after: {runners: asked(p, "/api/remote/3/runners"), details: asked(p, "/api/remote/3/runners/details")},
            alive: p.run("S.runners[0].alive"), ...state(p)};
  },

  // another task's log is asked at once, the one left never shows under it
  async logs() {
    const old = gate();
    const p = await page({search: "?studio=3", storage: {"runner@3": "/b"}, routes: (u) => (
      u.includes("/tasks/log?id=7&") ? old.p : u.includes("/tasks/log?id=8&") ? [{event: "eight"}] : undefined)});
    p.run("openTask(7); loadLog()");
    await flush();
    p.run("openTask(8); loadLog()");
    await flush();
    old.open([{event: "seven"}]);
    await flush();
    return {task: p.run("S.task"), log: p.run("S.log")};
  },

  // every read of what the page shows that fails is in the summary, named, until it is read again or left
  async failures() {
    let statusDown = true;
    const p = await page({search: "?studio=3", storage: {"runner@3": "/b"}, routes: (u) => {
      if (u.startsWith("/api/remote/3/status?")) return statusDown ? {error: "B does not answer: timed out"} : {};
      if (u.startsWith("/api/remote/3/tests?")) return {tests: {error: "timed out"}};
      if (u.startsWith("/api/remote/3/tasks/log?")) return {error: "no task 7"};
      return undefined;
    }});
    const out = {pipeline: state(p).summary, pipelineBody: html(p, "body")};
    statusDown = false;
    p.run("S.pipeline = null; loadPipeline()");
    await flush();
    out.recovered = state(p).summary;
    p.run('setTab("tests")');
    await flush();
    out.tests = state(p).summary;
    p.run('setTab("overview"); openTask(7); loadLog()');
    await flush();
    out.log = state(p).summary;
    p.run("closeTask()");
    out.closed = state(p).summary;
    return out;
  },

  // a tasks command failing on the runner (inside a good answer) and details not read: the last read stays, marked
  async lastRead() {
    let down = false;
    const p = await page({search: "?studio=3&tab=overview", storage: {"runner@3": "/b"}, routes: (u) => {
      if (u.startsWith("/api/remote/3/tasks?")) return down ? {tasks: {error: "timed out"}, statuses: {statuses: []}}
        : {tasks: [{id: 7, status: "open", deps: [], labels: [], areas: [], type: "t", title: "seven"}], statuses: {statuses: ["open"]}};
      if (u.startsWith("/api/remote/3/runners/details?")) return down ? {error: "B does not answer: reset"}
        : {status: {runs: [{task: 7, title: "seven", backend: "x", seconds: 5}]}, events: [], problems: [{text: "p", time: null, source: "s"}]};
      return undefined;
    }});
    down = true;
    p.run("loadTasks(); loadDetail()");
    await flush();
    const out = {...state(p), tasks: p.run("everyTask().map((t) => t.id)"), running: p.run("[...S.running.keys()]"), body: html(p, "body")};
    const never = await page({search: "?studio=3&tab=problems", storage: {"runner@3": "/b"},
                              routes: (u) => (u.startsWith("/api/remote/3/runners/details?") ? {error: "B does not answer: reset"} : undefined)});
    return {...out, neverRead: html(never, "body")};
  },

  // the tasks of a remote not read (the proxy's 502) while its runners are: said in the summary and above the table,
  // never "no tasks"
  async tasksFail() {
    const p = await page({search: "?studio=3&tab=tasks", storage: {"runner@3": "/b"},
                          routes: (u) => (u.startsWith("/api/remote/3/tasks") ? {error: "B does not answer: timed out"} : undefined)});
    return {...state(p), errs: html(p, "errs"), view: html(p, "view")};
  },
};

SCENARIOS[process.argv[2]]().then((r) => console.log(JSON.stringify(r)), (e) => { console.error(e); process.exit(1); });
