// The studio switcher without the DOM, so node can run it (tests/test_studio.py): which Studio the page shows (this
// machine's or a remote one, through this Studio's proxy), the header's switcher and its add form.

// The page's API path for the Studio shown: a remote one's goes through `/api/remote/<id>/`; `studio` null: this one.
function apiPath(path, studio) {
  if (!studio || !path.startsWith("/api/")) return path;
  return `/api/remote/${encodeURIComponent(studio)}/${path.slice("/api/".length)}`;
}

// The URL always names the Studio shown (`?studio=<id>`, this machine's `local`), so a tab reloads what it showed
// whatever another tab picked since; storage (shared by every tab) only when the URL names none.
const LOCAL = "local";
const studioFromUrl = (param, stored) => (param !== null && param !== undefined ? (param && param !== LOCAL ? param : null) : stored || null);
const studioParam = (studio) => studio || LOCAL;

// The runner picked last, one per Studio: a remote's runners are not this machine's.
const runnerKey = (studio) => (studio ? `runner@${studio}` : "runner");

const studioName = (remotes, studio) => {
  if (!studio) return "This machine";
  const r = remotes.find((x) => String(x.id) === String(studio));
  return r ? r.name || r.url : `studio ${studio}`;  // not in the list read (yet)
};

// The header: `This machine | <remote> × | ... | + Add`, the add form while `form` is set ({url, token, name,
// error, busy}: what was typed survives a redraw) and `note`, an error of the remotes themselves (not read, not removed).
function studioBar(remotes, studio, form, h, note) {
  const on = (id) => (String(id || "") === String(studio || "") ? "on" : "");
  const tabs = [`<button class="studio ${on(null)}" data-studio="">This machine</button>`,
    ...remotes.map((r) => `<span class="studio-remote"><button class="studio ${on(r.id)}" data-studio="${h.esc(r.id)}" title="${h.esc(r.url)}">${h.esc(r.name || r.url)}</button><button class="studio-x" data-remove="${h.esc(r.id)}" title="Remove ${h.esc(r.name || r.url)}">×</button></span>`),
    `<button class="studio" data-add ${form ? "disabled" : ""}>+ Add</button>`];
  const add = form ? `<form class="add-studio" data-add-form>
      <input name="url" value="${h.esc(form.url || "")}" placeholder="Address: host:port or http://host:port" required autocomplete="off">
      <input name="token" type="password" value="${h.esc(form.token || "")}" placeholder="Token (studio share prints it there)" required autocomplete="off">
      <input name="name" value="${h.esc(form.name || "")}" placeholder="Name (optional)" autocomplete="off">
      <button class="primary" type="submit" ${form.busy ? "disabled" : ""}>${form.busy ? "Checking…" : "Add"}</button>
      <button type="button" data-add-cancel>Cancel</button>
      ${form.error ? `<span class="err">${h.esc(form.error)}</span>` : ""}</form>` : "";
  return `<div class="studios">${tabs.join("")}${note ? `<span class="err">${h.esc(note)}</span>` : ""}</div>${add}`;
}

if (typeof module !== "undefined") module.exports = {apiPath, runnerKey, studioName, studioBar, studioFromUrl, studioParam, LOCAL};
