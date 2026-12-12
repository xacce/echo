// The Pipeline tab without the DOM: `echo status --json` laid out in its three blocks, in work -> done, not in dev
// -> in dev, not in a version, and each item's cells, so node can run them (tests/test_studio.py). Every word is the
// JSON's: core owns the block summaries, holds, the `where` line and the hung items; this file only says where they
// go and draws them.
const pstr = (v) => (v === null || v === undefined ? "" : String(v));
const pday = (v) => pstr(v).slice(0, 10);
const pnow = (...xs) => xs.filter((x) => x !== null && x !== undefined && x !== "").join(": ");

function pcard(it, meta = true) {
  const p = it.progress;
  return {
    kind: "card", id: pstr(it.id), title: pstr(it.title),
    progress: p && Number(p.total) > 0 ? {done: Number(p.done) || 0, total: Number(p.total)} : null,
    now: pnow(it.state, it.detail), branch: meta ? pstr(it.branch) : "", date: meta ? pday(it.since) : "",
    link: pstr(it.link),
  };
}

function pbranch(it) {
  return {kind: "branch", title: pstr(it.branch), unit: pstr(it.unit), date: pday(it.since)};
}

function pcommit(c) {
  return {kind: "commit", id: pstr(c.id), title: pstr(c.title), date: pday(c.since),
          items: (Array.isArray(c.items) ? c.items : []).map((it) => ({detail: pstr(it.detail), link: pstr(it.link)}))};
}

function pmigration(m) {
  return {kind: "migration", id: pstr(m.id), title: pstr(m.title), bump: pstr(m.bump)};
}

// The three blocks and the problems, from the status JSON alone. `commits[i].items` is core's hang of the reporters'
// `dev` items on the commit they name; `items` holds only the unhung ones. No title, summary, hold or line is made
// here: core owns every word.
function pipelineModel(data) {
  if (!data || typeof data !== "object") return {error: "Studio got no answer from `echo status --json`"};
  if (data.error) return {error: pstr(data.error)};
  if (data.missing) return {missing: true};
  const work = data.in_work || {}, lacked = data.not_in_dev || {}, dev = data.in_dev || {};
  const report = dev.staging_report || {};
  const inDev = [
    ...(Array.isArray(dev.commits) ? dev.commits : []).map(pcommit),
    ...(Array.isArray(dev.migrations) ? dev.migrations : []).map(pmigration),
    ...(Array.isArray(dev.items) ? dev.items : []).map((it) => pcard(it, true)),
  ];
  if (Array.isArray(report.items) && report.items.length) {
    inDev.push({kind: "heading", title: pstr(report.label)});
    inDev.push(...report.items.map((it) => pcard(it, true)));
  }
  const columns = [
    {key: "work", title: pstr(work.title), summary: pstr(work.summary), where: "",
     items: (Array.isArray(work.items) ? work.items : []).map((it) => pcard(it, false)), hold: pstr(work.hold)},
    {key: "not-in-dev", title: pstr(lacked.title), summary: pstr(lacked.summary), where: "",
     items: (Array.isArray(lacked.items) ? lacked.items : []).map(pbranch), hold: pstr(lacked.hold)},
    {key: "in-dev", title: pstr(dev.title), summary: pstr(dev.summary), where: pstr(dev.where),
     items: inDev, hold: pstr(dev.hold)},
  ];
  return {columns, problems: Array.isArray(data.problems) ? data.problems.map(pstr) : []};
}

function pbar(p) {
  if (!p) return "";
  return `<div class="pbar"><i style="width:${Math.round(100 * p.done / p.total)}%"></i></div>` +
    `<span class="dim">${p.done}/${p.total}</span>`;
}

// h: the page's esc (it lives in studio.js, with the DOM's world).
function pipelineItem(it, h) {
  const title = (it.id ? `<span class="mono">${h.esc(it.id)}</span> ` : "") + h.esc(it.title);
  if (it.kind === "heading") return `<div class="pipe-heading dim mono">${h.esc(it.title)}:</div>`;
  if (it.kind === "branch") return `<div class="pipe-card"><div class="pipe-title mono">${h.esc(it.title)}</div>
    ${it.unit ? `<div>${h.esc(it.unit)}</div>` : ""}${it.date ? `<div class="dim">${h.esc(it.date)}</div>` : ""}</div>`;
  if (it.kind === "commit") return `<div class="pipe-card"><div class="pipe-title">${title}</div>
    <div class="dim mono">${h.esc(it.id)}${it.date ? ` · ${h.esc(it.date)}` : ""}</div>
    ${it.items.map((x) => `${x.detail ? `<div>${h.esc(x.detail)}</div>` : ""}
      ${x.link ? `<a href="${h.esc(x.link)}" target="_blank" rel="noopener">PR</a>` : ""}`).join("")}</div>`;
  if (it.kind === "migration") return `<div class="pipe-card"><div class="pipe-title mono">${h.esc(it.id)}</div>
    <div>${h.esc(it.title)}</div>${it.bump ? `<div class="dim">${h.esc(it.bump)}</div>` : ""}</div>`;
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
      <header><h3>${h.esc(c.title)}</h3><span class="dim">${h.esc(c.summary)}</span></header>
      ${c.where ? `<div class="pipe-where dim mono">${h.esc(c.where)}</div>` : ""}
      <div class="pipe-items">${c.items.map((it) => pipelineItem(it, h)).join("")}</div>
      <div class="pipe-hold"><span class="dim">hold:</span> ${h.esc(c.hold)}</div></section>`).join("");
  const problems = model.problems.length
    ? `<section class="part problems">${model.problems.map((p) => `<div>! ${h.esc(p)}</div>`).join("")}</section>` : "";
  return `<div class="pipe-bar"><button data-pipe-refresh>Refresh</button>
      <span class="dim">read from this project's <span class="mono">echo status --json</span>; Studio gathers nothing
      of its own. It refreshes when the tab opens and when you press Refresh.</span></div>
    <div class="pipeline">${columns}</div>${problems}`;
}

if (typeof module !== "undefined") {
  module.exports = {pipelineModel, pipelinePage, pipelineItem, pcard, pbranch, pcommit, pmigration};
}
