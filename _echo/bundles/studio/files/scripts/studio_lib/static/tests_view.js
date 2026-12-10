// The tests tab without the DOM: sorting and the cells of a row, so node can run them (tests/test_studio.py).
// A project's tests bundle may be older than Studio: a field it does not know is undefined, never null (null is
// "known: none"). Fields from tests 10 on: group, group_size, last. From tests 9 on: actuality, branch.
const TEST_SPEEDS = ["fast", "medium", "slow", "very-slow"];
const TEST_STATES = ["failed", "stale", "never", "missing", "skipped", "passed"];  // the least proven first
const TEST_COLS = {  // key: [header, sort value]
  id: ["Test", (t) => t.id],
  group: ["Group", (t) => t.group_size > 1 ? t.group : ""],  // the cell is blank for a test alone: so is its sort value
  speed: ["Speed", (t) => t.speed ? TEST_SPEEDS.indexOf(t.speed) : TEST_SPEEDS.length],
  state: ["State", (t) => TEST_STATES.indexOf(t.state)],
  actuality: ["Actuality", (t) => t.actuality ?? -1],
  last: ["Last run", (t) => t.last === undefined ? -1 : t.last === null ? 0 : Date.parse(t.last.at) || 1],  // at: local time
  tags: ["Tags", (t) => (t.tags || []).join(" ")],
};

function sortTests(list, key, dir) {
  const get = TEST_COLS[key][1];
  return list.map((t, i) => [t, i]).sort(([a, i], [b, j]) => {
    const x = get(a), y = get(b);
    return (x < y ? -1 : x > y ? 1 : 0) * dir || i - j;  // ties keep the list's order
  }).map(([t]) => t);
}

const sameValues = (list, key) => list.every((t) => TEST_COLS[key][1](t) === TEST_COLS[key][1](list[0]));

// The tab's order until a header is clicked: the least actual on dev first; while actuality tells nothing (all
// equal: nothing merged into dev yet), the least recently run.
const autoSort = (list) => [sameValues(list, "actuality") ? "last" : "actuality", 1];

const testBranch = (list) => (list.find((t) => t.branch !== undefined) || {}).branch ?? null;
const testsFromOlderBundle = (list) => list.filter((t) => t.last === undefined).length;

function testCells(t) {
  const last = t.last === undefined ? {kind: "unknown"} : t.last === null ? {kind: "never"}
    : {kind: "run", result: t.last.result, at: t.last.at, commit: String(t.last.commit).slice(0, 10)};
  return {
    group: t.group_size > 1 ? t.group : "", groupSize: t.group_size > 1 ? t.group_size : 0,
    speed: !t.speed ? "new" : t.median === null || t.median === undefined ? t.speed : `${t.speed} ${t.median.toFixed(2)}s`,
    state: t.state, actuality: t.actuality === undefined ? null : Number(t.actuality).toFixed(2), last,
  };
}

// h: the page's esc, pill and ago (they live in studio.js, with the DOM's world).
function testRow(t, h) {
  const c = testCells(t), l = c.last;
  const last = l.kind === "run" ? `${h.pill(l.result)} ${h.esc(h.ago(l.at))} <span class="mono">${h.esc(l.commit)}</span>`
    : l.kind === "never" ? "never run" : `<span title="this project's tests bundle is older than Studio: upgrade it">unknown</span>`;
  return `<tr><td class="mono">${h.esc(t.id)}${(t.problems || []).length ? `<div class="dim" style="color:#ef4444">${h.esc(t.problems.join("; "))}</div>` : ""}</td>
    <td class="dim mono">${h.esc(c.group)}${c.groupSize ? `<div>${c.groupSize} tests</div>` : ""}</td>
    <td>${h.esc(c.speed)}</td><td>${h.pill(c.state)}</td>
    <td>${c.actuality ?? `<span class="dim">unknown</span>`}</td>
    <td class="dim">${last}</td>
    <td>${(t.tags || []).map((x) => `<span class="tag">${h.esc(x)}</span>`).join("")}</td></tr>`;
}

// The tab's body for a non-empty list sorted by [key, dir].
function testsPage(list, [key, dir], h) {
  const counts = {}, branch = testBranch(list), old = testsFromOlderBundle(list);
  for (const t of list) counts[t.speed || "new"] = (counts[t.speed || "new"] || 0) + 1;
  const head = Object.entries(TEST_COLS).map(([k, [name]]) =>
    `<th class="sort" data-sort="${k}">${name}${k === key && !sameValues(list, k) ? (dir > 0 ? " ▲" : " ▼") : ""}</th>`).join("");
  return `<div class="count dim">${list.length} tests · ${[...TEST_SPEEDS, "new"]
      .filter((s) => counts[s]).map((s) => `${s} ${counts[s]}`).join(" · ")}
    · speed: the median of the last load-adjusted times · state: this project's code as it is now
    · actuality${branch ? ` on ${h.esc(branch)}` : ""}: 0 = not proven there yet, 1 = just run
    · last run: the newest of this project's runs of the test (all its branches and worktrees)</div>
    ${old ? `<section class="part err">${old === list.length ? "All" : old} of the tests come from a tests bundle older than Studio (no last run or group): upgrade it in the project.</section>` : ""}
    <table class="tasks"><tr>${head}</tr>${sortTests(list, key, dir).map((t) => testRow(t, h)).join("")}</table>`;
}

if (typeof module !== "undefined") module.exports = {sortTests, autoSort, sameValues, testBranch, testsFromOlderBundle, testCells, testRow, testsPage, TEST_COLS};
