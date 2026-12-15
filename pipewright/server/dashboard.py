"""The single-page dashboard served at ``GET /``.

The page is plain HTML with inline CSS and JavaScript and talks to the JSON
API: it lists pipelines (with a button to start a run), recent runs
(refreshed from the ``/api/events`` stream), catalog datasets with a preview,
and has a SQL console over catalog datasets.  When the server requires a
token the page asks for it once and keeps it in ``localStorage``.
"""

from __future__ import annotations

from functools import lru_cache

from ..util import Template

PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }}</title>
<style>
:root { --fg: #1d232b; --muted: #66707c; --line: #dde2e8; --bg: #f6f7f9; --card: #fff; --accent: #2f6fd6;
        --ok: #1f8a4c; --bad: #c43d3d; --warn: #b7791f; }
* { box-sizing: border-box; }
body { margin: 0; font: 14px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; color: var(--fg); background: var(--bg); }
header { display: flex; align-items: baseline; gap: 12px; padding: 14px 24px; background: var(--card); border-bottom: 1px solid var(--line); }
header h1 { font-size: 18px; margin: 0; }
header .meta { color: var(--muted); font-size: 12px; }
main { display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 16px; padding: 16px 24px; }
section { background: var(--card); border: 1px solid var(--line); border-radius: 6px; padding: 12px 16px; overflow: auto; }
section.wide { grid-column: 1 / -1; }
h2 { font-size: 14px; margin: 0 0 8px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); }
table { border-collapse: collapse; width: 100%; font-size: 13px; }
th, td { text-align: left; padding: 4px 8px; border-bottom: 1px solid var(--line); white-space: nowrap; }
th { font-weight: 600; color: var(--muted); }
td.num { text-align: right; font-variant-numeric: tabular-nums; }
.status { font-weight: 600; }
.status.success, .status.succeeded { color: var(--ok); }
.status.failed, .status.error { color: var(--bad); }
.status.running, .status.queued { color: var(--warn); }
button { font: inherit; padding: 3px 10px; border: 1px solid var(--accent); background: var(--accent); color: #fff; border-radius: 4px; cursor: pointer; }
button.link { background: none; color: var(--accent); border: none; padding: 0; }
textarea { width: 100%; min-height: 84px; font: 13px/1.4 ui-monospace, Menlo, monospace; padding: 8px; border: 1px solid var(--line); border-radius: 4px; }
.error { color: var(--bad); white-space: pre-wrap; }
.muted { color: var(--muted); }
#events { font: 12px/1.4 ui-monospace, Menlo, monospace; max-height: 180px; overflow: auto; margin: 0; }
</style>
</head>
<body>
<header><h1>{{ title }}</h1><span class="meta">version {{ version }} &middot; <span id="conn">connecting&hellip;</span></span></header>
<main>
  <section><h2>Pipelines</h2><div id="pipelines" class="muted">loading&hellip;</div></section>
  <section><h2>Recent runs</h2><div id="runs" class="muted">loading&hellip;</div></section>
  <section><h2>Datasets</h2><div id="datasets" class="muted">loading&hellip;</div></section>
  <section><h2>Run events</h2><pre id="events" class="muted"></pre></section>
  <section class="wide"><h2>SQL console</h2>
    <textarea id="sql" spellcheck="false" placeholder="SELECT * FROM my_dataset LIMIT 10"></textarea>
    <p><button id="run-sql">Run query</button> <span id="sql-meta" class="muted"></span></p>
    <div id="sql-result"></div>
  </section>
</main>
<script>
"use strict";
const tokenKey = "pipewright.token";
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v === null || v === undefined ? "" : v).replace(/[&<>"']/g, (c) => "&#" + c.charCodeAt(0) + ";");

async function api(path, options) {
  options = options || {};
  const headers = Object.assign({"Content-Type": "application/json"}, options.headers || {});
  const token = localStorage.getItem(tokenKey);
  if (token) headers["Authorization"] = "Bearer " + token;
  const response = await fetch(path, Object.assign({}, options, {headers: headers}));
  if (response.status === 401) {
    const entered = prompt("This server needs an access token:");
    if (entered) { localStorage.setItem(tokenKey, entered); return api(path, options); }
  }
  const data = await response.json();
  if (!response.ok) throw new Error((data.error && data.error.message) || response.statusText);
  return data;
}

function table(columns, rows, render) {
  if (!rows.length) return '<p class="muted">nothing yet</p>';
  const head = columns.map((c) => "<th>" + esc(c) + "</th>").join("");
  const body = rows.map((row) => "<tr>" + columns.map((c) => render(row, c)).join("") + "</tr>").join("");
  return "<table><thead><tr>" + head + "</tr></thead><tbody>" + body + "</tbody></table>";
}

const cell = (value) => '<td class="' + (typeof value === "number" ? "num" : "") + '">' + esc(value) + "</td>";
const statusCell = (value) => '<td><span class="status ' + esc(value) + '">' + esc(value) + "</span></td>";

async function loadPipelines() {
  const data = await api("/api/pipelines");
  $("pipelines").innerHTML = table(["name", "steps", "description", ""], data.pipelines, (p, c) => {
    if (c === "") return p.error ? '<td class="error">' + esc(p.error) + "</td>" : '<td><button data-run="' + esc(p.name) + '">Run</button></td>';
    return cell(p[c]);
  });
}

async function loadRuns() {
  const data = await api("/api/runs?limit=15");
  const rows = data.active.concat(data.runs.filter((r) => !data.active.some((a) => a.run_id === r.run_id)));
  $("runs").innerHTML = table(["run_id", "pipeline", "status", "duration"], rows, (r, c) =>
    c === "status" ? statusCell(r.status) : cell(c === "duration" && typeof r.duration === "number" ? r.duration.toFixed(3) + "s" : r[c]));
}

async function loadDatasets() {
  const data = await api("/api/datasets");
  $("datasets").innerHTML = table(["name", "format", "owner", "tags", ""], data.datasets, (d, c) =>
    c === "" ? '<td><button class="link" data-preview="' + esc(d.name) + '">preview</button></td>' : cell(Array.isArray(d[c]) ? d[c].join(", ") : d[c]));
}

function showResult(data, meta) {
  const columns = data.columns.map((c) => c.name);
  $("sql-result").innerHTML = table(columns, data.rows, (row, c) => cell(row[c]));
  $("sql-meta").textContent = meta + " - " + data.row_count + " rows" + (data.truncated ? " (truncated)" : "");
}

async function runQuery() {
  $("sql-meta").textContent = "running...";
  try {
    const data = await api("/api/query", {method: "POST", body: JSON.stringify({sql: $("sql").value})});
    showResult(data, "tables: " + (data.tables.join(", ") || "none") + ", " + (data.elapsed * 1000).toFixed(1) + " ms");
  } catch (err) {
    $("sql-meta").textContent = "";
    $("sql-result").innerHTML = '<p class="error">' + esc(err.message) + "</p>";
  }
}

document.addEventListener("click", async (event) => {
  const target = event.target;
  try {
    if (target.dataset.run) {
      const data = await api("/api/pipelines/" + encodeURIComponent(target.dataset.run) + "/runs", {method: "POST", body: "{}"});
      logEvent("started " + data.run_id);
      loadRuns();
    } else if (target.dataset.preview) {
      const data = await api("/api/datasets/" + encodeURIComponent(target.dataset.preview) + "/preview?rows=50");
      showResult(data, "preview of " + target.dataset.preview);
    }
  } catch (err) { logEvent("error: " + err.message); }
});

function logEvent(text) {
  const box = $("events");
  box.textContent = (new Date().toLocaleTimeString() + "  " + text + "\n" + box.textContent).slice(0, 20000);
}

function connectEvents() {
  const token = localStorage.getItem(tokenKey);
  const source = new EventSource("/api/events" + (token ? "?token=" + encodeURIComponent(token) : ""));
  source.onopen = () => { $("conn").textContent = "live"; };
  source.onerror = () => { $("conn").textContent = "reconnecting..."; };
  source.onmessage = () => {};
  ["run.started", "run.finished", "run.error", "step.finished", "step.failed"].forEach((kind) => {
    source.addEventListener(kind, (message) => {
      const data = JSON.parse(message.data);
      logEvent(kind + " " + data.pipeline + (data.step ? "/" + data.step : "") + (data.status ? " " + data.status : "") + (data.error ? " - " + data.error : ""));
      if (kind.startsWith("run.")) { loadRuns(); loadDatasets(); }
    });
  });
}

$("run-sql").addEventListener("click", runQuery);
$("sql").addEventListener("keydown", (event) => { if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) runQuery(); });
Promise.all([loadPipelines(), loadRuns(), loadDatasets()]).catch((err) => logEvent("error: " + err.message)).then(connectEvents);
</script>
</body>
</html>
"""


@lru_cache(maxsize=1)
def _template() -> Template:
    return Template(PAGE, name="dashboard.html", strict=True)


def render_dashboard(*, title: str = "pipewright", version: str = "") -> str:
    """The dashboard HTML for a server called ``title``."""
    return _template().render({"title": title, "version": version})
