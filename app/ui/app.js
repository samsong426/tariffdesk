/* ── TariffDesk UI ──────────────────────────────────────────────────────── */

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------
document.addEventListener("DOMContentLoaded", () => {
  loadRelease();
  loadCountries();
  initSources();        // seed two source rows for compare mode
  navSetup();
});

function dismissDisclaimer() {
  document.getElementById("disclaimer-overlay").classList.add("hidden");
}

// ---------------------------------------------------------------------------
// Cross-tab field mapping for copy prompt
// ---------------------------------------------------------------------------
const TAB_FIELDS = {
  landed:  { hts: "lc-hts",  origin: "lc-origin",  freight: "lc-freight",  qty: "lc-qty",  fob: "lc-cost"    },
  reprice: { hts: "rps-hts", origin: "rps-origin", freight: "rps-freight", qty: "rps-qty",  fob: "rps-cost"   },
  verify:  { hts: "sv-hts",  origin: "sv-origin",  freight: "sv-freight",  qty: "sv-qty",  fob: "sv-old-fob" },
};

const FIELD_LABELS = { hts: "HTS code", origin: "origin country", freight: "freight", qty: "quantity", fob: "FOB cost" };
const TAB_LABELS   = { landed: "Landed Cost", reprice: "Catalog Reprice", verify: "Supplier Verify" };

let _pendingCopy = null; // { copies: [{srcId, dstId}], label }

function checkCopyPrompt(fromTab, toTab) {
  dismissCopyBanner();
  const src = TAB_FIELDS[fromTab];
  const dst = TAB_FIELDS[toTab];
  if (!src || !dst) return;

  const copies = [];
  const fieldNames = [];
  for (const [field, srcId] of Object.entries(src)) {
    const dstId = dst[field];
    if (!dstId) continue;
    const srcVal = document.getElementById(srcId)?.value?.trim();
    const dstVal = document.getElementById(dstId)?.value?.trim();
    if (srcVal && srcVal !== dstVal) {
      copies.push({ srcId, dstId });
      fieldNames.push(FIELD_LABELS[field] || field);
    }
  }
  if (!copies.length) return;

  _pendingCopy = copies;
  document.getElementById("copy-banner-text").textContent =
    `Copy ${fieldNames.join(", ")} from ${TAB_LABELS[fromTab]}?`;
  document.getElementById("copy-banner").classList.remove("hidden");
}

function applyCopyBanner() {
  if (_pendingCopy) {
    _pendingCopy.forEach(({ srcId, dstId }) => {
      const src = document.getElementById(srcId);
      const dst = document.getElementById(dstId);
      if (src && dst) dst.value = src.value;
    });
    _pendingCopy = null;
  }
  dismissCopyBanner();
}

function dismissCopyBanner() {
  document.getElementById("copy-banner")?.classList.add("hidden");
  _pendingCopy = null;
}

// ---------------------------------------------------------------------------
// Navigation
// ---------------------------------------------------------------------------
let _currentTab = "lookup";

function navSetup() {
  document.querySelectorAll(".nav a").forEach(a => {
    a.addEventListener("click", e => {
      e.preventDefault();
      const tab = a.dataset.tab;
      const prev = _currentTab;
      _currentTab = tab;
      document.querySelectorAll(".nav a").forEach(x => x.classList.remove("active"));
      document.querySelectorAll(".tab").forEach(x => x.classList.remove("active"));
      a.classList.add("active");
      document.getElementById("tab-" + tab).classList.add("active");
      checkCopyPrompt(prev, tab);
    });
  });
}

// ---------------------------------------------------------------------------
// Release badge
// ---------------------------------------------------------------------------
async function loadRelease() {
  try {
    const r = await api("/api/release");
    document.getElementById("release-badge").innerHTML =
      `<strong>${r.title}</strong>`;
  } catch {
    document.getElementById("release-badge").textContent = "HTS data unavailable";
  }
}

// ---------------------------------------------------------------------------
// Country list (shared by Landed Cost + Supplier Verify dropdowns)
// ---------------------------------------------------------------------------
let _countries = [];

async function loadCountries() {
  try {
    _countries = await api("/api/countries");
    ["lc-origin", "sv-origin", "rps-origin", "cmp-country-0", "cmp-country-1"].forEach(id => {
      const el = document.getElementById(id);
      if (el) populateCountrySelect(el);
    });
  } catch { /* silently skip — fields still usable manually */ }
}

function populateCountrySelect(el) {
  el.innerHTML = "";
  _countries.forEach(c => {
    const opt = document.createElement("option");
    opt.value = c.code;
    opt.textContent = `${c.name} (${c.code})`;
    el.appendChild(opt);
  });
  // Default to CN
  el.value = "CN";
}

// ---------------------------------------------------------------------------
// HTS code propagation — fills all HTS inputs across tabs
// ---------------------------------------------------------------------------
function sendToTabs(code, navigateTo) {
  ["lc-hts", "cmp-hts", "sv-hts", "rps-hts"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = code;
  });
  if (navigateTo) {
    document.querySelectorAll(".nav a").forEach(x => x.classList.remove("active"));
    document.querySelectorAll(".tab").forEach(x => x.classList.remove("active"));
    const link = document.querySelector(`.nav a[data-tab="${navigateTo}"]`);
    if (link) link.classList.add("active");
    document.getElementById("tab-" + navigateTo)?.classList.add("active");
    _currentTab = navigateTo;
  }
}

function htsActionMenu(code) {
  return `<div class="hts-actions">
    <span class="text-muted" style="font-size:12px">Use in:</span>
    <button class="btn btn-secondary btn-sm" onclick="sendToTabs('${esc(code)}','landed')">Landed Cost</button>
    <button class="btn btn-secondary btn-sm" onclick="sendToTabs('${esc(code)}','reprice')">Reprice</button>
    <button class="btn btn-secondary btn-sm" onclick="sendToTabs('${esc(code)}','verify')">Supplier Verify</button>
  </div>`;
}

// ---------------------------------------------------------------------------
// Mode toggles
// ---------------------------------------------------------------------------
function lookupMode(mode) {
  toggle("lookup-search-panel", mode === "search");
  toggle("lookup-code-panel",   mode === "code");
  document.querySelectorAll("#tab-lookup .mode-toggle button").forEach(b =>
    b.classList.toggle("active", b.dataset.mode === mode));
}

function landedMode(mode) {
  // Sync shared fields between single and compare panels
  const pairs = [
    ["lc-hts",     "cmp-hts"],
    ["lc-qty",     "cmp-qty"],
    ["lc-freight", "cmp-freight"],
    ["lc-weight",  "cmp-weight"],
  ];
  if (mode === "compare") {
    pairs.forEach(([src, dst]) => {
      const v = document.getElementById(src)?.value;
      if (v) document.getElementById(dst).value = v;
    });
    // Pre-fill the first source row with the single-origin country + FOB cost
    const origin = document.getElementById("lc-origin")?.value;
    const cost   = document.getElementById("lc-cost")?.value;
    const firstCountry = document.getElementById("cmp-country-0");
    const firstCost    = document.getElementById("cmp-cost-0");
    if (origin && firstCountry) firstCountry.value = origin;
    if (cost   && firstCost)    firstCost.value    = cost;
  } else {
    pairs.forEach(([dst, src]) => {
      const v = document.getElementById(src)?.value;
      if (v) document.getElementById(dst).value = v;
    });
  }
  toggle("landed-single-panel",  mode === "single");
  toggle("landed-compare-panel", mode === "compare");
  document.querySelectorAll("#tab-landed .mode-toggle button").forEach(b =>
    b.classList.toggle("active", b.dataset.mode === mode));
}

function verifyMode(mode) {
  toggle("verify-single-panel", mode === "single");
  toggle("verify-batch-panel",  mode === "batch");
  document.querySelectorAll("#tab-verify .mode-toggle button").forEach(b =>
    b.classList.toggle("active", b.dataset.mode === mode));
}

// ---------------------------------------------------------------------------
// HTS Lookup — search
// ---------------------------------------------------------------------------
async function doSearch() {
  const kw  = val("kw-input");
  const only = document.getElementById("classifiable-only").checked;
  if (!kw) return;

  const container = document.getElementById("search-results");
  container.innerHTML = loadingHtml();
  document.getElementById("search-count").textContent = "";

  try {
    const results = await api(`/api/search?keyword=${encodeURIComponent(kw)}&classifiable_only=${only}`);
    document.getElementById("search-count").textContent =
      `${results.length} result${results.length !== 1 ? "s" : ""}`;
    container.innerHTML = results.length === 0
      ? alert("info", 'No results found for "' + kw + '"')
      : renderSearchTable(results);
  } catch (e) {
    container.innerHTML = alert("error", e.message);
  }
}

// Sort + filter state for search results
let _searchRows = [];
let _sortKey = null;
let _sortDir = 1;
let _filterText = "";

function sortSearch(key) {
  if (_sortKey === key) { _sortDir *= -1; } else { _sortKey = key; _sortDir = 1; }
  _rerenderSearch();
}

function filterSearch(text) {
  _filterText = text.toLowerCase();
  _rerenderSearch();
}

function _getFilteredSorted() {
  let rows = [..._searchRows];
  if (_filterText)
    rows = rows.filter(r =>
      r.description.toLowerCase().includes(_filterText) ||
      r.hts_code.toLowerCase().includes(_filterText)
    );
  if (_sortKey)
    rows.sort((a, b) => {
      const av = a[_sortKey] ?? "", bv = b[_sortKey] ?? "";
      return av < bv ? -_sortDir : av > bv ? _sortDir : 0;
    });
  return rows;
}

function _rerenderSearch() {
  const rows = _getFilteredSorted();

  // Update only tbody — preserves filter input and focus
  const tbody = document.querySelector("#search-results tbody");
  if (tbody) tbody.innerHTML = _searchBodyHtml(rows);

  // Update sort indicators on thead
  document.querySelectorAll("#search-results thead th[data-skey]").forEach(th => {
    const key = th.dataset.skey;
    th.classList.toggle("sort-active", key === _sortKey);
    const base = th.dataset.label;
    th.innerHTML = base + (key === _sortKey ? (_sortDir === 1 ? " &#8593;" : " &#8595;") : "");
  });

  document.getElementById("search-count").textContent =
    `${rows.length} result${rows.length !== 1 ? "s" : ""}${_filterText ? " (filtered)" : ""}`;
}

function _searchBodyHtml(rows) {
  if (!rows.length)
    return `<tr><td colspan="7" style="text-align:center;color:var(--t3);padding:20px">No results match filter</td></tr>`;
  return rows.map(r => `
    <tr>
      <td><span class="tag">${esc(r.hts_code)}</span></td>
      <td>${esc(r.description)}</td>
      <td class="num">${esc(r.general_rate) || "<span class='text-muted'>—</span>"}</td>
      <td>${r.special_rate
        ? `<span class="text-muted text-mono" title="${esc(r.special_rate)}">${esc(r.special_rate.slice(0,30))}${r.special_rate.length>30?"…":""}</span>`
        : "<span class='text-muted'>—</span>"}</td>
      <td class="num">${esc(r.other_rate) || "<span class='text-muted'>—</span>"}</td>
      <td>${r.is_classifiable ? "<span class='badge badge-green'>&#10003;</span>" : ""}</td>
      <td>
        <div style="display:flex;gap:4px;flex-wrap:wrap">
          <button class="btn btn-secondary btn-sm" onclick="sendToTabs('${esc(r.hts_code)}','landed')">Landed Cost</button>
          <button class="btn btn-secondary btn-sm" onclick="sendToTabs('${esc(r.hts_code)}','reprice')">Reprice</button>
          <button class="btn btn-secondary btn-sm" onclick="sendToTabs('${esc(r.hts_code)}','verify')">Verify</button>
        </div>
      </td>
    </tr>`).join("");
}

function renderSearchTable(rows, rerender = false) {
  if (!rerender) { _searchRows = rows; _filterText = ""; _sortKey = null; _sortDir = 1; }
  const th = (label, key, align) => {
    const active = _sortKey === key;
    const arrow  = active ? (_sortDir === 1 ? " &#8593;" : " &#8595;") : "";
    return `<th class="${align||""} sortable${active?" sort-active":""}" data-skey="${key}" data-label="${label}" onclick="sortSearch('${key}')">${label}${arrow}</th>`;
  };

  const body = rows.map(r => `
    <tr>
      <td><span class="tag">${esc(r.hts_code)}</span></td>
      <td>${esc(r.description)}</td>
      <td class="num">${esc(r.general_rate) || "<span class='text-muted'>—</span>"}</td>
      <td>${r.special_rate
        ? `<span class="text-muted text-mono" title="${esc(r.special_rate)}">${esc(r.special_rate.slice(0,30))}${r.special_rate.length>30?"…":""}</span>`
        : "<span class='text-muted'>—</span>"}</td>
      <td class="num">${esc(r.other_rate) || "<span class='text-muted'>—</span>"}</td>
      <td>${r.is_classifiable ? "<span class='badge badge-green'>&#10003;</span>" : ""}</td>
      <td>
        <div style="display:flex;gap:4px;flex-wrap:wrap">
          <button class="btn btn-secondary btn-sm" onclick="sendToTabs('${esc(r.hts_code)}','landed')">Landed Cost</button>
          <button class="btn btn-secondary btn-sm" onclick="sendToTabs('${esc(r.hts_code)}','reprice')">Reprice</button>
          <button class="btn btn-secondary btn-sm" onclick="sendToTabs('${esc(r.hts_code)}','verify')">Verify</button>
        </div>
      </td>
    </tr>`).join("");

  return `<div class="result-box">
    <div class="result-box-header">
      <h3>Results</h3>
      <div class="filter-wrap">
        <input id="desc-filter" type="text" class="filter-input"
          placeholder="Filter by description…"
          value="${esc(_filterText)}"
          oninput="filterSearch(this.value)">
      </div>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr>
          ${th("HTS Code","hts_code")}
          ${th("Description","description")}
          ${th("General","general_rate","num")}
          <th>Special / FTA</th>
          ${th("Column 2","other_rate","num")}
          ${th("Classifiable","is_classifiable")}
          <th>Use in</th>
        </tr></thead>
        <tbody>${body.length ? body : "<tr><td colspan='7' style='text-align:center;color:var(--t3);padding:20px'>No results match filter</td></tr>"}</tbody>
      </table>
    </div>
  </div>`;
}

// ---------------------------------------------------------------------------
// HTS Lookup — single code
// ---------------------------------------------------------------------------
async function doLookup() {
  const code = val("code-input");
  if (!code) return;

  const container = document.getElementById("code-result");
  container.innerHTML = loadingHtml();

  try {
    const r = await api(`/api/lookup?code=${encodeURIComponent(code)}`);
    container.innerHTML = `
      <div class="result-box">
        <div class="result-box-header">
          <h3><span class="tag">${esc(r.hts_code)}</span> &nbsp;${esc(r.description)}</h3>
        </div>
        <div class="result-box-body">
          <div class="form-grid cols-3">
            <div class="stat-card">
              <div class="stat-label">General (MFN)</div>
              <div class="stat-val">${esc(r.general_rate) || "Free"}</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">Special / FTA</div>
              <div class="stat-val text-mono" style="font-size:13px;word-break:break-word">
                ${esc(r.special_rate) || "—"}</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">Column 2 (Russia / Cuba)</div>
              <div class="stat-val">${esc(r.other_rate) || "—"}</div>
            </div>
          </div>
          <div class="btn-row mt-16">
            <span class="text-muted">Use this code in:</span>
            <button class="btn btn-secondary btn-sm" onclick="sendToTabs('${esc(r.hts_code)}','landed')">Landed Cost</button>
            <button class="btn btn-secondary btn-sm" onclick="sendToTabs('${esc(r.hts_code)}','reprice')">Reprice</button>
            <button class="btn btn-secondary btn-sm" onclick="sendToTabs('${esc(r.hts_code)}','verify')">Supplier Verify</button>
          </div>
        </div>
      </div>`;
  } catch (e) {
    container.innerHTML = alert("error", e.message);
  }
}

// ---------------------------------------------------------------------------
// Landed cost — single
// ---------------------------------------------------------------------------
async function calcLanded() {
  const hts = val("lc-hts");
  const cost = numVal("lc-cost");
  const qty  = numVal("lc-qty");
  if (!hts || !cost || !qty) {
    document.getElementById("landed-result").innerHTML =
      alert("warn", "HTS code, FOB cost and quantity are required.");
    return;
  }

  setBtnLoading("lc-btn", true);
  const container = document.getElementById("landed-result");
  container.innerHTML = "";

  try {
    const r = await api("/api/calc", "POST", {
      hts_code:           hts,
      unit_cost_usd:      cost,
      quantity:           qty,
      origin_country:     val("lc-origin") || "CN",
      freight_total_usd:  numVal("lc-freight") || 0,
      weight_kg_per_unit: numVal("lc-weight") || 0,
      insurance_rate_pct: numVal("lc-insurance") ?? 0.5,
      broker_fee_usd:     numVal("lc-broker") ?? 150,
    });
    container.innerHTML = renderLandedResult(r);
  } catch (e) {
    container.innerHTML = alert("error", e.message);
  } finally {
    setBtnLoading("lc-btn", false);
  }
}

function renderLandedResult(r) {
  const ch99Line = r.ch99_duty_per_unit > 0 ? `
    <div class="breakdown-row">
      <span class="label">
        Section 301 / Ch.99 duty
        ${r.ch99_codes.length ? `<span class="text-muted">(${r.ch99_codes.join(", ")})</span>` : ""}
        ${r.ch99_scope_method === "fallback"
          ? `<span class="badge badge-amber" title="Country scope used hardcoded ranges">⚠ fallback</span>` : ""}
      </span>
      <span class="val">${r.ch99_rate_raw ? `<span class="rate">${esc(r.ch99_rate_raw)}</span>` : ""} $${fmt(r.ch99_duty_per_unit)}</span>
    </div>` : "";

  const insuranceLine = r.insurance_per_unit > 0 ? `
    <div class="breakdown-row">
      <span class="label">Insurance</span>
      <span class="val">$${fmt(r.insurance_per_unit)}</span>
    </div>` : "";

  const brokerLine = r.broker_per_unit > 0 ? `
    <div class="breakdown-row">
      <span class="label">Broker fee</span>
      <span class="val">$${fmt(r.broker_per_unit)}</span>
    </div>` : "";

  return `
  <div class="result-box">
    <div class="result-box-header">
      <h3>
        <span class="tag">${esc(r.hts_code)}</span>
        &nbsp;${esc(r.description.slice(0,60))}${r.description.length>60?"…":""}
      </h3>
      <span class="badge badge-gray">${esc(r.origin_country_name)} (${esc(r.origin_country)})</span>
    </div>
    <div class="result-box-body">
      <div class="breakdown">
        <div class="breakdown-row">
          <span class="label">FOB unit cost</span>
          <span class="val">$${fmt(r.unit_cost_usd)}</span>
        </div>
        <div class="breakdown-row">
          <span class="label">Base duty <span class="rate">${esc(r.base_rate_raw)}</span></span>
          <span class="val">$${fmt(r.base_duty_per_unit)}</span>
        </div>
        ${ch99Line}
        <div class="breakdown-row">
          <span class="label">Freight per unit</span>
          <span class="val">$${fmt(r.freight_per_unit)}</span>
        </div>
        ${insuranceLine}
        ${brokerLine}
        <div class="breakdown-row total">
          <span class="label">Landed cost / unit</span>
          <span class="val">$${fmt(r.unit_landed_cost)}</span>
        </div>
      </div>

      <div class="stat-grid">
        <div class="stat-card">
          <div class="stat-label">Total (${fmtQty(r.quantity)} units)</div>
          <div class="stat-val">$${fmtLarge(r.total_landed_cost)}</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">Effective duty rate</div>
          <div class="stat-val" style="color:${r.effective_duty_rate_pct>20?"var(--red)":r.effective_duty_rate_pct>5?"var(--amber)":"var(--green)"}">
            ${r.effective_duty_rate_pct.toFixed(1)}%
          </div>
        </div>
        <div class="stat-card">
          <div class="stat-label">Cost increase vs FOB</div>
          <div class="stat-val">${r.cost_increase_pct.toFixed(1)}%</div>
        </div>
      </div>
    </div>
  </div>`;
}

// ---------------------------------------------------------------------------
// Landed cost — compare
// ---------------------------------------------------------------------------
let _sourceCount = 0;

function initSources() {
  addSource("CN", "45");
  addSource("VN", "52");
}

function addSource(countryCode = "", costVal = "") {
  const idx = _sourceCount++;
  const list = document.getElementById("sources-list");
  const row = document.createElement("div");
  row.className = "source-row";
  row.id = `source-row-${idx}`;

  // Build select options
  const opts = _countries.length
    ? _countries.map(c => `<option value="${c.code}"${c.code===countryCode?" selected":""}>${c.name} (${c.code})</option>`).join("")
    : `<option value="${countryCode}">${countryCode}</option>`;

  row.innerHTML = `
    <div class="field">
      <label>Country</label>
      <select id="cmp-country-${idx}">${opts || `<option value="CN">China (CN)</option>`}</select>
    </div>
    <div class="field">
      <label>FOB unit cost (USD)</label>
      <input id="cmp-cost-${idx}" type="number" step="0.01" min="0" value="${costVal}" placeholder="0.00">
    </div>
    <div style="padding-top:20px">
      <button class="btn-icon" onclick="removeSource(${idx})" title="Remove">✕</button>
    </div>`;
  list.appendChild(row);
}

function removeSource(idx) {
  document.getElementById(`source-row-${idx}`)?.remove();
}

async function calcCompare() {
  const hts = val("cmp-hts");
  const qty  = numVal("cmp-qty");
  if (!hts || !qty) {
    document.getElementById("compare-result").innerHTML =
      alert("warn", "HTS code and quantity are required.");
    return;
  }

  // Collect sources
  const sources = [];
  document.querySelectorAll(".source-row").forEach(row => {
    const idx = row.id.replace("source-row-", "");
    const country = document.getElementById(`cmp-country-${idx}`)?.value;
    const cost    = parseFloat(document.getElementById(`cmp-cost-${idx}`)?.value);
    if (country && cost > 0) sources.push({ country, cost });
  });

  if (sources.length < 2) {
    document.getElementById("compare-result").innerHTML =
      alert("warn", "Add at least 2 source countries to compare.");
    return;
  }

  setBtnLoading("cmp-btn", true);
  const container = document.getElementById("compare-result");
  container.innerHTML = "";

  try {
    const results = await api("/api/compare", "POST", {
      hts_code:           hts,
      sources,
      quantity:           qty,
      freight_total_usd:  numVal("cmp-freight") || 0,
      weight_kg_per_unit: numVal("cmp-weight") || 0,
    });
    container.innerHTML = renderCompareResult(results);
  } catch (e) {
    container.innerHTML = alert("error", e.message);
  } finally {
    setBtnLoading("cmp-btn", false);
  }
}

function renderCompareResult(rows) {
  const best    = rows[0].unit_landed_cost;
  const worst   = rows[rows.length - 1].unit_landed_cost;
  const savings = worst - best;

  const body = rows.map((r, i) => `
    <tr class="${i === 0 ? "rank-1" : ""}">
      <td>${i === 0 ? "✓" : i + 1}</td>
      <td>${esc(r.origin_country_name)} <span class="text-muted">(${esc(r.origin_country)})</span></td>
      <td class="num">$${fmt(r.unit_cost_usd)}</td>
      <td class="num">${esc(r.base_rate_raw)}</td>
      <td class="num">${r.ch99_rate_raw ? esc(r.ch99_rate_raw) : "—"}</td>
      <td class="num">$${fmt(r.unit_landed_cost)}</td>
      <td class="num">
        <span style="color:${r.effective_duty_rate_pct>20?"var(--red)":r.effective_duty_rate_pct>5?"var(--amber)":"var(--green)"}">
          ${r.effective_duty_rate_pct.toFixed(1)}%
        </span>
      </td>
    </tr>`).join("");

  const savingsNote = savings > 0.01
    ? `<div class="alert alert-success mt-16">
        <span>&#128161;</span>
        <span>Best source saves <strong>$${fmt(savings)}/unit</strong> vs worst
        ($${fmtLarge(savings * rows[0].quantity || 0)} on this order)</span>
       </div>` : "";

  return `
  <div class="result-box">
    <div class="result-box-header">
      <h3>Sourcing comparison — ranked by landed cost</h3>
    </div>
    <div class="result-box-body">
      <div class="table-wrap">
        <table>
          <thead><tr>
            <th>Rank</th><th>Country</th><th class="num">FOB/unit</th>
            <th class="num">Base rate</th><th class="num">Addl duty</th>
            <th class="num">Landed/unit</th><th class="num">Eff. duty</th>
          </tr></thead>
          <tbody>${body}</tbody>
        </table>
      </div>
      ${savingsNote}
    </div>
  </div>`;
}

// ---------------------------------------------------------------------------
// Catalog repricing
// ---------------------------------------------------------------------------
function repriceMode(mode) {
  toggle("reprice-single-panel", mode === "single");
  toggle("reprice-batch-panel",  mode === "batch");
  document.querySelectorAll("#tab-reprice .mode-toggle button").forEach(b =>
    b.classList.toggle("active", b.dataset.mode === mode));
}

async function calcSingleReprice() {
  const hts    = val("rps-hts");
  const cost   = numVal("rps-cost");
  const margin = numVal("rps-margin");
  if (!hts || !cost || !margin) {
    document.getElementById("reprice-single-result").innerHTML =
      alert("warn", "HTS code, unit cost and margin are required.");
    return;
  }
  if (margin <= 0 || margin >= 100) {
    document.getElementById("reprice-single-result").innerHTML =
      alert("warn", "Margin must be between 1 and 99%.");
    return;
  }

  setBtnLoading("rps-btn", true);
  const container = document.getElementById("reprice-single-result");
  container.innerHTML = "";

  try {
    const qty = numVal("rps-qty") || 1;
    const r = await api("/api/calc", "POST", {
      hts_code:           hts,
      unit_cost_usd:      cost,
      quantity:           qty,
      origin_country:     val("rps-origin") || "CN",
      freight_total_usd:  numVal("rps-freight") || 0,
      weight_kg_per_unit: 0,
      insurance_rate_pct: 0,
      broker_fee_usd:     numVal("rps-broker") || 0,
    });

    const landedCost     = r.unit_landed_cost;
    const requiredPrice  = landedCost / (1 - margin / 100);
    const currentPrice   = numVal("rps-price");
    const changePct      = currentPrice
      ? ((requiredPrice - currentPrice) / currentPrice * 100)
      : null;
    const action = !currentPrice ? "N/A"
      : requiredPrice > currentPrice * 1.005 ? "RAISE"
      : requiredPrice < currentPrice * 0.995 ? "LOWER"
      : "MAINTAIN";

    const actionBadge = {
      RAISE:    "<span class='badge badge-red'>&#8593; Raise price</span>",
      LOWER:    "<span class='badge badge-green'>&#8595; Lower price</span>",
      MAINTAIN: "<span class='badge badge-gray'>&#10003; Price OK</span>",
      "N/A":    "",
    }[action] || "";

    container.innerHTML = `
      <div class="result-box">
        <div class="result-box-header">
          <h3><span class="tag">${esc(r.hts_code)}</span> &nbsp;${esc(r.description.slice(0,55))}${r.description.length>55?"…":""}</h3>
          <span class="badge badge-gray">${esc(r.origin_country_name)}</span>
        </div>
        <div class="result-box-body">
          <div class="breakdown">
            <div class="breakdown-row">
              <span class="label">FOB unit cost</span>
              <span class="val">$${fmt(r.unit_cost_usd)}</span>
            </div>
            <div class="breakdown-row">
              <span class="label">Base duty <span class="rate">${esc(r.base_rate_raw)}</span></span>
              <span class="val">$${fmt(r.base_duty_per_unit)}</span>
            </div>
            ${r.ch99_duty_per_unit > 0 ? `<div class="breakdown-row">
              <span class="label">Section 301 / Ch.99 duty</span>
              <span class="val">$${fmt(r.ch99_duty_per_unit)}</span>
            </div>` : ""}
            <div class="breakdown-row">
              <span class="label">Freight + broker</span>
              <span class="val">$${fmt(r.freight_per_unit + r.broker_per_unit)}</span>
            </div>
            <div class="breakdown-row total">
              <span class="label">Landed cost / unit</span>
              <span class="val">$${fmt(landedCost)}</span>
            </div>
          </div>

          <div class="stat-grid">
            <div class="stat-card">
              <div class="stat-label">Required price / unit (${margin}% margin)</div>
              <div class="stat-val">$${fmtLarge(requiredPrice)}</div>
            </div>
            ${currentPrice ? `<div class="stat-card">
              <div class="stat-label">Current price / unit</div>
              <div class="stat-val">$${fmtLarge(currentPrice)}</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">Price change needed</div>
              <div class="stat-val" style="color:${action==='RAISE'?'var(--red)':action==='LOWER'?'var(--green)':'var(--t2)'}">
                ${changePct !== null ? (changePct > 0 ? "+" : "") + changePct.toFixed(1) + "%" : "—"}
              </div>
            </div>` : ""}
            <div class="stat-card">
              <div class="stat-label">Effective duty rate</div>
              <div class="stat-val">${r.effective_duty_rate_pct.toFixed(1)}%</div>
            </div>
          </div>
          ${qty > 1 ? `
          <div class="breakdown" style="margin-top:16px">
            <div class="breakdown-row" style="font-weight:600;color:var(--t2);font-size:12px;text-transform:uppercase;letter-spacing:.04em">
              <span class="label">Order totals &nbsp;<span style="font-weight:400">(${qty.toLocaleString()} units)</span></span>
            </div>
            <div class="breakdown-row">
              <span class="label">Total landed cost</span>
              <span class="val">$${fmt(landedCost * qty)}</span>
            </div>
            ${currentPrice ? `<div class="breakdown-row">
              <span class="label">Current total revenue</span>
              <span class="val text-muted">$${fmt(currentPrice * qty)}</span>
            </div>` : ""}
            <div class="breakdown-row total">
              <span class="label">Required total revenue</span>
              <span class="val">$${fmt(requiredPrice * qty)}</span>
            </div>
            <div class="breakdown-row">
              <span class="label">Gross margin dollars</span>
              <span class="val" style="color:var(--green)">$${fmt((requiredPrice - landedCost) * qty)}</span>
            </div>
          </div>` : ""}
          ${currentPrice ? `<div class="btn-row mt-16">${actionBadge}</div>` : ""}
        </div>
      </div>`;
  } catch(e) {
    container.innerHTML = alert("error", e.message);
  } finally {
    setBtnLoading("rps-btn", false);
  }
}

async function runReprice() {
  const file = document.getElementById("reprice-file").files[0];
  if (!file) {
    document.getElementById("reprice-result").innerHTML =
      alert("warn", "Please select a catalog file first.");
    return;
  }

  const margin  = numVal("rp-margin");
  const freight = numVal("rp-freight");
  const broker  = numVal("rp-broker");
  const workers = numVal("rp-workers");

  if (!margin || margin >= 100) {
    document.getElementById("reprice-result").innerHTML =
      alert("warn", "Target margin must be between 1 and 99%.");
    return;
  }

  setBtnLoading("rp-btn", true);
  document.getElementById("reprice-result").innerHTML = loadingHtml("Processing catalog…");

  const form = new FormData();
  form.append("file", file);

  try {
    const r = await apiForm(
      `/api/reprice/batch?margin=${margin}&freight=${freight}&broker=${broker}&workers=${workers}`,
      form
    );
    document.getElementById("reprice-result").innerHTML = renderRepriceResult(r);
  } catch (e) {
    document.getElementById("reprice-result").innerHTML = alert("error", e.message);
  } finally {
    setBtnLoading("rp-btn", false);
  }
}

function renderRepriceResult(r) {
  const badgeFor = action => {
    if (action === "RAISE")    return `<span class="badge badge-red">↑ Raise</span>`;
    if (action === "LOWER")    return `<span class="badge badge-green">↓ Lower</span>`;
    if (action === "MAINTAIN") return `<span class="badge badge-gray">✓ OK</span>`;
    return `<span class="badge badge-amber">Error</span>`;
  };

  const body = r.results.map(row => `
    <tr>
      <td><span class="text-mono">${esc(row.sku)}</span></td>
      <td>${esc(row.product_name || "")}</td>
      <td><span class="tag">${esc(row.hts_code)}</span></td>
      <td>${esc(row.origin_country || "")}</td>
      <td class="num">${row.quantity != null ? Number(row.quantity).toLocaleString() : "—"}</td>
      <td class="num">${row.unit_cost_usd != null ? "$"+esc(row.unit_cost_usd) : "—"}</td>
      <td class="num">${row.effective_duty_pct != null ? row.effective_duty_pct+"%" : "—"}</td>
      <td class="num">${row.current_price_usd != null ? "$"+esc(row.current_price_usd) : "—"}</td>
      <td class="num">${row.required_price_usd != null ? "$"+esc(row.required_price_usd) : "—"}</td>
      <td class="num">${row.price_change_pct != null
        ? `<span style="color:${parseFloat(row.price_change_pct)>0?"var(--red)":"var(--green)"}">${row.price_change_pct}%</span>`
        : "—"}</td>
      <td class="num">${row.total_current_revenue ? "$"+esc(row.total_current_revenue) : "—"}</td>
      <td class="num">${row.total_required_revenue ? "$"+esc(row.total_required_revenue) : "—"}</td>
      <td>${row.notes ? `<span class="text-muted">${esc(row.notes)}</span>` : badgeFor(row.action)}</td>
    </tr>`).join("");

  const errNote = r.errors > 0
    ? `<div class="alert alert-warn"><span>⚠</span>
       <span>${r.errors} SKU${r.errors>1?"s":""} could not be priced — check HTS codes and see Notes column</span></div>` : "";

  return `
  ${errNote}
  <div class="result-box">
    <div class="result-box-header">
      <h3>${r.count} SKUs processed</h3>
      <div style="display:flex;gap:8px">
        <span class="badge badge-blue">${r.raise_count} to raise</span>
        <span class="badge badge-green">${r.lower_count} to lower</span>
        ${r.errors>0?`<span class="badge badge-amber">${r.errors} errors</span>`:""}
      </div>
    </div>
    <div class="alert alert-success" style="margin:16px 24px 0">
      <span>✅</span>
      <span>Saved to <button class="btn-link" onclick="openFile('${esc(r.output_path)}')">${esc(r.output_path)}</button></span>
    </div>
    <div class="result-box-body">
      <div class="table-wrap">
        <table>
          <thead><tr>
            <th>SKU</th><th>Product</th><th>HTS</th><th>Origin</th>
            <th class="num">Qty</th><th class="num">FOB/unit</th><th class="num">Eff. Duty</th>
            <th class="num">Current $/unit</th><th class="num">Required $/unit</th>
            <th class="num">Change %</th>
            <th class="num">Current total</th><th class="num">Required total</th>
            <th>Action</th>
          </tr></thead>
          <tbody>${body}</tbody>
        </table>
      </div>
    </div>
  </div>`;
}

// ---------------------------------------------------------------------------
// Supplier verify — single
// ---------------------------------------------------------------------------
async function runVerify() {
  const hts = val("sv-hts");
  const oldFob = numVal("sv-old-fob");
  const newFob = numVal("sv-new-fob");
  if (!hts || !oldFob || !newFob) {
    document.getElementById("verify-result").innerHTML =
      alert("warn", "HTS code, old FOB and new FOB are required.");
    return;
  }

  setBtnLoading("sv-btn", true);
  const container = document.getElementById("verify-result");
  container.innerHTML = "";

  try {
    const r = await api("/api/verify/single", "POST", {
      hts_code:       hts,
      origin_country: val("sv-origin") || "CN",
      old_fob:        oldFob,
      new_fob:        newFob,
      old_tariff_pct: numVal("sv-old-tariff") || 0,
      freight_per_unit: (numVal("sv-freight") || 0) / (numVal("sv-qty") || 1),
      quantity:       numVal("sv-qty") || 100,
    });
    container.innerHTML = renderVerifyResult(r);
  } catch (e) {
    container.innerHTML = alert("error", e.message);
  } finally {
    setBtnLoading("sv-btn", false);
  }
}

function renderVerifyResult(r) {
  const verdictLabel = {
    JUSTIFIED:         "✓  Justified",
    MINOR_PADDING:     "~  Minor padding (≤5%) — likely rounding",
    MODERATE_PADDING:  "⚠  Moderate padding (5–20%) — worth discussing",
    EXCESSIVE_PADDING: "✗  Excessive overcharge (>20%) — negotiate hard or switch suppliers",
    NO_TARIFF_APPLIES: "✗  No tariff applies — increase is entirely unjustified",
    ERROR:             "✗  Error",
  }[r.verdict] || r.verdict;

  const verdictColor = {
    JUSTIFIED: "var(--green)", MINOR_PADDING: "var(--green)",
    MODERATE_PADDING: "var(--amber)",
    EXCESSIVE_PADDING: "var(--red)", NO_TARIFF_APPLIES: "var(--purple)",
    ERROR: "var(--red)",
  }[r.verdict] || "var(--text)";

  const paddingNote = r.supplier_padding > 0 && r.quantity
    ? `<div class="alert alert-warn mt-16">
        <span>&#128184;</span>
        <span>At ${fmtQty(r.quantity)} units, supplier padding costs you an extra
        <strong>$${fmtLarge(r.supplier_padding * r.quantity)}</strong></span>
       </div>` : "";

  return `
  <div class="result-box">
    <div class="result-box-header">
      <h3>
        <span class="tag">${esc(r.hts_code)}</span>
        &nbsp;${esc((r.description||"").slice(0,55))}${(r.description||"").length>55?"…":""}
      </h3>
      <span class="badge badge-gray">${esc(r.origin_name||r.origin_country)}</span>
    </div>
    <div class="result-box-body">

      <div style="padding:14px 0 18px">
        <div style="font-size:16px;font-weight:700;color:${verdictColor}">${verdictLabel}</div>
        ${r.verdict !== "JUSTIFIED" && r.verdict !== "ERROR"
          ? `<div class="text-muted mt-4">Effective duty rate: <strong>${(r.effective_duty_pct||0).toFixed(1)}%</strong>
             &nbsp;|&nbsp; Base: ${esc(r.base_rate_raw||"—")}
             ${r.ch99_codes ? `&nbsp;+&nbsp; Ch.99: ${esc(r.ch99_codes)}` : ""}</div>` : ""}
      </div>

      <div class="table-wrap">
        <table>
          <thead><tr>
            <th></th>
            <th class="num">Old</th>
            <th class="num">Justified</th>
            <th class="num">Quoted</th>
          </tr></thead>
          <tbody>
            <tr>
              <td>FOB unit price</td>
              <td class="num">$${fmt(r.old_fob)}</td>
              <td class="num">$${fmt(r.old_fob)}</td>
              <td class="num">$${fmt(r.new_fob)}</td>
            </tr>
            <tr>
              <td>Tariff cost</td>
              <td class="num">$${fmt(r.old_fob * (r.old_tariff_pct||0) / 100)}</td>
              <td class="num">$${fmt(r.tariff_justified_increase != null ? r.old_fob * (r.effective_duty_pct||0)/100 : 0)}</td>
              <td class="num">$${fmt(r.new_fob * (r.effective_duty_pct||0) / 100)}</td>
            </tr>
            <tr style="font-weight:600;border-top:2px solid var(--border)">
              <td>Landed cost / unit</td>
              <td class="num">$${fmt(r.old_landed)}</td>
              <td class="num">$${fmt(r.justified_landed)}</td>
              <td class="num">$${fmt(r.new_landed)}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="stat-grid mt-16">
        <div class="stat-card">
          <div class="stat-label">Tariff-justified increase</div>
          <div class="stat-val" style="color:var(--text-2)">
            +$${fmt(r.tariff_justified_increase || 0)}/unit
          </div>
        </div>
        <div class="stat-card">
          <div class="stat-label">Supplier padding</div>
          <div class="stat-val" style="color:${r.supplier_padding>0?"var(--red)":"var(--green)"}">
            ${r.supplier_padding > 0 ? "+" : ""}$${fmt(Math.abs(r.supplier_padding||0))}/unit
          </div>
        </div>
        <div class="stat-card">
          <div class="stat-label">Padding %</div>
          <div class="stat-val" style="color:${r.supplier_padding_pct>20?"var(--red)":r.supplier_padding_pct>5?"var(--amber)":"var(--green)"}">
            ${(r.supplier_padding_pct||0).toFixed(1)}%
          </div>
        </div>
      </div>
      ${paddingNote}
    </div>
  </div>`;
}

// ---------------------------------------------------------------------------
// Supplier verify — batch
// ---------------------------------------------------------------------------
async function runVerifyBatch() {
  const file = document.getElementById("verify-file").files[0];
  if (!file) {
    document.getElementById("verify-batch-result").innerHTML =
      alert("warn", "Please select a CSV file first.");
    return;
  }

  setBtnLoading("vb-btn", true);
  document.getElementById("verify-batch-result").innerHTML = loadingHtml("Verifying quotes…");

  const form = new FormData();
  form.append("file", file);

  try {
    const r = await apiForm("/api/verify/batch", form);
    document.getElementById("verify-batch-result").innerHTML = renderVerifyBatchResult(r);
  } catch (e) {
    document.getElementById("verify-batch-result").innerHTML = alert("error", e.message);
  } finally {
    setBtnLoading("vb-btn", false);
  }
}

function renderVerifyBatchResult(r) {
  const badgeFor = v => ({
    JUSTIFIED:         `<span class="badge badge-green">Justified</span>`,
    MINOR_PADDING:     `<span class="badge badge-green">Minor padding</span>`,
    MODERATE_PADDING:  `<span class="badge badge-amber">Moderate padding</span>`,
    EXCESSIVE_PADDING: `<span class="badge badge-red">Excessive padding</span>`,
    NO_TARIFF_APPLIES: `<span class="badge badge-purple">No tariff</span>`,
    ERROR:             `<span class="badge badge-amber">Error</span>`,
  }[v] || `<span class="badge badge-gray">${esc(v)}</span>`);

  const body = r.results.map(row => `
    <tr>
      <td><span class="text-mono">${esc(row.sku||"")}</span></td>
      <td>${esc(row.supplier||"")}</td>
      <td><span class="tag">${esc(row.hts_code||"")}</span></td>
      <td>${esc(row.origin_country||"")}</td>
      <td class="num">$${fmt(row.old_fob)}</td>
      <td class="num">$${fmt(row.new_fob)}</td>
      <td class="num">${row.effective_duty_pct != null ? row.effective_duty_pct+"%" : "—"}</td>
      <td class="num" style="color:${(row.supplier_padding||0)>0?"var(--red)":"var(--green)"}">
        ${(row.supplier_padding||0)>0?"+":""}$${fmt(Math.abs(row.supplier_padding||0))}
      </td>
      <td class="num">${(row.supplier_padding_pct||0).toFixed(1)}%</td>
      <td>${badgeFor(row.verdict)}</td>
    </tr>`).join("");

  return `
  <div class="result-box">
    <div class="result-box-header">
      <h3>${r.count} quotes verified</h3>
    </div>
    <div class="alert alert-success" style="margin:16px 24px 0">
      <span>✅</span>
      <span>Saved to <button class="btn-link" onclick="openFile('${esc(r.output_path)}')">${esc(r.output_path)}</button></span>
    </div>
    <div class="result-box-body">
      <div class="table-wrap">
        <table>
          <thead><tr>
            <th>SKU</th><th>Supplier</th><th>HTS</th><th>Origin</th>
            <th class="num">Old FOB</th><th class="num">New FOB</th>
            <th class="num">Duty</th>
            <th class="num">Padding</th><th class="num">Padding %</th>
            <th>Verdict</th>
          </tr></thead>
          <tbody>${body}</tbody>
        </table>
      </div>
    </div>
  </div>`;
}

// ---------------------------------------------------------------------------
// Sample CSV download — served by backend with Content-Disposition header
// ---------------------------------------------------------------------------
function downloadSample(type) {
  const endpoint = type === "catalog" ? "/api/sample/catalog" : "/api/sample/suppliers";
  window.location.href = endpoint;
}

// ---------------------------------------------------------------------------
// Open a saved output file via OS default app
// ---------------------------------------------------------------------------
async function openFile(path) {
  try {
    await api("/api/open-file?path=" + encodeURIComponent(path));
  } catch(e) {
    alert("error", "Could not open file: " + e.message);
  }
}

// ---------------------------------------------------------------------------
// File upload helpers
// ---------------------------------------------------------------------------
function fileChosen(inputId, zoneId, nameId) {
  const f = document.getElementById(inputId).files[0];
  const name = document.getElementById(nameId);
  if (f) { name.textContent = f.name; name.classList.remove("hidden"); }
}

function dragOver(e, zoneId) {
  e.preventDefault();
  document.getElementById(zoneId).classList.add("drag-over");
}

function dragLeave(zoneId) {
  document.getElementById(zoneId).classList.remove("drag-over");
}

function dropFile(e, inputId, zoneId) {
  e.preventDefault();
  dragLeave(zoneId);
  const dt = e.dataTransfer;
  if (dt.files.length) {
    const input = document.getElementById(inputId);
    // Assign dropped file to the input
    const list = new DataTransfer();
    list.items.add(dt.files[0]);
    input.files = list.files;
    input.dispatchEvent(new Event("change"));
  }
}

// ---------------------------------------------------------------------------
// Utility helpers
// ---------------------------------------------------------------------------
async function api(url, method = "GET", body = null) {
  const opts = { method, headers: {} };
  if (body) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(url, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

async function apiForm(url, form) {
  const res = await fetch(url, { method: "POST", body: form });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

function val(id)    { return document.getElementById(id)?.value?.trim() || ""; }
function numVal(id) { const v = parseFloat(document.getElementById(id)?.value); return isNaN(v) ? null : v; }
function esc(s)     { return String(s ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;"); }
function fmt(n)     { return (n == null ? "—" : parseFloat(n).toFixed(4)); }
function fmtLarge(n){ return (n == null ? "—" : parseFloat(n).toLocaleString("en-US", {minimumFractionDigits:2, maximumFractionDigits:2})); }
function fmtQty(n)  { return parseInt(n).toLocaleString(); }
function toggle(id, show) {
  document.getElementById(id)?.classList.toggle("hidden", !show);
}

function setBtnLoading(id, loading) {
  const btn = document.getElementById(id);
  if (!btn) return;
  if (loading) {
    btn._origText = btn.innerHTML;
    btn.innerHTML = `<span class="spinner"></span> Working…`;
    btn.disabled = true;
  } else {
    btn.innerHTML = btn._origText || "Run";
    btn.disabled = false;
  }
}

function loadingHtml(msg = "Loading…") {
  return `<div style="display:flex;align-items:center;gap:10px;padding:24px;color:var(--text-2)">
    <span class="spinner spinner-dark"></span> ${esc(msg)}
  </div>`;
}

function alert(type, msg) {
  const icons = { error: "&#10060;", warn: "&#9888;", info: "&#8505;", success: "&#10003;" };
  const icon = icons[type] || icons.info;
  return `<div class="alert alert-${type}"><span>${icon}</span><span>${esc(msg)}</span></div>`;
}
