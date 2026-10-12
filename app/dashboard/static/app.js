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

/* --- overview ----------------------------------------------------- */

async function renderOverview() {
  const body = page("Overview", "Funnel health across the current lead database.");
  body.appendChild(el("div", { class: "empty" }, el("span", { class: "spin" }), " Loading…"));
  let data;
  try { data = await api("GET", "/api/overview"); }
  catch (err) { body.replaceChildren(el("div", { class: "card" }, el("p", { text: err.message }))); return; }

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

  const toolbar = el("div", { class: "toolbar" },
    el("div", { class: "field grow" }, el("label", { text: "Search" }), search),
    el("div", { class: "field" }, el("label", { text: "Classification" }), classSel),
    el("div", { class: "field" }, el("label", { text: "Scored" }), scoredSel),
    el("div", { class: "field" }, el("label", { text: "Website" }), webSel),
    el("div", { class: "field" }, el("label", { text: "Sort" }), sortSel)
  );
  const actions = el("div", { class: "toolbar" }, runBtn, researchBtn, analyzeBtn, exportCsv, exportJson);
  body.append(toolbar, actions, tableHost);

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
    catch (err) { tableHost.replaceChildren(el("p", { text: err.message })); return; }
    const rows = data.items.map((b) => el("tr", {},
      el("td", { text: b.name || "—" }),
      el("td", { class: "nowrap", text: b.city ? b.city + ", " + (b.country || "") : (b.country || "—") }),
      el("td", { class: "nowrap", text: b.category || "—" }),
      el("td", {}, classPill(b.score_classification)),
      el("td", { class: "right", text: b.score_total === null || b.score_total === undefined ? "—" : String(b.score_total) }),
      el("td", { class: "right", text: num(b.signal_count) }),
      el("td", { class: "nowrap", text: b.package || "—" })
    ));
    rows.forEach((tr, i) => tr.addEventListener("click", () => openDrawer(data.items[i].id)));
    const table = el("table", {},
      el("thead", {}, el("tr", {},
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
  catch (err) { clear(drawer); drawer.appendChild(el("p", { text: err.message })); return; }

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
  const analysisBox = el("div", { class: "section" });
  const signalBox = el("div", { class: "section" });
  const researchBox = el("div", { class: "section" });

  const scoreBtn = el("button", { class: "btn primary", text: "Score now" });
  const ruleBtn = el("button", { class: "btn", text: "Analyze (rules)" });
  const aiBtn = el("button", { class: "btn", text: "Analyze (AI)" });
  const actions = el("div", { class: "toolbar" }, scoreBtn, ruleBtn, aiBtn);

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

  function reload() { closeDrawer(); openDrawer(id); }

  renderScore(scoreBox, data);
  renderAnalysis(analysisBox, data.analysis);
  renderSignals(signalBox, data.signals);
  renderResearch(researchBox, data.research);

  clear(drawer);
  drawer.append(head, actions, el("div", { class: "section" }, el("h3", { text: "Details" }), info), scoreBox, analysisBox, signalBox, researchBox);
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

/* --- discover ----------------------------------------------------- */

async function renderDiscover() {
  const body = page("Discover", "Run a discovery provider to add new businesses.");
  const country = el("input", { placeholder: "e.g. US", value: "US" });
  const region = el("input", { placeholder: "e.g. California" });
  const city = el("input", { placeholder: "e.g. San Diego" });
  const category = el("input", { placeholder: "e.g. med spa" });
  const provider = selectField([["overpass", "overpass (OSM)"], ["fixture", "fixture (local)"]]);
  const limit = el("input", { type: "number", value: "50", min: "1" });
  const run = el("button", { class: "btn primary", text: "Start discovery" });

  const form = el("div", { class: "card" },
    el("div", { class: "grid cols-2" },
      field("Country (required)", country),
      field("Region", region),
      field("City", city),
      field("Category", category),
      field("Provider", provider),
      field("Limit", limit)
    ),
    el("div", { class: "mt" }, run)
  );
  body.append(form);

  run.addEventListener("click", async () => {
    if (!country.value.trim()) { toast("Country required", "", "err"); return; }
    run.disabled = true;
    try {
      await api("POST", "/api/discovery", {
        country: country.value.trim(), region: region.value.trim(), city: city.value.trim(),
        category: category.value.trim(), provider: provider.value, limit: Number(limit.value) || 50,
      });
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
    catch (err) { listHost.replaceChildren(el("p", { text: err.message })); return; }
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

/* --- settings ----------------------------------------------------- */

async function renderSettings() {
  const body = page("Settings", "Read-only view of the effective configuration.");
  body.appendChild(el("div", { class: "empty" }, el("span", { class: "spin" }), " Loading…"));
  let health, config, ai;
  try {
    health = await api("GET", "/api/health");
    config = await api("GET", "/api/config");
    ai = await api("GET", "/api/ai/status");
  } catch (err) { body.replaceChildren(el("p", { text: err.message })); return; }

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
