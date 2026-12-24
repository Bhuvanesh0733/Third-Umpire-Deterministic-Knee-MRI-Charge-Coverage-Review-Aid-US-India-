/* Third Umpire — Client Controller (Isolated US & India Modes, Zero LLM Calls) */

(() => {
  const inFmt = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
  const usFmt = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });

  const esc = (v) =>
    String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

  const fmtMoney = (v, cur) => {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "N/A";
    const num = Math.round(Number(v));
    const sign = num < 0 ? "-" : "";
    return cur === "INR" ? `${sign}₹${inFmt.format(Math.abs(num))}` : `${sign}$${usFmt.format(Math.abs(num))}`;
  };

  const fmtDiff = (d, cur) => {
    if (d === null || d === undefined) return "N/A";
    if (Math.abs(d) < 0.5) return `${cur === "INR" ? "₹0" : "$0"} (Home)`;
    return d > 0 ? `+${fmtMoney(d, cur)}` : `-${fmtMoney(Math.abs(d), cur)}`;
  };

  const toneOf = (text) => {
    if (["Fair", "Criteria met", "MET", "WAIVED", "Below watch percentile", "At or below CGHS reference", "official", "written_quote", "met", "fair"].includes(text)) return "fair";
    if (["Flagged", "Criteria not met", "NOT_MET", "Above flag percentile", "not met", "high"].includes(text)) return "flagged";
    if (["Price not assessed: no data", "No price data", "not assessed"].includes(text)) return "neutral";
    return "call";
  };

  const verdictToneOf = (verdict) => {
    if (verdict === "Fair") return "fair";
    if (verdict === "Flagged") return "flagged";
    if (verdict === "Price not assessed: no data") return "nodata";
    return "call";
  };

  const sourceBadge = (r) => {
    const isIll = r.source_type === "illustrative" || String(r.source || "").toLowerCase().includes("illustrative");
    return isIll ? `<span class="badge badge-illustrative">illustrative</span>` : "";
  };

  const badge = (text, forcedTone = null) => {
    const label = String(text).replace("NOT_MET", "Not met").replace("WAIVED", "Waived").replace("written_quote", "written quote").replace("public_listing", "public listing");
    return `<span class="badge badge-${forcedTone || toneOf(text)}">${esc(label)}</span>`;
  };

  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

  const state = {
    mode: "us",
    meta: null,
    view: "review",
    claim: null,
    cutoffs: { warn_percentile: 75, flag_percentile: 90, min_prices: 8 },
    selectedMapHospital: null,
    batchSource: "curated",
    batchFile: null,
    batchData: null,
    batchPage: 1,
    batchVerdicts: new Set(["Fair", "Umpire's Call", "Flagged", "Price not assessed: no data"]),
    batchQuery: "",
    reqSeq: 0,
  };

  async function postJSON(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(err.detail || "Request failed");
    }
    return res.json();
  }

  async function loadMode(mode) {
    state.mode = mode;
    state.batchData = null;
    state.batchFile = null;
    state.selectedMapHospital = null;
    $$(".mode-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === mode));

    const res = await fetch(`/api/meta?mode=${mode}`);
    state.meta = await res.json();

    const isUS = mode === "us";
    $("#brand-meta").textContent = isUS ? "US Main Demo · USD" : "India Extension · Coimbatore · INR";
    $("#lbl-scheme").textContent = isUS ? "Insurer" : "Scheme / policy";
    $("#lbl-price").textContent = isUS ? "Billed amount (USD)" : "Billed amount (INR)";
    $("#lbl-deductible").textContent = isUS ? "Deductible ($)" : "Deductible (₹)";
    $("#money-sign").textContent = isUS ? "$" : "₹";
    $("#us-slice-row").hidden = !isUS;
    $("#us-clinical-extra").hidden = !isUS;
    $("#india-acc-row").hidden = isUS;
    $("#india-clinical-extra").hidden = isUS;
    $("#switch-heading").textContent = isUS ? "Same patient, same scan, three insurers" : "Same patient, same scan, three Indian schemes";
    $("#ha-heading").textContent = isUS ? "Home & Away — US (Chicago)" : "Home & Away — India (Coimbatore)";
    $("#sample-claims-link").href = `/api/sample-claims-csv?mode=${mode}`;
    $("#price-template-link").href = `/api/price-template?mode=${mode}`;
    $("#upload-mode-lbl").textContent = isUS ? "US · USD" : "India · INR";
    $("#upload-schema-note").innerHTML = `Required columns: <code>${esc(state.meta.required_price_columns.join(", "))}</code>. Valid statuses: <code>official</code>, <code>written_quote</code>, <code>public_listing</code>, <code>unverified</code>.`;

    updateSubbar();
    populateModeControls();
    applyPreset(state.meta.presets[0].id);
  }

  function updateSubbar() {
    const s = state.meta.store_summary;
    const label = state.mode === "us" ? "US (USD)" : "India (INR)";
    $("#subbar-mode-status").textContent =
      `${label}: ${s.eligible_price_rows} eligible price(s), ${s.unverified_rows} unverified excluded · Zero LLM calls.`;

    const missWrap = $("#missing-files-wrap");
    if (s.missing_files && s.missing_files.length) {
      const m = s.missing_files[0];
      missWrap.hidden = false;
      $("#missing-files-banner").innerHTML =
        `<strong>No US prices loaded. Upload a price file</strong> ` +
        `<details class="banner-details"><summary>Details</summary>` +
        `<div class="banner-details-body">Expected file: <code>${esc(m.path)}</code> · Required columns: <code>${esc(m.required_columns.join(", "))}</code>. Upload it in <strong>Data &amp; Rules</strong> or switch to <strong>India · INR</strong>.</div>` +
        `</details>`;
    } else {
      missWrap.hidden = true;
    }
  }

  function populateModeControls() {
    $("#preset-select").innerHTML = state.meta.presets
      .map((p) => `<option value="${esc(p.id)}">${esc(p.label)}</option>`)
      .join("");
    $("#f-procedure").innerHTML = state.meta.procedures
      .map((p) => `<option value="${esc(p.code)}">${esc(p.label)}</option>`)
      .join("");
    $("#f-hospital").innerHTML = state.meta.hospitals
      .map((h) => `<option value="${esc(h.hospital)}">${esc(h.hospital)}</option>`)
      .join("");

    const scHtml = state.meta.schemes
      .map((sc) => {
        const short = sc.replace("Insurer ", "Ins. ").replace(" (Tamil Nadu)", "").replace("Health (IRDAI)", "(IRDAI)");
        return `<button type="button" class="seg-btn" data-val="${esc(sc)}">${esc(short)}</button>`;
      })
      .join("");

    const bindSeg = (wrap) => {
      wrap.innerHTML = scHtml;
      $$(".seg-btn", wrap).forEach((btn) =>
        btn.addEventListener("click", () => {
          state.claim.scheme = btn.dataset.val;
          syncForm();
          refreshView();
        })
      );
    };
    bindSeg($("#f-scheme"));
    bindSeg($("#ha-scheme-switch"));
  }

  function bindStaticEvents() {
    $$(".mode-btn").forEach((b) => b.addEventListener("click", () => loadMode(b.dataset.mode)));
    $$(".tab").forEach((b) => b.addEventListener("click", () => switchView(b.dataset.view)));
    $("#goto-switch").addEventListener("click", () => switchView("switch"));
    $("#goto-map").addEventListener("click", () => switchView("map"));
    $("#goto-data-upload").addEventListener("click", () => switchView("data"));

    $("#toggle-cutoffs").addEventListener("click", (e) => {
      const d = $("#cutoff-drawer");
      d.hidden = !d.hidden;
      e.target.setAttribute("aria-expanded", String(!d.hidden));
    });

    const onCutoff = () => {
      let wp = Number($("#ctrl-warn-p").value);
      let fp = Number($("#ctrl-flag-p").value);
      if (fp <= wp) { fp = Math.min(99, wp + 5); $("#ctrl-flag-p").value = String(fp); }
      const mn = Number($("#ctrl-min-n").value);
      state.cutoffs = { warn_percentile: wp, flag_percentile: fp, min_prices: mn };
      $("#val-warn-p").textContent = `P${wp}`;
      $("#val-flag-p").textContent = `P${fp}`;
      $("#val-min-n").textContent = String(mn);
      refreshView(true);
    };
    $("#ctrl-warn-p").addEventListener("input", onCutoff);
    $("#ctrl-flag-p").addEventListener("input", onCutoff);
    $("#ctrl-min-n").addEventListener("input", onCutoff);

    $("#preset-select").addEventListener("change", (e) => applyPreset(e.target.value));
    $("#f-procedure").addEventListener("change", (e) => { state.claim.procedure_code = e.target.value; refreshView(); });
    $("#f-hospital").addEventListener("change", (e) => {
      const h = state.meta.hospitals.find((x) => x.hospital === e.target.value);
      state.claim.hospital = e.target.value;
      state.selectedMapHospital = e.target.value;
      if (state.mode === "india" && h?.accreditation) state.claim.accreditation = h.accreditation;
      syncForm();
      refreshView();
    });

    $$("#f-setting .seg-btn").forEach((b) => b.addEventListener("click", () => { state.claim.setting = b.dataset.val; syncForm(); refreshView(); }));
    $$("#f-charge-type .seg-btn").forEach((b) => b.addEventListener("click", () => { state.claim.charge_type = b.dataset.val; syncForm(); refreshView(); }));
    $$("#f-accreditation .seg-btn").forEach((b) => b.addEventListener("click", () => { state.claim.accreditation = b.dataset.val; syncForm(); refreshView(); }));

    $("#f-price").addEventListener("input", (e) => {
      if (!$("#f-price-missing").checked) {
        const v = parseFloat(e.target.value);
        state.claim.price = Number.isNaN(v) ? null : v;
        refreshView();
      }
    });
    $("#f-price-missing").addEventListener("change", (e) => {
      $("#f-price").disabled = e.target.checked;
      state.claim.price = e.target.checked ? null : parseFloat($("#f-price").value) || 0;
      refreshView();
    });

    // Policy inputs
    $("#f-start-date").addEventListener("change", (e) => { state.claim.policy_start_date = e.target.value || null; refreshView(); });
    $("#f-scan-date").addEventListener("change", (e) => { state.claim.scan_date = e.target.value || null; refreshView(); });
    $("#f-wait-days").addEventListener("input", (e) => { state.claim.waiting_period_days = e.target.value === "" ? null : parseFloat(e.target.value); refreshView(); });
    $("#f-deductible").addEventListener("input", (e) => { state.claim.deductible_remaining = e.target.value === "" ? null : parseFloat(e.target.value); refreshView(); });
    $("#f-copay").addEventListener("input", (e) => { state.claim.copay_percent = e.target.value === "" ? null : parseFloat(e.target.value); refreshView(); });
    $("#f-weeks").addEventListener("input", (e) => {
      state.claim.weeks_conservative_therapy = parseFloat(e.target.value);
      $("#val-weeks").textContent = `${e.target.value} wks`;
      refreshView();
    });

    // Tri-state checklist + rider buttons
    $$(".seg-tri").forEach((g) => {
      const f = g.dataset.field;
      g.innerHTML = `<button type="button" class="seg-btn" data-val="true">Yes</button><button type="button" class="seg-btn" data-val="false">No</button><button type="button" class="seg-btn" data-val="null">?</button>`;
      $$(".seg-btn", g).forEach((b) =>
        b.addEventListener("click", () => {
          state.claim[f] = b.dataset.val === "true" ? true : b.dataset.val === "false" ? false : null;
          syncForm();
          refreshView();
        })
      );
    });

    // Batch
    $$("#batch-source-seg .seg-btn").forEach((b) =>
      b.addEventListener("click", () => {
        if (!b.dataset.source) return;
        state.batchSource = b.dataset.source;
        $$("#batch-source-seg .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
      })
    );
    $("#batch-file-input").addEventListener("change", (e) => {
      const f = e.target.files?.[0] || null;
      state.batchFile = f;
      state.batchSource = "upload";
      $("#batch-upload-label").textContent = f ? f.name : "Upload CSV";
    });
    $("#run-batch-btn").addEventListener("click", runBatch);
    $("#export-batch-btn").addEventListener("click", exportBatchCSV);
    $$("#batch-verdict-filters .seg-btn").forEach((b) =>
      b.addEventListener("click", () => {
        b.classList.toggle("active");
        const v = b.dataset.verdict;
        if (state.batchVerdicts.has(v)) state.batchVerdicts.delete(v); else state.batchVerdicts.add(v);
        state.batchPage = 1;
        renderBatchTable();
      })
    );
    $("#batch-search").addEventListener("input", (e) => { state.batchQuery = e.target.value.trim().toLowerCase(); state.batchPage = 1; renderBatchTable(); });

    // Price CSV upload / reset
    $("#prices-file-input").addEventListener("change", uploadPricesCSV);
    $("#reset-prices-btn").addEventListener("click", resetPrices);

    // Limits modal
    $("#open-limits").addEventListener("click", () => ($("#limits-modal").hidden = false));
    $("#close-limits").addEventListener("click", () => ($("#limits-modal").hidden = true));
    $("#limits-modal").addEventListener("click", (e) => { if (e.target.id === "limits-modal") $("#limits-modal").hidden = true; });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#limits-modal").hidden = true; });
  }

  function switchView(view) {
    state.view = view;
    $$(".tab").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
    $$(".view").forEach((s) => s.classList.toggle("active", s.id === `view-${view}`));
    refreshView();
  }

  function applyPreset(id) {
    const p = state.meta.presets.find((x) => x.id === id);
    if (!p) return;
    state.claim = structuredClone(p.claim);
    state.selectedMapHospital = state.claim.hospital;
    $("#preset-select").value = id;
    syncForm();
    refreshView();
  }

  function syncForm() {
    const c = state.claim;
    $$("#f-scheme .seg-btn, #ha-scheme-switch .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.val === c.scheme));
    $("#f-procedure").value = c.procedure_code;
    $("#f-hospital").value = c.hospital;
    $$("#f-setting .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.val === (c.setting || "outpatient")));
    $$("#f-charge-type .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.val === (c.charge_type || "facility")));
    $$("#f-accreditation .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.val === (c.accreditation || "NABH")));

    const pMiss = c.price === null || c.price === undefined;
    $("#f-price-missing").checked = pMiss;
    $("#f-price").disabled = pMiss;
    if (!pMiss) $("#f-price").value = c.price;

    $("#f-start-date").value = c.policy_start_date || "";
    $("#f-scan-date").value = c.scan_date || "";
    $("#f-wait-days").value = c.waiting_period_days ?? "";
    $("#f-deductible").value = c.deductible_remaining ?? "";
    $("#f-copay").value = c.copay_percent ?? "";
    $("#f-weeks").value = c.weeks_conservative_therapy ?? 0;
    $("#val-weeks").textContent = `${c.weeks_conservative_therapy ?? 0} wks`;

    $$(".seg-tri").forEach((g) => {
      const v = c[g.dataset.field];
      const target = v === true ? "true" : v === false ? "false" : "null";
      $$(".seg-btn", g).forEach((b) => b.classList.toggle("active", b.dataset.val === target));
    });
  }

  async function refreshView(forceBatch = false) {
    if (!state.claim) return;
    const seq = ++state.reqSeq;
    try {
      if (state.view === "review" || state.view === "switch") {
        const sw = await postJSON("/api/switch", { mode: state.mode, claim: state.claim, cutoffs: state.cutoffs });
        if (seq !== state.reqSeq) return;
        $("#tab-diff-dot").hidden = !sw.verdict_differs;
        if (state.view === "review") renderReview(sw.decisions[state.claim.scheme]);
        else renderSwitch(sw);
      } else if (state.view === "map") {
        const ha = await postJSON("/api/home-and-away", { mode: state.mode, claim: state.claim, cutoffs: state.cutoffs });
        if (seq !== state.reqSeq) return;
        renderMap(ha);
      } else if (state.view === "batch") {
        if (!state.batchData || (forceBatch && state.batchSource !== "upload")) await runBatch();
      } else if (state.view === "data") {
        await renderDataTab();
      }
    } catch (err) {
      console.error(err);
    }
  }

  // ---------------- Render: Review ----------------
  function renderReview(d) {
    const t = verdictToneOf(d.verdict);
    const bm = d.price.benchmark;
    const cur = d.currency;

    $("#review-verdict").className = `verdict-block tone-${t}`;
    $("#review-verdict").innerHTML = `
      <div>
        <div class="verdict-kicker">${esc(d.scheme)} · ${esc(bm.procedure_code)} · ${esc(d.disclaimer)}</div>
        <div class="verdict-headline">${esc(d.verdict)}</div>
        <div class="verdict-top-labels">
          ${badge("Coverage: " + d.coverage_label, toneOf(d.coverage_label))}
          ${badge("Price: " + d.price_label, toneOf(d.price_label))}
        </div>
        <div class="muted">${esc(d.verdict_reason)}</div>
      </div>
      ${badge(d.verdict)}
    `;

    const missEl = $("#review-missing-banner");
    if (d.missing_items && d.missing_items.length) {
      missEl.hidden = false;
      missEl.innerHTML = `<strong>Missing information (returning Umpire's Call unless a rule already failed):</strong> ${esc(d.missing_items.join(", "))}.`;
    } else {
      missEl.hidden = true;
    }

    $("#review-cov-card").innerHTML = `
      <div class="ev-label">1. Coverage &amp; checklist (${d.coverage.checklist_answered}/${d.coverage.checklist_total} confirmed)</div>
      <div>${badge(d.coverage.status)}</div>
      <div class="ev-sub">${esc(d.coverage.summary)}</div>
    `;

    let priceSub = "";
    if (bm.sufficient_data && d.price.percentile_rank !== null) {
      priceSub = `n=${bm.peer_count} eligible prices · approx. ${Math.round(d.price.percentile_rank)}th pct`;
    } else if (bm.method === "india_cghs_reference" && d.price.delta_amount !== null) {
      const s = d.price.delta_amount > 0 ? "+" : "";
      priceSub = `${s}${fmtMoney(d.price.delta_amount, cur)} (${s}${d.price.delta_percent.toFixed(1)}%) vs ${bm.reference_label} — no percentile (n=${bm.peer_count} < ${bm.min_prices_required})`;
    } else if (d.price.position === "No price data") {
      priceSub = "No comparable prices loaded for this procedure, setting, charge type, and plan.";
    } else {
      priceSub = `n=${bm.peer_count} eligible (min ${bm.min_prices_required} for percentiles)`;
    }
    $("#review-price-card").innerHTML = `
      <div class="ev-label">2. Price position (${cur})</div>
      <div>${badge(d.price.position)}</div>
      <div class="ev-sub">${esc(priceSub)}</div>
    `;

    // Cost-share deterministic card
    const cs = d.coverage.cost_share;
    $("#review-costshare-card").innerHTML = cs.available
      ? `<div class="ev-label">Deterministic patient &amp; insurer share estimate</div>
         <div class="cost-grid">
           <div class="cost-item"><div class="cost-k">Deductible applied</div><div class="cost-v">${fmtMoney(cs.deductible_applied, cur)}</div></div>
           <div class="cost-item"><div class="cost-k">Co-pay (${cs.copay_percent_effective}%)</div><div class="cost-v">${fmtMoney(cs.copay_amount, cur)}</div></div>
           <div class="cost-item highlight"><div class="cost-k">Patient share</div><div class="cost-v">${fmtMoney(cs.estimated_patient_share, cur)}</div></div>
           <div class="cost-item highlight"><div class="cost-k">Estimated insurer share</div><div class="cost-v">${fmtMoney(cs.estimated_insurer_share, cur)}</div></div>
         </div>
         <p class="cost-formula mono">${esc(cs.formula_text || "")}</p>
         <p class="source-line">${esc(cs.note)}</p>`
      : `<div class="ev-label">Deterministic patient &amp; insurer share estimate</div>
         <div class="ev-sub" style="color:#92400e;">${esc(cs.note)}</div>`;

    // Price chart & stats
    $("#price-chart-title").textContent =
      bm.method === "india_cghs_reference"
        ? `Charge vs ${bm.reference_label} (reference, not a private-hospital cap)`
        : bm.sufficient_data
        ? `Charge vs eligible peer prices (n=${bm.peer_count})`
        : d.price.position === "No price data"
        ? "Price not assessed: no data"
        : `Price check — insufficient comparable prices (n=${bm.peer_count})`;
    $("#price-chart-sub").textContent = d.price.explanation;
    $("#price-mode-tag").textContent =
      bm.method === "india_cghs_reference" ? "CGHS Reference" : bm.sufficient_data ? `Percentiles (n=${bm.peer_count})` : bm.peer_count === 0 ? "No data (n=0)" : `Too few (n=${bm.peer_count})`;

    window.TUCharts.renderPriceChart($("#review-price-chart"), d.price);

    if (bm.method === "india_cghs_reference") {
      const s = (d.price.delta_amount || 0) > 0 ? "+" : "";
      $("#review-stat-row").innerHTML = `
        <div class="stat-box"><div class="stat-label">CGHS Ref (${esc(state.claim.accreditation)})</div><div class="stat-val">${fmtMoney(bm.reference_rate, cur)}</div></div>
        <div class="stat-box"><div class="stat-label">Diff Amount</div><div class="stat-val">${d.price.delta_amount !== null ? s + fmtMoney(d.price.delta_amount, cur) : "N/A"}</div></div>
        <div class="stat-box"><div class="stat-label">Diff %</div><div class="stat-val">${d.price.delta_percent !== null ? s + d.price.delta_percent.toFixed(1) + "%" : "N/A"}</div></div>
        <div class="stat-box"><div class="stat-label">Date Collected</div><div class="stat-val" style="font-size:0.9rem;">${esc(bm.reference_date || "N/A")}</div></div>
      `;
    } else {
      $("#review-stat-row").innerHTML = `
        <div class="stat-box"><div class="stat-label">Eligible n</div><div class="stat-val">${bm.peer_count}</div></div>
        <div class="stat-box"><div class="stat-label">Median</div><div class="stat-val">${fmtMoney(bm.median_price, cur)}</div></div>
        <div class="stat-box"><div class="stat-label">P${Math.round(bm.warn_percentile)}</div><div class="stat-val">${fmtMoney(bm.p_warn, cur)}</div></div>
        <div class="stat-box"><div class="stat-label">P${Math.round(bm.flag_percentile)}</div><div class="stat-val">${fmtMoney(bm.p_flag, cur)}</div></div>
      `;
    }
    $("#review-price-source").textContent = `Source: ${bm.source_summary}` + (bm.date_range ? ` · Checked: ${bm.date_range}` : "");

    $("#review-rules").innerHTML = d.coverage.rules
      .map((r) => `
        <div class="audit-item">
          <div class="audit-top">
            <div><span class="rule-code">${esc(r.rule_id)}</span>${esc(r.reason)}</div>
            ${badge(r.status)}
          </div>
          <div class="audit-detail">${esc(r.detail)}</div>
          <div class="audit-source">Source: ${esc(r.source)}${sourceBadge(r)}</div>
        </div>`)
      .join("");
  }

  // ---------------- Render: Switch ----------------
  function renderSwitch(sw) {
    const c = state.claim;
    const cur = state.meta.currency;
    $("#switch-summary").innerHTML = `Simulated claim · ${esc(c.procedure_code)} · ${esc(c.hospital)} · <strong class="mono">${fmtMoney(c.price, cur)}</strong> · Review aid only — cannot approve claims.`;

    $("#switch-notice").innerHTML = sw.verdict_differs
      ? `<div class="warn-banner">Verdict differs — ${esc(Object.entries(sw.decisions).map(([k, v]) => `${k}: ${v.verdict}`).join(" · "))}</div>`
      : `<div class="note-banner">All three insurers/schemes returned the same verdict.</div>`;

    const vc = {};
    Object.values(sw.decisions).forEach((d) => (vc[d.verdict] = (vc[d.verdict] || 0) + 1));

    $("#switch-cards").innerHTML = Object.entries(sw.decisions)
      .map(([sc, d]) => {
        const isOutlier = sw.verdict_differs && vc[d.verdict] < 3;
        const notes = d.coverage.rules.filter((r) => r.status !== "MET").map((r) => `<li><strong>${esc(r.rule_id)}</strong> (${esc(r.status)}): ${esc(r.detail)}</li>`);
        if (!notes.length) notes.push(`<li>All deterministic checks met.</li>`);
        notes.push(`<li>${esc(d.price.explanation)}</li>`);
        return `<div class="scheme-card ${isOutlier ? "outlier" : ""}">
          <div class="scheme-card-top"><span class="scheme-title">${esc(sc)}</span>${isOutlier ? badge("Differs", "call") : ""}</div>
          <div>${badge(d.verdict)}</div>
          <div class="muted"><strong>Coverage:</strong> ${esc(d.coverage.status)} · <strong>Price:</strong> ${esc(d.price.position)}</div>
          <ul class="scheme-reasons">${notes.join("")}</ul>
          <div class="scheme-foot">${esc(state.meta.policies[sc].policy_profile)}</div>
        </div>`;
      }).join("");

    const schemes = Object.keys(sw.decisions);
    $("#switch-diff-table").innerHTML = `
      <thead><tr><th>Criterion</th>${schemes.map((s) => `<th>${esc(s)}</th>`).join("")}<th>Differs?</th></tr></thead>
      <tbody>${sw.diff_rows.map((r) => `<tr class="${r.changed ? "row-diff" : ""}">
        <td><strong>${esc(r.criterion)}</strong></td>
        ${schemes.map((s) => r.values[s].status === "NOT_REQUIRED" ? `<td class="muted">Not required</td>` : `<td>${badge(r.values[s].status)}</td>`).join("")}
        <td>${r.changed ? badge("Yes", "call") : `<span class="muted">No</span>`}</td>
      </tr>`).join("")}</tbody>`;
  }

  // ---------------- Render: Home & Away ----------------
  function renderMap(ha) {
    const planLabel = ha.payer_label ? `${ha.payer_label} ${ha.plan_label || ""}`.trim() : ha.scheme;
    const hasPoints = ha.points && ha.points.length > 0;
    $("#ha-subtitle").textContent = `${ha.points.length} plotted hospital(s) for ${planLabel} (${ha.procedure_code}, ${ha.currency}). Unverified prices are excluded.`;
    const extraNoData = (ha.verdict_counts["Price not assessed: no data"] || 0) > 0
      ? ` ${badge(`No data: ${ha.verdict_counts["Price not assessed: no data"]}`, "neutral")}`
      : "";
    $("#ha-counts").innerHTML = `${badge(`Fair: ${ha.verdict_counts.Fair || 0}`, "fair")} ${badge(`Umpire's Call: ${ha.verdict_counts["Umpire's Call"] || 0}`, "call")} ${badge(`Flagged: ${ha.verdict_counts.Flagged || 0}`, "flagged")}${extraNoData}`;
    $("#ha-skipped-tag").textContent = `Skipped: ${ha.skipped_count}`;

    const mapLayout = $("#ha-map-layout");
    const plottedSheet = $("#ha-plotted-sheet");
    const tablesGrid = $("#ha-tables-grid");
    const mapEl = $("#home-away-map");

    if (!hasPoints || !ha.figure) {
      mapLayout.hidden = true;
      plottedSheet.hidden = true;
      tablesGrid.classList.add("single-col");
      if (window.Plotly && mapEl.data) window.Plotly.purge(mapEl);
      $("#ha-note").innerHTML = `<strong>No eligible prices for this slice — map hidden.</strong> See why each hospital was skipped below, or upload a price CSV in <strong>Data &amp; Rules</strong>.`;
    } else {
      mapLayout.hidden = false;
      plottedSheet.hidden = false;
      tablesGrid.classList.remove("single-col");
      $("#ha-note").innerHTML = `Each pin shows its price status (<code>official</code>, <code>written_quote</code>, <code>public_listing</code>), source, and collection date. Review aid only — cannot approve claims.`;

      if (window.Plotly) {
        window.Plotly.react(mapEl, ha.figure.data, ha.figure.layout, { responsive: true, displaylogo: false, modeBarButtonsToRemove: ["lasso2d", "select2d", "toImage"] });
        if (mapEl.removeAllListeners) mapEl.removeAllListeners("plotly_click");
        mapEl.on("plotly_click", (ev) => {
          const name = ev?.points?.[0]?.customdata;
          if (name) { state.selectedMapHospital = name; renderInspector(ha); }
        });
      }

      if (!ha.points.some((p) => p.hospital === state.selectedMapHospital)) {
        state.selectedMapHospital = ha.points.find((p) => p.is_home)?.hospital || ha.points[0]?.hospital || null;
      }
      renderInspector(ha);
    }

    $("#ha-table").innerHTML = hasPoints
      ? `<thead><tr><th>Hospital</th><th class="num">Amount</th><th class="num">Diff</th><th class="num">Distance</th><th>Status</th><th>Verdict</th></tr></thead>
         <tbody>${ha.points.map((p) => {
           const dist = p.distance_km === null ? "N/A" : p.is_home ? "0" : (ha.mode === "us" ? `${p.distance_miles.toFixed(2)} mi` : `${p.distance_km.toFixed(2)} km`);
           return `<tr class="${p.is_home ? "row-home" : ""}" data-hosp="${esc(p.hospital)}">
             <td>${esc(p.hospital)} ${p.is_home ? badge("HOME", "neutral") : ""}</td>
             <td class="num">${fmtMoney(p.amount, p.currency)}</td>
             <td class="num">${fmtDiff(p.price_diff, p.currency)}</td>
             <td class="num">${dist}</td>
             <td>${badge(p.status)}</td>
             <td>${badge(p.verdict)}</td>
           </tr>`;
         }).join("")}</tbody>`
      : "";
    $$("#ha-table tbody tr[data-hosp]").forEach((tr) => tr.addEventListener("click", () => { state.selectedMapHospital = tr.dataset.hosp; renderInspector(ha); }));

    $("#ha-skipped-title").textContent = `Skipped hospitals (${ha.skipped_count})`;
    $("#ha-skipped-table").innerHTML = ha.skipped.length
      ? `<thead><tr><th>Hospital</th><th>Reason skipped</th></tr></thead><tbody>${ha.skipped.map((s) => `<tr><td>${esc(s.hospital)}</td><td style="color:#92400e;">${esc(s.reason)}</td></tr>`).join("")}</tbody>`
      : `<tbody><tr><td class="muted">All hospitals plotted.</td></tr></tbody>`;
  }

  function renderInspector(ha) {
    const el = $("#ha-selected-card");
    const pt = (ha.points || []).find((p) => p.hospital === state.selectedMapHospital);
    if (!pt) { el.innerHTML = `<p class="muted">Select a plotted pin or row.</p>`; return; }
    const dist = pt.distance_km === null ? "N/A" : pt.is_home ? "0 (Home)" : `${pt.distance_km.toFixed(2)} km / ${pt.distance_miles.toFixed(2)} mi`;
    el.innerHTML = `
      <div class="insp-title">${esc(pt.hospital)}</div>
      <div style="margin-bottom:0.6rem;display:flex;gap:0.35rem;flex-wrap:wrap;">${pt.is_home ? badge("HOME", "neutral") : ""}${badge(pt.verdict)}${badge(pt.status)}</div>
      <div class="insp-row"><span>Amount</span><strong class="mono">${fmtMoney(pt.amount, pt.currency)}</strong></div>
      <div class="insp-row"><span>Distance</span><strong class="mono">${dist}</strong></div>
      <div class="insp-row"><span>Diff vs Home</span><strong class="mono">${fmtDiff(pt.price_diff, pt.currency)}</strong></div>
      <div class="insp-row"><span>Date collected</span><span class="mono">${esc(pt.date_collected)}</span></div>
      <div class="insp-row"><span>Price source</span><span style="text-align:right;font-size:0.74rem;">${esc(pt.source)}</span></div>
      <div class="insp-row"><span>Coords source</span><span style="text-align:right;font-size:0.73rem;color:#71717a;">${esc(pt.coord_source)} (${esc(pt.coord_date_checked)})</span></div>
      ${pt.is_home ? "" : `<button type="button" class="btn btn-quiet" id="insp-set-home" style="width:100%;margin-top:0.7rem;">Set as Home</button>`}
    `;
    const btn = $("#insp-set-home");
    if (btn) btn.addEventListener("click", () => { state.claim.hospital = pt.hospital; state.selectedMapHospital = pt.hospital; syncForm(); refreshView(); });
  }

  // ---------------- Render: Batch ----------------
  async function runBatch() {
    const btn = $("#run-batch-btn"), status = $("#batch-status");
    btn.disabled = true;
    status.textContent = "Running deterministic batch evaluation…";
    try {
      let data;
      if (state.batchSource === "upload") {
        if (!state.batchFile) { status.textContent = "Select a CSV file first."; return; }
        const fd = new FormData(); fd.append("file", state.batchFile);
        const qs = new URLSearchParams({ mode: state.mode, warn_percentile: String(state.cutoffs.warn_percentile), flag_percentile: String(state.cutoffs.flag_percentile), min_prices: String(state.cutoffs.min_prices) });
        const res = await fetch(`/api/batch/upload?${qs}`, { method: "POST", body: fd });
        if (!res.ok) throw new Error((await res.json()).detail || "Upload failed");
        data = await res.json();
      } else {
        data = await postJSON("/api/batch/preset", { mode: state.mode, source: state.batchSource, cutoffs: state.cutoffs });
      }
      state.batchData = data; state.batchPage = 1;
      $("#export-batch-btn").disabled = !data.csv;
      const hasNoData = (data.verdict_counts["Price not assessed: no data"] || 0) > 0;
      const ndBtn = $("#batch-nodata-filter");
      if (ndBtn) ndBtn.hidden = !hasNoData;
      status.textContent = `Evaluated ${data.total_claims.toLocaleString()} simulated claim(s) in ${data.total_ms.toFixed(1)} ms (${Math.round(data.claims_per_second).toLocaleString()}/s) — Prices loaded once: ${data.store_load_ms.toFixed(2)} ms · Rules bound: ${(data.rules_load_ms || 0).toFixed(2)} ms · Evaluation: ${data.evaluation_ms.toFixed(1)} ms.`;
      $("#batch-stats").innerHTML = `
        <div class="stat-box"><div class="stat-label">Simulated Claims</div><div class="stat-val">${data.total_claims.toLocaleString()}</div></div>
        <div class="stat-box"><div class="stat-label">Total Time</div><div class="stat-val">${data.total_ms.toFixed(1)} ms</div></div>
        <div class="stat-box"><div class="stat-label">Throughput</div><div class="stat-val">${Math.round(data.claims_per_second).toLocaleString()}/s</div></div>
        <div class="stat-box"><div class="stat-label">Avg Latency</div><div class="stat-val">${data.ms_per_claim.toFixed(3)} ms</div></div>
        <div class="stat-box"><div class="stat-label">Mode / Currency</div><div class="stat-val">${esc(data.currency)}</div></div>`;
      window.TUCharts.renderBatchCharts($("#batch-overall-chart"), $("#batch-scheme-chart"), data);
      renderBatchTable();
    } catch (err) {
      status.textContent = `Error: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  }

  function renderBatchTable() {
    const data = state.batchData;
    if (!data) return;
    const q = state.batchQuery;
    const filtered = data.rows.filter((r) => state.batchVerdicts.has(r.verdict) && (!q || `${r.claim_id} ${r.hospital} ${r.scheme}`.toLowerCase().includes(q)));
    const pageSize = 25, pages = Math.max(1, Math.ceil(filtered.length / pageSize));
    if (state.batchPage > pages) state.batchPage = pages;
    const rows = filtered.slice((state.batchPage - 1) * pageSize, state.batchPage * pageSize);

    $("#batch-table-caption").textContent = `${filtered.length} matching rows` + (data.truncated ? ` (preview capped at 500 of ${data.total_claims.toLocaleString()})` : "");
    $("#batch-table").innerHTML = `
      <thead><tr><th>ID</th><th>Origin</th><th>Scheme</th><th>Hospital</th><th class="num">Amount</th><th>Coverage</th><th>Price Position</th><th>Verdict</th><th>Missing / Failed</th></tr></thead>
      <tbody>${rows.map((r) => `<tr>
        <td class="mono nowrap">${esc(r.claim_id)}</td>
        <td><span class="badge badge-neutral">${esc(r.data_origin)}</span></td>
        <td class="nowrap">${esc(r.scheme)}</td>
        <td>${esc(r.hospital)}</td>
        <td class="num nowrap">${fmtMoney(r.price, r.currency)}</td>
        <td>${badge(r.coverage)}</td>
        <td style="font-size:0.75rem;">${esc(r.price_position)}</td>
        <td>${badge(r.verdict)}</td>
        <td style="font-size:0.73rem;color:#52525b;">${esc([r.failed_rules && "Fail: " + r.failed_rules, r.missing_items && "Miss: " + r.missing_items].filter(Boolean).join(" · ") || "—")}</td>
      </tr>`).join("") || `<tr><td colspan="9" class="muted" style="text-align:center;">No matching rows.</td></tr>`}</tbody>`;
    $("#batch-pager").innerHTML = `<button type="button" class="btn btn-quiet" id="pg-prev" ${state.batchPage <= 1 ? "disabled" : ""}>Prev</button><span>Page ${state.batchPage} / ${pages}</span><button type="button" class="btn btn-quiet" id="pg-next" ${state.batchPage >= pages ? "disabled" : ""}>Next</button>`;
    $("#pg-prev").addEventListener("click", () => { state.batchPage -= 1; renderBatchTable(); });
    $("#pg-next").addEventListener("click", () => { state.batchPage += 1; renderBatchTable(); });
  }

  function exportBatchCSV() {
    if (!state.batchData?.csv) return;
    const blob = new Blob([state.batchData.csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a"); a.href = url; a.download = `third_umpire_${state.mode}_batch.csv`; a.click(); URL.revokeObjectURL(url);
  }

  // ---------------- Render: Data & Rules ----------------
  async function uploadPricesCSV(e) {
    const file = e.target.files?.[0];
    if (!file) return;
    const status = $("#prices-upload-status");
    const fd = new FormData(); fd.append("file", file);
    try {
      const res = await fetch(`/api/prices/upload?mode=${state.mode}`, { method: "POST", body: fd });
      const payload = await res.json();
      if (!res.ok) throw new Error(payload.detail || "Upload failed");
      const r = payload.report;
      state.meta.store_summary = payload.store_summary;
      updateSubbar();
      status.textContent = `Kept ${r.rows_kept} (${r.eligible_for_verdicts} eligible, ${r.unverified_excluded_from_verdicts} unverified excluded). Dropped: ${r.dropped_wrong_currency} wrong currency, ${r.dropped_percentage_or_formula} pct/formula, ${r.dropped_invalid_amount} invalid amount.`;
      await renderDataTab();
    } catch (err) {
      status.textContent = `Upload error: ${err.message}`;
    } finally { e.target.value = ""; }
  }

  async function resetPrices() {
    const res = await fetch(`/api/prices?mode=${state.mode}`, { method: "DELETE" });
    const payload = await res.json();
    state.meta.store_summary = payload.store_summary;
    updateSubbar();
    $("#prices-upload-status").textContent = "Reset price store to mode defaults.";
    await renderDataTab();
  }

  async function renderDataTab() {
    const res = await fetch(`/api/data?mode=${state.mode}`);
    const data = await res.json();
    $("#data-price-counts").textContent = `${data.store_summary.eligible_price_rows} eligible · ${data.store_summary.unverified_rows} unverified`;

    $("#prices-table").innerHTML = data.prices.length
      ? `<thead><tr><th>Hospital</th><th>Code</th><th class="num">Amount</th><th>Currency</th><th>Status</th><th>Date Collected</th><th>Source</th></tr></thead>
         <tbody>${data.prices.map((p) => `<tr class="${p.status === "unverified" ? "row-unverified" : ""}">
           <td>${esc(p.hospital)}</td>
           <td class="mono">${esc(p.procedure_code)}</td>
           <td class="num">${fmtMoney(p.amount, p.currency)}</td>
           <td class="mono">${esc(p.currency)}</td>
           <td>${badge(p.status)}</td>
           <td class="mono nowrap">${esc(p.date_collected)}</td>
           <td class="muted" style="font-size:0.74rem;">${esc(p.source)}</td>
         </tr>`).join("")}</tbody>`
      : `<tbody><tr><td class="muted">No prices loaded for ${esc(data.mode.toUpperCase())} mode yet. Upload a CSV above.</td></tr></tbody>`;

    $("#hospitals-table").innerHTML = `
      <thead><tr><th>Hospital</th><th>Locality</th><th class="num">Lat, Lon</th><th>Source</th><th>Date Checked</th></tr></thead>
      <tbody>${data.hospitals.map((h) => `<tr>
        <td><strong>${esc(h.hospital)}</strong></td>
        <td class="muted">${esc(h.locality || h.city || "")}</td>
        <td class="num nowrap">${esc(h.latitude)}, ${esc(h.longitude)}</td>
        <td class="muted" style="font-size:0.74rem;">${esc(h.coord_source)}</td>
        <td class="mono nowrap">${esc(h.date_checked || "")}</td>
      </tr>`).join("")}</tbody>`;

    const keys = Object.keys(data.policies);
    $("#policy-matrix-table").innerHTML = `
      <thead><tr><th>Criterion</th>${keys.map((k) => `<th>${esc(k)}</th>`).join("")}<th>Differs?</th></tr></thead>
      <tbody>${data.criteria_matrix.map((r) => `<tr class="${r.differs ? "row-diff" : ""}">
        <td><strong>${esc(r.criterion)}</strong></td>
        ${keys.map((k) => `<td>${esc(r[k])}</td>`).join("")}
        <td>${r.differs ? badge("Yes", "call") : `<span class="muted">No</span>`}</td>
      </tr>`).join("")}</tbody>`;

    $("#policy-accordions").innerHTML = Object.entries(data.policies)
      .map(([k, pol], i) => `<details class="acc" ${i === 0 ? "open" : ""}>
        <summary>${esc(pol.display_label)} (${pol.rules.length} policy rules + waiting period)</summary>
        <div class="acc-body">
          <p class="muted" style="margin-bottom:0.45rem;">${esc(pol.notes)}</p>
          ${pol.rules.map((r) => `<div class="acc-rule">
            <div><span class="rule-code">${esc(r.id)}</span><code>${esc(r.field)} ${esc(r.operator)} ${esc(JSON.stringify(r.value))}</code></div>
            <div class="audit-detail">${esc(r.reason)}</div>
            <div class="audit-source">Source: ${esc(r.source)}${sourceBadge(r)}</div>
          </div>`).join("")}
          <div class="acc-rule">
            <div><span class="rule-code">POL-WAIT</span><code>waiting_period_days</code></div>
            <div class="audit-detail">Scan must occur on or after policy start date and after waiting period (waived by day-1 rider or acute red flag).</div>
            <div class="audit-source">Source: Illustrative baseline eligibility rule (not tied to a single payer PDF)<span class="badge badge-illustrative">illustrative</span></div>
          </div>
        </div>
      </details>`).join("");
  }

  bindStaticEvents();
  loadMode("us").catch((err) => console.error("Third Umpire init error:", err));
})();
