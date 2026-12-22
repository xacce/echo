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

// the page with `search` and `storage`; `routes(path, body)`: an answer, a promise of one, or a thrown error
async function page({search = "", storage = {}, routes = () => undefined}) {
  const store = {...storage}, calls = [];
  const ctx = {
    document: {getElementById: (() => { const els = {}; return (id) => (els[id] ||= element()); })(),
               querySelectorAll: () => [], querySelector: () => null, addEventListener() {}, hidden: false},
    location: {search, pathname: "/"},
    history: {replaceState(a, b, u) { ctx.lastUrl = u; }},
    localStorage: {getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); },
                   removeItem: (k) => { delete store[k]; }},
    URLSearchParams, console, confirm: () => true, setInterval: () => 0, setTimeout: () => 0,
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
      const value = await answer;
      if (value instanceof Error) throw value;
      return {json: async () => value};
    },
  };
  vm.createContext(ctx);
  for (const f of FILES) vm.runInContext(fs.readFileSync(path.join(STATIC, f), "utf8"), ctx, {filename: f});
  await flush();
  return {ctx, store, calls, run: (code) => vm.runInContext(code, ctx)};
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

  // the runner picked, its Studio not answering when the page opens: drawn and read on the first list that has it
  async offline() {
    let down = true;
    const p = await page({search: "?studio=3", storage: {"runner@3": "/b"},
                          routes: (u) => (u === "/api/remote/3/runners" && down ? new Error("down") : undefined)});
    const before = {...state(p), status: asked(p, "/api/remote/3/status")};
    down = false;
    p.run("loadList()");
    await flush();
    return {before, after: {...state(p), status: asked(p, "/api/remote/3/status")}};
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

  // the tasks of a remote not read (the proxy's 502) while its runners are: said in the summary and above the table,
  // never "no tasks"
  async tasksFail() {
    const p = await page({search: "?studio=3&tab=tasks", storage: {"runner@3": "/b"},
                          routes: (u) => (u.startsWith("/api/remote/3/tasks") ? {error: "B does not answer: timed out"} : undefined)});
    return {...state(p), errs: html(p, "errs"), view: html(p, "view")};
  },
};

SCENARIOS[process.argv[2]]().then((r) => console.log(JSON.stringify(r)), (e) => { console.error(e); process.exit(1); });
