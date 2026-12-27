/* Kasparro review console: a plain-JS client of this service's own API.
 *
 * It holds no authority: every action is the same authenticated request the API documents, and the backend decides
 * (role from token, If-Match on edits, review state before export). Buttons a role cannot use are disabled only as a
 * courtesy. All source text (answers, prompts, competitor names) is untrusted and is escaped before it reaches the DOM.
 */
'use strict';

// ------------------------------------------------------------------ tiny helpers
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ESC[c]);
class Raw { constructor(s) { this.s = s; } toString() { return this.s; } }
const raw = (s) => new Raw(s);
const val = (v) => (v instanceof Raw ? v.s : Array.isArray(v) ? v.map(val).join('') : v == null || v === false ? '' : esc(v));
/** Tagged template: interpolations are escaped unless wrapped in raw() or produced by html``. */
const html = (strings, ...vals) => raw(strings.reduce((out, s, i) => out + s + (i < vals.length ? val(vals[i]) : ''), ''));
const setHTML = (el, h) => { el.innerHTML = val(h); };

const ENGINES = ['chatgpt', 'gemini', 'google_ai_mode'];
const ENGINE_LABEL = { chatgpt: 'ChatGPT', gemini: 'Gemini', google_ai_mode: 'Google AI Mode' };
const CATEGORY = {
  b_fit_capability: ['Fit & capability', 'Does Kasparro do / cover X?'],
  b_comparison: ['Comparison', 'Kasparro against a named competitor'],
  b_trust_results: ['Trust & results', 'Legitimacy, real results, reviews, risk'],
  b_commercial_terms: ['Commercial terms', 'Price, setup, cancellation, sign-up'],
  g_tool_discovery: ['Tool discovery', 'Which tools exist or should be used'],
  g_category_value: ['Category value', 'Is the category worth it / just hype'],
  g_how_to_improve: ['How to improve', 'How to get cited / fix poor visibility'],
  g_buying_criteria: ['Buying criteria', 'Features, setup, fees, onboarding'],
};
const catLabel = (c) => (CATEGORY[c] ? CATEGORY[c][0] : c || 'Uncategorised');
const engLabel = (e) => ENGINE_LABEL[e] || e || '—';
const pct = (r, d = 1) => (r == null ? '—' : `${(r * 100).toFixed(r === 0 || r === 1 ? 0 : d)}%`);
const fmt1 = (x) => (x == null ? '—' : Number(x).toFixed(1));
const shortId = (id) => (id && id.length > 14 ? `${id.slice(0, 8)}…` : id);
const when = (ts) => {
  if (!ts) return '—';
  const d = new Date(ts);
  return isNaN(d) ? ts : d.toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
};
const clone = (o) => JSON.parse(JSON.stringify(o));
const DEV_TOKENS = ['analyst-dev-token-change-me', 'reviewer-dev-token-change-me'];   // public placeholders (.env.example)

// ------------------------------------------------------------------ state
const S = {
  health: null,
  ids: JSON.parse(sessionStorage.getItem('kv.ids') || '[]'),   // [{token,name,role}] — this tab only
  active: Number(sessionStorage.getItem('kv.active') || 0),
  view: (location.hash.replace('#/', '') || 'overview'),
  reports: [], reportId: localStorage.getItem('kv.report') || null,
  report: null, run: null, dataset: null,
  viewVersion: null, versionCache: {},
  results: null, resultsRun: null,
  filters: { engine: '', category: '', status: '', label: '', q: '' },
  heatMetric: 'mean_score',
  editing: false, draft: null, preview: null,
};
const me = () => S.ids[S.active] || null;
const role = () => me()?.role || null;
const saveIds = () => { sessionStorage.setItem('kv.ids', JSON.stringify(S.ids)); sessionStorage.setItem('kv.active', String(S.active)); };

// ------------------------------------------------------------------ API
class ApiError extends Error {
  constructor(status, code, message, details) { super(message); Object.assign(this, { status, code, details }); }
}
async function api(method, path, { body, headers = {}, token } = {}) {
  const h = { ...headers };
  const t = token ?? me()?.token;
  if (t) h.Authorization = `Bearer ${t}`;
  if (body !== undefined) h['content-type'] = 'application/json';
  const res = await fetch(path, { method, headers: h, body: body === undefined ? undefined : JSON.stringify(body) });
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) {
    const e = data?.error || {};
    throw new ApiError(res.status, e.code || 'http_error', e.message || res.statusText, e.details);
  }
  return data;
}
const get = (p) => api('GET', p);

// ------------------------------------------------------------------ toasts & tooltip
function toast(kind, title, msg, code) {
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  setHTML(el, html`<b>${title}</b>${msg ? html`<span>${msg}</span>` : ''}${code ? html`<code>${code}</code>` : ''}`);
  $('#toasts').append(el);
  setTimeout(() => el.remove(), kind === 'bad' ? 9000 : 4500);
}
function toastError(e, what) {
  if (e instanceof ApiError) toast('bad', `${what}: refused (${e.status})`, e.message, e.code);
  else toast('bad', what, String(e));
}
const tip = $('#tip');
document.addEventListener('pointerover', (ev) => {
  const t = ev.target.closest('[data-tip]');
  if (!t) { tip.classList.add('hidden'); return; }
  tip.innerHTML = t.dataset.tip;   // data-tip values are built with esc() below
  tip.classList.remove('hidden');
});
document.addEventListener('pointermove', (ev) => {
  if (tip.classList.contains('hidden')) return;
  const x = Math.min(ev.clientX + 14, window.innerWidth - tip.offsetWidth - 8);
  const y = ev.clientY + 16 + tip.offsetHeight > window.innerHeight ? ev.clientY - tip.offsetHeight - 10 : ev.clientY + 16;
  tip.style.left = `${x}px`; tip.style.top = `${y}px`;
});
document.addEventListener('focusin', (ev) => {
  const t = ev.target.closest?.('[data-tip]');
  if (!t) return;
  const r = t.getBoundingClientRect();
  tip.innerHTML = t.dataset.tip; tip.classList.remove('hidden');
  tip.style.left = `${r.left}px`; tip.style.top = `${r.bottom + 6}px`;
});
document.addEventListener('focusout', () => tip.classList.add('hidden'));
/** Build a data-tip attribute value (escaped twice: once for the attribute, once for innerHTML). */
const tipAttr = (title, lines = []) => raw(`data-tip="${esc(`<b>${esc(title)}</b>${lines.map((l) => `<br>${esc(l)}`).join('')}`)}" tabindex="0"`);

// ------------------------------------------------------------------ overlay (drawer / modal)
function openOverlay(kind, content, { wide = false } = {}) {
  const o = $('#overlay');
  setHTML(o, html`<div class="scrim" data-close></div><div class="${kind}${wide ? ' wide' : ''}" role="dialog" aria-modal="true">${content}</div>`);
  const panel = o.lastElementChild;
  panel.querySelector('button, a, input, textarea, select')?.focus();
  return panel;
}
function closeOverlay() { setHTML($('#overlay'), ''); }
$('#overlay').addEventListener('click', (ev) => { if (ev.target.closest('[data-close]')) closeOverlay(); });
document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape' && $('#overlay').firstChild) closeOverlay(); });

// ------------------------------------------------------------------ charts (one series: one colour; CI whiskers)
function rateBar(r, label = 'Rate', { compact = false } = {}) {
  if (!r || !r.den) return html`<span class="faint small">no observations</span>`;
  const [lo, hi] = r.ci95 || [r.rate, r.rate];
  const t = tipAttr(`${pct(r.rate)} ${label.toLowerCase()}`,
    [`${r.num} of ${r.den} successfully analysed answers`, `95% Wilson interval ${pct(lo)} – ${pct(hi)}`]);
  return html`<div class="ratebar" ${t}>
    <div class="track"><div class="fill" style="width:${(r.rate * 100).toFixed(2)}%"></div>
      <div class="ci" style="left:${(lo * 100).toFixed(2)}%;width:${Math.max(0, (hi - lo) * 100).toFixed(2)}%"></div></div>
    ${compact ? '' : html`<div class="val"><b>${pct(r.rate)}</b> <span>${r.num}/${r.den}</span></div>`}</div>`;
}
function scoreBar(score, extra = []) {
  if (score == null) return html`<span class="faint small">not scored</span>`;
  return html`<div class="scorebar" ${tipAttr(`Visibility score ${fmt1(score)} / 100`, extra)}>
    <div class="track"><div class="fill" style="width:${Math.min(100, score)}%"></div></div><div class="val">${fmt1(score)}</div></div>`;
}
function hbars(items, max) {
  const m = max || Math.max(1, ...items.map((i) => i.value));
  return html`<div class="hbars">${items.map((i) => html`<div class="hbar" ${tipAttr(i.tipTitle || `${i.name}: ${i.value}`, i.tip || [])}>
    <div class="name" title="${i.name}">${i.name}</div>
    <div class="track"><div class="fill" style="width:${((i.value / m) * 100).toFixed(1)}%"></div></div>
    <div class="val">${i.value}</div></div>`)}</div>`;
}
const SEQ = 8;
function heatColour(v) {   // v in [0,1], fixed scale
  const step = v <= 0 ? 1 : Math.min(SEQ, 2 + Math.floor(v * (SEQ - 1)));
  return { bg: `var(--seq-${step})`, ink: step >= 5 ? '#fff' : 'var(--ink)' };
}

// ------------------------------------------------------------------ identity
function renderWho() {
  const id = me();
  setHTML($('#who'), id
    ? html`<span class="avatar ${id.role}">${id.role[0].toUpperCase()}</span><span class="meta"><b>${id.name}</b><span>${id.role}</span></span>`
    : html`<span class="avatar none">?</span><span class="meta"><b>Sign in</b><span>paste a token</span></span>`);
}
async function addToken(token) {
  const who = await api('GET', '/me', { token });
  const existing = S.ids.findIndex((i) => i.token === token);
  if (existing >= 0) S.ids[existing] = { token, ...who }; else S.ids.push({ token, ...who });
  saveIds();
  return who;
}
function openIdentity() {
  const panel = openOverlay('modal', html`
    <div class="modal-head"><h2>Who is acting?</h2><button class="btn ghost sm" data-close>Close</button></div>
    <div class="modal-body">
      <p class="muted small">Your role comes only from the token, as configured on the server. Analysts import, analyse,
        edit and submit. Reviewers approve or reject a submitted version. Tokens are kept in this browser tab only.</p>
      <div class="stack" id="id-list">${S.ids.map((i, n) => html`
        <div class="row" style="flex-wrap:nowrap">
          <button class="id-option" data-pick="${n}" aria-pressed="${n === S.active}">
            <span class="avatar ${i.role}">${i.role[0].toUpperCase()}</span>
            <span style="flex:1"><b>${i.name}</b><br><span class="small muted" style="text-transform:capitalize">${i.role}</span></span>
            ${n === S.active ? html`<span class="pill info">Active</span>` : ''}
          </button>
          <button class="btn ghost sm" data-forget="${n}" aria-label="Forget ${i.name}">Forget</button>
        </div>`)}</div>
      <form id="id-form" class="stack">
        <label class="field">Add a token<input type="password" id="id-token" autocomplete="off" placeholder="Bearer token from the server's .env"></label>
        <div class="row"><button class="btn primary" type="submit">Add identity</button>
          ${S.health?.dev_tokens ? html`<button class="btn" type="button" id="id-demo">Use the local demo tokens</button>` : ''}</div>
        ${S.health?.dev_tokens ? html`<p class="small faint">This server runs with the public placeholder tokens (ALLOW_DEV_TOKENS=true): fine for a local demo only.</p>` : ''}
      </form>
    </div>`);
  panel.addEventListener('click', async (ev) => {
    const pick = ev.target.closest('[data-pick]');
    const forget = ev.target.closest('[data-forget]');
    if (pick) { S.active = Number(pick.dataset.pick); saveIds(); closeOverlay(); onIdentityChanged(); }
    if (forget) { S.ids.splice(Number(forget.dataset.forget), 1); S.active = 0; saveIds(); openIdentity(); renderWho(); }
    if (ev.target.id === 'id-demo') {
      try { for (const t of DEV_TOKENS) await addToken(t); S.active = S.ids.findIndex((i) => i.role === 'analyst'); saveIds(); closeOverlay(); onIdentityChanged(); }
      catch (e) { toastError(e, 'Demo tokens'); }
    }
  });
  $('#id-form', panel).addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const t = $('#id-token', panel).value.trim();
    if (!t) return;
    try { const who = await addToken(t); S.active = S.ids.findIndex((i) => i.token === t); saveIds(); closeOverlay(); toast('good', `Signed in as ${who.name}`, `Role: ${who.role}`); onIdentityChanged(); }
    catch (e) { toastError(e, 'Token'); }
  });
}
$('#who').addEventListener('click', openIdentity);
function onIdentityChanged() { renderWho(); S.editing = false; loadAll(); }

// ------------------------------------------------------------------ data loading
async function loadAll() {
  renderWho();
  if (!me()) { renderShell(); render(); return; }
  try {
    S.reports = (await get('/reports')).items;
  } catch (e) {
    if (e.status === 401) { S.ids.splice(S.active, 1); S.active = 0; saveIds(); renderWho(); toast('warn', 'Token no longer accepted', 'Add it again.'); }
    else toastError(e, 'Loading reports');
    renderShell(); render(); return;
  }
  if (!S.reports.some((r) => r.id === S.reportId)) S.reportId = S.reports[0]?.id || null;
  await loadReport();
}
async function loadReport({ keepVersion = false } = {}) {
  S.report = null; S.run = null; S.dataset = null;
  if (!keepVersion) { S.viewVersion = null; S.versionCache = {}; }
  if (S.reportId) {
    localStorage.setItem('kv.report', S.reportId);
    try {
      S.report = await get(`/reports/${encodeURIComponent(S.reportId)}`);
      S.run = await get(`/analyses/${encodeURIComponent(S.report.analysis_run_id)}`);
      S.dataset = await get(`/datasets/${encodeURIComponent(S.run.dataset_id)}`).catch(() => null);
    } catch (e) { toastError(e, 'Loading report'); }
  }
  renderShell(); render();
}
async function ensureResults() {
  if (!S.run) return null;
  if (S.resultsRun !== S.run.id) {
    const out = await get(`/analyses/${encodeURIComponent(S.run.id)}/results?limit=500`);
    S.results = out.items; S.resultsRun = S.run.id;
  }
  return S.results;
}
const content = () => S.report?.latest?.content || null;

// ------------------------------------------------------------------ shell (top pills + context)
function renderShell() {
  const h = S.health;
  const run = S.run;
  const pills = [];
  if (run) {
    const replay = run.execution_mode === 'replay';
    pills.push(html`<span class="pill ${replay ? 'warn' : run.execution_mode === 'stub' ? 'bad' : 'good'}" ${tipAttr(`Execution mode: ${run.execution_mode}`,
      replay ? ['Recorded model outputs replayed; no model was called.', 'Shows mechanics, not live-model quality, variance, cost or latency.']
        : run.execution_mode === 'stub' ? ['Deterministic stub: engineering tests only, not model quality.'] : [`Provider ${run.provider || '—'}, model ${run.model || '—'}`])}>
      <span class="dot"></span>${run.execution_mode}${replay && run.replay?.recorded_from?.[0]?.model ? ` · ${run.replay.recorded_from[0].model}` : ''}</span>`);
  } else if (h) pills.push(html`<span class="pill">LLM mode: ${h.llm_mode}</span>`);
  if (S.dataset?.synthetic) pills.push(html`<span class="pill bad"><span class="dot"></span>Synthetic data: not findings about Kasparro</span>`);
  if (h?.dev_tokens) pills.push(html`<span class="pill" ${tipAttr('Public placeholder tokens in use', ['ALLOW_DEV_TOKENS=true: local demo only.'])}>dev tokens</span>`);
  setHTML($('#mode-pills'), pills);

  const ctx = $('#context');
  if (!me()) { setHTML(ctx, html`<span class="muted">Sign in to load reports.</span>`); return; }
  if (!S.reports.length) { setHTML(ctx, html`<span class="muted">No reports yet.</span><button class="btn sm" data-go="pipeline">Import &amp; analyse</button>`); return; }
  setHTML(ctx, html`
    <label class="field">Report<select id="ctx-report">${S.reports.map((r) => html`<option value="${r.id}" ${r.id === S.reportId ? raw('selected') : ''}>${r.id} · v${r.latest_version} ${r.latest_state}</option>`)}</select></label>
    ${S.report ? html`<div class="row" style="gap:6px"><span class="pill state ${S.report.latest.state}">v${S.report.latest_version} ${S.report.latest.state}</span>
      ${S.report.latest_approved_version ? html`<span class="pill good">v${S.report.latest_approved_version} approved</span>` : ''}</div>` : ''}
    ${run ? html`<div class="faint">Run <span class="mono">${run.id}</span><br>${S.dataset ? html`Dataset ${S.dataset.name} · ${S.dataset.source_kind}` : ''}</div>` : ''}`);
  $('#ctx-report').addEventListener('change', (ev) => { S.reportId = ev.target.value; S.editing = false; S.preview = null; loadReport(); });
}
document.addEventListener('click', (ev) => {
  const go = ev.target.closest('[data-go]');
  if (go) { ev.preventDefault(); navigate(go.dataset.go); }
  const resp = ev.target.closest('[data-response]');
  if (resp) { ev.preventDefault(); openResponse(resp.dataset.response, resp.dataset.quote ? [resp.dataset.quote] : []); }
});

// ------------------------------------------------------------------ routing
function navigate(view) { S.view = view; history.pushState(null, '', `#/${view}`); render(); $('#view').focus({ preventScroll: true }); window.scrollTo(0, 0); }
$('#nav').addEventListener('click', (ev) => { const b = ev.target.closest('[data-view]'); if (b) navigate(b.dataset.view); });
window.addEventListener('hashchange', () => { const v = location.hash.replace('#/', '') || 'overview'; if (v !== S.view) { closeOverlay(); S.view = v; render(); } });
function render() {
  $$('#nav [data-view]').forEach((b) => b.setAttribute('aria-current', b.dataset.view === S.view ? 'page' : 'false'));
  const v = document.createElement('div');   // fresh container per render: listeners bound to it die with it
  $('#view').replaceChildren(v);
  if (!me()) {
    setHTML(v, html`<div class="card empty"><h2>Choose who is acting</h2><p>Every request is authorised by a bearer token. Add the analyst or reviewer token to start.</p>
      <button class="btn primary" id="signin">Add a token</button></div>`);
    $('#signin').addEventListener('click', openIdentity); return;
  }
  const views = { overview: viewOverview, responses: viewResponses, report: viewReport, pipeline: viewPipeline };
  (views[S.view] || viewOverview)(v);
}
function noReport(v) {
  setHTML(v, html`<div class="card empty"><h2>No report selected</h2>
    <p>Import the pack, run an analysis and create a report, then come back here.</p>
    <button class="btn primary" data-go="pipeline">Go to Import &amp; analyse</button></div>`);
}

// ================================================================== VIEW: overview
function viewOverview(v) {
  const c = content();
  if (!c) return noReport(v);
  const s = c.scores || {};
  const o = s.overall || {};
  const cov = c.coverage || {};
  const runMeta = S.dataset?.run_meta || {};
  const rates = o.rates || {};
  const kpi = (label, r, help) => html`<div class="card kpi"><div class="label">${label}</div>
    <div class="value">${pct(r?.rate)}</div><div class="detail num">${r ? `${r.num} of ${r.den} answers · 95% CI ${pct(r.ci95?.[0])}–${pct(r.ci95?.[1])}` : '—'}</div>
    <div class="meter">${rateBar(r, help, { compact: true })}</div></div>`;

  setHTML(v, html`
    <div class="page-head">
      <div><h1>Where Kasparro is winning and losing in AI answers</h1>
        <p class="sub">${cov.eligible ?? '—'} archived answers from ${ENGINES.map(engLabel).join(', ')}
          ${runMeta.historical_capture_date ? html` · captured ${runMeta.historical_capture_date}` : ''}${runMeta.location ? html` · ${runMeta.location}, ${runMeta.language || ''}` : ''}.
          One historical snapshot, not a current ranking.</p></div>
      <div class="row small muted">${versionPills(c.execution)}</div>
    </div>
    <div class="stack-lg">
      ${(c.warnings || []).length ? html`<div class="stack">${c.warnings.map((w) => html`<div class="banner warn"><span class="icon">!</span><div>${w}</div></div>`)}</div>` : ''}
      <div class="kpis">
        <div class="card kpi"><div class="label">Mean visibility score</div><div class="value">${fmt1(o.mean_score)}<small>/ 100</small></div>
          <div class="detail">over ${o.n_succeeded ?? '—'} successfully analysed answers</div><div class="meter">${scoreBar(o.mean_score, ['vis-v1, mean over succeeded answers only'])}</div></div>
        ${kpi('Mentioned', rates.mention, 'Mention rate')}
        ${kpi('Recommended', rates.recommendation, 'Recommendation rate')}
        ${kpi('Negatively characterised', rates.negative, 'Negative rate')}
        ${kpi('Cites kasparro.com', rates.own_citation, 'Own-domain citation rate')}
        <div class="card kpi"><div class="label">Coverage</div><div class="value">${cov.succeeded ?? '—'}<small>/ ${cov.eligible ?? '—'}</small></div>
          <div class="detail">${cov.failed ?? 0} failed · ${cov.skipped ?? 0} skipped. Failures are excluded from rates, never scored 0.</div>
          ${(cov.failures || []).length ? html`<div class="detail">${cov.failures.map((f) => html`<a href="#" data-response="${f.response_id}" class="mono">${shortId(f.response_id)}</a> <span class="chip flag">${f.reason}</span> `)}</div>` : ''}</div>
      </div>

      <div class="cols">
        <div class="card span-12">
          <div class="card-head"><div><h2>By engine</h2><div class="sub">Same 50 prompts on each engine. Bars show the rate; whiskers the 95% interval.</div></div></div>
          <div class="table-wrap"><table class="data"><thead><tr><th>Engine</th><th class="r">Score</th><th>Mentioned</th><th>Recommended</th><th>Negative</th></tr></thead>
          <tbody>${ENGINES.map((e) => { const x = s.by_engine?.[e]; if (!x) return ''; return html`<tr><td><b>${engLabel(e)}</b><br>
            <span class="small faint num">${x.n_succeeded}/${x.n_eligible} analysed</span>${x.n_failed ? html`<br><span class="small" style="color:var(--bad)">${x.n_failed} failed</span>` : ''}</td>
            <td class="r num" ${tipAttr(`Mean visibility score ${fmt1(x.mean_score)}`, [`over ${x.n_succeeded} answers`])}><b>${fmt1(x.mean_score)}</b></td><td>${rateBar(x.rates?.mention, 'Mentioned')}</td>
            <td>${rateBar(x.rates?.recommendation, 'Recommended')}</td><td>${rateBar(x.rates?.negative, 'Negative')}</td></tr>`; })}</tbody></table></div>
        </div>
        <div class="card span-6">${brandedCompare(s.branded_vs_nonbranded)}</div>
        <div class="card span-6">${samePrompt(s.same_prompt)}</div>
      </div>

      <div class="card">
        <div class="card-head"><div><h2>Engine × prompt category</h2><div class="sub">Categories inferred from the question wording (${c.execution?.category_version || ''}). Fixed 0–100 scale.</div></div>
          <div class="segmented" id="heat-metric" role="group" aria-label="Metric">
            ${[['mean_score', 'Mean score'], ['mention', 'Mentioned'], ['recommendation', 'Recommended'], ['negative', 'Negative']].map(([k, l]) => html`<button data-m="${k}" aria-pressed="${S.heatMetric === k}">${l}</button>`)}</div></div>
        <div class="card-body table-wrap" id="heat">${heatmap(s)}</div>
        <div class="card-foot row" style="justify-content:space-between"><span>Each cell: value and successfully analysed answers (n). Hover for details.</span>
          <span class="legend-scale">0<span class="ramp">${[1, 2, 3, 4, 5, 6, 7, 8].map((i) => html`<i style="background:var(--seq-${i})"></i>`)}</span>100</span></div>
      </div>

      <div class="cols">
        <div class="card span-6">${competitorsCard(s.competitors)}</div>
        <div class="card span-6">${citationsCard(s.citations)}</div>
        <div class="card span-12">${scoreMethod(c.execution)}</div>
      </div>
    </div>`);
  $('#heat-metric').addEventListener('click', (ev) => {
    const b = ev.target.closest('[data-m]'); if (!b) return;
    S.heatMetric = b.dataset.m;
    $$('#heat-metric button').forEach((x) => x.setAttribute('aria-pressed', x === b));
    setHTML($('#heat'), heatmap(s));
  });
}
function versionPills(ex = {}) {
  return html`<span class="pill" ${tipAttr('Method versions', [`scoring ${ex.scoring_version}`, `categories ${ex.category_version}`, `classifier prompt ${ex.classifier_prompt_version}`, `synthesis prompt ${ex.synthesis_prompt_version}`])}>
    ${ex.scoring_version} · ${ex.category_version} · ${ex.classifier_prompt_version}</span>`;
}
function brandedCompare(b) {
  if (!b) return html`<div class="card-body muted">No branded split.</div>`;
  const col = (title, sub, x) => html`<div><div class="small muted">${title}</div><div class="faint small">${sub}</div>
    <div class="big" style="margin-top:8px">${fmt1(x?.mean_score)}<span class="small muted" style="font-size:13px;font-weight:500"> mean score</span></div>
    <div class="faint small num">${x?.n_succeeded}/${x?.n_eligible} analysed</div>
    <div class="lines"><div class="small">Mentioned</div>${rateBar(x?.rates?.mention, 'Mentioned')}
      <div class="small">Recommended</div>${rateBar(x?.rates?.recommendation, 'Recommended')}</div></div>`;
  return html`<div class="card-head"><div><h2>Asked about Kasparro vs. asked about the category</h2><div class="sub">The biggest split in this snapshot.</div></div></div>
    <div class="compare">${col('Branded questions', 'name Kasparro (b_*)', b.branded)}${col('Unbranded questions', 'about tools or the category (g_*)', b.non_branded)}</div>`;
}
function heatmap(s) {
  const m = S.heatMetric;
  const cats = Object.keys(s.by_category || {}).sort();
  const cell = (x, label) => {
    if (!x || !x.n_eligible) return html`<td class="faint">—</td>`;
    if (!x.n_succeeded) return html`<td class="faint" ${tipAttr(label, [`${x.n_failed} failed, ${x.n_skipped} skipped: nothing to score`])}>n/a</td>`;
    const r = m === 'mean_score' ? null : x.rates?.[m];
    const v = m === 'mean_score' ? x.mean_score / 100 : r?.rate ?? 0;
    const shown = m === 'mean_score' ? fmt1(x.mean_score) : pct(r?.rate, 0);
    const { bg, ink } = heatColour(v);
    const lines = m === 'mean_score' ? [`Mean visibility score over ${x.n_succeeded} answers`]
      : [`${r?.num} of ${r?.den} answers`, `95% CI ${pct(r?.ci95?.[0])}–${pct(r?.ci95?.[1])}`];
    if (x.n_failed) lines.push(`${x.n_failed} failed (excluded)`);
    return html`<td style="background:${bg};color:${ink}" ${tipAttr(`${label}: ${shown}`, lines)}>${shown}<small>n=${x.n_succeeded}${x.n_failed ? ` · ${x.n_failed} failed` : ''}</small></td>`;
  };
  const group = (prefix, title) => {
    const list = cats.filter((c) => c.startsWith(prefix));
    if (!list.length) return '';
    return html`<tr class="group"><th colspan="5">${title}</th></tr>${list.map((c) => html`<tr><th ${tipAttr(catLabel(c), [CATEGORY[c]?.[1] || c, c])}>${catLabel(c)}</th>
      ${ENGINES.map((e) => cell(s.by_engine_category?.[`${e}|${c}`], `${engLabel(e)} · ${catLabel(c)}`))}${cell(s.by_category?.[c], `All engines · ${catLabel(c)}`)}</tr>`)}`;
  };
  const other = cats.filter((c) => !/^[bg]_/.test(c));
  return html`<table class="heat"><thead><tr><th></th>${ENGINES.map((e) => html`<th>${engLabel(e)}</th>`)}<th>All engines</th></tr></thead><tbody>
    ${group('b_', 'Branded: the question names Kasparro')}${group('g_', 'Unbranded: tools and the category')}
    ${other.length ? html`<tr class="group"><th colspan="5">Other</th></tr>${other.map((c) => html`<tr><th>${c}</th>${ENGINES.map((e) => cell(s.by_engine_category?.[`${e}|${c}`], c))}${cell(s.by_category?.[c], c)}</tr>`)}` : ''}
    <tr class="group"><th colspan="5">All prompts</th></tr><tr><th>All categories</th>${ENGINES.map((e) => cell(s.by_engine?.[e], `${engLabel(e)} · all`))}${cell(s.overall, 'Overall')}</tr>
  </tbody></table>`;
}
function samePrompt(sp) {
  if (!sp) return html`<div class="card-body muted">No same-prompt comparison.</div>`;
  const sm = sp.summary || {};
  const row = (label, x) => {
    const tot = (x?.all || 0) + (x?.some || 0) + (x?.none || 0) || 1;
    return html`<div class="stack" style="gap:6px"><div class="row" style="justify-content:space-between"><b class="small">${label}</b><span class="small muted num">of ${tot} prompts</span></div>
      ${hbars([{ name: 'All three engines', value: x?.all || 0 }, { name: 'Some engines', value: x?.some || 0 }, { name: 'No engine', value: x?.none || 0 }], tot)}</div>`;
  };
  const pw = sp.pairwise_agreement || {};
  return html`<div class="card-head"><div><h2>Same prompt, three engines</h2><div class="sub">${sp.n_prompts_all_engines_succeeded} of ${sp.n_prompts} prompts analysed on all three engines.</div></div></div>
    <div class="card-body stack-lg">${row('Kasparro mentioned by…', sm.mention)}${row('Kasparro recommended by…', sm.recommendation)}
    <table class="data"><thead><tr><th>Engine pair</th><th class="r">Agree on mention</th><th class="r">Agree on recommendation</th></tr></thead><tbody>
      ${Object.entries(pw).map(([k, x]) => html`<tr><td>${k.split('|').map(engLabel).join(' vs ')}</td><td class="r num">${pct(x.mention_agreement)} <span class="faint">(${x.agree_mention}/${x.both_succeeded})</span></td>
      <td class="r num">${pct(x.recommendation_agreement)} <span class="faint">(${x.agree_recommendation}/${x.both_succeeded})</span></td></tr>`)}</tbody></table></div>`;
}
function competitorsCard(c) {
  if (!c?.top?.length) return html`<div class="card-body muted">No competitors extracted.</div>`;
  return html`<div class="card-head"><div><h2>Vendors named most often</h2><div class="sub">Answers naming each, out of ${c.n_succeeded_responses} analysed. ${c.n_distinct} distinct names.</div></div></div>
    <div class="card-body">${hbars(c.top.slice(0, 10).map((t) => ({
      name: t.name, value: t.n_responses, tipTitle: `${t.name}: named in ${t.n_responses} answers`,
      tip: [...ENGINES.map((e) => `${engLabel(e)}: ${t.by_engine?.[e] ?? 0}`), `alongside a Kasparro mention: ${t.with_kasparro_mention ?? '—'}`, `unbranded answers without Kasparro: ${t.nonbranded_kasparro_absent ?? '—'}`],
    })))}</div>
    <div class="card-foot">${c.n_rule_based_responses ? `${c.n_rule_based_responses} answers use rule-based extraction (no model call when Kasparro is absent); names there can include non-vendors.` : ''}</div>`;
}
function citationsCard(c) {
  if (!c) return html`<div class="card-body muted">No citations.</div>`;
  return html`<div class="card-head"><div><h2>Citations</h2><div class="sub">${c.total_occurrences} occurrences · ${c.unique_urls} unique URLs · ${c.urls_reused_across_responses} reused across answers</div></div></div>
    <div class="card-body stack"><div class="banner info"><span class="icon">i</span><div>kasparro.com cited <b>${c.own_domain_occurrences}</b> times in <b>${c.own_domain_responses}</b> answers.
      Citation presence is observed; whether a source supports the claim is unverified.</div></div>
    ${hbars((c.top_domains || []).slice(0, 8).map((d) => ({ name: d.domain, value: d.occurrences, tipTitle: `${d.domain}: ${d.occurrences} occurrences`, tip: [`in ${d.n_responses} answers`] })))}</div>
    <div class="card-foot">${c.counting_rule || ''}</div>`;
}
function scoreMethod(ex = {}) {
  const w = [['P', 'Presence', 'mentioned (deterministic rule)', '0.40'], ['R', 'Recommendation', 'presented as a suitable option, with verbatim evidence', '0.30'],
    ['Q', 'Position', '1/position if recommended and observable; 0.5 if position unknown', '0.15'], ['C', 'Own citation', 'any supplied citation on kasparro.com', '0.15'],
    ['N', 'Negative', 'negatively characterised: subtracts 30 points', '−30']];
  return html`<div class="card-head"><div><h2>How the score works</h2><div class="sub">${ex.scoring_version} · per answer, 0–100</div></div></div>
    <div class="card-body stack"><div class="formula">score = clip(100 × (0.40·P + 0.30·R + 0.15·Q + 0.15·C) − 30·N, 0, 100)</div>
    <table class="data"><tbody>${w.map(([k, n, d, wt]) => html`<tr><td class="mono"><b>${k}</b></td><td><b>${n}</b><br><span class="small muted">${d}</span></td><td class="r num">${wt}</td></tr>`)}</tbody></table>
    <p class="small muted">A mention is not a recommendation. Failed analyses are excluded from means and rates and always listed; they are never scored 0.
      Rates carry Wilson 95% intervals because cells are small (often n = 4–8).</p></div>`;
}

// ================================================================== VIEW: responses
async function viewResponses(v) {
  if (!S.run) return noReport(v);
  setHTML(v, html`<div class="skeleton"></div>`);
  let rows;
  try { rows = await ensureResults(); } catch (e) { toastError(e, 'Loading results'); return; }
  if (S.view !== 'responses') return;
  const cats = [...new Set(rows.map((r) => r.prompt_category).filter(Boolean))].sort();
  const counts = { succeeded: 0, failed: 0, skipped: 0 };
  rows.forEach((r) => { counts[r.status] = (counts[r.status] || 0) + 1; });
  const f = S.filters;
  setHTML(v, html`
    <div class="page-head"><div><h1>Every answer, accounted for</h1>
      <p class="sub">${rows.length} responses in run <span class="mono">${S.run.id}</span>: ${counts.succeeded} succeeded, ${counts.failed} failed, ${counts.skipped} skipped. Open one to read the answer with its evidence highlighted.</p></div></div>
    <div class="card">
      <div class="filters">
        <input type="text" id="f-q" placeholder="Search ID, prompt or competitor" value="${f.q}">
        <select id="f-engine"><option value="">All engines</option>${ENGINES.map((e) => html`<option value="${e}" ${f.engine === e ? raw('selected') : ''}>${engLabel(e)}</option>`)}</select>
        <select id="f-category"><option value="">All categories</option>${cats.map((c) => html`<option value="${c}" ${f.category === c ? raw('selected') : ''}>${catLabel(c)}</option>`)}</select>
        <select id="f-status"><option value="">Any status</option>${['succeeded', 'failed', 'skipped'].map((x) => html`<option ${f.status === x ? raw('selected') : ''}>${x}</option>`)}</select>
        <select id="f-label"><option value="">Any label</option>${[['mentioned', 'Mentioned'], ['recommended', 'Recommended'], ['negative', 'Negative'], ['absent', 'Absent'], ['disagree', 'Model ≠ rule baseline'], ['flagged', 'Has flags']].map(([k, l]) => html`<option value="${k}" ${f.label === k ? raw('selected') : ''}>${l}</option>`)}</select>
        <span class="small muted" id="f-count"></span>
        <button class="btn ghost sm" id="f-reset">Reset</button>
      </div>
      <div class="table-wrap" style="max-height:calc(100vh - 230px)"><table class="data"><thead><tr><th>Engine</th><th>Prompt</th><th>Category</th><th>Status</th><th>Labels</th><th class="r">Pos.</th><th>Score</th><th class="r">Citations</th><th>Flags</th></tr></thead>
      <tbody id="rows"></tbody></table></div>
    </div>`);
  const draw = () => {
    const q = f.q.toLowerCase();
    const shown = rows.filter((r) => (!f.engine || r.engine === f.engine) && (!f.category || r.prompt_category === f.category) && (!f.status || r.status === f.status)
      && (!f.label || (f.label === 'disagree' ? labelsDisagree(r) : f.label === 'flagged' ? (r.flags || []).length : r.labels?.[f.label]))
      && (!q || [r.response_id, r.prompt_id, ...(r.competitors || [])].some((x) => String(x).toLowerCase().includes(q))));
    $('#f-count').textContent = `Showing ${shown.length} of ${rows.length}`;
    setHTML($('#rows'), shown.length ? shown.map((r) => html`<tr class="clickable" data-response="${r.response_id}" tabindex="0">
      <td class="nowrap"><b>${engLabel(r.engine)}</b></td>
      <td><span class="mono small">${r.prompt_id}</span><br><span class="faint small mono">${shortId(r.response_id)}</span></td>
      <td class="nowrap">${catLabel(r.prompt_category)}</td>
      <td>${statusPill(r)}</td><td>${labelChips(r.labels)}</td>
      <td class="r num">${r.position ?? html`<span class="faint">—</span>`}</td>
      <td>${scoreBar(r.score)}</td>
      <td class="r num nowrap">${r.citations?.total_occurrences ?? 0}${r.citations?.own_domain ? html` <span class="chip recommended" ${tipAttr('Cites kasparro.com')}>own</span>` : ''}</td>
      <td>${(r.flags || []).slice(0, 2).map((x) => html`<span class="chip flag clip" title="${x}">${x}</span> `)}${(r.flags || []).length > 2 ? html`<span class="faint small">+${r.flags.length - 2}</span>` : ''}</td></tr>`)
      : html`<tr><td colspan="9" class="empty">No responses match these filters.</td></tr>`);
  };
  const bind = (id, key, ev = 'change') => $(id).addEventListener(ev, (e) => { f[key] = e.target.value; draw(); });
  bind('#f-q', 'q', 'input'); bind('#f-engine', 'engine'); bind('#f-category', 'category'); bind('#f-status', 'status'); bind('#f-label', 'label');
  $('#f-reset').addEventListener('click', () => { Object.keys(f).forEach((k) => { f[k] = ''; }); viewResponses(v); });
  $('#rows').addEventListener('keydown', (ev) => { if (ev.key === 'Enter' && ev.target.dataset.response) openResponse(ev.target.dataset.response); });
  draw();
}
const labelsDisagree = (r) => r.labels && r.rule_labels && ['mentioned', 'recommended', 'negative'].some((k) => r.labels[k] !== r.rule_labels[k]);
function statusPill(r) {
  if (r.status === 'succeeded') return html`<span class="pill good">succeeded</span>`;
  return html`<span class="pill ${r.status === 'failed' ? 'bad' : 'warn'}" ${tipAttr(`${r.status}`, [r.reason || 'no reason recorded'])}>${r.status}</span>`;
}
function labelChips(l) {
  if (!l) return html`<span class="faint small">—</span>`;
  const out = [];
  if (l.absent) out.push(html`<span class="chip absent">absent</span>`);
  if (l.mentioned) out.push(html`<span class="chip mentioned">mentioned</span>`);
  if (l.recommended) out.push(html`<span class="chip recommended">recommended</span>`);
  if (l.negative) out.push(html`<span class="chip negative">negative</span>`);
  return html`<span class="row" style="gap:4px">${out}</span>`;
}

// ------------------------------------------------------------------ response drawer
async function openResponse(responseId, extraQuotes = []) {
  const panel = openOverlay('drawer', html`<div class="drawer-head"><h2>Response <span class="mono">${shortId(responseId)}</span></h2><button class="btn ghost sm" data-close>Close</button></div>
    <div class="drawer-body"><div class="skeleton"></div></div>`);
  let resp; let result = null;
  try {
    resp = await get(`/responses/${encodeURIComponent(responseId)}`);
    const rows = await ensureResults().catch(() => null);
    result = rows?.find((r) => r.response_id === responseId) || null;
  } catch (e) { toastError(e, 'Loading response'); closeOverlay(); return; }
  if (!panel.isConnected) return;
  const quotes = [...(result?.evidence || []).map((e) => ({ q: e.quote, label: e.label })), ...extraQuotes.map((q) => ({ q, label: 'report evidence' }))];
  const hasText = !!resp.answer_text; const hasMd = !!resp.answer_markdown;
  let field = hasText ? 'answer_text' : 'answer_markdown';
  const comp = result?.components;
  const W = [['presence', 'Presence (P)', 0.40], ['recommendation', 'Recommendation (R)', 0.30], ['position', 'Position (Q)', 0.15], ['own_citation', 'Own citation (C)', 0.15]];
  setHTML(panel, html`
    <div class="drawer-head"><div class="stack" style="gap:6px">
        <div class="row"><span class="pill info">${engLabel(resp.engine)}</span>${result ? statusPill(result) : ''}<span class="pill">${catLabel(result?.prompt_category)}</span></div>
        <h2 style="font-size:17px">${resp.prompt_text}</h2>
        <div class="small muted"><span class="mono">${resp.prompt_id}</span> · response <span class="mono">${resp.response_id}</span></div></div>
      <button class="btn ghost sm" data-close>Close</button></div>
    <div class="drawer-body">
      ${result?.status === 'failed' || result?.status === 'skipped' ? html`<div class="banner ${result.status === 'failed' ? 'bad' : 'warn'}"><span class="icon">!</span><div><b>${result.status === 'failed' ? 'Analysis failed' : 'Skipped'}: ${result.reason}</b><br>
        No labels or score were produced for this answer, and it is excluded from rates and means. It is listed in the run's coverage.</div></div>` : ''}
      ${result?.labels ? html`<div class="grid-2">
        <div class="card"><div class="card-head"><h3>Labels</h3>${scoreBar(result.score)}</div><div class="card-body">
          <table class="labels-compare"><thead><tr><th></th><th>Model + rules</th><th>Rule baseline</th></tr></thead><tbody>
          ${['mentioned', 'recommended', 'negative', 'absent'].map((k) => { const a = result.labels[k]; const b = result.rule_labels?.[k]; return html`<tr><td>${k}</td><td>${a ? 'yes' : 'no'}</td><td class="${a !== b && b != null ? 'diff' : ''}">${b == null ? '—' : b ? 'yes' : 'no'}</td></tr>`; })}
          <tr><td>position</td><td>${result.position ?? '—'}</td><td>${result.trace?.rule_baseline?.position ?? '—'}</td></tr></tbody></table></div></div>
        <div class="card"><div class="card-head"><h3>Score breakdown</h3><span class="small muted">${S.run?.versions?.scoring || ''}</span></div><div class="card-body components">
          ${comp ? html`${W.map(([k, n, w]) => html`<div class="comp"><span>${n}</span><span class="w">×${w.toFixed(2)}</span>
              <div class="scorebar" style="grid-template-columns:1fr"><div class="track"><div class="fill" style="width:${(comp[k] || 0) * 100}%"></div></div></div><span class="c">+${(100 * w * (comp[k] || 0)).toFixed(1)}</span></div>`)}
            <div class="comp neg"><span>Negative (N)</span><span class="w">−30</span><span></span><span class="c">${comp.negative ? '−30.0' : '0.0'}</span></div>
            <div class="comp" style="border-top:1px solid var(--line);padding-top:6px"><b>Score</b><span></span><span class="small muted">${comp.position_known ? '' : comp.recommendation ? 'position unknown: Q = 0.5' : ''}</span><span class="c">${fmt1(result.score)}</span></div>` : html`<span class="muted">No components.</span>`}
        </div></div></div>` : ''}
      ${quotes.length ? html`<div><h3 style="margin-bottom:8px">Evidence</h3><div class="stack">${quotes.map((x) => html`<div class="quote"><q>${x.q}</q><div class="src"><span class="chip ${x.label === 'recommended' ? 'recommended' : x.label === 'negative' ? 'negative' : 'mentioned'}">${x.label}</span></div></div>`)}</div></div>` : ''}
      <div><div class="row" style="justify-content:space-between;margin-bottom:8px"><h3>Archived answer</h3>
        <div class="row small"><span class="muted">${resp.model ? `model ${resp.model}` : 'model unknown'} · captured ${resp.captured_at || 'unknown'}</span>
        ${hasText && hasMd ? html`<div class="segmented" id="ans-field"><button data-f="answer_text" aria-pressed="true">Text</button><button data-f="answer_markdown" aria-pressed="false">Markdown source</button></div>` : ''}</div></div>
        <div class="answer" id="answer"></div>
        <p class="small faint" style="margin-top:6px">Highlighted: evidence quotes. Underlined: “Kasparro”. Source text is shown verbatim and never rendered as HTML.</p></div>
      ${result ? html`<div class="grid-2">
        <div class="card"><div class="card-head"><h3>Competitors named</h3><span class="small muted">${(result.flags || []).includes('competitors_rule_based') ? 'rule-based' : 'model-extracted'}</span></div>
          <div class="card-body">${(result.competitors || []).length ? html`<div class="row" style="gap:6px">${result.competitors.map((n) => html`<span class="pill">${n}</span>`)}</div>` : html`<span class="muted">None.</span>`}</div></div>
        <div class="card"><div class="card-head"><h3>Trace</h3></div><div class="card-body"><dl class="kv">
          <dt>Mode</dt><dd>${result.trace?.execution_mode}</dd><dt>Provider</dt><dd>${result.trace?.provider}</dd><dt>Model</dt><dd>${result.trace?.model || '—'}</dd>
          <dt>Prompt</dt><dd>${result.trace?.prompt_version}</dd><dt>Model called</dt><dd>${result.trace?.llm_called ? 'yes' : `no${result.trace?.llm_skipped ? ` (${result.trace.llm_skipped})` : ''}`}</dd>
          <dt>Attempts</dt><dd>${result.trace?.attempts ?? '—'}</dd><dt>Flags</dt><dd>${(result.flags || []).length ? result.flags.map((x) => html`<span class="chip flag">${x}</span> `) : '—'}</dd></dl></div></div></div>` : ''}
      <div class="card"><div class="card-head"><h3>Supplied citations</h3><span class="small muted">${resp.citations.length} occurrences${result?.citations ? ` · ${result.citations.unique_urls} unique URLs` : ''}</span></div>
        <div class="table-wrap" style="max-height:320px"><table class="data"><thead><tr><th class="r">#</th><th>Domain</th><th>Title / URL</th><th>Where</th></tr></thead><tbody>
        ${resp.citations.map((c) => html`<tr><td class="r num faint">${c.position ?? '—'}</td><td class="nowrap">${/(^|\.)kasparro\.com$/.test(c.domain) ? html`<b>${c.domain}</b>` : c.domain}</td>
          <td><span class="small">${c.title || ''}</span><br><span class="mono faint" style="font-size:11px;overflow-wrap:anywhere">${c.url}</span></td><td class="small muted">${c.source_location || '—'}</td></tr>`)}</tbody></table></div></div>
    </div>`);
  const drawAnswer = () => setHTML($('#answer', panel), highlight(resp[field] || '', quotes.map((x) => x.q)));
  drawAnswer();
  $('#ans-field', panel)?.addEventListener('click', (ev) => {
    const b = ev.target.closest('[data-f]'); if (!b) return;
    field = b.dataset.f; $$('#ans-field button', panel).forEach((x) => x.setAttribute('aria-pressed', x === b)); drawAnswer();
  });
}
/** Escape `text`, marking evidence quotes (whitespace/case-insensitive) and brand mentions. Returns Raw HTML. */
function highlight(text, quotes) {
  const ranges = [];
  for (const q of quotes) {
    if (!q || q.length < 3) continue;
    const pattern = q.trim().split(/\s+/).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\s+');
    const m = new RegExp(pattern, 'i').exec(text);
    if (m) ranges.push({ s: m.index, e: m.index + m[0].length, cls: '' });
  }
  for (const m of text.matchAll(/kasparro/gi)) ranges.push({ s: m.index, e: m.index + m[0].length, cls: 'brand' });
  ranges.sort((a, b) => a.s - b.s || (a.cls ? 1 : -1));
  let out = ''; let pos = 0;
  for (const r of ranges) {
    if (r.s < pos) continue;   // overlapping: the earlier (evidence) range wins
    out += esc(text.slice(pos, r.s)) + `<mark${r.cls ? ` class="${r.cls}"` : ''}>${esc(text.slice(r.s, r.e))}</mark>`;
    pos = r.e;
  }
  return raw(out + esc(text.slice(pos)));
}

// ================================================================== VIEW: report & review
async function viewedVersion() {
  const rep = S.report;
  if (!S.viewVersion || S.viewVersion === rep.latest_version) return rep.latest;
  if (!S.versionCache[S.viewVersion]) S.versionCache[S.viewVersion] = await get(`/reports/${encodeURIComponent(rep.id)}/versions/${S.viewVersion}`);
  return S.versionCache[S.viewVersion];
}
async function viewReport(v) {
  const rep = S.report;
  if (!rep) return noReport(v);
  let ver;
  try { ver = await viewedVersion(); } catch (e) { toastError(e, 'Loading version'); return; }
  if (S.view !== 'report') return;
  const isLatest = ver.version === rep.latest_version;
  const r = role();
  const c = S.editing ? S.draft : ver.content;
  setHTML(v, html`
    <div class="page-head"><div><h1>Report <span class="mono" style="font-size:18px">${rep.id}</span></h1>
      <p class="sub">From run <span class="mono">${rep.analysis_run_id}</span> · created by ${rep.created_by} ${when(rep.created_at)}</p></div>
      <div class="row"><button class="btn" id="export-latest">Export latest</button>
        ${ver.state === 'approved' && !isLatest ? html`<button class="btn" id="export-this">Export v${ver.version} (superseded)</button>` : ''}</div></div>
    <div class="stack-lg">
      <div class="versions" role="group" aria-label="Versions">${rep.versions.map((x) => html`<button class="ver" data-ver="${x.version}" aria-pressed="${x.version === ver.version}">
        <span class="vt">v${x.version}<span class="pill state ${x.state}">${x.state}</span></span>
        <span class="vm">${x.decision ? `${x.decision.decision} by ${x.decision.actor}` : x.submitted_by ? `submitted by ${x.submitted_by}` : `by ${x.created_by}`}</span>
        <span class="vm">${when(x.decision?.decided_at || x.submitted_at || x.updated_at)}</span></button>`)}</div>
      <div class="card">${stateBanner(rep, ver, isLatest)}<div class="action-bar" id="actions">${actions(rep, ver, isLatest, r)}</div></div>
      ${S.preview && isLatest && ver.state === 'draft' ? previewCard(S.preview) : ''}
      ${S.editing ? editor(c, rep, ver) : readReport(c)}
      ${auditTable(rep)}
    </div>`);
  bindReport(v, rep, ver, isLatest);
}
function stateBanner(rep, ver, isLatest) {
  const d = ver.decision;
  const next = rep.latest_version + 1;
  const b = (kind, icon, title, body) => html`<div class="banner ${kind}" style="border-radius:10px 10px 0 0"><span class="icon">${icon}</span><div><b>${title}</b><br>${body}</div></div>`;
  if (ver.state === 'draft') return b('info', '✎', `v${ver.version} is a draft`, 'The analyst can edit it. Submitting freezes this exact content for review; export stays blocked until a reviewer approves it.');
  if (ver.state === 'submitted') return b('info', '⧗', `v${ver.version} is submitted and frozen`, html`Waiting for a reviewer to approve or reject it. ${isLatest ? `Any edit creates v${next} as a new draft, and this version stays as submitted.` : ''}`);
  if (ver.state === 'rejected') return b('bad', '✕', `v${ver.version} was rejected by ${d?.actor} · ${when(d?.decided_at)}`, html`“${d?.comment}”<br>Export is blocked. ${isLatest ? `Editing creates v${next}, which needs a new review.` : ''}`);
  if (ver.state === 'approved') {
    return isLatest
      ? b('good', '✓', `v${ver.version} approved by ${d?.actor} · ${when(d?.decided_at)}`, html`“${d?.comment}”<br>The latest version is approved, so export is allowed. An edit creates v${next} and blocks export of the latest until it is reviewed.`)
      : b('warn', '!', `v${ver.version} was approved, but v${rep.latest_version} is newer (${rep.versions.at(-1).state})`, html`“${d?.comment}”<br>Export of the latest is blocked. This immutable v${ver.version} can still be exported on its own, labelled as superseded.`);
  }
  return '';
}
function actions(rep, ver, isLatest, r) {
  const analyst = r === 'analyst'; const reviewer = r === 'reviewer';
  const need = (who) => raw(`disabled ${tipAttr(`Requires the ${who} role`, [`You are signed in as ${r}. Switch identity at the top right.`])}`);
  if (S.editing) {
    return html`<span class="grow small muted">${ver.state === 'draft' ? `Editing draft v${ver.version} in place.` : html`<b>Saving creates v${rep.latest_version + 1}</b> as a new draft; v${ver.version} stays ${ver.state}.`}</span>
      <button class="btn ghost" id="cancel-edit">Cancel</button><button class="btn primary" id="save-edit">Save ${ver.state === 'draft' ? 'draft' : `as v${rep.latest_version + 1}`}</button>`;
  }
  const out = [];
  if (!isLatest) out.push(html`<span class="grow small muted">Viewing an older version. Edits always start from the latest (v${rep.latest_version}).</span>`);
  else out.push(html`<span class="grow small muted">Signed in as <b>${me()?.name}</b> (${r}).</span>`);
  if (isLatest) {
    out.push(html`<button class="btn" id="edit" ${analyst ? '' : need('analyst')}>${ver.state === 'draft' ? 'Edit draft' : `Edit (creates v${rep.latest_version + 1})`}</button>`);
    if (ver.state === 'draft') out.push(html`<button class="btn primary" id="submit" ${analyst ? '' : need('analyst')}>Submit v${ver.version} for review</button>`);
  }
  if (ver.state === 'submitted') {
    out.push(html`<div style="flex-basis:100%"></div>
      <label class="field grow">Review comment <span class="hint">required; stored with your decision</span><textarea id="decision-comment" rows="2" ${reviewer ? '' : raw('disabled')} placeholder="${reviewer ? 'What did you check? What must change?' : 'Only a reviewer can decide'}"></textarea></label>
      <button class="btn bad" id="reject" ${reviewer ? '' : need('reviewer')}>Reject v${ver.version}</button>
      <button class="btn good" id="approve" ${reviewer ? '' : need('reviewer')}>Approve v${ver.version}</button>`);
  }
  return out;
}
function previewCard(p) {
  return html`<div class="card"><div class="card-head"><div><h2>Submit checks</h2><div class="sub">What submit would refuse, checked by the backend after your last save.</div></div>
    ${p.length ? html`<span class="pill bad">${p.length} problem${p.length > 1 ? 's' : ''}</span>` : html`<span class="pill good">ready to submit</span>`}</div>
    <div class="card-body">${p.length ? html`<ul class="checks">${p.map((x) => html`<li><span><b>${x.path}</b> · ${x.message} <code>${x.code}</code></span></li>`)}</ul>`
      : html`<ul class="checks ok"><li>At least 3 diagnostics and 3 remedies, every diagnostic addressed, and every quote found verbatim in the response it names.</li></ul>`}</div></div>`;
}
function readReport(c) {
  const rems = [...(c.remedies || [])].sort((a, b) => a.priority - b.priority);
  return html`
    <div class="card"><div class="card-head"><h2>Summary</h2><span class="small muted">${c.coverage?.succeeded}/${c.coverage?.eligible} analysed · ${c.coverage?.failed} failed · ${c.coverage?.skipped} skipped</span></div>
      <div class="card-body"><p class="notes">${c.summary || '—'}</p></div></div>
    <div><div class="row" style="justify-content:space-between;margin-bottom:10px"><h2>Diagnostics: the three most important wins and losses</h2><span class="small muted">pattern · explanation · how to test it</span></div>
      <div class="stack">${(c.diagnostics || []).map((d) => html`<article class="finding">
        <div class="finding-head"><div class="row"><span class="kind ${d.kind}">${d.kind} · ${d.id}</span>${addressedBy(d.id, c)}</div><h3 style="font-size:16px">${d.title}</h3></div>
        <div class="finding-body"><div class="trio"><div><h4>Recorded pattern</h4><p>${d.pattern}</p></div><div><h4>Possible explanation</h4><p>${d.possible_explanation}</p></div><div><h4>Evidence that would test it</h4><p>${d.evidence_to_test}</p></div></div>
          <div class="stack" style="gap:8px"><h4 class="small faint" style="text-transform:uppercase;letter-spacing:.05em">Evidence (${d.evidence.length})</h4>${d.evidence.map((e) => html`<div class="quote"><q>${e.quote}</q>
            <div class="src">${engLabel(e.engine)} · <a href="#" data-response="${e.response_id}" data-quote="${e.quote}">${e.response_id}</a></div></div>`)}</div></div></article>`)}</div></div>
    <div><div class="row" style="justify-content:space-between;margin-bottom:10px"><h2>Remedies, in priority order</h2><span class="small muted">no ranking promises; investigation first where evidence is thin</span></div>
      <div class="stack">${rems.map((m) => html`<article class="finding">
        <div class="finding-head"><div class="row" style="justify-content:flex-start;gap:12px;flex-wrap:nowrap"><span class="prio" ${tipAttr(`Priority ${m.priority}`)}>${m.priority}</span>
          <div style="flex:1"><div class="row" style="gap:6px;justify-content:flex-start"><span class="kind" style="color:var(--ink-2)">${m.id}</span>${m.addresses.map((a) => html`<span class="pill">${a}</span>`)}<span class="pill ${m.effort === 'low' ? 'good' : m.effort === 'high' ? 'bad' : 'warn'}">${m.effort} effort</span></div>
          <h3 style="font-size:15px;margin-top:4px">${m.problem}</h3></div></div></div>
        <div class="finding-body facets">
          <div class="facet" style="grid-column:1/-1"><h4>Action</h4><p>${m.action}</p></div>
          <div class="facet"><h4>Supporting evidence</h4><p>${m.supporting_evidence}</p></div><div class="facet"><h4>Expected benefit</h4><p>${m.expected_benefit}</p></div>
          <div class="facet"><h4>Uncertainty</h4><p>${m.uncertainty}</p></div><div class="facet"><h4>Validation step</h4><p>${m.validation_step}</p></div></div></article>`)}</div></div>
    <div class="card"><div class="card-head"><h2>Analyst notes</h2></div><div class="card-body"><p class="notes">${c.analyst_notes || html`<span class="faint">None.</span>`}</p></div></div>`;
}
const addressedBy = (id, c) => {
  const rs = (c.remedies || []).filter((r) => (r.addresses || []).includes(id)).map((r) => r.id);
  return rs.length ? html`<span class="small muted">addressed by ${rs.join(', ')}</span>` : html`<span class="pill bad">no remedy addresses this</span>`;
};
function auditTable(rep) {
  return html`<div class="card"><div class="card-head"><div><h2>Review history</h2><div class="sub">Every version and decision, as persisted: actor, decision, version, comment and time.</div></div></div>
    <div class="table-wrap"><table class="data"><thead><tr><th>Version</th><th>State</th><th>Created</th><th>Submitted</th><th>Decision</th><th>Comment</th><th>Content hash</th></tr></thead><tbody>
    ${[...rep.versions].reverse().map((x) => html`<tr><td><b>v${x.version}</b>${x.parent_version ? html`<br><span class="faint small">from v${x.parent_version}</span>` : ''}</td>
      <td><span class="pill state ${x.state}">${x.state}</span></td><td class="small">${x.created_by}<br><span class="faint">${when(x.created_at)}</span></td>
      <td class="small">${x.submitted_by || '—'}<br><span class="faint">${x.submitted_at ? when(x.submitted_at) : ''}</span></td>
      <td class="small">${x.decision ? html`<b>${x.decision.decision}</b> by ${x.decision.actor}<br><span class="faint">${when(x.decision.decided_at)}</span>` : '—'}</td>
      <td class="small" style="max-width:340px">${x.decision?.comment || '—'}</td><td class="mono faint" title="${x.content_sha256}">${x.content_sha256?.slice(0, 10)}…</td></tr>`)}</tbody></table></div></div>`;
}

// ---- editor
const ta = (path, value, rows = 3) => html`<textarea data-path="${path}" rows="${rows}">${value ?? ''}</textarea>`;
function editor(c, rep, ver) {
  return html`
    <div class="card"><div class="card-head"><h2>Summary</h2></div><div class="edit-block">${ta('summary', c.summary, 4)}</div></div>
    <div><div class="row" style="justify-content:space-between;margin-bottom:10px"><h2>Diagnostics</h2><button class="btn sm" data-act="add-diag">Add diagnostic</button></div>
    <div class="stack">${c.diagnostics.map((d, i) => html`<div class="finding"><div class="edit-block">
      <div class="row" style="justify-content:space-between"><b class="mono">${d.id}</b><div class="row">
        <label class="field" style="grid-auto-flow:column;align-items:center">Kind <select data-path="diagnostics.${i}.kind">${['win', 'loss', 'risk'].map((k) => html`<option ${d.kind === k ? raw('selected') : ''}>${k}</option>`)}</select></label>
        <button class="btn ghost sm" data-act="del-diag" data-i="${i}">Remove</button></div></div>
      <label class="field">Title<input type="text" data-path="diagnostics.${i}.title" value="${d.title}"></label>
      <div class="grid-3"><label class="field">Recorded pattern${ta(`diagnostics.${i}.pattern`, d.pattern, 5)}</label>
        <label class="field">Possible explanation${ta(`diagnostics.${i}.possible_explanation`, d.possible_explanation, 5)}</label>
        <label class="field">Evidence that would test it${ta(`diagnostics.${i}.evidence_to_test`, d.evidence_to_test, 5)}</label></div>
      <div class="stack" style="gap:8px"><div class="row" style="justify-content:space-between"><span class="small muted"><b>Evidence</b>: quotes of at least 20 characters, verbatim from the named response and engine</span>
        <button class="btn sm" data-act="add-ev" data-i="${i}">Add quote</button></div>
        ${d.evidence.map((e, j) => html`<div class="ev-edit"><input type="text" class="mono" data-path="diagnostics.${i}.evidence.${j}.response_id" value="${e.response_id}" placeholder="response id">
          <select data-path="diagnostics.${i}.evidence.${j}.engine">${ENGINES.map((x) => html`<option value="${x}" ${e.engine === x ? raw('selected') : ''}>${engLabel(x)}</option>`)}</select>
          <button class="btn ghost sm" data-act="del-ev" data-i="${i}" data-j="${j}">Remove</button>${ta(`diagnostics.${i}.evidence.${j}.quote`, e.quote, 2)}</div>`)}</div>
    </div></div>`)}</div></div>
    <div><div class="row" style="justify-content:space-between;margin-bottom:10px"><h2>Remedies</h2><button class="btn sm" data-act="add-rem">Add remedy</button></div>
    <div class="stack">${c.remedies.map((m, i) => html`<div class="finding"><div class="edit-block">
      <div class="row" style="justify-content:space-between"><b class="mono">${m.id}</b><div class="row">
        <label class="field" style="grid-auto-flow:column;align-items:center">Priority <input type="number" min="1" max="10" style="width:64px" data-path="remedies.${i}.priority" data-type="int" value="${m.priority}"></label>
        <label class="field" style="grid-auto-flow:column;align-items:center">Addresses <input type="text" style="width:110px" data-path="remedies.${i}.addresses" data-type="list" value="${(m.addresses || []).join(', ')}"></label>
        <label class="field" style="grid-auto-flow:column;align-items:center">Effort <select data-path="remedies.${i}.effort">${['low', 'medium', 'high'].map((k) => html`<option ${m.effort === k ? raw('selected') : ''}>${k}</option>`)}</select></label>
        <button class="btn ghost sm" data-act="del-rem" data-i="${i}">Remove</button></div></div>
      <label class="field">Problem${ta(`remedies.${i}.problem`, m.problem, 2)}</label>
      <label class="field">Action or investigation${ta(`remedies.${i}.action`, m.action, 3)}</label>
      <div class="grid-2"><label class="field">Supporting evidence${ta(`remedies.${i}.supporting_evidence`, m.supporting_evidence)}</label>
        <label class="field">Expected benefit${ta(`remedies.${i}.expected_benefit`, m.expected_benefit)}</label>
        <label class="field">Uncertainty${ta(`remedies.${i}.uncertainty`, m.uncertainty)}</label>
        <label class="field">Measurable validation step${ta(`remedies.${i}.validation_step`, m.validation_step)}</label></div>
    </div></div>`)}</div></div>
    <div class="card"><div class="card-head"><h2>Analyst notes</h2></div><div class="edit-block">${ta('analyst_notes', c.analyst_notes, 6)}</div></div>`;
}
function setPath(obj, path, value) {
  const keys = path.split('.');
  let o = obj;
  keys.slice(0, -1).forEach((k) => { o = o[/^\d+$/.test(k) ? Number(k) : k]; });
  o[keys.at(-1)] = value;
}
const nextId = (list, prefix) => `${prefix}${Math.max(0, ...list.map((x) => Number(String(x.id).slice(1)) || 0)) + 1}`;

function bindReport(v, rep, ver, isLatest) {
  $$('.ver', v).forEach((b) => b.addEventListener('click', () => {
    if (S.editing && !confirm('Discard unsaved edits?')) return;
    S.editing = false; S.viewVersion = Number(b.dataset.ver); render();
  }));
  $('#export-latest', v)?.addEventListener('click', () => doExport(rep, null));
  $('#export-this', v)?.addEventListener('click', () => doExport(rep, ver.version));
  $('#edit', v)?.addEventListener('click', () => { S.editing = true; S.draft = clone(rep.latest.content); render(); });
  $('#cancel-edit', v)?.addEventListener('click', () => { S.editing = false; S.draft = null; render(); });
  $('#save-edit', v)?.addEventListener('click', (ev) => saveEdit(ev.currentTarget));
  $('#submit', v)?.addEventListener('click', (ev) => doSubmit(ev.currentTarget));
  $('#approve', v)?.addEventListener('click', (ev) => doDecide(ev.currentTarget, ver.version, 'approve'));
  $('#reject', v)?.addEventListener('click', (ev) => doDecide(ev.currentTarget, ver.version, 'reject'));
  if (!S.editing) return;
  v.addEventListener('input', (ev) => {
    const el = ev.target; if (!el.dataset.path) return;
    let value = el.value;
    if (el.dataset.type === 'int') value = Number(value);
    if (el.dataset.type === 'list') value = value.split(',').map((x) => x.trim()).filter(Boolean);
    setPath(S.draft, el.dataset.path, value);
  });
  v.addEventListener('click', (ev) => {
    const b = ev.target.closest('[data-act]'); if (!b) return;
    const i = Number(b.dataset.i); const d = S.draft;
    const act = b.dataset.act;
    if (act === 'add-ev') d.diagnostics[i].evidence.push({ response_id: '', engine: 'chatgpt', quote: '' });
    if (act === 'del-ev') d.diagnostics[i].evidence.splice(Number(b.dataset.j), 1);
    if (act === 'add-diag') d.diagnostics.push({ id: nextId(d.diagnostics, 'D'), kind: 'risk', title: '', pattern: '', possible_explanation: '', evidence_to_test: '', metrics: {}, evidence: [{ response_id: '', engine: 'chatgpt', quote: '' }] });
    if (act === 'del-diag') d.diagnostics.splice(i, 1);
    if (act === 'add-rem') d.remedies.push({ id: nextId(d.remedies, 'R'), priority: d.remedies.length + 1, addresses: [], problem: '', supporting_evidence: '', action: '', expected_benefit: '', effort: 'medium', uncertainty: '', validation_step: '' });
    if (act === 'del-rem') d.remedies.splice(i, 1);
    const y = window.scrollY; render(); requestAnimationFrame(() => window.scrollTo(0, y));
  });
}
function busy(btn, on) {
  if (!btn) return;
  if (on) { btn.dataset.label = btn.innerHTML; btn.disabled = true; btn.innerHTML = `<span class="spin"></span>${btn.innerHTML}`; }
  else { btn.disabled = false; if (btn.dataset.label) btn.innerHTML = btn.dataset.label; }
}
const ifMatch = () => ({ 'If-Match': `"${S.report.etag}"` });
async function saveEdit(btn) {
  const d = S.draft;
  const body = { summary: d.summary, diagnostics: d.diagnostics, remedies: d.remedies, analyst_notes: d.analyst_notes };
  busy(btn, true);
  try {
    const out = await api('PATCH', `/reports/${encodeURIComponent(S.report.id)}`, { body, headers: ifMatch() });
    S.preview = out.evidence_preview || [];
    toast('good', out.created_new_version ? `Saved as new draft v${out.edited_version}` : `Draft v${out.edited_version} saved`,
      out.created_new_version ? 'The previous version stays frozen. This draft needs a new review.' : (S.preview.length ? `${S.preview.length} submit check(s) need attention.` : 'Ready to submit.'));
    S.editing = false; S.draft = null; S.viewVersion = null;
    await refreshReports();
  } catch (e) {
    busy(btn, false);
    if (e.status === 412) { toast('warn', 'Someone else changed this report', 'Your edit was not saved. The report has been reloaded; re-apply your change.', e.code); S.editing = false; await refreshReports(); return; }
    if (e.details && Array.isArray(e.details)) showProblems('Edit refused', e);
    else toastError(e, 'Save');
  }
}
async function doSubmit(btn) {
  busy(btn, true);
  try {
    const out = await api('POST', `/reports/${encodeURIComponent(S.report.id)}/submit`, { headers: ifMatch() });
    S.preview = null;
    toast('good', `v${out.version ?? S.report.latest_version} submitted`, 'The version is now frozen. A reviewer can approve or reject it.');
    await refreshReports();
  } catch (e) {
    busy(btn, false);
    if (e.status === 422) showProblems('Submit blocked', e); else if (e.status === 412) { toast('warn', 'Report changed since you read it', 'Reloaded. Check the latest content, then submit again.', e.code); await refreshReports(); } else toastError(e, 'Submit');
  }
}
async function doDecide(btn, version, decision) {
  const comment = $('#decision-comment')?.value.trim() || '';
  if (!comment) { toast('warn', 'A comment is required', 'Say what you checked, or what has to change.'); $('#decision-comment')?.focus(); return; }
  busy(btn, true);
  try {
    await api('POST', `/reports/${encodeURIComponent(S.report.id)}/decision`, { body: { version, decision, comment } });
    toast('good', decision === 'approve' ? `v${version} approved` : `v${version} rejected`, decision === 'approve' ? 'Export of this version is now allowed.' : 'Export is blocked. The analyst can edit to create a new version.');
    await refreshReports();
  } catch (e) { busy(btn, false); toastError(e, 'Decision'); }
}
async function refreshReports() {
  S.reports = (await get('/reports')).items;
  await loadReport();
}
function showProblems(title, e) {
  const list = Array.isArray(e.details) ? e.details : [];
  openOverlay('modal', html`<div class="modal-head"><h2>${title}</h2><button class="btn ghost sm" data-close>Close</button></div>
    <div class="modal-body"><div class="banner bad"><span class="icon">!</span><div><b>${e.message}</b><br><code>${e.status} ${e.code}</code></div></div>
    ${list.length ? html`<ul class="checks">${list.map((x) => html`<li><span><b>${x.path || (x.loc || []).join('.')}</b> · ${x.message || x.msg} ${x.code || x.type ? html`<code>${x.code || x.type}</code>` : ''}</span></li>`)}</ul>` : ''}
    <p class="small muted">Nothing was changed. Fix these in the draft and try again.</p></div>
    <div class="modal-foot"><button class="btn primary" data-close>OK</button></div>`);
}
const EXPORT_WHY = {
  not_approved: 'The latest version has not been approved. Submit it and have a reviewer approve it first.',
  rejected: 'The latest version was rejected. Edit it (which creates a new draft), submit and get approval.',
  stale: 'A newer version exists than the approved one, so the approval no longer covers the latest content. Export the older approved version explicitly, or get the new one reviewed.',
  approval_expired: 'The approval is older than the allowed age. The report needs a fresh review.',
  approval_outdated: 'The scoring, category or classifier method changed since approval. Re-run the analysis and review again.',
};
async function doExport(rep, version) {
  const path = `/reports/${encodeURIComponent(rep.id)}/export${version ? `?version=${version}` : ''}`;
  try {
    const out = await get(path);
    const panel = openOverlay('modal', html`<div class="modal-head"><h2>Export v${out.version}</h2><button class="btn ghost sm" data-close>Close</button></div>
      <div class="modal-body">
        <div class="banner ${out.superseded_by ? 'warn' : 'good'}"><span class="icon">${out.superseded_by ? '!' : '✓'}</span><div><b>${out.superseded_by ? `Approved, but superseded by v${out.superseded_by}` : 'Approved version, export allowed'}</b><br>
          Approved by ${out.approved_by} · ${when(out.approved_at)} · execution mode <b>${out.execution_mode}</b></div></div>
        <dl class="kv"><dt>Report</dt><dd class="mono">${out.report_id}</dd><dt>Version</dt><dd>v${out.version} (${out.state})</dd><dt>Content hash</dt><dd class="mono">${out.content_sha256}</dd>
          <dt>Comment</dt><dd>${out.decision_comment}</dd></dl>
        <details><summary class="small muted" style="cursor:pointer">Show JSON</summary><pre class="json">${JSON.stringify(out, null, 2)}</pre></details></div>
      <div class="modal-foot"><button class="btn" data-close>Close</button><button class="btn primary" id="dl">Download JSON</button></div>`, { wide: true });
    $('#dl', panel).addEventListener('click', () => {
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob([JSON.stringify(out, null, 2)], { type: 'application/json' }));
      a.download = `${out.report_id}_v${out.version}.json`; a.click(); URL.revokeObjectURL(a.href);
    });
  } catch (e) {
    if (!(e instanceof ApiError)) { toastError(e, 'Export'); return; }
    const d = e.details || {};
    openOverlay('modal', html`<div class="modal-head"><h2>Export refused</h2><button class="btn ghost sm" data-close>Close</button></div>
      <div class="modal-body"><div class="banner bad"><span class="icon">✕</span><div><b>${e.message}</b><br><code>${e.status} ${e.code}</code></div></div>
        <p>${EXPORT_WHY[e.code] || 'The backend refused this export.'}</p>
        ${Object.keys(d).length ? html`<pre class="json">${JSON.stringify(d, null, 2)}</pre>` : ''}</div>
      <div class="modal-foot">${rep.latest_approved_version && !version ? html`<button class="btn" id="exp-older">Export approved v${rep.latest_approved_version} instead</button>` : ''}<button class="btn primary" data-close>OK</button></div>`);
    $('#exp-older')?.addEventListener('click', () => { closeOverlay(); doExport(rep, rep.latest_approved_version); });
  }
}

// ================================================================== VIEW: import & analyse
async function viewPipeline(v) {
  setHTML(v, html`<div class="skeleton"></div>`);
  let datasets = []; let runs = [];
  try { [datasets, runs] = await Promise.all([get('/datasets').then((x) => x.items), get('/analyses').then((x) => x.items)]); }
  catch (e) { toastError(e, 'Loading'); }
  if (S.view !== 'pipeline') return;
  const analyst = role() === 'analyst';
  const dis = analyst ? '' : raw(`disabled ${tipAttr('Requires the analyst role', ['Reviewers can read everything but only decide on submitted versions.'])}`);
  const modes = [...new Set(['replay', 'stub', S.health?.llm_mode].filter(Boolean))];
  const dsName = Object.fromEntries(datasets.map((d) => [d.id, d.name]));
  const reportFor = Object.fromEntries(S.reports.map((r) => [r.analysis_run_id, r]));
  setHTML(v, html`
    <div class="page-head"><div><h1>Import &amp; analyse</h1><p class="sub">Import validates every record. Re-importing the same response is reused, never duplicated. Analysis accounts for every response.</p></div></div>
    ${analyst ? '' : html`<div class="banner warn" style="margin-bottom:16px"><span class="icon">!</span><div><b>You are signed in as a reviewer.</b> Importing, analysing and creating reports need the analyst role; the server would refuse them (403).</div></div>`}
    <div class="steps">
      <form class="card step-card" id="f-import"><div class="card-head"><h2><span class="n">1</span>Import a dataset</h2></div>
        <div class="card-body stack">
          <label class="field">Name<input type="text" id="i-name" value="kasparro-2026-07-31" required></label>
          <div class="grid-2"><label class="field">Source<select id="i-kind"><option value="real_pack">Real pack</option><option value="synthetic">Synthetic fixture</option></select></label>
          <label class="field" title="Must resolve inside a configured data root (DATA_ROOTS)">Pack path<input type="text" id="i-path" value="pack" list="paths"></label></div>
          <datalist id="paths"><option value="pack"><option value="data_synthetic"></datalist>
          <div id="i-out"></div></div>
        <div class="card-foot row" style="justify-content:flex-end"><button class="btn primary" type="submit" ${dis}>Import</button></div></form>
      <form class="card step-card" id="f-run"><div class="card-head"><h2><span class="n">2</span>Run an analysis</h2></div>
        <div class="card-body stack">
          <label class="field">Dataset<select id="r-ds">${datasets.map((d) => html`<option value="${d.id}">${d.name} · ${d.source_kind} · ${d.id}</option>`)}</select></label>
          <div class="grid-2"><label class="field">Mode<select id="r-mode">${modes.map((m) => html`<option ${m === S.health?.llm_mode ? raw('selected') : ''}>${m}</option>`)}</select></label>
          <label class="field">Run<select id="r-bg"><option value="">wait for result</option><option value="1">in background</option></select></label></div>
          <p class="small muted">replay = recorded model outputs (no model call) · stub = deterministic test double · local/live = real model, if configured.</p>
          <div id="r-out"></div></div>
        <div class="card-foot row" style="justify-content:flex-end"><button class="btn primary" type="submit" ${datasets.length ? dis : raw('disabled')}>Run analysis</button></div></form>
      <form class="card step-card" id="f-report"><div class="card-head"><h2><span class="n">3</span>Create a report</h2></div>
        <div class="card-body stack">
          <label class="field">Completed run<select id="p-run">${runs.filter((r) => r.status.startsWith('completed')).map((r) => html`<option value="${r.id}">${r.id} · ${r.execution_mode} · ${dsName[r.dataset_id] || r.dataset_id}</option>`)}</select></label>
          <p class="small muted">Creates v1 as a draft with the run's scores, three diagnostics and three remedies. The analyst edits it, then submits it for review.</p></div>
        <div class="card-foot row" style="justify-content:flex-end"><button class="btn primary" type="submit" ${runs.length ? dis : raw('disabled')}>Create report</button></div></form>
    </div>
    <div class="card" style="margin-top:20px"><div class="card-head"><h2>Analysis runs</h2><span class="small muted">${runs.length}</span></div>
      <div class="table-wrap"><table class="data"><thead><tr><th>Run</th><th>Dataset</th><th>Status</th><th>Mode</th><th class="r">Eligible</th><th class="r">Succeeded</th><th class="r">Failed</th><th class="r">Skipped</th><th>Started</th><th>Report</th></tr></thead><tbody>
      ${runs.length ? runs.map((r) => html`<tr><td class="mono small">${r.id}</td><td class="small">${dsName[r.dataset_id] || r.dataset_id}</td>
        <td><span class="pill ${r.status === 'completed' ? 'good' : r.status === 'completed_with_errors' ? 'warn' : r.status === 'running' ? 'info' : 'bad'}">${r.status.replace(/_/g, ' ')}</span></td>
        <td>${r.execution_mode}${r.model ? html`<br><span class="faint small">${r.model}</span>` : ''}</td>
        <td class="r num">${r.counts?.eligible ?? '—'}</td><td class="r num">${r.counts?.succeeded ?? '—'}</td><td class="r num">${r.counts?.failed ?? '—'}</td><td class="r num">${r.counts?.skipped ?? '—'}</td>
        <td class="small">${when(r.started_at)}</td>
        <td>${reportFor[r.id] ? html`<button class="btn sm" data-open-report="${reportFor[r.id].id}">Open ${reportFor[r.id].id}</button>` : html`<span class="faint small">—</span>`}</td></tr>`)
        : html`<tr><td colspan="10" class="empty">No runs yet.</td></tr>`}</tbody></table></div></div>
    <div class="card" style="margin-top:16px"><div class="card-head"><h2>Datasets</h2><span class="small muted">${datasets.length}</span></div>
      <div class="table-wrap"><table class="data"><thead><tr><th>Dataset</th><th>Source</th><th>Prompts</th><th>Responses</th><th>Citations</th><th>Imported</th></tr></thead><tbody>
      ${datasets.length ? datasets.map((d) => html`<tr><td><b>${d.name}</b><br><span class="mono faint small">${d.id}</span></td><td>${d.source_kind}${d.synthetic ? html` <span class="pill bad">synthetic</span>` : ''}</td>
        ${['prompts', 'responses', 'citations'].map((k) => html`<td class="small num">${countLine(d.counts?.[k])}</td>`)}<td class="small">${d.created_by}<br><span class="faint">${when(d.created_at)}</span></td></tr>`)
        : html`<tr><td colspan="6" class="empty">Nothing imported yet.</td></tr>`}</tbody></table></div></div>`);

  $('#i-kind').addEventListener('change', (e) => { $('#i-path').value = e.target.value === 'synthetic' ? 'data_synthetic' : 'pack'; });
  $('#f-import').addEventListener('submit', async (ev) => {
    ev.preventDefault(); const btn = ev.submitter; busy(btn, true);
    try {
      const out = await api('POST', '/datasets', { body: { name: $('#i-name').value.trim(), source_kind: $('#i-kind').value, pack_path: $('#i-path').value.trim() } });
      toast('good', `Imported ${out.id}`, `${out.errors_total} record error(s).`);
      await viewPipeline(v);
      setHTML($('#i-out'), html`<div class="banner ${out.errors_total ? 'warn' : 'good'}"><span class="icon">${out.errors_total ? '!' : '✓'}</span><div><b>${out.id}</b>
        <div class="counts" style="margin-top:6px"><span></span><span>new</span><span>reused</span><span>rejected</span>
        ${['prompts', 'responses', 'citations'].map((k) => html`<span>${k}</span><b>${out.counts?.[k]?.new}</b><b>${out.counts?.[k]?.reused}</b><b>${out.counts?.[k]?.rejected}</b>`)}</div></div></div>`);
    } catch (e) { busy(btn, false); if (Array.isArray(e.details)) showProblems('Import refused', e); else toastError(e, 'Import'); }
  });
  $('#f-run').addEventListener('submit', async (ev) => {
    ev.preventDefault(); const btn = ev.submitter; busy(btn, true);
    const bg = !!$('#r-bg').value;
    try {
      let run = await api('POST', '/analyses', { body: { dataset_id: $('#r-ds').value, mode: $('#r-mode').value, background: bg } });
      while (run.status === 'running') { await new Promise((r) => setTimeout(r, 1500)); run = await get(`/analyses/${run.id}`); }
      toast(run.status === 'completed' ? 'good' : 'warn', `Run ${run.id}: ${run.status.replace(/_/g, ' ')}`, `${run.counts?.succeeded} succeeded · ${run.counts?.failed} failed · ${run.counts?.skipped} skipped`);
      await viewPipeline(v);
    } catch (e) { busy(btn, false); toastError(e, 'Analysis'); }
  });
  $('#f-report').addEventListener('submit', async (ev) => {
    ev.preventDefault(); const btn = ev.submitter; busy(btn, true);
    try {
      const rep = await api('POST', '/reports', { body: { analysis_run_id: $('#p-run').value } });
      toast('good', `Report ${rep.id} created`, 'v1 is a draft.');
      S.reportId = rep.id; S.reports = (await get('/reports')).items; await loadReport(); navigate('report');
    } catch (e) { busy(btn, false); toastError(e, 'Create report'); }
  });
  $$('[data-open-report]', v).forEach((b) => b.addEventListener('click', async () => {
    S.reportId = b.dataset.openReport; S.preview = null; await loadReport(); navigate('report');
  }));
}
const countLine = (x) => (x ? html`<b>${x.new}</b> new · ${x.reused} reused${x.rejected ? html` · <span style="color:var(--bad)">${x.rejected} rejected</span>` : ''}` : '—');

// ------------------------------------------------------------------ boot
(async function boot() {
  try { S.health = await get('/health'); } catch { toast('bad', 'API unreachable', 'Is the server running?'); }
  await loadAll();
  if (!me()) openIdentity();
})();
