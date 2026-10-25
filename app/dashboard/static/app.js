"use strict";

/* ------------------------------------------------------------------ *
 * Lead Agent dashboard — zero-build SPA.
 * Talks only to the local /api on the same origin. No inline handlers
 * or inline styles (the server sets a strict CSP).
 * ------------------------------------------------------------------ */

const state = {
  authed: false,
  csrf: "",
  healthTimer: null,
  jobsTimer: null,
};

/* --- tiny DOM helpers --------------------------------------------- */

function el(tag, props, ...children) {
  const node = document.createElement(tag);
  if (props) {
    for (const [key, value] of Object.entries(props)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key.startsWith("on") && typeof value === "function") {
        node.addEventListener(key.slice(2).toLowerCase(), value);
      } else if (key === "style" && typeof value === "object") {
        Object.assign(node.style, value);
      } else if (key === "dataset" && typeof value === "object") {
        Object.assign(node.dataset, value);
      } else if (value === true) {
        node.setAttribute(key, "");
      } else {
        node.setAttribute(key, String(value));
      }
    }
  }
  append(node, children);
  return node;
}

function append(node, children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    if (Array.isArray(child)) append(node, child);
    else if (child instanceof Node) node.appendChild(child);
    else node.appendChild(document.createTextNode(String(child)));
  }
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function main() {
  return document.getElementById("main");
}

/* --- toasts ------------------------------------------------------- */

function toast(title, body, kind) {
  const wrap = document.getElementById("toasts");
  const box = el("div", { class: "toast " + (kind || "") },
    el("div", { class: "t-title", text: title }),
    body ? el("div", { class: "t-body", text: body }) : null
  );
  wrap.appendChild(box);
  setTimeout(() => {
    box.style.opacity = "0";
    box.style.transition = "opacity .4s";
    setTimeout(() => box.remove(), 420);
  }, kind === "err" ? 6000 : 3600);
}

/* --- api ---------------------------------------------------------- */

async function api(method, path, body) {
  const headers = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET" && state.csrf) headers["X-CSRF-Token"] = state.csrf;
  const res = await fetch(path, {
    method,
    headers,
    credentials: "same-origin",
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (res.status === 401) {
    state.authed = false;
    state.csrf = "";
    stopTimers();
    showLogin("Your session expired. Please sign in again.");
    throw new Error("unauthorized");
  }
  const ct = res.headers.get("content-type") || "";
  const data = ct.includes("application/json") ? await res.json() : null;
  if (!res.ok) {
    const msg = data && data.error && data.error.message
      ? data.error.message
      : "Request failed (HTTP " + res.status + ")";
    throw new Error(msg);
  }
  return data;
}

/* --- formatting --------------------------------------------------- */

function classKey(classification) {
  const value = String(classification || "");
  return value === "LOW PRIORITY" ? "LOW" : value;
}

function classPill(classification) {
  if (!classification) return el("span", { class: "faint", text: "—" });
  return el("span", { class: "pill " + classKey(classification), text: classification });
}

function confPill(confidence) {
  if (!confidence) return el("span", { class: "faint", text: "—" });
  return el("span", { class: "pill conf-" + confidence, text: confidence });
}

function num(value) {
  if (value === null || value === undefined || value === "") return "—";
  return Number(value).toLocaleString();
}

/* --- auth / session ----------------------------------------------- */

function bindGlobal() {
  document.getElementById("logout-btn").addEventListener("click", doLogout);
  window.addEventListener("hashchange", route);
}

async function boot() {
  bindGlobal();
  let session;
  try {
    const res = await fetch("/api/auth/session", { credentials: "same-origin" });
    session = await res.json();
  } catch (err) {
    showLogin("Cannot reach the dashboard server.");
    return;
  }
  if (session.authenticated) {
    state.authed = true;
    state.csrf = session.csrf_token;
    enterApp();
  } else {
    showLogin("");
  }
}

function enterApp() {
  document.body.classList.add("authed");
  document.getElementById("topbar").hidden = false;
  startHealth();
  if (!location.hash) location.hash = "#/overview";
  route();
}

function stopTimers() {
  if (state.healthTimer) clearInterval(state.healthTimer);
  if (state.jobsTimer) clearInterval(state.jobsTimer);
  state.healthTimer = null;
  state.jobsTimer = null;
}

function showLogin(message) {
  stopTimers();
  document.body.classList.remove("authed");
  document.getElementById("topbar").hidden = true;
  const host = main();
  clear(host);
  const password = el("input", { type: "password", autocomplete: "current-password", placeholder: "Dashboard password" });
  const submit = el("button", { class: "btn primary", type: "submit", text: "Sign in" });
  const form = el("form", {}, password, el("div", { class: "mt" }, submit));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submit.disabled = true;
    try {
      const res = await api("POST", "/api/auth/login", { password: password.value });
      state.authed = true;
      state.csrf = res.csrf_token;
      enterApp();
    } catch (err) {
      toast("Sign-in failed", err.message, "err");
      submit.disabled = false;
    }
  });
  host.appendChild(el("div", { class: "card center-card" },
    el("h1", { text: "Lead Agent" }),
    el("p", { class: "subtle", text: "Sign in to the local dashboard." }),
    message ? el("p", { class: "faint", text: message }) : null,
    form
  ));
  password.focus();
}

async function doLogout() {
  try { await api("POST", "/api/auth/logout", {}); } catch (err) { /* ignore */ }
  state.authed = false;
  state.csrf = "";
  showLogin("Signed out.");
}

/* --- health badge ------------------------------------------------- */

async function pollHealth() {
  try {
    const health = await api("GET", "/api/health");
    const badge = document.getElementById("health-badge");
    const text = document.getElementById("health-text");
    badge.className = "badge ok";
    text.textContent = "online";
    badge.title = "Python " + health.python + " · " + health.engine.counts.businesses + " businesses";
  } catch (err) {
    if (err.message === "unauthorized") return;
    const badge = document.getElementById("health-badge");
    document.getElementById("health-text").textContent = "offline";
    badge.className = "badge err";
  }
}

function startHealth() {
  pollHealth();
  state.healthTimer = setInterval(pollHealth, 20000);
}

/* --- router ------------------------------------------------------- */

function route() {
  if (!state.authed) return;
  if (state.jobsTimer) { clearInterval(state.jobsTimer); state.jobsTimer = null; }
  const hash = location.hash.replace(/^#\/?/, "");
  const parts = hash.split("/").filter(Boolean);
  setActiveNav(parts[0] || "overview");
  const view = parts[0] || "overview";
  if (view === "overview") renderOverview();
  else if (view === "prospects") renderProspects();
  else if (view === "discover") renderDiscover();
  else if (view === "jobs") renderJobs();
  else if (view === "exports") renderExports();
  else if (view === "outreach") renderOutreach();
  else if (view === "settings") renderSettings();
  else renderOverview();
}

function setActiveNav(view) {
  document.querySelectorAll("#nav a").forEach((link) => {
    link.classList.toggle("active", link.dataset.view === view);
  });
}

function page(title, subtitle) {
  const host = main();
  clear(host);
  host.appendChild(el("div", { class: "mb" },
    el("h1", { text: title }),
    subtitle ? el("p", { class: "subtle", text: subtitle }) : null
  ));
  const body = el("div", {});
  host.appendChild(body);
  return body;
}

function errorState(message, retry) {
  return el("div", { class: "card error-state" },
    el("span", { class: "err-mark", text: "!" }),
    el("div", { class: "grow" },
      el("div", { text: "Something went wrong." }),
      el("p", { class: "subtle", text: message || "" })
    ),
    retry ? el("button", { class: "btn", text: "Retry", onClick: retry }) : null
  );
}

/* --- overview ----------------------------------------------------- */

async function renderOverview() {
  const body = page("Overview", "Funnel health across the current lead database.");
  body.appendChild(el("div", { class: "empty" }, el("span", { class: "spin" }), " Loading…"));
  let data;
  try { data = await api("GET", "/api/overview"); }
  catch (err) { body.replaceChildren(errorState(err.message, renderOverview)); return; }

  const c = data.counts;
  const stats = el("div", { class: "grid cols-4" },
    statCard("Businesses", c.businesses, true),
    statCard("With website", c.with_website, false),
    statCard("Researched", c.researched, false),
    statCard("Signals", c.signals, false),
    statCard("Scored", c.scored, false),
    statCard("Analyzed", c.analyzed, false),
    statCard("Locations", c.locations, false),
    statCard("Sources", c.sources, false)
  );

  const total = c.businesses || 1;
  const bands = el("div", { class: "grid cols-2" },
    el("div", { class: "card" },
      el("h3", { text: "Classifications" }),
      ...[ "HOT", "WARM", "POSSIBLE", "LOW PRIORITY" ].map((name) => {
        const entry = (data.classification || []).find((x) => x.classification === name) || { count: 0 };
        return barRow(name, entry.count, total, classKey(name));
      })
    ),
    el("div", { class: "card" },
      el("h3", { text: "Signals by confidence" }),
      ...(data.signals_by_confidence || []).map((row) => barRow(row.confidence, row.count, c.signals || 1, "")),
    )
  );

  const dists = el("div", { class: "grid cols-2" },
    distTable("Top categories", data.categories, "value"),
    distTable("Countries", data.countries, "value")
  );

  const recent = el("div", { class: "card section" },
    el("h3", { text: "Recent jobs" }),
    ...((data.recent_jobs || []).length
      ? data.recent_jobs.map(jobLine)
      : [el("div", { class: "faint", text: "No jobs yet." })])
  );

  body.replaceChildren(
    stats,
    el("div", { class: "section" }, bands),
    el("div", { class: "section" }, dists),
    recent
  );
}

function statCard(label, value, violet) {
  return el("div", { class: "card stat" + (violet ? " violet" : "") },
    el("span", { class: "value", text: num(value) }),
    el("span", { class: "label", text: label })
  );
}

function barRow(label, count, total, kind) {
  const pct = total ? Math.round((count / total) * 100) : 0;
  const fill = el("span", {});
  fill.style.width = pct + "%";
  return el("div", { class: "mb" },
    el("div", { class: "row-between" },
      el("span", { text: label }),
      el("span", { class: "faint", text: num(count) + " · " + pct + "%" })
    ),
    el("div", { class: "bar " + (kind || "") }, fill)
  );
}

function distTable(title, rows, key) {
  const items = rows || [];
  return el("div", { class: "card" },
    el("h3", { text: title }),
    items.length
      ? el("table", {},
          el("tbody", {}, ...items.slice(0, 8).map((row) =>
            el("tr", {}, el("td", { text: row[key] || "—" }), el("td", { class: "right faint", text: num(row.count) }))
          ))
        )
      : el("div", { class: "faint", text: "No data." })
  );
}

function jobLine(job) {
  return el("div", { class: "job-row" },
    el("span", { class: "job-type", text: job.type }),
    el("span", { class: "pill", text: job.status }),
    el("span", { class: "job-msg", text: job.total ? job.done + "/" + job.total : (job.message || "") })
  );
}

/* --- prospects ---------------------------------------------------- */

async function renderProspects() {
  const body = page("Prospects", "Search, filter and act on discovered businesses.");
  const filters = { q: "", classification: "", country: "", category: "", has_website: "", scored: "", sort: "score_desc", page: 1 };
  const selected = new Set();

  const search = el("input", { type: "search", placeholder: "Search name, website, city…" });
  const classSel = selectField([["", "All classifications"], ["HOT", "HOT"], ["WARM", "WARM"], ["POSSIBLE", "POSSIBLE"], ["LOW PRIORITY", "LOW PRIORITY"]]);
  const scoredSel = selectField([["", "Scored + unscored"], ["true", "Scored only"], ["false", "Unscored only"]]);
  const webSel = selectField([["", "Any website"], ["true", "Has website"], ["false", "No website"]]);
  const sortSel = selectField([["score_desc", "Score ↓"], ["score_asc", "Score ↑"], ["name", "Name"], ["recent", "Recently updated"], ["id", "ID"]]);

  const tableHost = el("div", { class: "card" });
  const runBtn = el("button", { class: "btn primary", text: "Score all" });
  const researchBtn = el("button", { class: "btn", text: "Research all" });
  const analyzeBtn = el("button", { class: "btn", text: "Analyze all (rules)" });
  const exportCsv = el("a", { class: "btn", href: "/api/export?format=csv", text: "Export CSV" });
  const exportJson = el("a", { class: "btn", href: "/api/export?format=json", text: "Export JSON" });

  const selInfo = el("span", { class: "faint sel-info", text: "0 selected" });
  const scoreSel = el("button", { class: "btn primary", text: "Score selected" });
  const analyzeSel = el("button", { class: "btn", text: "Analyze selected" });
  const researchSel = el("button", { class: "btn", text: "Research selected" });
  const contactsSel = el("button", { class: "btn", text: "Find contacts" });
  const clearSel = el("button", { class: "btn", text: "Clear selection" });
  const selBar = el("div", { class: "toolbar selection-bar" }, selInfo, scoreSel, analyzeSel, researchSel, contactsSel, clearSel);

  const toolbar = el("div", { class: "toolbar" },
    el("div", { class: "field grow" }, el("label", { text: "Search" }), search),
    el("div", { class: "field" }, el("label", { text: "Classification" }), classSel),
    el("div", { class: "field" }, el("label", { text: "Scored" }), scoredSel),
    el("div", { class: "field" }, el("label", { text: "Website" }), webSel),
    el("div", { class: "field" }, el("label", { text: "Sort" }), sortSel)
  );
  const actions = el("div", { class: "toolbar" }, runBtn, researchBtn, analyzeBtn, exportCsv, exportJson);
  body.append(toolbar, actions, selBar, tableHost);

  function updateSel() {
    selInfo.textContent = selected.size + " selected";
    for (const btn of [scoreSel, analyzeSel, researchSel, contactsSel, clearSel]) btn.disabled = selected.size === 0;
  }
  updateSel();

  async function selectionAction(question, path) {
    if (!selected.size) return;
    if (!window.confirm(question)) return;
    const count = selected.size;
    try {
      await api("POST", path, { scope: "ids", business_ids: [...selected] });
      toast("Job queued", count + " businesses · track it on the Jobs page.", "ok");
      location.hash = "#/jobs";
    } catch (err) { toast("Could not start job", err.message, "err"); }
  }

  scoreSel.addEventListener("click", () => selectionAction("Score the " + selected.size + " selected businesses?", "/api/score"));
  analyzeSel.addEventListener("click", () => selectionAction("Run rule-based analysis on the selected businesses?", "/api/analyze"));
  researchSel.addEventListener("click", () => selectionAction("Research the selected businesses with a website? This fetches external sites.", "/api/research"));
  contactsSel.addEventListener("click", () => selectionAction("Find contacts for the selected businesses? This fetches their public websites.", "/api/contacts"));
  clearSel.addEventListener("click", () => { selected.clear(); load(); });

  let debounce = null;
  search.addEventListener("input", () => {
    clearTimeout(debounce);
    debounce = setTimeout(() => { filters.q = search.value; filters.page = 1; load(); }, 250);
  });
  classSel.addEventListener("change", () => { filters.classification = classSel.value; filters.page = 1; load(); });
  scoredSel.addEventListener("change", () => { filters.scored = scoredSel.value; filters.page = 1; load(); });
  webSel.addEventListener("change", () => { filters.has_website = webSel.value; filters.page = 1; load(); });
  sortSel.addEventListener("change", () => { filters.sort = sortSel.value; load(); });

  runBtn.addEventListener("click", () => bulkAction("Score all businesses?", "/api/score"));
  researchBtn.addEventListener("click", () => bulkAction("Research every business with a website? This fetches external sites.", "/api/research"));
  analyzeBtn.addEventListener("click", () => bulkAction("Run rule-based analysis on all businesses?", "/api/analyze"));

  async function bulkAction(question, path) {
    if (!window.confirm(question)) return;
    try {
      const res = await api("POST", path, { scope: "all" });
      toast("Job queued", "Track it on the Jobs page.", "ok");
      location.hash = "#/jobs";
      return res;
    } catch (err) { toast("Could not start job", err.message, "err"); }
  }

  async function load() {
    tableHost.replaceChildren(el("div", { class: "empty" }, el("span", { class: "spin" }), " Loading…"));
    const query = new URLSearchParams();
    Object.entries(filters).forEach(([k, v]) => { if (v !== "" && v !== null) query.set(k, v); });
    let data;
    try { data = await api("GET", "/api/businesses?" + query.toString()); }
    catch (err) { tableHost.replaceChildren(errorState(err.message, load)); return; }

    const pageIds = data.items.map((b) => b.id);
    const headCb = el("input", { type: "checkbox", class: "row-check", title: "Select all rows on this page" });
    headCb.checked = pageIds.length > 0 && pageIds.every((id) => selected.has(id));
    headCb.addEventListener("change", () => {
      pageIds.forEach((id) => { if (headCb.checked) selected.add(id); else selected.delete(id); });
      load();
    });

    const rows = data.items.map((b) => {
      const cb = el("input", { type: "checkbox", class: "row-check", title: "Select " + (b.name || "business") });
      cb.checked = selected.has(b.id);
      cb.addEventListener("click", (event) => event.stopPropagation());
      cb.addEventListener("change", () => { if (cb.checked) selected.add(b.id); else selected.delete(b.id); updateSel(); });
      const tr = el("tr", {},
        el("td", { class: "checkbox-cell" }, cb),
        el("td", { text: b.name || "—" }),
        el("td", { class: "nowrap", text: b.city ? b.city + ", " + (b.country || "") : (b.country || "—") }),
        el("td", { class: "nowrap", text: b.category || "—" }),
        el("td", {}, classPill(b.score_classification)),
        el("td", { class: "right", text: b.score_total === null || b.score_total === undefined ? "—" : String(b.score_total) }),
        el("td", { class: "right", text: num(b.signal_count) }),
        el("td", { class: "nowrap", text: b.package || "—" })
      );
      tr.addEventListener("click", () => openDrawer(b.id));
      return tr;
    });

    const table = el("table", {},
      el("thead", {}, el("tr", {},
        el("th", { class: "checkbox-cell" }, headCb),
        el("th", { text: "Name" }), el("th", { text: "Location" }), el("th", { text: "Category" }),
        el("th", { text: "Class" }), el("th", { class: "right", text: "Score" }),
        el("th", { class: "right", text: "Signals" }), el("th", { text: "Package" })
      )),
      el("tbody", {}, ...rows)
    );
    const pager = el("div", { class: "row-between mt" },
      el("span", { class: "faint", text: num(data.total) + " businesses" }),
      el("span", { class: "faint", text: "Page " + data.page + " / " + data.pages })
    );
    const prev = el("button", { class: "btn", text: "‹ Prev" });
    const next = el("button", { class: "btn", text: "Next ›" });
    prev.disabled = data.page <= 1;
    next.disabled = data.page >= data.pages;
    prev.addEventListener("click", () => { filters.page = data.page - 1; load(); });
    next.addEventListener("click", () => { filters.page = data.page + 1; load(); });
    tableHost.replaceChildren(
      data.items.length ? table : el("div", { class: "empty", text: "No matching businesses." }),
      el("div", { class: "row-between mt" }, pager, el("div", {}, prev, " ", next))
    );
    updateSel();
  }

  load();
}

function selectField(options) {
  const select = el("select", {});
  options.forEach(([value, label]) => select.appendChild(el("option", { value, text: label })));
  return select;
}

/* --- prospect drawer ---------------------------------------------- */

async function openDrawer(id) {
  const scrim = el("div", { class: "drawer-scrim" });
  const drawer = el("div", { class: "drawer" });
  const close = el("button", { class: "btn close", text: "Close" });
  close.addEventListener("click", closeDrawer);
  scrim.addEventListener("click", closeDrawer);
  function closeDrawer() { scrim.remove(); drawer.remove(); }

  drawer.appendChild(el("div", {},
    el("span", { class: "spin" }), " Loading…"
  ));
  document.body.append(scrim, drawer);

  let data;
  try { data = await api("GET", "/api/businesses/" + id); }
  catch (err) { clear(drawer); drawer.appendChild(errorState(err.message, () => reload())); return; }

  const b = data.business;
  const head = el("div", { class: "drawer-head" },
    el("div", {},
      el("h2", { text: b.name || "Business #" + b.id }),
      el("div", { class: "subtle", text: [b.category, b.city, b.region, b.country].filter(Boolean).join(" · ") || "No location data" })
    ),
    close
  );

  const info = el("dl", { class: "kv" },
    kv("Website", b.website ? el("a", { href: b.website, target: "_blank", rel: "noopener", text: b.website }) : "—"),
    kv("Phone", b.phone || "—"),
    kv("Address", b.address || "—"),
    kv("Source", b.source || "—"),
    kv("Updated", b.updated_at || "—")
  );

  const scoreBox = el("div", { class: "section" });
  const profileBox = el("div", { class: "section" });
  const analysisBox = el("div", { class: "section" });
  const signalBox = el("div", { class: "section" });
  const researchBox = el("div", { class: "section" });
  const contactBox = el("div", { class: "section" });

  const scoreBtn = el("button", { class: "btn primary", text: "Score now" });
  const ruleBtn = el("button", { class: "btn", text: "Analyze (rules)" });
  const aiBtn = el("button", { class: "btn", text: "Analyze (AI)" });
  const contactsBtn = el("button", { class: "btn", text: "Find contacts" });
  const actions = el("div", { class: "toolbar" }, scoreBtn, ruleBtn, aiBtn, contactsBtn);

  scoreBtn.addEventListener("click", async () => {
    scoreBtn.disabled = true;
    try { await api("POST", "/api/businesses/" + id + "/score", {}); toast("Scored", "Score refreshed.", "ok"); openDrawerReplace(id, closeDrawer); reload(); }
    catch (err) { toast("Score failed", err.message, "err"); }
    scoreBtn.disabled = false;
  });
  ruleBtn.addEventListener("click", async () => {
    ruleBtn.disabled = true;
    try { await api("POST", "/api/businesses/" + id + "/analyze", { use_ai: false }); toast("Analyzed", "Rule analysis saved.", "ok"); reload(); }
    catch (err) { toast("Analysis failed", err.message, "err"); }
    ruleBtn.disabled = false;
  });
  aiBtn.addEventListener("click", async () => {
    aiBtn.disabled = true;
    try {
      const res = await api("POST", "/api/businesses/" + id + "/analyze", { use_ai: true });
      toast("AI job queued", res.job ? "Job " + res.job.id.slice(0, 8) : "Queued.", "ok");
    } catch (err) { toast("AI analysis failed", err.message, "err"); }
    aiBtn.disabled = false;
  });
  contactsBtn.addEventListener("click", async () => {
    contactsBtn.disabled = true;
    try {
      const res = await api("POST", "/api/businesses/" + id + "/contacts", { force: true });
      toast("Contact discovery queued", res.job ? "Job " + res.job.id.slice(0, 8) : "Queued.", "ok");
      location.hash = "#/jobs";
    } catch (err) { toast("Contact discovery failed", err.message, "err"); }
    contactsBtn.disabled = false;
  });

  function reload() { closeDrawer(); openDrawer(id); }

  renderScore(scoreBox, data);
  renderProfile(profileBox, data.profile);
  renderAnalysis(analysisBox, data.analysis);
  renderSignals(signalBox, data.signals);
  renderResearch(researchBox, data.research);
  renderContacts(contactBox, data, id);

  clear(drawer);
  drawer.append(head, actions, el("div", { class: "section" }, el("h3", { text: "Details" }), info), scoreBox, profileBox, analysisBox, signalBox, researchBox, contactBox);
}

function openDrawerReplace() { /* retained for symmetry; reload handles refresh */ }

function kv(label, value) {
  return [el("dt", { text: label }), el("dd", {}, value)];
}

function renderScore(box, data) {
  const s = data.score;
  if (!s) { box.append(el("h3", { text: "Score" }), el("div", { class: "faint", text: "Not scored yet." })); return; }
  const parts = el("div", { class: "grid cols-4" },
    statCard("Total", s.total, true),
    statCard("Fit", s.fit, false),
    statCard("Complexity", s.complexity, false),
    statCard("Automation", s.automation, false)
  );
  const contribs = (s.contributions || []).map((c) =>
    el("div", { class: "signal" },
      el("div", { class: "sig-top" },
        el("span", { class: "sig-key", text: c.label || c.key }),
        el("span", { class: "pill", text: c.component }),
        confPill(c.confidence),
        el("span", { class: "faint", text: "+" + c.points.toFixed(1) })
      ),
      c.evidence ? el("div", { class: "sig-evidence", text: c.evidence }) : null
    )
  );
  box.append(
    el("h3", { text: "Score " + (data.score_stale ? "(stale — evidence is newer)" : "") }),
    el("div", { class: "row-between mb" }, classPill(s.classification), el("span", { class: "faint", text: s.scored_at || "" })),
    parts,
    el("div", { class: "section" }, el("h3", { text: "Contributions" }), ...(contribs.length ? contribs : [el("div", { class: "faint", text: "No contributions." })]))
  );
}

function renderProfile(box, profile) {
  box.appendChild(el("h3", { text: "Evidence profile" }));
  if (!profile || !Array.isArray(profile.fields) || !profile.fields.length) {
    box.appendChild(el("div", { class: "faint", text: "No profile recorded." }));
    return;
  }
  const labels = {};
  for (const field of profile.fields) labels[field.key] = field.label || field.key;
  box.appendChild(el("div", { class: "faint mb",
    text: profile.verified + " verified · " + profile.inferred + " inferred · "
      + profile.unknown + " unknown · " + profile.completeness_pct + "% recorded" }));
  box.appendChild(el("table", {},
    el("thead", {}, el("tr", {},
      el("th", { text: "Field" }), el("th", { text: "Value" }),
      el("th", { text: "Evidence" }), el("th", { text: "Source" }),
      el("th", { text: "Observed" })
    )),
    el("tbody", {}, ...profile.fields.map((field) =>
      el("tr", {},
        el("td", { text: field.label || field.key }),
        el("td", { text: field.value || "Not recorded" }),
        el("td", {}, confPill(field.confidence), field.evidence
          ? el("div", { class: "faint", text: field.evidence }) : null),
        el("td", { class: "faint", text: field.source || "" }),
        el("td", { class: "faint", text: field.observed_at || "" })
      )
    ))
  ));
  if (profile.gaps && profile.gaps.length) {
    box.appendChild(el("div", { class: "faint mt",
      text: "Gaps: " + profile.gaps.map((key) => labels[key] || key).join(", ") }));
  }
}

function renderAnalysis(box, analysis) {
  box.appendChild(el("h3", { text: "Analysis" }));
  const entries = [["Rule", analysis.rule], ["AI", analysis.ai]];
  let any = false;
  for (const [label, opp] of entries) {
    if (!opp) continue;
    any = true;
    box.appendChild(el("div", { class: "section" },
      el("div", { class: "row-between" },
        el("strong", { text: label + " · " + (opp.recommended_package || "no package") }),
        confPill(opp.confidence)
      ),
      el("p", { class: "subtle", text: opp.recommended_solution || "" }),
      ul(opp.pain_points, "Pain points"),
      ul(opp.opportunities, "Opportunities"),
      opp.ungrounded_claims && opp.ungrounded_claims.length
        ? ul(opp.ungrounded_claims, "Ungrounded claims (discarded)")
        : null,
      el("div", { class: "faint", text: opp.reasoning || "" })
    ));
  }
  if (!any) box.appendChild(el("div", { class: "faint", text: "No analysis yet." }));
}

function ul(items, title) {
  if (!items || !items.length) return null;
  return el("div", {},
    el("div", { class: "faint", text: title }),
    el("ul", {}, ...items.map((item) => el("li", { text: String(item) })))
  );
}

function renderSignals(box, signals) {
  box.appendChild(el("h3", { text: "Signals (" + signals.length + ")" }));
  if (!signals.length) { box.appendChild(el("div", { class: "faint", text: "No signals recorded." })); return; }
  for (const s of signals) {
    box.appendChild(el("div", { class: "signal" },
      el("div", { class: "sig-top" },
        el("span", { class: "sig-key", text: s.key }),
        confPill(s.confidence),
        el("span", { class: "pill", text: s.category })
      ),
      s.evidence ? el("div", { class: "sig-evidence", text: s.evidence }) : null,
      s.source_url ? el("div", { class: "sig-src", text: s.source_url }) : null
    ));
  }
}

function renderResearch(box, research) {
  box.appendChild(el("h3", { text: "Research attempts (" + research.length + ")" }));
  if (!research.length) { box.appendChild(el("div", { class: "faint", text: "No research attempts." })); return; }
  box.appendChild(el("table", {},
    el("thead", {}, el("tr", {},
      el("th", { text: "Outcome" }), el("th", { class: "right", text: "Pages" }),
      el("th", { class: "right", text: "Signals" }), el("th", { text: "Reason" })
    )),
    el("tbody", {}, ...research.map((r) =>
      el("tr", {},
        el("td", { text: r.outcome }), el("td", { class: "right", text: num(r.pages_fetched) }),
        el("td", { class: "right", text: num(r.signals_added) }), el("td", { class: "faint", text: r.reason || "" })
      )
    ))
  ));
}

function renderContacts(box, data, businessId) {
  const contacts = data.contacts || [];
  const s = data.contact_summary || {};
  const status = s.status || "Pending";

  const recheck = el("button", { class: "btn", text: "Recheck" });
  recheck.addEventListener("click", async () => {
    recheck.disabled = true;
    try {
      const res = await api("POST", "/api/businesses/" + businessId + "/contacts", { force: true });
      toast("Recheck queued", res.job ? "Job " + res.job.id.slice(0, 8) : "Queued.", "ok");
      location.hash = "#/jobs";
    } catch (err) { toast("Recheck failed", err.message, "err"); }
    recheck.disabled = false;
  });

  box.append(
    el("div", { class: "row-between mb" },
      el("div", {},
        el("h3", { text: "Contacts" }),
        el("span", { class: "pill", text: status + (s.stale ? " · Stale" : "") }),
        s.last_checked ? el("span", { class: "faint", text: "  last checked " + s.last_checked }) : null
      ),
      recheck
    )
  );
  if (!contacts.length) {
    box.appendChild(el("div", { class: "faint",
      text: status === "Pending"
        ? "Contact discovery has not run yet."
        : "No decision-maker contacts found yet." }));
    return;
  }
  for (const c of contacts) {
    box.appendChild(el("div", { class: "signal" },
      el("div", { class: "sig-top" },
        el("span", { class: "sig-key", text: c.full_name || "General business contact" }),
        el("span", { class: "pill", text: c.email_status || "UNKNOWN" }),
        c.title ? el("span", { class: "pill", text: c.title }) : null,
        el("span", { class: "faint", text: "tier " + c.role_tier })
      ),
      c.email
        ? el("div", {}, c.email)
        : el("div", { class: "faint", text: "No email found" }),
      c.company_affiliation ? el("div", { class: "faint", text: c.company_affiliation }) : null,
      c.evidence ? el("div", { class: "sig-evidence", text: c.evidence }) : null,
      c.source_url ? el("div", { class: "sig-src", text: c.source_url }) : null,
      el("div", { class: "faint",
        text: "provider: " + (c.provider || "—") + (c.checked_at ? "  checked " + c.checked_at : "") })
    ));
  }
}

/* --- discover ----------------------------------------------------- */

async function renderDiscover() {
  const body = page("Discover", "Run a discovery provider to add new businesses.");
  const country = el("input", { placeholder: "e.g. US", value: "US" });
  const region = el("input", { placeholder: "e.g. California" });
  const city = el("input", { placeholder: "e.g. San Diego" });
  const category = el("input", { placeholder: "e.g. med spa" });
  const provider = selectField([["overpass", "overpass (OSM)"], ["fixture", "fixture (local)"]]);
  const fixture = el("input", { placeholder: "examples/demo_fixture.json" });
  const fixtureField = field("Fixture file (fixture provider)", fixture);
  fixtureField.hidden = true;
  const limit = el("input", { type: "number", value: "50", min: "1" });
  const run = el("button", { class: "btn primary", text: "Start discovery" });

  provider.addEventListener("change", () => {
    fixtureField.hidden = provider.value !== "fixture";
  });

  const form = el("div", { class: "card" },
    el("div", { class: "grid cols-2" },
      field("Country (required)", country),
      field("Region", region),
      field("City", city),
      field("Category", category),
      field("Provider", provider),
      fixtureField,
      field("Limit", limit)
    ),
    el("div", { class: "mt" }, run)
  );
  body.append(form);

  run.addEventListener("click", async () => {
    if (!country.value.trim()) { toast("Country required", "", "err"); return; }
    run.disabled = true;
    try {
      const payload = {
        country: country.value.trim(), region: region.value.trim(), city: city.value.trim(),
        category: category.value.trim(), provider: provider.value, limit: Number(limit.value) || 50,
      };
      if (provider.value === "fixture" && fixture.value.trim()) {
        payload.fixture = fixture.value.trim();
      }
      await api("POST", "/api/discovery", payload);
      toast("Discovery queued", "Track progress on the Jobs page.", "ok");
      location.hash = "#/jobs";
    } catch (err) { toast("Discovery failed", err.message, "err"); }
    run.disabled = false;
  });
}

function field(label, input) {
  return el("div", { class: "field" }, el("label", { text: label }), input);
}

/* --- jobs --------------------------------------------------------- */

async function renderJobs() {
  const body = page("Jobs", "Background discovery, research, scoring and analysis.");
  const listHost = el("div", { class: "card" });
  body.append(listHost);

  async function load() {
    let data;
    try { data = await api("GET", "/api/jobs?limit=100"); }
    catch (err) { listHost.replaceChildren(errorState(err.message, load)); return; }
    const jobs = data.items || [];
    if (!jobs.length) { listHost.replaceChildren(el("div", { class: "empty", text: "No jobs yet. Start one from Discover or Prospects." })); return; }
    listHost.replaceChildren(...jobs.map(jobRow));
    const active = jobs.some((j) => j.status === "running" || j.status === "queued");
    if (active && !state.jobsTimer) {
      state.jobsTimer = setInterval(load, 2000);
    } else if (!active && state.jobsTimer) {
      clearInterval(state.jobsTimer); state.jobsTimer = null;
    }
  }

  function jobRow(job) {
    const pct = job.total ? Math.round((job.done / job.total) * 100) : (job.status === "succeeded" ? 100 : 0);
    const fill = el("span", {});
    fill.style.width = pct + "%";
    const cancel = el("button", { class: "btn danger", text: "Cancel" });
    cancel.disabled = job.status !== "running" && job.status !== "queued";
    cancel.addEventListener("click", async () => {
      try { await api("POST", "/api/jobs/" + job.id + "/cancel", {}); toast("Cancellation requested", "", "ok"); load(); }
      catch (err) { toast("Cancel failed", err.message, "err"); }
    });
    return el("div", { class: "job-row" },
      el("span", { class: "job-type", text: job.type }),
      el("span", { class: "job-status" }, el("span", { class: "pill " + (job.status === "failed" ? "HOT" : ""), text: job.status })),
      el("div", { class: "job-progress" }, el("div", { class: "bar" }, fill)),
      el("span", { class: "job-msg", text: job.error || job.message || (job.total ? job.done + " / " + job.total : "") }),
      cancel
    );
  }

  await load();
  if (!state.jobsTimer) state.jobsTimer = setInterval(load, 4000);
}

/* --- exports ------------------------------------------------------ */

async function renderExports() {
  const body = page("Exports", "Download the current lead rows as CSV or JSON.");
  body.appendChild(el("div", { class: "empty" }, el("span", { class: "spin" }), " Loading…"));
  let health;
  try { health = await api("GET", "/api/health"); }
  catch (err) { body.replaceChildren(errorState(err.message, renderExports)); return; }

  const c = health.engine.counts;
  body.replaceChildren(
    el("div", { class: "grid cols-3" },
      statCard("Businesses", c.businesses, true),
      statCard("Scored", c.scored, false),
      statCard("Analyzed", c.analyzed, false)
    ),
    el("div", { class: "card section" },
      el("h3", { text: "Destination" }),
      el("p", { class: "subtle", text: "Exports are written to the engine's export directory and streamed to your browser." }),
      el("dl", { class: "kv" },
        kv("Export directory", health.engine_settings.export_dir)
      ),
      el("div", { class: "toolbar mt" },
        el("a", { class: "btn primary", href: "/api/export?format=csv", text: "Download CSV" }),
        el("a", { class: "btn", href: "/api/export?format=json", text: "Download JSON" })
      )
    )
  );
}

/* --- outreach ----------------------------------------------------- */

function quietLabel(quiet) {
  if (!quiet) return "off";
  const { start, end, timezone } = quiet;
  if (start < 0 || end < 0 || start === end) return "off";
  return String(start).padStart(2, "0") + ":00–" + String(end).padStart(2, "0") + ":00 " + (timezone || "UTC");
}

async function renderOutreach() {
  const body = page("Outreach", "Draft, review and — only when explicitly enabled — send outreach emails.");
  let config;
  try { config = await api("GET", "/api/outreach/config"); }
  catch (err) { body.replaceChildren(errorState(err.message, renderOutreach)); return; }

  const missing = [];
  if (!config.sender_email) missing.push("a sender email");
  if (!config.physical_address_configured) missing.push("a physical postal address");
  if (!config.unsubscribe_configured) missing.push("an unsubscribe base URL");

  const banner = config.sending_enabled
    ? el("span", { class: "badge ok" }, el("span", { class: "pip" }), el("span", { text: "Sending enabled · " + config.provider }))
    : el("span", { class: "badge warn" }, el("span", { class: "pip" }), el("span", { text: "Sending disabled — drafts only" }));

  body.appendChild(el("div", { class: "card" },
    el("div", { class: "row-between" }, el("h3", { text: "Status" }), banner),
    el("dl", { class: "kv" },
      kv("Provider", config.provider),
      kv("Sender", config.sender_email ? (config.sender_name ? config.sender_name + " <" + config.sender_email + ">" : config.sender_email) : "—"),
      kv("Daily limit", num(config.daily_limit)),
      kv("Hourly limit", config.hourly_limit ? num(config.hourly_limit) : "off"),
      kv("Quiet hours", quietLabel(config.quiet_hours)),
      kv("AI drafting", config.ai_enabled ? "on" : "off (template)")
    ),
    missing.length
      ? el("p", { class: "subtle", text: "To enable sending, also configure " + missing.join(", ") + " via LEAD_AGENT_OUTREACH_* env vars." })
      : null
  ));

  const cName = el("input", { placeholder: "Campaign name" });
  const cGoal = el("input", { placeholder: "Goal (e.g. book more appointments)" });
  const cOffer = el("input", { placeholder: "Offer (e.g. online booking setup)" });
  const cSender = el("input", { placeholder: "Sender name" });
  const cLimit = el("input", { type: "number", min: "0", value: "0" });
  const createBtn = el("button", { class: "btn primary", text: "Create campaign" });
  createBtn.addEventListener("click", async () => {
    if (!cName.value.trim()) { toast("Name required", "", "err"); return; }
    createBtn.disabled = true;
    try {
      const camp = await api("POST", "/api/outreach/campaigns", {
        name: cName.value.trim(), goal: cGoal.value.trim(), offer: cOffer.value.trim(),
        sender_name: cSender.value.trim(), daily_limit: Number(cLimit.value) || 0,
      });
      cName.value = cGoal.value = cOffer.value = cSender.value = "";
      toast("Campaign created", "", "ok");
      await loadCampaigns();
      openCampaign(camp.id);
    } catch (err) { toast("Create failed", err.message, "err"); }
    createBtn.disabled = false;
  });

  body.appendChild(el("div", { class: "card section" },
    el("h3", { text: "New campaign" }),
    el("div", { class: "grid cols-2" },
      field("Name", cName), field("Goal", cGoal), field("Offer", cOffer),
      field("Sender name", cSender), field("Daily limit (0 = server default)", cLimit)
    ),
    el("div", { class: "mt" }, createBtn)
  ));

  const listHost = el("div", { class: "card section" });
  const detailHost = el("div", { class: "section" });
  const suppHost = el("div", { class: "card section" });
  body.append(listHost, detailHost, suppHost);

  async function loadCampaigns() {
    listHost.replaceChildren(el("h3", { text: "Campaigns" }), el("div", { class: "empty" }, el("span", { class: "spin" }), " Loading…"));
    let data;
    try { data = await api("GET", "/api/outreach/campaigns"); }
    catch (err) { listHost.replaceChildren(el("h3", { text: "Campaigns" }), errorState(err.message, loadCampaigns)); return; }
    const campaigns = data.campaigns || [];
    if (!campaigns.length) {
      listHost.replaceChildren(el("h3", { text: "Campaigns" }), el("div", { class: "faint", text: "No campaigns yet." }));
      return;
    }
    listHost.replaceChildren(el("h3", { text: "Campaigns" }), el("table", {},
      el("thead", {}, el("tr", {},
        el("th", { text: "Name" }), el("th", { text: "Status" }),
        el("th", { class: "right", text: "Drafts" }), el("th", { text: "Approved" }))),
      el("tbody", {}, ...campaigns.map((c) => {
        const tr = el("tr", {},
          el("td", { text: c.name }),
          el("td", {}, el("span", { class: "pill", text: c.status })),
          el("td", { class: "right", text: num(c.draft_count) }),
          el("td", { text: c.approved ? "yes" : "no" })
        );
        tr.addEventListener("click", () => openCampaign(c.id));
        return tr;
      }))
    ));
  }

  async function openCampaign(id) {
    detailHost.replaceChildren(el("div", { class: "card" }, el("div", { class: "empty" }, el("span", { class: "spin" }), " Loading…")));
    let camp;
    try { camp = await api("GET", "/api/outreach/campaigns/" + id); }
    catch (err) { detailHost.replaceChildren(errorState(err.message, () => openCampaign(id))); return; }
    const reload = () => { openCampaign(id); loadCampaigns(); };
    detailHost.replaceChildren(...campaignDetail(camp, config, reload));
  }

  async function loadSuppression() {
    suppHost.replaceChildren(el("h3", { text: "Suppression list" }), el("div", { class: "empty" }, el("span", { class: "spin" }), " Loading…"));
    let data;
    try { data = await api("GET", "/api/outreach/suppression"); }
    catch (err) { suppHost.replaceChildren(el("h3", { text: "Suppression list" }), errorState(err.message, loadSuppression)); return; }
    const entries = data.suppression || [];
    const emailInput = el("input", { type: "email", placeholder: "email@example.com" });
    const addBtn = el("button", { class: "btn", text: "Add" });
    addBtn.addEventListener("click", async () => {
      if (!emailInput.value.trim()) { toast("Email required", "", "err"); return; }
      try {
        await api("POST", "/api/outreach/suppression", { email: emailInput.value.trim() });
        emailInput.value = "";
        toast("Suppressed", "", "ok");
        loadSuppression();
      } catch (err) { toast("Add failed", err.message, "err"); }
    });
    const rows = entries.map((entry) => {
      const rm = el("button", { class: "btn danger", text: "Remove" });
      rm.addEventListener("click", async () => {
        try {
          await api("DELETE", "/api/outreach/suppression?email=" + encodeURIComponent(entry.email));
          toast("Removed", "", "ok");
          loadSuppression();
        } catch (err) { toast("Remove failed", err.message, "err"); }
      });
      return el("tr", {},
        el("td", { text: entry.email }),
        el("td", { class: "faint", text: entry.reason || "" }),
        el("td", {}, rm));
    });
    suppHost.replaceChildren(
      el("h3", { text: "Suppression list" }),
      el("p", { class: "subtle", text: "Suppressed addresses cannot be approved or sent." }),
      el("div", { class: "toolbar" }, field("Add email", emailInput), addBtn),
      entries.length
        ? el("table", {},
            el("thead", {}, el("tr", {}, el("th", { text: "Email" }), el("th", { text: "Reason" }), el("th", {}))),
            el("tbody", {}, ...rows))
        : el("div", { class: "faint", text: "No suppressed addresses." })
    );
  }

  await loadCampaigns();
  loadSuppression();
}

function campaignDetail(camp, config, reload) {
  const FINAL = ["CANCELLED", "COMPLETED"];
  const approveCamp = el("button", { class: "btn", text: camp.approved ? "Approved" : "Approve campaign" });
  approveCamp.disabled = camp.approved;
  approveCamp.addEventListener("click", async () => {
    approveCamp.disabled = true;
    try { await api("POST", "/api/outreach/campaigns/" + camp.id + "/approve", {}); toast("Campaign approved", "", "ok"); reload(); }
    catch (err) { toast("Approve failed", err.message, "err"); approveCamp.disabled = false; }
  });

  async function setStatus(status) {
    try { await api("POST", "/api/outreach/campaigns/" + camp.id + "/status", { status }); toast("Campaign " + status.toLowerCase(), "", "ok"); reload(); }
    catch (err) { toast("Status change failed", err.message, "err"); }
  }

  const canFlip = !FINAL.includes(camp.status);
  const pauseBtn = el("button", { class: "btn", text: camp.status === "PAUSED" ? "Resume" : "Pause" });
  pauseBtn.disabled = !canFlip;
  pauseBtn.addEventListener("click", () => setStatus(camp.status === "PAUSED" ? "ACTIVE" : "PAUSED"));

  const cancelBtn = el("button", { class: "btn danger", text: "Cancel" });
  cancelBtn.disabled = !canFlip;
  cancelBtn.addEventListener("click", () => { if (window.confirm("Cancel this campaign?")) setStatus("CANCELLED"); });

  const queueBtn = el("button", { class: "btn", text: "Queue approved" });
  queueBtn.disabled = !camp.approved;
  queueBtn.addEventListener("click", async () => {
    queueBtn.disabled = true;
    try { const res = await api("POST", "/api/outreach/campaigns/" + camp.id + "/queue", {}); toast("Queued", res.queued + " draft(s) ready to send", "ok"); reload(); }
    catch (err) { toast("Queue failed", err.message, "err"); queueBtn.disabled = false; }
  });

  const sendBtn = el("button", { class: "btn primary", text: "Send approved" });
  sendBtn.disabled = !config.sending_enabled || !camp.approved || camp.status === "PAUSED" || FINAL.includes(camp.status);
  sendBtn.title = config.sending_enabled ? "" : "Sending is disabled in configuration";
  sendBtn.addEventListener("click", async () => {
    if (!window.confirm("Send every approved draft in this campaign?")) return;
    sendBtn.disabled = true;
    try {
      const res = await api("POST", "/api/outreach/campaigns/" + camp.id + "/send", {});
      const attempts = res.attempts || [];
      const sent = attempts.filter((a) => a.status === "SENT").length;
      const skipped = attempts.filter((a) => a.status === "SKIPPED").length;
      const blocked = attempts.filter((a) => a.status === "BLOCKED").length;
      toast("Send complete", sent + " sent · " + blocked + " blocked · " + skipped + " skipped", "ok");
      reload();
    } catch (err) { toast("Send failed", err.message, "err"); sendBtn.disabled = false; }
  });

  const followupsEnabled = !!(config.followups && config.followups.enabled);
  const followupBtn = el("button", { class: "btn", text: "Schedule follow-ups" });
  followupBtn.disabled = !followupsEnabled;
  followupBtn.title = followupsEnabled
    ? "Create the next follow-up for every sent draft in this campaign"
    : "Follow-ups are disabled in configuration";
  followupBtn.addEventListener("click", async () => {
    followupBtn.disabled = true;
    try {
      const res = await api("POST", "/api/outreach/campaigns/" + camp.id + "/followups", {});
      const count = (res.drafts || []).length;
      toast("Follow-ups scheduled", count + " draft(s) created", count ? "ok" : "warn");
      reload();
    } catch (err) { toast("Schedule failed", err.message, "err"); followupBtn.disabled = false; }
  });

  const head = el("div", { class: "card" },
    el("div", { class: "row-between" },
      el("h3", { text: camp.name }),
      el("span", { class: "pill" + (camp.status === "PAUSED" || camp.status === "CANCELLED" ? " warn" : ""), text: camp.status })),
    el("dl", { class: "kv" },
      kv("Goal", camp.goal || "—"),
      kv("Offer", camp.offer || "—"),
      kv("Daily limit", num(camp.daily_limit))),
    el("div", { class: "toolbar" }, approveCamp, queueBtn, sendBtn, followupBtn, pauseBtn, cancelBtn),
    !config.sending_enabled
      ? el("p", { class: "subtle", text: "Sending is disabled. Enable with LEAD_AGENT_OUTREACH_SENDING_ENABLED=true after the provider is verified." })
      : null
  );

  const selected = new Set();
  const drafts = camp.drafts || [];

  const bulkApprove = el("button", { class: "btn primary", text: "Approve selected" });
  const bulkReject = el("button", { class: "btn", text: "Reject selected" });
  async function bulk(action) {
    if (!selected.size) { toast("Select drafts first", "", "err"); return; }
    try {
      const res = await api("POST", "/api/outreach/drafts/bulk", { action, draft_ids: [...selected] });
      const ok = (res.results || []).filter((r) => r.ok).length;
      toast("Bulk " + action, ok + " updated (ineligible drafts skipped)", "ok");
      reload();
    } catch (err) { toast("Bulk action failed", err.message, "err"); }
  }
  bulkApprove.addEventListener("click", () => bulk("approve"));
  bulkReject.addEventListener("click", () => bulk("reject"));

  const draftCard = el("div", { class: "card section" },
    el("div", { class: "row-between" },
      el("h3", { text: "Drafts (" + drafts.length + ")" }),
      drafts.length ? el("div", { class: "toolbar" }, bulkApprove, bulkReject) : null),
    drafts.length
      ? el("div", {}, ...drafts.map((d) => draftCardRow(d, config, reload, selected)))
      : el("div", { class: "faint", text: "No drafts yet. Generate some below." })
  );

  return [head, campaignPicker(camp, reload), draftCard];
}

function campaignPicker(camp, reload) {
  const host = el("div", { class: "card section" },
    el("h3", { text: "Draft for prospects" }),
    el("p", { class: "subtle", text: "Recipient addresses are never scraped. Generate drafts, then add each recipient manually." }),
    el("div", { class: "empty" }, el("span", { class: "spin" }), " Loading prospects…")
  );
  api("GET", "/api/businesses?page_size=50&sort=score_desc").then((data) => {
    const selected = new Set();
    const rows = (data.items || []).map((b) => {
      const cb = el("input", { type: "checkbox" });
      cb.addEventListener("change", () => { if (cb.checked) selected.add(b.id); else selected.delete(b.id); });
      return el("label", { class: "pick-row" }, cb,
        el("span", { text: (b.name || ("Business #" + b.id)) + (b.score_classification ? " · " + b.score_classification : "") }));
    });
    const genBtn = el("button", { class: "btn primary", text: "Generate drafts for selected" });
    const insightCb = el("input", { type: "checkbox" });
    const insightToggle = el("label", { class: "row-start mt" }, insightCb,
      el("span", { class: "faint", text: " evidence-grounded insight drafts (records evidence, observed/inferred states and psychology rationale)" }));
    genBtn.addEventListener("click", async () => {
      if (!selected.size) { toast("Select prospects first", "", "err"); return; }
      genBtn.disabled = true;
      try {
        const path = insightCb.checked ? "/sales-drafts" : "/drafts";
        const res = await api("POST", "/api/outreach/campaigns/" + camp.id + path, { business_ids: [...selected] });
        toast("Drafts generated", (res.drafts || []).length + " created (ineligible prospects skipped).", "ok");
        reload();
      } catch (err) { toast("Drafting failed", err.message, "err"); genBtn.disabled = false; }
    });
    host.replaceChildren(
      el("h3", { text: "Draft for prospects" }),
      el("p", { class: "subtle", text: "Recipient addresses are never scraped. Generate drafts, then add each recipient manually." }),
      rows.length ? el("div", { class: "pick-list" }, ...rows) : el("div", { class: "faint", text: "No businesses found." }),
      insightToggle,
      el("div", { class: "mt" }, genBtn)
    );
  }).catch((err) => host.replaceChildren(errorState(err.message, null)));
  return host;
}

function draftCardRow(d, config, reload, selected) {
  const TERMINAL = ["SENT", "REPLIED", "BOUNCED", "SUPPRESSED"];
  const isTerminal = TERMINAL.includes(d.status);
  const statusPill = el("span", { class: "pill", text: d.status });

  const checkbox = el("input", { type: "checkbox" });
  checkbox.disabled = isTerminal;
  checkbox.addEventListener("change", () => {
    if (checkbox.checked) selected.add(d.id); else selected.delete(d.id);
  });

  const emailInput = el("input", { type: "email", placeholder: "recipient@example.com", value: d.recipient_email || "" });
  const saveBtn = el("button", { class: "btn", text: "Save recipient" });
  saveBtn.addEventListener("click", async () => {
    try { await api("POST", "/api/outreach/drafts/" + d.id + "/recipient", { email: emailInput.value.trim() }); toast("Recipient saved", "", "ok"); reload(); }
    catch (err) { toast("Save failed", err.message, "err"); }
  });

  const canApprove = !!d.recipient_email && !(d.validation || []).length && (d.status === "DRAFT" || d.status === "FAILED" || d.status === "REJECTED");
  const approveBtn = el("button", { class: "btn primary", text: "Approve" });
  approveBtn.disabled = !canApprove;
  approveBtn.addEventListener("click", async () => {
    try { await api("POST", "/api/outreach/drafts/" + d.id + "/approve", {}); toast("Draft approved", "", "ok"); reload(); }
    catch (err) { toast("Approve failed", err.message, "err"); }
  });

  const rejectBtn = el("button", { class: "btn", text: "Reject" });
  rejectBtn.disabled = isTerminal;
  rejectBtn.addEventListener("click", async () => {
    try { await api("POST", "/api/outreach/drafts/" + d.id + "/reject", {}); toast("Draft rejected", "", "ok"); reload(); }
    catch (err) { toast("Reject failed", err.message, "err"); }
  });

  const regenBtn = el("button", { class: "btn", text: "Regenerate" });
  regenBtn.disabled = isTerminal;
  regenBtn.title = "Re-draft from the same evidence (clears approval)";
  regenBtn.addEventListener("click", async () => {
    regenBtn.disabled = true;
    try { await api("POST", "/api/outreach/drafts/" + d.id + "/regenerate", {}); toast("Draft regenerated", "", "ok"); reload(); }
    catch (err) { toast("Regenerate failed", err.message, "err"); regenBtn.disabled = false; }
  });

  const editSubject = el("input", { value: d.subject || "" });
  const editBody = el("textarea", { rows: "6" });
  editBody.value = d.body || "";
  const editSave = el("button", { class: "btn primary", text: "Save edits" });
  editSave.disabled = isTerminal;
  editSave.addEventListener("click", async () => {
    editSave.disabled = true;
    try {
      await api("POST", "/api/outreach/drafts/" + d.id + "/edit", { subject: editSubject.value, body: editBody.value });
      toast("Draft updated", "Returned to review — approve again to send", "ok");
      reload();
    } catch (err) { toast("Edit failed", err.message, "err"); editSave.disabled = false; }
  });

  const problems = (d.validation || []).length
    ? el("div", { class: "faint", text: "Validation: " + d.validation.join("; ") })
    : null;

  const preview = d.preview
    ? el("details", {},
        el("summary", { text: "Preview" }),
        el("div", { class: "faint", text: "To: " + d.preview.to_email }),
        el("div", { class: "subtle", text: "Subject: " + d.preview.subject }),
        el("pre", { class: "preview", text: d.preview.body }),
        (d.preview.problems || []).length
          ? el("div", { class: "faint", text: "Compliance: " + d.preview.problems.join("; ") })
          : null)
    : el("span", { class: "faint", text: "Add a recipient to preview the final email." });

  const editor = el("details", {},
    el("summary", { text: "Edit content" }),
    el("div", { class: "grid" }, field("Subject", editSubject), field("Body", editBody)),
    el("div", { class: "mt" }, editSave));

  const outcome = isTerminal
    ? el("div", { class: "toolbar" },
        el("button", { class: "btn", text: "Mark replied", disabled: d.status !== "SENT",
          onclick: async () => { try { await api("POST", "/api/outreach/drafts/" + d.id + "/reply", {}); toast("Marked replied — address suppressed", "", "ok"); reload(); } catch (err) { toast("Failed", err.message, "err"); } } }),
        el("button", { class: "btn", text: "Mark bounced", disabled: d.status !== "SENT",
          onclick: async () => { try { await api("POST", "/api/outreach/drafts/" + d.id + "/bounce", {}); toast("Marked bounced — address suppressed", "", "ok"); reload(); } catch (err) { toast("Failed", err.message, "err"); } } }))
    : null;

  const followupsEnabled = !!(config.followups && config.followups.enabled);
  const isFollowup = (d.step || 0) > 0;
  const stepNote = isFollowup
    ? el("span", { class: "faint", text: " · step " + d.step + (d.due_at ? " · due " + String(d.due_at).slice(0, 10) : "") })
    : null;

  const followupActions = isFollowup
    ? null
    : el("div", { class: "toolbar" },
        el("button", { class: "btn", text: "Schedule follow-up",
          disabled: !followupsEnabled || d.status !== "SENT",
          title: followupsEnabled
            ? (d.status === "SENT" ? "Create a follow-up from this sent draft" : "Only sent drafts can be followed up")
            : "Follow-ups are disabled in configuration",
          onclick: async (ev) => {
            const btn = ev.currentTarget;
            btn.disabled = true;
            try {
              const res = await api("POST", "/api/outreach/drafts/" + d.id + "/followups", {});
              if (res.scheduled) toast("Follow-up scheduled", "A new draft was created", "ok");
              else toast("No follow-up created", "Already at the step limit, or the recipient is missing or suppressed", "warn");
              reload();
            } catch (err) { toast("Schedule failed", err.message, "err"); btn.disabled = false; }
          } }),
        el("button", { class: "btn", text: "Cancel follow-ups",
          disabled: !followupsEnabled,
          title: "Cancel this draft's pending follow-ups",
          onclick: async (ev) => {
            if (!window.confirm("Cancel pending follow-ups for this draft?")) return;
            const btn = ev.currentTarget;
            btn.disabled = true;
            try {
              const res = await api("POST", "/api/outreach/drafts/" + d.id + "/followups/cancel", {});
              toast("Follow-ups cancelled", (res.cancelled || []).length + " draft(s) cancelled", "ok");
              reload();
            } catch (err) { toast("Cancel failed", err.message, "err"); btn.disabled = false; }
          } })
      );

  const analysisPanel = renderDraftAnalysis(d.analysis);

  /* The operator reviews the exact message before approving, so the full
     subject and body are always shown rather than hidden behind a details
     element. The preview below additionally shows the rendered footer and any
     compliance problems for the current recipient. */
  const messagePanel = el("div", { class: "draft-message" },
    el("div", { class: "subtle", text: "Subject: " + (d.subject || "(empty)") }),
    el("pre", { class: "preview", text: d.body || "(empty body)" }));

  /* Bind the displayed approval to the exact content version. A fingerprint is
     written on approval and cleared by any edit/regenerate/recipient change;
     an approved draft with no fingerprint fails closed at send time. */
  const versionLine = d.approved_content_hash
    ? el("div", { class: "faint", title: d.approved_content_hash,
        text: "Approved exact version " + d.approved_content_hash.slice(0, 12)
          + "… · any edit or regenerate requires approval again" })
    : ((d.status === "APPROVED" || d.status === "QUEUED")
        ? el("div", { class: "faint", text: "No approved content fingerprint — re-approve before this can send." })
        : null);

  const outcomePanel = draftOutcomePanel(d, reload);

  return el("div", { class: "draft-card" },
    el("div", { class: "row-between" },
      el("div", { class: "row-start" }, checkbox,
        el("strong", { text: d.business_name }), " ", statusPill,
        el("span", { class: "faint", text: " · " + (d.model || "template") + (d.confidence ? " · " + d.confidence : "") }),
        stepNote),
      el("span", { class: "faint", text: d.weakness_summary || "" })),
    messagePanel,
    versionLine,
    analysisPanel,
    problems,
    el("div", { class: "toolbar" }, field("Recipient", emailInput), saveBtn, approveBtn, rejectBtn, regenBtn),
    editor,
    preview,
    outcomePanel,
    outcome,
    followupActions
  );
}

/* Manually recorded meeting/outcome trail for one draft.

   There is no calendar, CRM or inbound-mail integration, so every step is
   entered by the operator with a reference. Sending an email never books a
   meeting, and an unrecorded attendance/conversion stays UNKNOWN. Steps are
   ordered: BOOKED -> ATTENDED/NO_SHOW -> CONVERTED/NOT_CONVERTED. */
function draftOutcomePanel(d, reload) {
  const recorded = d.outcome || null;
  const canRecord = d.status === "SENT" || d.status === "REPLIED";
  if (!recorded && !canRecord) return null;

  const stage = recorded ? recorded.stage : "NOT_BOOKED";
  const post = async (body, okMessage) => {
    try {
      await api("POST", "/api/outreach/drafts/" + d.id + "/outcome", body);
      toast(okMessage, "", "ok");
      reload();
    } catch (err) { toast("Outcome not recorded", err.message, "err"); }
  };

  const controls = [];
  if (canRecord && (!recorded || !recorded.booked)) {
    controls.push(el("button", { class: "btn primary", text: "Record booking", onclick: () => {
      const reference = window.prompt("Booking reference (calendar confirmation, reply, or other evidence)");
      if (!reference || !reference.trim()) {
        toast("Booking not recorded", "A reference is required", "warn");
        return;
      }
      post({ stage: "BOOKED", evidence: reference.trim(), recorded_by: "dashboard" }, "Booking recorded");
    } }));
  } else if (canRecord && recorded && recorded.attendance === "UNKNOWN") {
    controls.push(
      el("button", { class: "btn", text: "Attended", onclick: () =>
        post({ stage: "ATTENDED", recorded_by: "dashboard" }, "Attendance recorded") }),
      el("button", { class: "btn", text: "No-show", onclick: () =>
        post({ stage: "NO_SHOW", recorded_by: "dashboard" }, "No-show recorded") }));
  }
  if (canRecord && recorded && recorded.attendance === "ATTENDED" && recorded.conversion === "UNKNOWN") {
    controls.push(
      el("button", { class: "btn", text: "Converted", onclick: () =>
        post({ stage: "CONVERTED", recorded_by: "dashboard" }, "Conversion recorded") }),
      el("button", { class: "btn", text: "Not converted", onclick: () =>
        post({ stage: "NOT_CONVERTED", recorded_by: "dashboard" }, "Outcome recorded") }));
  }

  const details = [];
  if (recorded) {
    if (recorded.booking_evidence) {
      details.push(el("div", { class: "faint", text: "Booking evidence: " + recorded.booking_evidence
        + (recorded.booking_source ? " (" + recorded.booking_source + ")" : "") }));
    }
    if (recorded.notes) details.push(el("div", { class: "faint", text: "Notes: " + recorded.notes }));
    if (recorded.recorded_by) details.push(el("div", { class: "faint", text: "Recorded by: " + recorded.recorded_by }));
  }

  return el("details", { class: "analysis", open: canRecord },
    el("summary", { text: "Meeting & outcome · " + stage }),
    el("div", { class: "row-start" },
      el("span", { class: "pill", text: "Stage: " + stage }),
      el("span", { class: "pill", text: "Attendance: " + (recorded ? recorded.attendance : "UNKNOWN") }),
      el("span", { class: "pill", text: "Conversion: " + (recorded ? recorded.conversion : "UNKNOWN") })),
    el("div", { class: "faint", text: "Recorded manually — UNKNOWN means not recorded, not a negative result. "
      + "A send never creates a booking." }),
    ...details,
    controls.length ? el("div", { class: "toolbar" }, ...controls) : null
  );
}

/* Render the grounded sales analysis recorded with a draft, when present.
   Only shows recorded evidence, observed/inferred states and the short,
   auditable psychology rationale — never hidden reasoning. Drafts produced by
   the plain outreach pipeline carry no analysis and render nothing extra. */
function renderDraftAnalysis(analysis) {
  if (!analysis || typeof analysis !== "object") return null;
  const states = analysis.states || {};
  const recipient = analysis.recipient || {};
  const principles = analysis.principles || [];
  const evidenceText = (analysis.evidence_text || "").trim();
  const evidenceKeys = analysis.evidence_keys || [];
  const unresolved = analysis.unresolved || [];
  const withhold = analysis.withhold_reasons || [];

  const statePill = (label, value) => el("span", { class: "pill", text: label + ": " + (value || "UNKNOWN") });

  return el("details", { class: "analysis" },
    el("summary", { text: "Insight (evidence · psychology · confidence)" }),
    el("div", { class: "row-start" },
      statePill("Observation", states.observation),
      statePill("Problem", states.problem),
      statePill("Capability", states.capability)),
    (recipient.name || recipient.email)
      ? el("div", { class: "faint", text: "Decision-maker: "
          + (recipient.name || "general contact")
          + (recipient.title ? " (" + recipient.title + ")" : "")
          + (recipient.email
              ? " · " + recipient.email + " · " + (recipient.email_status || "UNKNOWN")
              : " · no email") })
      : el("div", { class: "faint", text: "No decision-maker on file." }),
    analysis.observation ? el("div", { class: "subtle", text: "Observation: " + analysis.observation }) : null,
    analysis.problem ? el("div", { class: "subtle", text: "Problem/opportunity: " + analysis.problem }) : null,
    analysis.capability ? el("div", { class: "subtle", text: "OppleAI capability: " + analysis.capability }) : null,
    (evidenceKeys.length || evidenceText)
      ? el("div", {},
          el("div", { class: "faint", text: "Evidence (" + (evidenceKeys.join(", ") || "—") + ")" }),
          evidenceText ? el("pre", { class: "preview", text: evidenceText }) : null)
      : el("div", { class: "faint", text: "No evidence behind the principal claim." }),
    principles.length
      ? el("div", {},
          el("div", { class: "faint", text: "Psychology" }),
          ...principles.map((p) => el("div", { class: "subtle", text: (p.name || p.key) + " — " + (p.rationale || "") })))
      : null,
    el("div", { class: "faint", text: "Analysis confidence: " + (analysis.analysis_confidence || "UNKNOWN")
      + " · contact confidence: " + (analysis.contact_confidence || "UNKNOWN")
      + (typeof analysis.lead_score === "number" ? " · lead score: " + analysis.lead_score : "") }),
    unresolved.length
      ? el("div", { class: "faint", text: "Unresolved: " + unresolved.join("; ") })
      : null,
    withhold.length
      ? el("div", { class: "faint", text: "Reasons to withhold: " + withhold.join("; ") })
      : null
  );
}

/* --- settings ----------------------------------------------------- */

async function renderSettings() {
  const body = page("Settings", "Read-only view of the effective configuration.");
  body.appendChild(el("div", { class: "empty" }, el("span", { class: "spin" }), " Loading…"));
  let health, config, ai;
  try {
    health = await api("GET", "/api/health");
    config = await api("GET", "/api/config");
    ai = await api("GET", "/api/ai/status");
  } catch (err) { body.replaceChildren(errorState(err.message, renderSettings)); return; }

  const bands = (config.scoring.bands || []).map((band) =>
    el("tr", {}, el("td", { text: band.classification }), el("td", { class: "right", text: band.min + " – " + band.max }))
  );
  const rawPackages = config.packages.packages || config.packages || [];
  const estimates = config.packages.value_estimates || {};
  const packagePairs = Array.isArray(rawPackages)
    ? rawPackages.map((pkg) => [pkg.id || pkg.name, pkg])
    : Object.entries(rawPackages);
  const packages = packagePairs.map(([key, pkg]) =>
    el("tr", {},
      el("td", { text: pkg.name || key }),
      el("td", { class: "right", text: num(pkg.price_usd) }),
      el("td", { class: "right", text: num((estimates[key] || {}).monthly_usd) })
    )
  );

  body.replaceChildren(
    el("div", { class: "grid cols-2" },
      el("div", { class: "card" },
        el("h3", { text: "Runtime" }),
        el("dl", { class: "kv" },
          kv("Version", health.version),
          kv("Python", health.python),
          kv("Database", health.engine.db_path),
          kv("DB exists", health.engine.db_exists ? "yes" : "no"),
          kv("Jobs DB", health.jobs.db_path)
        )
      ),
      el("div", { class: "card" },
        el("h3", { text: "AI" }),
        el("div", { class: "badge " + (ai.reachable ? "ok" : (ai.enabled ? "warn" : "err")) },
          el("span", { class: "pip" }),
          el("span", { text: ai.enabled ? (ai.reachable ? "reachable" : "enabled · unreachable") : "disabled" })
        ),
        el("dl", { class: "kv mt" },
          kv("Endpoint", ai.base_url),
          kv("Model", ai.model),
          kv("Small model", ai.small_model),
          kv("Detail", ai.detail || (ai.models.length + " models"))
        )
      )
    ),
    el("div", { class: "grid cols-2 section" },
      el("div", { class: "card" }, el("h3", { text: "Scoring bands" }),
        el("table", {}, el("tbody", {}, ...bands))),
      el("div", { class: "card" }, el("h3", { text: "Packages" }),
        el("table", {}, el("thead", {}, el("tr", {}, el("th", { text: "Package" }), el("th", { class: "right", text: "Price" }), el("th", { class: "right", text: "Monthly" }))), el("tbody", {}, ...packages)))
    ),
    el("div", { class: "card section" },
      el("h3", { text: "Fetch policy" }),
      el("dl", { class: "kv" },
        kv("Respect robots.txt", health.fetch_policy.respect_robots ? "yes" : "no"),
        kv("Request delay", health.fetch_policy.request_delay_seconds + "s"),
        kv("Max pages / site", health.fetch_policy.max_pages_per_site),
        kv("User agent", health.fetch_policy.user_agent)
      )
    ),
    el("div", { class: "card section" },
      el("h3", { text: "Exports" }),
      el("p", { class: "subtle", text: "Download the current lead rows (written to the exports directory)." }),
      el("div", { class: "toolbar" },
        el("a", { class: "btn", href: "/api/export?format=csv", text: "Download CSV" }),
        el("a", { class: "btn", href: "/api/export?format=json", text: "Download JSON" })
      )
    )
  );
}

document.addEventListener("DOMContentLoaded", boot);
