"use strict";

const $ = (sel) => document.querySelector(sel);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const day = (iso) => (iso ? iso.slice(0, 10) : "—");
const MODE_LABEL = {
  bm25: "BM25", dense: "Dense", hybrid: "Hybrid (RRF)", hybrid_expanded: "Hybrid + expansion", full: "Full (reranked)",
};
const MODES = Object.keys(MODE_LABEL);
const STAGE_LABEL = { bm25: "BM25", dense: "dense", rrf: "RRF", rerank: "rerank" };
let rowSeq = 0;

const form = $("#search-form");
const results = $("#results");
const go = $("#go");
const q = $("#q");
const qError = $("#q-error");

const dataset = () => form.elements.dataset.value;
const ago = (iso) => {
  if (!iso) return "never";
  const h = (Date.now() - new Date(iso)) / 36e5;
  return h < 1 ? "under an hour ago" : h < 48 ? `${Math.round(h)} h ago` : `${Math.round(h / 24)} days ago`;
};

async function loadDatasets() {
  try {
    const list = await (await fetch("/datasets")).json();
    const live = form.querySelector("input[name=dataset][value=live]");
    live.disabled = !list.some((d) => d.dataset === "live");
    live.parentElement.title = live.disabled ? "No live snapshot yet: run python -m app.cli refresh-live" : "";
  } catch { /* the demo still works */ }
}

async function loadSnapshot() {
  const ds = dataset();
  try {
    const r = await fetch(`/datasets/${ds}/snapshot`);
    if (!r.ok) throw new Error(await r.text());
    const s = await r.json();
    const model = `<span class="mono">${esc(s.embedding_model)}@${esc(s.embedding_revision.slice(0, 8))}</span>`;
    if (ds === "demo") {
      $("#snapshot").innerHTML =
        `<strong>Demo dataset</strong> · synthetic · as of <strong>${esc(s.as_of)}</strong> (fixed clock)<br>` +
        `corpus v${esc(s.corpus_version)} · ${esc(s.passage_count)} passages · ${model}`;
      return;
    }
    const st = await (await fetch("/live/status")).json();
    const failed = st.sources.filter((x) => x.status !== "ok");
    const oldest = st.sources.map((x) => x.last_ok_at).filter(Boolean).sort()[0];
    $("#snapshot").innerHTML =
      `<strong>Live dataset</strong> · public investor feeds and Ashby boards · as of <strong>${esc(s.as_of)}</strong> (current time)<br>` +
      `corpus v${esc(s.corpus_version)} · ${esc(s.passage_count)} passages · ${st.sources.length} sources, oldest successful read ${ago(oldest)}` +
      (failed.length ? ` · <span class="badge b-bad">${failed.length} failed on the last read</span>` : "") +
      (st.review.length ? ` · ${st.review.length} announcements waiting for review` : "");
  } catch (e) {
    $("#snapshot").textContent = `Snapshot unavailable for the ${ds} dataset.`;
  }
}

async function runSearch(mode) {
  const r = await fetch("/search", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ query: q.value.trim(), mode, dataset: dataset(), include_unresolved: $("#unresolved").checked }),
  });
  if (!r.ok) {
    let msg = `Search failed (${r.status}).`;
    try { const b = await r.json(); msg += " " + (typeof b.detail === "string" ? b.detail : JSON.stringify(b.detail)); } catch {}
    throw new Error(msg);
  }
  return r.json();
}

function locationBadge(loc) {
  const cls = { match: "b-ok", unresolved: "b-warn", mismatch: "b-bad", not_requested: "b-info" }[loc.constraint_status];
  const label = {
    match: `Location matches: ${loc.reason}`,
    unresolved: `Location unresolved: ${loc.reason}`,
    not_requested: "No location filter",
    mismatch: `Location mismatch: ${loc.reason}`,
  }[loc.constraint_status];
  return `<span class="badge ${cls}">${esc(label)}</span>`;
}

function statusBadge(st) {
  if (st.board_status !== "open") return `<span class="badge b-bad">Closed on board</span>`;
  const when = `last checked ${day(st.last_successful_check)} (${st.days_since_check}d before as-of)`;
  return st.stale_check
    ? `<span class="badge b-warn">Stale check · ${esc(when)}</span>`
    : `<span class="badge b-ok">Open on official board · ${esc(when)}</span>`;
}

function excerptHtml(x) {
  const long = x.text.length > 420;
  const moved = x.fused_rank && x.stage === "rerank" ? ` (fused #${x.fused_rank})` : "";
  return `<blockquote class="excerpt${long ? " clamped" : ""}">
    <div class="excerpt-meta">
      <span>${esc(x.section_heading || "Whole description")}</span>
      <span class="mono">${esc(STAGE_LABEL[x.stage])} #${x.rank}${moved} · score ${x.score.toFixed(4)}</span>
      <span class="mono">${esc(x.passage_id)}</span>
    </div>
    <p>${esc(x.text)}</p>
    ${x.found_by ? `<div class="found-by">Found by ${x.found_by.map(esc).join(", ")}</div>` : ""}
    ${long ? `<button type="button" class="more" aria-expanded="false">Show full passage</button>` : ""}
  </blockquote>`;
}

function cardHtml(c) {
  const f = c.funding;
  const corr = (f.corroborating || []).map((s) =>
    `<a href="${esc(s.url)}" rel="noopener" target="_blank">${esc(s.title)}</a>`).join("; ");
  const unresolved = c.unresolved_constraints.map((u) => `${esc(u.constraint)}: ${esc(u.reason)}`).join("; ");
  return `<article class="card" aria-labelledby="t-${esc(c.vacancy_id)}">
    <div class="card-head">
      <span class="rank">#${c.rank}</span>
      <h3 id="t-${esc(c.vacancy_id)}">${esc(c.title)}</h3>
      <span class="company">${esc(c.company.name)} · <span class="mono">${esc(c.company.domain)}</span></span>
    </div>
    <div class="badges">${locationBadge(c.location)}${statusBadge(c.status)}</div>
    ${c.excerpts.map(excerptHtml).join("")}
    <dl class="facts">
      <dt>Funding</dt>
      <dd>${esc([f.stage, f.amount].filter(Boolean).join(" · ") || "Round")} announced ${esc(f.announced_on)} —
        <a href="${esc(f.source_url)}" rel="noopener" target="_blank">${esc(f.source_title)}</a>
        ${corr ? `<br><span class="muted">Also reported: ${corr}</span>` : ""}</dd>
      <dt>Timing</dt><dd>${esc(c.status.timing)}</dd>
      <dt>Location stated</dt><dd>${esc(c.location.stated || "Not stated in the posting")}</dd>
      ${unresolved ? `<dt>Unresolved</dt><dd>${unresolved}</dd>` : ""}
    </dl>
    <div class="links">
      <a class="apply" href="${esc(c.apply_url)}" rel="noopener" target="_blank">Apply on employer's board</a>
      <a href="${esc(c.listing_url)}" rel="noopener" target="_blank">View listing</a>
    </div>
  </article>`;
}

// A table of passages, each passage id toggling a row with its original text underneath.
function passageTable(rows, head, cells, passages) {
  const n = head.length + 2;
  const body = rows.map((c) => {
    const p = passages[c.passage_id] || {};
    const id = `pt-${++rowSeq}`;
    return `<tr>${cells(c).map((v) => `<td class="num">${v}</td>`).join("")}
      <td>${esc(p.vacancy_title || c.vacancy_id)}</td>
      <td class="num"><button type="button" class="psg-toggle" aria-expanded="false" aria-controls="${id}">
        <span class="chev" aria-hidden="true">▸</span>${esc(c.passage_id)}</button></td></tr>
    <tr class="psg-row" id="${id}" hidden><td colspan="${n}">
      <blockquote class="excerpt">
        <div class="excerpt-meta"><span>${esc(p.section_heading || "Whole description")}</span>
          <span class="mono">${esc((p.text || "").length)} chars · original text, as cited</span></div>
        <p>${esc(p.text)}</p>
      </blockquote></td></tr>`;
  }).join("");
  return `<div class="table-wrap"><table><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}
    <th>Vacancy</th><th>Passage</th></tr></thead><tbody>${body}</tbody></table></div>`;
}

function changeCell(d) {
  if (!d) return `<span class="muted">=</span>`;
  return d > 0 ? `<span class="up">↑${d}</span>` : `<span class="down">↓${-d}</span>`;
}

function traceHtml(r) {
  const t = r.trace;
  const P = t.passages;
  const excluded = t.excluded.map((x) =>
    `<tr><td>${esc(x.title)}<br><span class="muted">${esc(x.company)}</span></td><td>${x.reasons.map(esc).join("<br>")}</td></tr>`).join("");
  const timings = Object.entries(t.timings_ms).map(([k, v]) => `${k}: ${v} ms`).join(" · ");
  const ex = t.expansion;
  const variants = ex.variants.map((v) =>
    `<tr><td class="num">${esc(v.id)}</td><td>${esc(v.source)}${v.replaced ? `<br><span class="muted">rewrote “${esc(v.replaced)}”</span>` : ""}</td><td>${esc(v.text)}</td></tr>`).join("");
  const lists = Object.entries(t.lists).map(([name, l]) =>
    `<details class="sub"><summary><span class="mono">${esc(name)}</span> · ${l.candidates.length} candidates
       <span class="muted">· “${esc(l.query)}”</span></summary>
     ${passageTable(l.candidates, ["Rank", "Score"], (c) => [c.rank, c.score.toFixed(4)], P)}</details>`).join("");
  const fusion = t.fusion ? `<h4>RRF fusion (k = ${t.fusion.k}, ${t.fusion.lists.length} lists)</h4>
    <p class="muted small">Score = Σ 1 / (k + rank) over every list that found the passage.</p>
    ${passageTable(t.fusion.candidates, ["Rank", "RRF score", "Found by"],
      (c) => [c.rank, c.score.toFixed(5), c.contributions.map((x) => `${esc(x.list)}&nbsp;#${x.rank}`).join("<br>")], P)}` : "";
  const rr = t.rerank;
  const rerank = !rr ? "" : rr.status !== "ok"
    ? `<h4>Reranking</h4><p class="muted">Unavailable (${esc(rr.error)}). Results use the fused order.</p>`
    : `<h4>Cross-encoder reranking (${rr.scored} passages scored, cap ${rr.depth})</h4>
    <p class="muted small"><span class="mono">${esc(rr.model)}@${esc(rr.revision.slice(0, 8))}</span> reads the original
      request together with each passage. Scores are logits: only their order matters.</p>
    ${passageTable(rr.candidates, ["Rank", "Score", "Fused rank", "Change"],
      (c) => [c.rank, c.score.toFixed(3), c.fused_rank, changeCell(c.change)], P)}`;
  return `<details class="trace">
    <summary>Trace (${MODE_LABEL[r.mode]}): ${t.excluded.length} excluded · ${t.eligible_passages} eligible passages ·
      ${Object.keys(t.lists).length} list${Object.keys(t.lists).length > 1 ? "s" : ""} · ${t.timings_ms.total} ms</summary>
    <div class="trace-body">
      <h4>Parsed request</h4>
      <pre>${esc(JSON.stringify({
        relevance_text: t.parsed.relevance_text,
        funding_within_days: t.parsed.funding_within_days,
        location: t.parsed.location,
        seniority_preference: t.parsed.seniority_preference,
        notes: t.parsed.notes,
      }, null, 2))}</pre>
      <h4>Excluded before ranking</h4>
      ${excluded ? `<div class="table-wrap"><table><thead><tr><th>Vacancy</th><th>Reasons</th></tr></thead><tbody>${excluded}</tbody></table></div>`
                 : `<p class="muted">Nothing excluded.</p>`}
      <h4>Query variants <span class="muted small">(${esc(ex.implementation)} · ${esc(ex.status.replace("_", " "))})</span></h4>
      <div class="table-wrap"><table><thead><tr><th>Id</th><th>Source</th><th>Text searched</th></tr></thead><tbody>${variants}</tbody></table></div>
      <h4>Retrieval lists (depth ${t.depth})</h4>
      ${lists}
      ${fusion}
      ${rerank}
      <h4>Timings</h4><p class="mono">${esc(timings)}</p>
    </div>
  </details>`;
}

function summaryHtml(r) {
  return `<p class="summary"><span><b>${r.results.length}</b> results</span>
    <span><b>${r.trace.excluded.length}</b> excluded</span>
    <span>as of <b>${esc(r.as_of)}</b> (${esc(r.clock)})</span>
    <span>${r.trace.timings_ms.total} ms</span>
    ${r.dataset === "demo" ? `<a href="/replay?q=${encodeURIComponent(r.query)}">Replay this request through every stage</a>` : ""}</p>
    <p class="relq"><span class="muted">Ranked on:</span> “${esc(r.trace.parsed.relevance_text)}”</p>`;
}

function resultsHtml(r) {
  if (!r.results.length) {
    return `${summaryHtml(r)}<div class="empty">No eligible job matched. Open the trace to see what was excluded and why.</div>${traceHtml(r)}`;
  }
  return summaryHtml(r) + r.results.map(cardHtml).join("") + traceHtml(r);
}

function compareHtml(runs) {
  const all = runs.flatMap((r) => r.results);
  const info = Object.fromEntries(all.map((c) => [c.vacancy_id, c]));
  const rankIn = (r, id) => (r.results.find((c) => c.vacancy_id === id) || {}).rank;
  const ids = [...new Set(all.map((c) => c.vacancy_id))];
  const full = runs[runs.length - 1];
  ids.sort((x, y) => (rankIn(full, x) ?? 99) - (rankIn(full, y) ?? 99));
  const rows = ids.map((id) => `<tr><td>${esc(info[id].title)}<br><span class="muted">${esc(info[id].company.name)}</span></td>
    ${runs.map((r) => `<td class="num">${rankIn(r, id) ?? "—"}</td>`).join("")}</tr>`).join("");
  const ms = runs.map((r) => `<td class="num muted">${r.trace.timings_ms.total}</td>`).join("");
  return `${summaryHtml(full)}
    <section class="card" aria-labelledby="cmp-h">
      <h3 id="cmp-h">Rank of each vacancy in every mode</h3>
      <div class="table-wrap"><table><thead><tr><th>Vacancy</th>${runs.map((r) => `<th>${MODE_LABEL[r.mode]}</th>`).join("")}</tr></thead>
        <tbody>${rows}<tr><td class="muted">Server time (ms), modes run one after another</td>${ms}</tr></tbody></table></div>
    </section>
    <h2 class="section-h">${MODE_LABEL.full} results</h2>
    ${full.results.map(cardHtml).join("")}${traceHtml(full)}`;
}

async function submit(e) {
  if (e) e.preventDefault();
  const text = q.value.trim();
  if (text.length < 3) {
    qError.textContent = "Type at least a few words describing the role you want.";
    qError.hidden = false;
    q.focus();
    return;
  }
  qError.hidden = true;
  const mode = form.elements.mode.value;
  const url = new URL(location.href);
  url.searchParams.set("q", text);
  url.searchParams.set("mode", mode);
  if (dataset() === "demo") url.searchParams.delete("dataset"); else url.searchParams.set("dataset", dataset());
  history.replaceState(null, "", url);
  $("#replay-link").href = `/replay?q=${encodeURIComponent(text)}`;

  go.disabled = true;
  go.textContent = "Searching…";
  results.setAttribute("aria-busy", "true");
  results.innerHTML = '<div class="skeleton"></div><div class="skeleton"></div>';
  try {
    if (mode === "compare") {
      // One after another, so each mode's time is its own cost, not contention with the others.
      const runs = [];
      for (const m of MODES) runs.push(await runSearch(m));
      results.innerHTML = compareHtml(runs);
    } else {
      results.innerHTML = resultsHtml(await runSearch(mode));
    }
  } catch (err) {
    results.innerHTML = `<div class="empty" role="alert">${esc(err.message)} <button type="button" class="chip" id="retry">Retry</button></div>`;
    $("#retry").addEventListener("click", () => submit());
  } finally {
    go.disabled = false;
    go.textContent = "Search";
    results.setAttribute("aria-busy", "false");
  }
}

form.addEventListener("submit", submit);
q.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) submit(e);
});
document.querySelectorAll(".chip[data-q]").forEach((b) =>
  b.addEventListener("click", () => { q.value = b.dataset.q; submit(); }));
results.addEventListener("click", (e) => {
  const toggle = e.target.closest(".psg-toggle");
  if (toggle) {
    const row = document.getElementById(toggle.getAttribute("aria-controls"));
    const open = toggle.getAttribute("aria-expanded") !== "true";
    toggle.setAttribute("aria-expanded", String(open));
    row.hidden = !open;
    return;
  }
  const btn = e.target.closest(".more");
  if (!btn) return;
  const bq = btn.closest(".excerpt");
  const open = bq.classList.toggle("clamped") === false;
  btn.setAttribute("aria-expanded", String(open));
  btn.textContent = open ? "Show less" : "Show full passage";
});

const params = new URLSearchParams(location.search);
if (params.get("q")) q.value = params.get("q");
if ([...MODES, "compare"].includes(params.get("mode"))) {
  form.querySelector(`input[name=mode][value=${params.get("mode")}]`).checked = true;
}
form.querySelectorAll("input[name=dataset]").forEach((r) =>
  r.addEventListener("change", () => { loadSnapshot(); submit(); }));

(async () => {
  await loadDatasets();
  const live = form.querySelector("input[name=dataset][value=live]");
  if (params.get("dataset") === "live" && !live.disabled) live.checked = true;
  loadSnapshot();
  submit();
})();
