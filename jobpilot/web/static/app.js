// JobPilot dashboard: tiny hash router + fetch helpers. No framework, no CDN.
"use strict";

const $app = document.getElementById("app");
const STATUS_LABEL = {
  new: "New", qualified: "Qualified", ready: "Ready (has email)", no_contact: "No HR email", prepared: "Prepared",
  drafted: "In Gmail Drafts", applied: "Applied", skipped: "Skipped", rejected: "Rejected", error: "Error",
  target: "AI company · has email", not_ai: "Not AI", no_website: "No website", queued: "Queued",
  contacted: "Contacted", failed: "Failed",
};
const kindChip = (k) => k === "cold" ? `<span class="badge cold">Cold email</span> ` : "";
let lastEventId = 0;
let currentTask = null;

// ---------------------------------------------------------------- helpers
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const h = (strings, ...vals) => strings.reduce((out, s, i) => out + s + (i < vals.length ? vals[i] : ""), "");

async function api(path, opts = {}) {
  const init = { headers: { "Content-Type": "application/json" }, ...opts };
  if (init.body && typeof init.body !== "string") init.body = JSON.stringify(init.body);
  const r = await fetch(path, init);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
  return data;
}

function toast(msg, err = false) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.className = "toast show" + (err ? " err" : "");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.className = "toast"), 3600);
}

const badge = (status) => `<span class="badge ${esc(status)}">${esc(STATUS_LABEL[status] || status)}</span>`;
const scoreChip = (s) => s == null ? `<span class="score">–</span>` : `<span class="score ${s >= 85 ? "hi" : s >= 65 ? "mid" : ""}">${s}</span>`;
const words = (t) => (t.match(/\b[\w'’.+/-]+\b/g) || []).length;

async function withBusy(btn, fn) {
  const label = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = "Working…";
  try { return await fn(); }
  catch (e) { toast(e.message, true); }
  finally { btn.disabled = false; btn.innerHTML = label; }
}

// ---------------------------------------------------------------- router
const routes = [
  [/^#?\/?$/, viewHome, "home"],
  [/^#\/jobs(?:\?(.*))?$/, viewJobs, "jobs"],
  [/^#\/job\/(\d+)$/, viewJob, "jobs"],
  [/^#\/companies(?:\?(.*))?$/, viewCompanies, "companies"],
  [/^#\/drafts$/, viewDrafts, "drafts"],
  [/^#\/add$/, viewAdd, "add"],
  [/^#\/settings$/, viewSettings, "settings"],
];

async function route() {
  const hash = location.hash || "#/";
  for (const [re, fn, nav] of routes) {
    const m = hash.match(re);
    if (m) {
      document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === nav));
      try { await fn(...m.slice(1)); } catch (e) { $app.innerHTML = `<div class="panel empty">${esc(e.message)}</div>`; }
      return;
    }
  }
  location.hash = "#/";
}
window.addEventListener("hashchange", route);

// ---------------------------------------------------------------- task polling
async function pollSummary() {
  try {
    const s = await api("/api/summary");
    const pill = document.getElementById("task-pill");
    pill.className = "task-pill " + (s.task ? "busy" : "idle");
    document.getElementById("task-text").textContent = s.task ? `Running: ${s.task}` : "Idle";
    if (currentTask && !s.task) {
      const last = s.last_task;
      toast(last && last.ok ? `Finished: ${last.task}` : `Failed: ${last ? last.error : ""}`, !(last && last.ok));
      if ((location.hash || "#/") === "#/") viewHome();
    }
    currentTask = s.task;
    return s;
  } catch { return null; }
}
setInterval(pollSummary, 2500);

// ---------------------------------------------------------------- Dashboard
async function viewHome() {
  const s = await api("/api/summary");
  const c = s.counts;
  const n = (k) => c[k] || 0;
  const pct = Math.min(100, Math.round((100 * s.drafts_today) / Math.max(1, s.draft_cap)));
  $app.innerHTML = h`
    <h1>Dashboard</h1>
    <p class="sub">Find fresher AI/ML openings, get the company's HR email, tailor a 2-page resume and a short email, and save it to your Gmail Drafts. Nothing is sent automatically.</p>

    <div class="panel hero">
      <div style="flex:1">
        <h2>Run the whole pipeline</h2>
        <p>1) Openings: Technopark, Infopark and job boards → roles that fit (score ≥ ${s.min_score}) → HR email → tailored resume + email.
           2) Cold emails: AI/ML companies from the park directories → HR email → tailored resume + cold email.
           Everything lands in Gmail Drafts, one email per company.</p>
      </div>
      <div class="row">
        <label style="color:#d7e6f5;margin:0">Max drafts</label>
        <input id="limit" type="number" min="1" max="${s.draft_cap}" value="${Math.max(0, s.draft_cap - s.drafts_today)}">
        <button class="btn primary" id="run-full" ${s.task ? "disabled" : ""}>▶ Run now</button>
        <button class="btn ghost" id="run-discover" ${s.task ? "disabled" : ""}>Only find openings</button>
      </div>
    </div>

    <div class="grid g4 mt">
      <div class="panel stat"><div class="label">Openings tracked</div><div class="value">${s.total}</div>
        <div class="hint">${n("rejected")} filtered out by your rules</div></div>
      <div class="panel stat"><div class="label">Ready to tailor</div><div class="value">${n("ready")}</div>
        <div class="hint">fit + HR email found</div></div>
      <div class="panel stat"><div class="label">Gmail drafts today</div><div class="value">${s.drafts_today} <span class="muted small">/ ${s.draft_cap}</span></div>
        <div class="bar"><span style="width:${pct}%"></span></div></div>
      <div class="panel stat"><div class="label">Gemini calls today</div><div class="value">${s.llm_calls_today} <span class="muted small">/ ${s.llm_cap}</span></div>
        <div class="hint">${s.gemini_configured ? "API key set" : "⚠ no GEMINI key in .env"} · ${s.gmail_configured ? "Gmail set" : "⚠ Gmail not set"}</div></div>
    </div>

    <div class="panel mt">
      <div class="row"><h2 style="margin:0">Cold emails to AI companies</h2><span class="spacer"></span>
        <span class="muted small">${s.cold.enabled ? "" : "disabled in config.yaml · "}${s.cold.drafts_today} / ${s.cold.cap} today</span>
        <button class="btn sm" id="run-cold" ${s.task ? "disabled" : ""}>✉ Cold emails only</button></div>
      <div class="funnel mt">
        ${[["", "In directory", Object.values(s.cold.companies).reduce((a, b) => a + b, 0)], ["new", "Not checked yet"], ["target", "AI + HR email"],
           ["no_contact", "AI, no email"], ["not_ai", "Not AI"], ["contacted", "Contacted"]]
          .map(([k, l, v]) => `<div class="step ${["not_ai", "new", ""].includes(k) ? "gray" : ""}" data-company="${k}"><b>${v ?? (s.cold.companies[k] || 0)}</b><span>${l}</span></div>`).join("")}
      </div>
    </div>

    <div class="panel mt">
      <h2>Openings pipeline</h2>
      <div class="funnel">
        ${[["qualified", "Qualified"], ["no_contact", "No HR email"], ["ready", "Ready"], ["prepared", "Prepared"], ["drafted", "In Gmail Drafts"], ["applied", "Applied"], ["skipped", "Skipped"], ["rejected", "Rejected"]]
          .map(([k, l]) => `<div class="step ${["skipped", "rejected", "no_contact"].includes(k) ? "gray" : ""}" data-status="${k}"><b>${n(k)}</b><span>${l}</span></div>`).join("")}
      </div>
    </div>

    <div class="panel mt">
      <div class="row"><h2 style="margin:0">Activity</h2><span class="spacer"></span><span class="muted small">live</span></div>
      <div class="log mt" id="log"></div>
    </div>`;

  document.querySelectorAll(".funnel .step[data-status]").forEach((el) => el.onclick = () => (location.hash = `#/jobs?status=${el.dataset.status}`));
  document.querySelectorAll(".funnel .step[data-company]").forEach((el) => el.onclick = () => (location.hash = `#/companies${el.dataset.company ? "?status=" + el.dataset.company : ""}`));
  document.getElementById("run-cold").onclick = (e) => withBusy(e.currentTarget, async () => {
    await api("/api/run/cold", { method: "POST", body: { limit: limit() } });
    toast("Finding AI companies and writing cold emails…");
    currentTask = "cold";
  });
  const limit = () => parseInt(document.getElementById("limit").value || "0", 10) || null;
  document.getElementById("run-full").onclick = (e) => withBusy(e.currentTarget, async () => {
    await api("/api/run/full", { method: "POST", body: { limit: limit() } });
    toast("Started. Watch the activity log.");
    currentTask = "full";
  });
  document.getElementById("run-discover").onclick = (e) => withBusy(e.currentTarget, async () => {
    await api("/api/run/discover", { method: "POST", body: {} });
    toast("Searching for openings…");
    currentTask = "discover";
  });
  lastEventId = 0;
  await refreshLog(true);
}

async function refreshLog(reset = false) {
  const box = document.getElementById("log");
  if (!box) return;
  const evs = await api(`/api/events?after=${reset ? 0 : lastEventId}&limit=150`);
  if (reset) box.innerHTML = "";
  for (const ev of evs) {
    lastEventId = Math.max(lastEventId, ev.id);
    const line = document.createElement("div");
    line.className = ev.level;
    line.innerHTML = `<time>${esc(ev.ts.replace("T", " ").slice(5, 19))}</time>${esc(ev.message)}`;
    box.appendChild(line);
  }
  if (evs.length) box.scrollTop = box.scrollHeight;
  if (!evs.length && reset) box.innerHTML = `<div class="muted">No activity yet. Press “Run now”.</div>`;
}
setInterval(() => refreshLog(false).catch(() => {}), 2000);

// ---------------------------------------------------------------- Openings
const FILTERS = [
  ["", "All"], ["ready", "Ready"], ["prepared", "Prepared"], ["drafted", "In Gmail"], ["no_contact", "No HR email"],
  ["qualified", "Qualified"], ["applied", "Applied"], ["skipped", "Skipped"], ["rejected", "Rejected"], ["error", "Errors"],
];

async function viewJobs(qs) {
  const params = new URLSearchParams(qs || "");
  const status = params.get("status") || "";
  const q = params.get("q") || "";
  const rows = await api(`/api/jobs?${new URLSearchParams({ kind: "opening", ...(status && { status }), ...(q && { q }) })}`);
  $app.innerHTML = h`
    <div class="row"><div><h1>Openings</h1><p class="sub">${rows.length} shown · sorted by fit score</p></div>
      <span class="spacer"></span><button class="btn" id="rescreen">Re-apply rules</button></div>
    <div class="panel">
      <div class="row">
        <div class="chips">${FILTERS.map(([k, l]) => `<span class="chip ${k === status ? "on" : ""}" data-k="${k}">${l}</span>`).join("")}</div>
        <span class="spacer"></span>
        <input id="q" placeholder="Search title, company, city…" value="${esc(q)}" style="max-width:280px">
      </div>
      <div class="mt">${rows.length ? h`
        <table><thead><tr><th>Fit</th><th>Role</th><th>Location</th><th>HR email</th><th>Status</th><th></th></tr></thead><tbody>
        ${rows.map((r) => h`<tr class="click" data-id="${r.id}">
          <td>${scoreChip(r.score)}</td>
          <td><div class="t">${esc(r.title)}</div><div class="s">${esc(r.company)} · ${esc(r.source)}</div></td>
          <td class="small">${esc(r.location || "")}</td>
          <td class="small">${r.hr_email ? esc(r.hr_email) : `<span class="muted">—</span>`}</td>
          <td>${badge(r.status)}<div class="s" title="${esc(r.reason || "")}">${esc((r.reason || "").slice(0, 60))}</div></td>
          <td><a href="#/job/${r.id}">Open →</a></td></tr>`).join("")}
        </tbody></table>` : `<div class="empty">Nothing here yet.</div>`}</div>
    </div>`;
  document.querySelectorAll(".chip").forEach((c) => c.onclick = () => {
    const p = new URLSearchParams({ ...(c.dataset.k && { status: c.dataset.k }), ...(q && { q }) });
    location.hash = `#/jobs?${p}`;
  });
  const qi = document.getElementById("q");
  qi.onkeydown = (e) => { if (e.key === "Enter") location.hash = `#/jobs?${new URLSearchParams({ ...(status && { status }), ...(qi.value && { q: qi.value }) })}`; };
  document.querySelectorAll("tr.click").forEach((tr) => tr.onclick = (e) => { if (e.target.tagName !== "A") location.hash = `#/job/${tr.dataset.id}`; });
  document.getElementById("rescreen").onclick = (e) => withBusy(e.currentTarget, async () => {
    await api("/api/run/rescreen", { method: "POST", body: {} });
    toast("Re-checking every open job against config.yaml…");
    currentTask = "rescreen";
  });
}

// ---------------------------------------------------------------- Job detail
async function viewJob(id) {
  const { job, draft } = await api(`/api/jobs/${id}`);
  const meta = draft?.resume_meta || {};
  const tail = draft?.tailoring || {};
  $app.innerHTML = h`
    <div class="row">${job.kind === "cold" ? `<a href="#/companies">← Companies</a>` : `<a href="#/jobs">← Openings</a>`}</div>
    <div class="row mt" style="align-items:flex-start">
      <div style="flex:1;min-width:0"><h1>${kindChip(job.kind)}${esc(job.title)}</h1>
        <p class="sub" style="margin-bottom:12px">${esc(job.company)} · ${esc(job.location || "")}</p></div>
      ${scoreChip(job.score)} ${badge(job.status)}
    </div>
    <div class="split">
      <div class="panel">
        <div class="kv">
          <div>HR email</div><div>${job.hr_email ? `<b>${esc(job.hr_email)}</b> <span class="muted small">(${esc(job.email_source || "")})</span>` : `<span class="muted">not found</span>`}</div>
          <div>Source</div><div>${esc(job.source)} ${job.url ? `· <a href="${esc(job.url)}" target="_blank" rel="noopener">listing ↗</a>` : ""}</div>
          <div>Experience</div><div>${esc(job.experience || "not stated")}</div>
          <div>Closes</div><div>${esc(job.closes_at || "—")}</div>
          <div>Why</div><div class="small">${esc(job.reason || "")}</div>
        </div>
        <div class="row mt">
          <input id="email" placeholder="hr@company.com" value="${esc(job.hr_email || "")}" style="flex:1">
          <button class="btn sm" id="save-email">Use this email</button>
          <button class="btn sm" id="find-email">Find on website</button>
        </div>
        <div class="row mt">
          <button class="btn sm" data-status="applied">Mark applied</button>
          <button class="btn sm" data-status="skipped">Skip</button>
          ${["rejected", "skipped"].includes(job.status) ? `<button class="btn sm" data-status="${job.hr_email ? "ready" : "qualified"}">Restore</button>` : ""}
        </div>
        <div class="jd">${esc(job.description || "No description captured.")}</div>
      </div>

      <div class="panel">
        ${draft ? h`
          <div class="tabs"><button class="on" data-tab="email">Email</button><button data-tab="resume">Resume (${esc(meta.filename || "")})</button></div>
          <div id="tab-email">
            <label>To</label><input id="d-to" value="${esc(draft.recipient)}" ${draft.status === "drafted" ? "disabled" : ""}>
            <label>Subject</label><input id="d-subject" value="${esc(draft.subject)}" ${draft.status === "drafted" ? "disabled" : ""}>
            <label>Body <span id="wc" class="muted"></span></label>
            <textarea id="d-body" rows="20" ${draft.status === "drafted" ? "disabled" : ""}>${esc(draft.body)}</textarea>
            <div class="small muted mt">Attachment: <a href="/api/drafts/${draft.id}/resume.pdf" target="_blank">${esc(meta.filename || "resume.pdf")}</a>
              · written by ${esc(tail.email_method || "?")}</div>
            ${(tail.email_problems || []).length ? `<div class="note">${esc(tail.email_problems.join(" · "))}</div>` : ""}
          </div>
          <div id="tab-resume" style="display:none">
            <div class="meter">
              <span>Pages <b>${meta.pages}</b></span>
              <span>Fill <b>${(meta.fill || []).map((f) => Math.round(f * 100) + "%").join(" / ")}</b></span>
              <span>Font <b>${meta.font_size}pt × ${meta.line_spacing}</b></span>
              <span>Tailored by <b>${esc(tail.method || "?")}</b></span>
              ${(meta.dropped || []).length ? `<span>Left out to fit: <b>${esc(meta.dropped.join(", "))}</b></span>` : ""}
            </div>
            <iframe class="pdf" src="/api/drafts/${draft.id}/resume.pdf#view=FitH"></iframe>
            ${(tail.notes || []).length ? `<div class="note">Verifier: ${esc(tail.notes.join(" · "))}</div>` : `<div class="note ok">Verifier: every change is grounded in master_resume.json</div>`}
          </div>
          <div class="row mt">
            ${draft.status === "drafted"
              ? `<div class="note ok" style="margin:0">Saved in Gmail Drafts ${esc((draft.drafted_at || "").replace("T", " "))}. <a href="https://mail.google.com/mail/u/0/#drafts" target="_blank">Open Gmail ↗</a></div>`
              : h`<button class="btn" id="save-draft">Save edits</button>
                 <button class="btn" id="prepare">↻ Regenerate</button>
                 <span class="spacer"></span>
                 <button class="btn good" id="to-gmail">Save to Gmail Drafts</button>`}
          </div>`
        : h`<div class="empty">
              <p>No resume or email yet for this job.</p>
              <button class="btn primary" id="prepare" ${job.hr_email ? "" : "disabled"}>Tailor resume + write email</button>
              ${job.hr_email ? "" : `<p class="small">Add an HR email first.</p>`}
            </div>`}
      </div>
    </div>`;

  // tabs
  document.querySelectorAll(".tabs button").forEach((b) => b.onclick = () => {
    document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("on", x === b));
    document.getElementById("tab-email").style.display = b.dataset.tab === "email" ? "" : "none";
    document.getElementById("tab-resume").style.display = b.dataset.tab === "resume" ? "" : "none";
  });
  const body = document.getElementById("d-body");
  if (body) {
    const upd = () => {
      const core = body.value.split(/\n\s*\n/).slice(1, -2).join(" ");
      document.getElementById("wc").textContent = `· ~${words(core)} words in the body`;
    };
    body.oninput = upd; upd();
  }
  const on = (id, fn) => { const el = document.getElementById(id); if (el) el.onclick = (e) => withBusy(e.currentTarget, fn); };
  on("save-email", async () => { await api(`/api/jobs/${id}/email`, { method: "POST", body: { email: document.getElementById("email").value } }); toast("Email saved"); viewJob(id); });
  on("find-email", async () => { const r = await api(`/api/jobs/${id}/find-email`, { method: "POST" }); toast(r.email ? `Found ${r.email}` : r.how, !r.email); viewJob(id); });
  on("prepare", async () => { await api(`/api/jobs/${id}/prepare`, { method: "POST" }); toast("Resume and email ready"); viewJob(id); });
  on("save-draft", async () => {
    await api(`/api/drafts/${draft.id}`, { method: "PUT", body: { recipient: document.getElementById("d-to").value, subject: document.getElementById("d-subject").value, body: body.value } });
    toast("Saved");
  });
  on("to-gmail", async () => {
    await api(`/api/drafts/${draft.id}`, { method: "PUT", body: { recipient: document.getElementById("d-to").value, subject: document.getElementById("d-subject").value, body: body.value } });
    try {
      await api(`/api/drafts/${draft.id}/gmail`, { method: "POST", body: {} });
    } catch (e) {
      if (/already drafted/.test(e.message) && confirm(`${e.message}\n\nSave this one to Gmail Drafts anyway?`)) {
        await api(`/api/drafts/${draft.id}/gmail`, { method: "POST", body: { force: true } });
      } else throw e;
    }
    toast("Saved to Gmail Drafts ✓"); viewJob(id);
  });
  document.querySelectorAll("[data-status]").forEach((b) => b.onclick = (e) => withBusy(e.currentTarget, async () => {
    await api(`/api/jobs/${id}/status`, { method: "POST", body: { status: b.dataset.status } }); toast("Updated"); viewJob(id);
  }));
}

// ---------------------------------------------------------------- Companies (cold outreach)
const CO_FILTERS = [["target", "AI + HR email"], ["queued", "Queued"], ["contacted", "Contacted"], ["no_contact", "AI, no email"],
  ["new", "Not checked"], ["not_ai", "Not AI"], ["no_website", "No website"], ["skipped", "Skipped"], ["", "All"]];

async function viewCompanies(qs) {
  const params = new URLSearchParams(qs || "");
  const status = params.has("status") ? params.get("status") : "target";
  const q = params.get("q") || "";
  const rows = await api(`/api/companies?${new URLSearchParams({ ...(status && { status }), ...(q && { q }) })}`);
  $app.innerHTML = h`
    <div class="row"><div><h1>Companies</h1>
      <p class="sub">Cold emails go to AI/ML companies even when they have no opening posted. Each company's website is checked for AI/ML work and an HR email; you get a tailored resume and a short cold email, one per company, never repeated within the window set in config.yaml.</p></div></div>
    <div class="grid g2">
      <div class="panel">
        <h2>Find & check companies</h2>
        <p class="small muted">Reads the Technopark and Infopark directories, then visits company websites (about 3 s each).</p>
        <div class="row"><button class="btn" id="c-refresh">Refresh directory + check 60</button>
          <button class="btn" id="c-more">Check 150 more websites</button>
          <button class="btn primary" id="c-cold">✉ Write cold emails now</button></div>
      </div>
      <div class="panel">
        <h2>Add a company yourself</h2>
        <div class="grid g2" style="gap:8px">
          <input id="n-name" placeholder="Company name *"><input id="n-site" placeholder="https://website">
          <input id="n-email" placeholder="hr@company.com (optional)"><input id="n-city" placeholder="City">
        </div>
        <div class="row mt"><button class="btn" id="n-add">Add & check</button></div>
      </div>
    </div>
    <div class="panel mt">
      <div class="row">
        <div class="chips">${CO_FILTERS.map(([k, l]) => `<span class="chip ${k === status ? "on" : ""}" data-k="${k}">${l}</span>`).join("")}</div>
        <span class="spacer"></span>
        <input id="cq" placeholder="Search name, city, AI area…" value="${esc(q)}" style="max-width:260px">
      </div>
      <div class="mt">${rows.length ? h`
        <table><thead><tr><th>AI</th><th>Company</th><th>What they do (from their website)</th><th>HR email</th><th>Status</th><th></th></tr></thead><tbody>
        ${rows.slice(0, 400).map((r) => h`<tr>
          <td>${scoreChip(r.ai_score)}</td>
          <td><div class="t">${esc(r.name)}</div><div class="s">${esc(r.city || "")}${r.website ? ` · <a href="${esc(r.website)}" target="_blank" rel="noopener">site ↗</a>` : ""}</div></td>
          <td class="small" style="max-width:420px"><div>${esc((r.about || "").slice(0, 170))}</div><div class="s">${esc(r.ai_terms || r.tags || "")}</div></td>
          <td class="small">${r.hr_email ? esc(r.hr_email) : `<span class="muted">${esc(r.listed_email || "—")}</span>`}</td>
          <td>${badge(r.status)}${r.cold_job_status ? `<div class="s">email: ${esc(STATUS_LABEL[r.cold_job_status] || r.cold_job_status)}</div>` : ""}</td>
          <td style="white-space:nowrap">${r.cold_job_id
            ? `<a href="#/job/${r.cold_job_id}">Open email →</a>`
            : r.hr_email ? `<button class="btn sm" data-queue="${r.id}">Write email</button>` : ""}
            ${r.status !== "skipped" ? `<button class="btn sm" data-skip="${r.id}" title="Never email this company">✕</button>` : ""}</td>
        </tr>`).join("")}</tbody></table>
        ${rows.length > 400 ? `<p class="small muted">Showing 400 of ${rows.length}. Use search to narrow down.</p>` : ""}`
        : `<div class="empty">No companies here. ${status === "target" ? "Press “Refresh directory + check 60”." : ""}</div>`}</div>
    </div>`;

  document.querySelectorAll(".chip").forEach((c) => c.onclick = () =>
    (location.hash = `#/companies?${new URLSearchParams({ status: c.dataset.k, ...(q && { q }) })}`));
  const qi = document.getElementById("cq");
  qi.onkeydown = (e) => { if (e.key === "Enter") location.hash = `#/companies?${new URLSearchParams({ status, ...(qi.value && { q: qi.value }) })}`; };
  const task = (name, body, msg) => (e) => withBusy(e.currentTarget, async () => {
    await api(`/api/run/${name}`, { method: "POST", body }); toast(msg); currentTask = name;
  });
  document.getElementById("c-refresh").onclick = task("companies", {}, "Refreshing the directory and checking websites…");
  document.getElementById("c-more").onclick = task("check-companies", { limit: 150 }, "Checking 150 company websites…");
  document.getElementById("c-cold").onclick = task("cold", {}, "Writing cold emails and saving them to Gmail Drafts…");
  document.getElementById("n-add").onclick = (e) => withBusy(e.currentTarget, async () => {
    const v = (k) => document.getElementById(`n-${k}`).value.trim();
    const r = await api("/api/companies", { method: "POST", body: { name: v("name"), website: v("site"), email: v("email"), city: v("city") } });
    toast(`${r.company.name}: ${STATUS_LABEL[r.company.status] || r.company.status}`);
    viewCompanies(qs);
  });
  document.querySelectorAll("[data-queue]").forEach((b) => b.onclick = (e) => withBusy(e.currentTarget, async () => {
    const r = await api(`/api/companies/${b.dataset.queue}/queue`, { method: "POST" });
    location.hash = `#/job/${r.job_id}`;
  }));
  document.querySelectorAll("[data-skip]").forEach((b) => b.onclick = (e) => withBusy(e.currentTarget, async () => {
    await api(`/api/companies/${b.dataset.skip}/status`, { method: "POST", body: { status: "skipped" } });
    toast("This company will not be emailed"); viewCompanies(qs);
  }));
}

// ---------------------------------------------------------------- Drafts
async function viewDrafts() {
  const rows = await api("/api/drafts");
  $app.innerHTML = h`
    <h1>Drafts</h1><p class="sub">Every tailored application. Open Gmail to review and press Send yourself.</p>
    <div class="panel">${rows.length ? h`
      <table><thead><tr><th>Fit</th><th>Role</th><th>To</th><th>Resume</th><th>Status</th><th>When</th></tr></thead><tbody>
      ${rows.map((r) => h`<tr class="click" data-id="${r.job_id}">
        <td>${scoreChip(r.score)}</td>
        <td><div class="t">${kindChip(r.kind)}${esc(r.title)}</div><div class="s">${esc(r.company)}</div></td>
        <td class="small">${esc(r.recipient)}</td>
        <td class="small"><a href="/api/drafts/${r.id}/resume.pdf" target="_blank">PDF</a></td>
        <td>${badge(r.status)}${r.error ? `<div class="s">${esc(r.error.slice(0, 80))}</div>` : ""}</td>
        <td class="small muted">${esc((r.drafted_at || r.created_at || "").replace("T", " ").slice(0, 16))}</td></tr>`).join("")}
      </tbody></table>` : `<div class="empty">No drafts yet.</div>`}</div>`;
  document.querySelectorAll("tr.click").forEach((tr) => tr.onclick = (e) => { if (e.target.tagName !== "A") location.hash = `#/job/${tr.dataset.id}`; });
}

// ---------------------------------------------------------------- Add a job
function viewAdd() {
  $app.innerHTML = h`
    <h1>Add a job</h1><p class="sub">Found an opening on LinkedIn, Naukri, a WhatsApp group or a company page? Paste it here and JobPilot will tailor the resume and email for it.</p>
    <div class="panel" style="max-width:860px">
      <div class="grid g2">
        <div><label>Job title *</label><input id="a-title" placeholder="Junior Computer Vision Engineer"></div>
        <div><label>Company *</label><input id="a-company" placeholder="Acme AI Pvt Ltd"></div>
        <div><label>HR / careers email</label><input id="a-email" placeholder="careers@acme.ai"></div>
        <div><label>Location</label><input id="a-location" placeholder="Kochi"></div>
        <div><label>Job link</label><input id="a-url" placeholder="https://…"></div>
        <div><label>Company website (to find the email)</label><input id="a-website" placeholder="https://acme.ai"></div>
      </div>
      <label>Job description</label><textarea id="a-desc" rows="12" placeholder="Paste the full job description"></textarea>
      <div class="row mt"><button class="btn primary" id="a-save">Add job</button></div>
    </div>`;
  document.getElementById("a-save").onclick = (e) => withBusy(e.currentTarget, async () => {
    const v = (k) => document.getElementById(`a-${k}`).value.trim();
    const r = await api("/api/jobs", { method: "POST", body: { title: v("title"), company: v("company"), email: v("email"), location: v("location"), url: v("url"), website: v("website"), description: v("desc") } });
    toast(r.created ? "Job added" : "This job was already tracked");
    location.hash = `#/job/${r.id}`;
  });
}

// ---------------------------------------------------------------- Settings
async function viewSettings() {
  const [s, cfg] = await Promise.all([api("/api/summary"), api("/api/config")]);
  $app.innerHTML = h`
    <h1>Settings</h1><p class="sub">Rules live in <code>${esc(cfg.path)}</code>; secrets in <code>.env</code>. Edit the files, then use “Re-apply rules” on the Openings page.</p>
    <div class="grid g2">
      <div class="panel">
        <h2>Connections</h2>
        <div class="kv">
          <div>Gemini</div><div>${s.gemini_configured ? "key(s) set" : "⚠ missing GEMINI_API_KEY"}</div>
          <div>Gmail</div><div>${s.gmail_configured ? esc(s.gmail_user) : "⚠ missing GMAIL_USER / GMAIL_APP_PASSWORD"}</div>
          <div>Sources</div><div>${s.sources.map((x) => `${esc(x.name)}${x.enabled ? "" : " (off)"}`).join(", ")}</div>
        </div>
        <div class="row mt"><button class="btn" id="health">Test connections</button></div>
        <div id="health-out" class="small mt"></div>
      </div>
      <div class="panel">
        <h2>Blocklist</h2>
        <p class="small muted">Addresses here never get a draft (e.g. someone who asked not to be contacted).</p>
        <div class="row"><input id="b-email" placeholder="person@company.com" style="flex:1"><button class="btn" id="b-add">Block</button></div>
      </div>
    </div>
    <div class="panel mt"><h2>config.yaml</h2><pre class="cfg">${esc(cfg.text)}</pre></div>`;
  document.getElementById("health").onclick = (e) => withBusy(e.currentTarget, async () => {
    const r = await api("/api/health");
    const line = (n, x) => `<div class="note ${x.ok ? "ok" : ""}">${n}: ${x.ok ? "OK" : esc(x.error)}${x.ok && x.drafts_folder ? ` · drafts folder ${esc(x.drafts_folder)}` : ""}</div>`;
    document.getElementById("health-out").innerHTML = line("Gemini", r.gemini) + line("Gmail", r.gmail);
  });
  document.getElementById("b-add").onclick = (e) => withBusy(e.currentTarget, async () => {
    const r = await api("/api/blocklist", { method: "POST", body: { email: document.getElementById("b-email").value } });
    toast(`Blocked ${r.email}`);
  });
}

pollSummary();
route();
