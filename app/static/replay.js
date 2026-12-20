"use strict";

const $ = (sel) => document.querySelector(sel);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const GRADE = {
  3: ["Highly relevant", "b-ok"], 2: ["Relevant", "b-ok"], 1: ["Partly relevant", "b-warn"], 0: ["Not relevant", "b-bad"],
};
const STAGE_LABEL = { bm25: "BM25", dense: "dense", rrf: "RRF", rerank: "rerank" };

const form = $("#replay-form");
const out = $("#replay");
const q = $("#q");
const go = $("#go");
let current = null;

const gradeChip = (g) => (g === null || g === undefined ? "" :
  `<span class="badge ${GRADE[g][1]}">${GRADE[g][0]}</span>`);
const fmt = (v, d = 3) => (v === null || v === undefined ? "—" : Number(v).toFixed(d));

function delta(now, before, lowerIsBetter) {
  if (now == null || before == null || now === before) return "";
  const better = lowerIsBetter ? now < before : now > before;
  const size = lowerIsBetter ? Math.abs(before - now) : Math.abs(now - before).toFixed(3);
  return ` <span class="${better ? "up" : "down"}" title="${better ? "better" : "worse"} than the stage before">${better ? "▲" : "▼"}${size}</span>`;
}

async function loadLabelled() {
  try {
    const list = await (await fetch("/eval/queries")).json();
    const sel = $("#labelled");
    const groups = { test: "Benchmark (test split, labelled before comparing)", dev: "Development examples" };
    for (const [split, name] of Object.entries(groups)) {
      const g = document.createElement("optgroup");
      g.label = name;
      for (const lq of list.filter((x) => x.split === split)) {
        const o = document.createElement("option");
        o.value = lq.id;
        o.textContent = `${lq.id}: ${lq.query}`;
        g.appendChild(o);
      }
      if (g.children.length) sel.appendChild(g);
    }
    const byId = Object.fromEntries(list.map((x) => [x.id, x]));
    const sync = () => { sel.value = list.find((x) => x.query.trim() === q.value.trim())?.id ?? ""; };
    sel.addEventListener("change", () => { if (byId[sel.value]) { q.value = byId[sel.value].query; submit(); } });
    q.addEventListener("input", sync);
    sync();
  } catch { /* the picker is optional */ }
}

function labelBanner(r) {
  if (!r.label) {
    return `<p class="note b-info">Not a labelled query, so there are no quality scores. You still get every
      stage's ranks and an explanation of each move. Pick a labelled query above to see the scores.</p>`;
  }
  const L = r.label;
  const full = r.stages.find((s) => s.mode === "full").metrics;
  const leaked = full.leaked.length;
  const checks = [];
  if (!full.relevant.length) {
    checks.push(`No job in the demo is relevant to this request, so nDCG and recall are undefined (—).
      What this query tests is that the filters keep the near misses out.`);
  }
  if (L.expect_empty) {
    checks.push(full.empty_as_expected ? "No job was eligible, as expected." : `<b>Expected no eligible job</b>, but some were returned.`);
  }
  if (L.must_exclude.length) {
    const why = L.must_exclude.map((v) => `${esc(v)}: ${esc(L.exclusion_reasons[v])}`).join("; ");
    checks.push(`${L.must_exclude.length} job${L.must_exclude.length > 1 ? "s" : ""} must stay excluded
      (<span title="${why}">${leaked ? `<b>${leaked} leaked</b>` : "none leaked"}</span>).`);
  }
  return `<p class="note ${L.labelled_after_results ? "b-warn" : "b-ok"}">
    Labelled query <b class="mono">${esc(L.id)}</b> (${esc(L.split)} split · ${esc(L.categories.join(", "))}).
    ${L.labelled_after_results ? "Its labels were written <b>after</b> seeing the results: fine for learning, not for the benchmark." : "Labels were written before comparing stages."}
    ${checks.join(" ")}</p>`;
}

function stagesHtml(r) {
  const labelled = !!r.label;
  const best = labelled ? Math.max(...r.stages.map((s) => s.metrics["ndcg@5"] ?? -1)) : null;
  const by = Object.fromEntries(r.stages.map((s) => [s.mode, s]));
  const rows = r.stages.map((s) => {
    const m = s.metrics;
    const prev = s.compare_to.length === 1 ? by[s.compare_to[0]] : null;
    const metricCells = !labelled ? "" : `
      <td class="num">${fmt(m["ndcg@5"])}${prev ? delta(m["ndcg@5"], prev.metrics["ndcg@5"], false) : ""}
        ${m["ndcg@5"] === best ? ` <span class="badge b-ok">best</span>` : ""}</td>
      <td class="num">${fmt(m["precision@3"], 2)}</td>
      <td class="num">${fmt(m["recall@10"], 2)}</td>
      <td>${m.all_evidence_found === null ? "—" : m.all_evidence_found ? `<span class="badge b-ok">found</span>` : `<span class="badge b-bad">missing</span>`}
        ${m.leaked.length ? `<br><span class="badge b-bad">${m.leaked.length} leaked</span>` : ""}</td>`;
    return `<tr>
      <th scope="row">${esc(s.label)}
        <span class="adds-inline small">${esc(s.adds)}</span></th>
      <td class="small adds-col">${esc(s.adds)}</td>
      ${metricCells}
      <td class="num">${s.total_ms} ms</td>
      <td class="small">${esc(s.summary)}</td></tr>`;
  }).join("");
  const metricHead = labelled ? `<th><abbr title="normalised discounted cumulative gain over the top 5">nDCG@5</abbr></th>
    <th><abbr title="share of the top 3 that are relevant">P@3</abbr></th><th><abbr title="share of relevant jobs in the top 10">Recall@10</abbr></th><th>Evidence</th>` : "";
  return `<section class="card" aria-labelledby="st-h">
    <h2 id="st-h" class="card-title">1. Stage by stage</h2>
    <p class="help">Each row adds one stage to the one above it. ▲ and ▼ compare with the stage it builds on.</p>
    <div class="table-wrap"><table class="stages"><thead><tr><th>Stage</th><th class="adds-col">What it adds</th>${metricHead}<th>Time</th><th>What happened</th></tr></thead>
    <tbody>${rows}</tbody></table></div>
    <p class="help">Times are server time for this run. They vary with machine load, so the benchmark reports p95 over many runs.</p>
  </section>`;
}

function meaningHtml(r) {
  if (!r.label) return "";
  const opts = r.stages.map((s) => `<option value="${s.mode}"${s.mode === "full" ? " selected" : ""}>${esc(s.label)}</option>`).join("");
  return `<details class="card explain">
    <summary><h2 class="card-title inline">What do these scores mean?</h2></summary>
    <dl class="defs">
      <dt>Relevant</dt><dd>A job graded 2 or 3 in this query's labels. Grade 1 counts only towards nDCG.</dd>
      <dt>P@3 (precision)</dt><dd>Of the top 3 results, the share that are relevant.</dd>
      <dt>Recall@10</dt><dd>Of all relevant jobs, the share that appear in the top 10. With only a few eligible jobs, this is often 1.00 for every stage.</dd>
      <dt>nDCG@5</dt><dd>Rewards putting the <b>most</b> relevant jobs <b>highest</b>. Each position earns (2<sup>grade</sup> − 1) ÷ log₂(position + 1);
        the total is divided by the best possible total. 1.0 is a perfect order.</dd>
      <dt>Evidence</dt><dd>Whether the card for a key job quotes the passage the labels say proves the match.</dd>
    </dl>
    <label class="label" for="ndcg-stage">Show the nDCG@5 sum for</label>
    <select id="ndcg-stage">${opts}</select>
    <div id="ndcg-sum"></div>
  </details>`;
}

function ndcgSum(r, mode) {
  const s = r.stages.find((x) => x.mode === mode);
  const m = s.metrics;
  const titles = Object.fromEntries(r.vacancies.map((v) => [v.vacancy_id, v.title]));
  const rows = m["gains@5"].map((g) => `<tr><td class="num">${g.position}</td><td>${esc(titles[g.vacancy_id] || g.vacancy_id)}</td>
    <td>${gradeChip(g.grade)}</td><td class="num">(2<sup>${g.grade}</sup> − 1) ÷ ${g.discount}</td><td class="num">${g.gain.toFixed(3)}</td></tr>`).join("");
  const total = m["gains@5"].reduce((a, g) => a + g.gain, 0);
  return `<div class="table-wrap"><table><thead><tr><th>Position</th><th>Job</th><th>Grade</th><th>Gain</th><th></th></tr></thead>
    <tbody>${rows}<tr><td></td><td colspan="3"><b>Total</b>, divided by the perfect order's total ${m["ideal_dcg@5"].toFixed(3)}</td>
    <td class="num"><b>${total.toFixed(3)} ÷ ${m["ideal_dcg@5"].toFixed(3)} = ${fmt(m["ndcg@5"])}</b></td></tr></tbody></table></div>`;
}

function matrixHtml(r) {
  const modes = r.stages.map((s) => s.mode);
  const compare = Object.fromEntries(r.stages.map((s) => [s.mode, s.compare_to]));
  const labels = Object.fromEntries(r.stages.map((s) => [s.mode, s.label]));
  const reasons = r.label ? r.label.reasons || {} : {};
  const rows = r.vacancies.map((v, i) => {
    const steps = Object.fromEntries(r.journeys[v.vacancy_id].map((s) => [s.mode, s]));
    const cells = modes.map((m) => {
      const s = steps[m];
      const prev = compare[m].length === 1 ? s.previous[0] : null;
      return `<td class="num">${s.rank ?? "—"}${delta(s.rank, prev, true)}</td>`;
    }).join("");
    const id = `j-${i}`;
    const journey = r.journeys[v.vacancy_id].map((s) =>
      `<li><b>${esc(labels[s.mode])}</b>: ${s.rank ? `rank ${s.rank}` : "not returned"}. ${esc(s.explanation)}</li>`).join("");
    return `<tr><td><button type="button" class="psg-toggle" aria-expanded="false" aria-controls="${id}">
        <span class="chev" aria-hidden="true">▸</span>${esc(v.title)}</button><br><span class="muted small">${esc(v.company)}</span></td>
      <td>${gradeChip(v.grade)}</td>${cells}</tr>
      <tr class="psg-row" id="${id}" hidden><td colspan="${modes.length + 2}"><div class="journey">
        ${reasons[v.vacancy_id] ? `<p class="small"><b>Why it's labelled this way:</b> ${esc(reasons[v.vacancy_id])}</p>` : ""}
        <ol>${journey}</ol>
        <p class="help">Ranks in the explanations are of the job's best <i>passage</i>. A job's rank can be higher,
          because other jobs' extra passages don't count twice.</p></div></td></tr>`;
  }).join("");
  return `<section class="card" aria-labelledby="mx-h">
    <h2 id="mx-h" class="card-title">2. Every job at every stage</h2>
    <p class="help">Click a job to see why it moved at each stage. ▲ means it rose compared with the stage before.</p>
    <div class="table-wrap"><table><thead><tr><th>Job</th><th>${r.label ? "Label" : ""}</th>
      ${r.stages.map((s) => `<th>${esc(s.label)}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>
  </section>`;
}

function sideHtml(r) {
  const opts = (sel) => r.stages.map((s) => `<option value="${s.mode}"${s.mode === sel ? " selected" : ""}>${esc(s.label)}</option>`).join("");
  return `<section class="card" aria-labelledby="sb-h">
    <h2 id="sb-h" class="card-title">3. Two stages side by side</h2>
    <div class="side-pick">
      <label>Left <select id="side-a">${opts("hybrid_expanded")}</select></label>
      <label>Right <select id="side-b">${opts("full")}</select></label>
    </div>
    <div class="side-grid"><div id="side-a-out"></div><div id="side-b-out"></div></div>
  </section>`;
}

function sideColumn(r, mode) {
  const run = r.runs[mode];
  const grades = Object.fromEntries(r.vacancies.map((v) => [v.vacancy_id, v.grade]));
  const label = r.stages.find((s) => s.mode === mode).label;
  const items = run.results.map((c) => {
    const x = c.excerpts[0];
    const moved = x.fused_rank && x.stage === "rerank" ? ` (fused #${x.fused_rank})` : "";
    return `<li class="mini"><div class="mini-head"><span class="rank">#${c.rank}</span><b>${esc(c.title)}</b>
        <span class="muted small">${esc(c.company.name)}</span> ${gradeChip(grades[c.vacancy_id])}</div>
      <blockquote class="excerpt clamped"><div class="excerpt-meta"><span>${esc(x.section_heading || "Whole description")}</span>
        <span class="mono">${esc(STAGE_LABEL[x.stage])} #${x.rank}${moved}</span></div><p>${esc(x.text)}</p></blockquote></li>`;
  }).join("");
  return `<h3 class="side-title">${esc(label)} <a class="small" href="/?q=${encodeURIComponent(r.query)}&mode=${mode}">open in Search</a></h3>
    <ol class="mini-list">${items}</ol>`;
}

function render(r) {
  current = r;
  out.innerHTML = `
    <p class="summary"><span>as of <b>${esc(r.as_of)}</b> (${esc(r.clock)})</span>
      <span><b>${r.vacancies.length}</b> jobs returned by at least one stage</span>
      <span><b>${r.runs.full.trace.excluded.length}</b> excluded by the filters</span></p>
    ${labelBanner(r)}${stagesHtml(r)}${meaningHtml(r)}${matrixHtml(r)}${sideHtml(r)}`;
  const sel = $("#ndcg-stage");
  if (sel) {
    const draw = () => { $("#ndcg-sum").innerHTML = ndcgSum(r, sel.value); };
    sel.addEventListener("change", draw);
    draw();
  }
  const drawSide = () => {
    $("#side-a-out").innerHTML = sideColumn(r, $("#side-a").value);
    $("#side-b-out").innerHTML = sideColumn(r, $("#side-b").value);
  };
  $("#side-a").addEventListener("change", drawSide);
  $("#side-b").addEventListener("change", drawSide);
  drawSide();
}

async function submit(e) {
  if (e) e.preventDefault();
  const text = q.value.trim();
  const err = $("#q-error");
  if (text.length < 3) {
    err.textContent = "Type a request, or pick a labelled query.";
    err.hidden = false;
    q.focus();
    return;
  }
  err.hidden = true;
  const url = new URL(location.href);
  url.searchParams.set("q", text);
  history.replaceState(null, "", url);
  go.disabled = true;
  go.textContent = "Replaying…";
  out.setAttribute("aria-busy", "true");
  out.innerHTML = '<div class="skeleton"></div><div class="skeleton"></div>';
  try {
    const res = await fetch("/replay", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ query: text, include_unresolved: $("#unresolved").checked }),
    });
    if (!res.ok) {
      let msg = `Replay failed (${res.status}).`;
      try { const b = await res.json(); msg += " " + (typeof b.detail === "string" ? b.detail : JSON.stringify(b.detail)); } catch {}
      throw new Error(msg);
    }
    render(await res.json());
  } catch (er) {
    out.innerHTML = `<div class="empty" role="alert">${esc(er.message)} <button type="button" class="chip" id="retry">Retry</button></div>`;
    $("#retry").addEventListener("click", () => submit());
  } finally {
    go.disabled = false;
    go.textContent = "Run replay";
    out.setAttribute("aria-busy", "false");
  }
}

form.addEventListener("submit", submit);
q.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) submit(e); });
out.addEventListener("click", (e) => {
  const t = e.target.closest(".psg-toggle");
  if (!t) return;
  const row = document.getElementById(t.getAttribute("aria-controls"));
  const open = t.getAttribute("aria-expanded") !== "true";
  t.setAttribute("aria-expanded", String(open));
  row.hidden = !open;
});

const params = new URLSearchParams(location.search);
q.value = params.get("q") || "Find senior backend roles at startups that announced funding in the last 90 days. I want transaction processing, event-driven systems, or reliability work. UK remote or hybrid in Leeds or Manchester.";
loadLabelled();
submit();
