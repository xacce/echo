// The Pipeline tab without the DOM: `echo status --json` laid out in four columns, chains -> dev -> staging ->
// version, and each item's cells, so node can run them (tests/test_studio.py). Nothing is gathered or decided
// here: every word comes from the JSON core and the bundles print; this file only says where it goes.
const PIPE_STAGES = [
  {key: "chains", title: "Chains", note: "in work"},
  {key: "dev", title: "Dev", note: "done, not in dev"},
  {key: "staging", title: "Staging", note: "in dev, not in a version"},
  {key: "version", title: "Version", note: "the next release"},
];

const pstr = (v) => (v === null || v === undefined ? "" : String(v));
const pday = (v) => pstr(v).slice(0, 10);
const pnow = (...xs) => xs.filter((x) => x !== null && x !== undefined && x !== "").join(": ");

function pcard(it) {
  const p = it.progress;
  return {
    kind: "card", id: pstr(it.id), title: pstr(it.title),
    progress: p && Number(p.total) > 0 ? {done: Number(p.done) || 0, total: Number(p.total)} : null,
    now: pnow(it.state, it.detail), branch: pstr(it.branch), date: pday(it.since), link: pstr(it.link),
  };
}

function pbranch(it) {
  return {kind: "branch", title: pstr(it.branch), unit: pstr(it.unit), date: pday(it.since)};
}

function pcommit(c, it) {
  return {kind: "commit", id: pstr(c.id), title: pstr(c.title), date: pday(c.since),
          detail: pstr(it && it.detail), link: pstr(it && it.link)};
}

function pmigration(m) {
  return {kind: "migration", id: pstr(m.id), title: pstr(m.title), bump: pstr(m.bump)};
}

function pversion(dev) {
  if (!dev.version && !dev.next) return null;
  return {kind: "version", title: dev.version ? `v${dev.version}` : "no version yet",
          next: dev.next ? `next ${dev.next}` : ""};
}

function pdevHold(lacked) {
  if (lacked.items === null || lacked.items === undefined) {
    return `unknown${lacked.dev ? ": see the problems" : ", no dev branch"}`;
  }
  if (!lacked.items.length) return `none, every branch is in ${pstr(lacked.dev) || "dev"}`;
  return `${lacked.items.length} branch(es) ${pstr(lacked.dev) || "dev"} lacks`;
}

function pversionHold(report) {
  const holds = Array.isArray(report.holds) ? report.holds : [];
  return holds.length ? `held: ${holds.join("; ")}` : "nothing holds it";
}

// The four columns and the problems, from the status JSON alone. A reporter's `dev` item that names one of core's
// commits hangs its detail and link on that commit's line instead of becoming a card of its own (as the text does).
function pipelineModel(data) {
  if (!data || typeof data !== "object") return {error: "Studio got no answer from `echo status --json`"};
  if (data.error) return {error: pstr(data.error)};
  if (data.missing) return {missing: true};
  const work = data.in_work || {}, lacked = data.not_in_dev || {}, dev = data.in_dev || {};
  const items = Array.isArray(dev.items) ? dev.items : [];
  const commits = Array.isArray(dev.commits) ? dev.commits : [];
  const commitIds = new Set(commits.map((c) => pstr(c.commit)));
  const hang = new Map(items.filter((it) => it.commit && commitIds.has(pstr(it.commit)))
    .map((it) => [pstr(it.commit), it]));
  const staging = commits.map((c) => pcommit(c, hang.get(pstr(c.commit))));
  staging.push(...items.filter((it) => !(it.commit && commitIds.has(pstr(it.commit)))).map(pcard));
  const report = dev.staging_report || {};
  const version = [];
  const v = pversion(dev);
  if (v) version.push(v);
  for (const m of (Array.isArray(dev.migrations) ? dev.migrations : [])) version.push(pmigration(m));
  for (const it of (Array.isArray(report.items) ? report.items : [])) version.push(pcard(it));
  const columns = [
    {key: "chains", title: "Chains", note: "in work",
     items: (Array.isArray(work.items) ? work.items : []).map(pcard),
     hold: pstr(work.hold), empty: pstr(work.summary) || "nothing in work"},
    {key: "dev", title: "Dev", note: "done, not in dev",
     items: (Array.isArray(lacked.items) ? lacked.items : []).map(pbranch), hold: pdevHold(lacked),
     empty: lacked.items === null || lacked.items === undefined ? "" : "nothing waiting for dev"},
    {key: "staging", title: "Staging", note: "in dev, not in a version", items: staging,
     hold: pstr(dev.hold), empty: pstr(dev.summary) || "nothing in dev"},
    {key: "version", title: "Version", note: "the next release", items: version, hold: pversionHold(report),
     empty: dev.version_known ? "no version yet" : "version unknown"},
  ];
  return {columns, problems: Array.isArray(data.problems) ? data.problems.map(pstr) : []};
}

function pbar(p) {
  if (!p) return "";
  return `<div class="pbar"><i style="width:${Math.round(100 * p.done / p.total)}%"></i></div>` +
    `<span class="dim">${p.done}/${p.total}</span>`;
}

// h: the page's esc and ago (they live in studio.js, with the DOM's world).
function pipelineItem(it, h) {
  const title = (it.id ? `<span class="mono">${h.esc(it.id)}</span> ` : "") + h.esc(it.title);
  if (it.kind === "branch") return `<div class="pipe-card"><div class="pipe-title mono">${h.esc(it.title)}</div>
    ${it.unit ? `<div>${h.esc(it.unit)}</div>` : ""}${it.date ? `<div class="dim">${h.esc(it.date)}</div>` : ""}</div>`;
  if (it.kind === "commit") return `<div class="pipe-card"><div class="pipe-title">${title}</div>
    <div class="dim mono">${h.esc(it.id)}${it.date ? ` · ${h.esc(it.date)}` : ""}</div>
    ${it.detail ? `<div>${h.esc(it.detail)}</div>` : ""}
    ${it.link ? `<a href="${h.esc(it.link)}" target="_blank" rel="noopener">PR</a>` : ""}</div>`;
  if (it.kind === "migration") return `<div class="pipe-card"><div class="pipe-title mono">${h.esc(it.id)}</div>
    <div>${h.esc(it.title)}</div>${it.bump ? `<div class="dim">${h.esc(it.bump)}</div>` : ""}</div>`;
  if (it.kind === "version") return `<div class="pipe-card"><div class="pipe-title">${h.esc(it.title)}</div>
    ${it.next ? `<div class="dim">${h.esc(it.next)}</div>` : ""}</div>`;
  return `<div class="pipe-card"><div class="pipe-title">${title}</div>
    ${pbar(it.progress)}${it.now ? `<div>${h.esc(it.now)}</div>` : ""}
    ${it.branch ? `<div class="dim mono">${h.esc(it.branch)}</div>` : ""}
    ${it.date ? `<div class="dim">${h.esc(it.date)}</div>` : ""}
    ${it.link ? `<a href="${h.esc(it.link)}" target="_blank" rel="noopener">PR</a>` : ""}</div>`;
}

function pipelinePage(model, h) {
  if (model.error) return `<section class="part err">${h.esc(model.error)}</section>`;
  if (model.missing) return `<div class="empty dim">The project folder is gone.</div>`;
  const columns = model.columns.map((c) => `<section class="pipe-col" data-col="${h.esc(c.key)}">
      <header><h3>${h.esc(c.title)}</h3><span class="dim">${h.esc(c.note)}</span></header>
      <div class="pipe-items">${c.items.length ? c.items.map((it) => pipelineItem(it, h)).join("")
        : `<div class="pipe-empty dim">${h.esc(c.empty)}</div>`}</div>
      <div class="pipe-hold"><span class="dim">hold:</span> ${h.esc(c.hold)}</div></section>`).join("");
  const problems = model.problems.length
    ? `<section class="part problems">${model.problems.map((p) => `<div>! ${h.esc(p)}</div>`).join("")}</section>` : "";
  return `<div class="pipe-bar"><button data-pipe-refresh>Refresh</button>
      <span class="dim">read from this project's <span class="mono">echo status --json</span>; Studio gathers nothing
      of its own. It refreshes when the tab opens and when you press Refresh.</span></div>
    <div class="pipeline">${columns}</div>${problems}`;
}

if (typeof module !== "undefined") {
  module.exports = {PIPE_STAGES, pipelineModel, pipelinePage, pipelineItem, pcard, pbranch, pcommit, pmigration};
}
