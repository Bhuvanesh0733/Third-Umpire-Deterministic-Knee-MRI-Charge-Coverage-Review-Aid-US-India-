/* Third Umpire — Editorial SVG Charts (USD & INR, Zero CDN, Zero Animations) */

window.TUCharts = (() => {
  const NS = "http://www.w3.org/2000/svg";
  const inFmt = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
  const usFmt = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });

  function el(tag, attrs = {}, parent = null) {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
    if (parent) parent.appendChild(n);
    return n;
  }

  function fmtMoney(v, currency = "USD") {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "N/A";
    const num = Math.round(Number(v));
    const sign = num < 0 ? "-" : "";
    return currency === "INR" ? `${sign}₹${inFmt.format(Math.abs(num))}` : `${sign}$${usFmt.format(Math.abs(num))}`;
  }

  function bindTip(node, html) {
    const tip = document.getElementById("chart-tooltip");
    node.style.cursor = "pointer";
    node.addEventListener("mouseenter", () => { tip.innerHTML = html; tip.hidden = false; });
    node.addEventListener("mousemove", (e) => {
      tip.style.left = Math.min(e.clientX + 12, window.innerWidth - 265) + "px";
      tip.style.top = Math.max(e.clientY - 12, 8) + "px";
    });
    node.addEventListener("mouseleave", () => { tip.hidden = true; });
  }

  function niceIntegerTicks(maxVal, targetTicks = 4) {
    const safeMax = Math.max(1, Math.ceil(Number(maxVal) || 0));
    const rawStep = safeMax / targetTicks;
    const mag = Math.pow(10, Math.floor(Math.log10(Math.max(rawStep, 1))));
    const norm = rawStep / mag;
    let mult = 1;
    if (norm <= 1) mult = 1;
    else if (norm <= 2) mult = 2;
    else if (norm <= 5) mult = 5;
    else mult = 10;
    const step = Math.max(1, Math.round(mult * mag));
    const top = Math.max(step, Math.ceil(safeMax / step) * step);
    const ticks = [];
    for (let v = 0; v <= top; v += step) ticks.push(v);
    return { top, ticks };
  }

  function renderPriceChart(container, priceData) {
    container.innerHTML = "";
    const bm = priceData.benchmark;
    const cur = bm.currency;
    const claim = priceData.claim_price !== null ? Number(priceData.claim_price) : null;

    const W = 740, H = 156, padL = 32, padR = 32, bandY = 48, bandH = 38;
    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Price comparison chart" }, container);

    // Case A: Sufficient peer prices (>= min_prices) -> P75 / P90 zones + peer dots
    if (bm.sufficient_data && bm.p_warn !== null && bm.p_flag !== null) {
      const peers = (priceData.peer_rows || []).map((r) => Number(r.amount));
      const maxRef = Math.max(bm.p_flag * 1.22, claim ? claim * 1.12 : 0, peers.length ? Math.max(...peers) * 1.08 : 0, 100);
      const xS = (v) => padL + (Math.max(0, v) / maxRef) * (W - padL - padR);

      const x0 = xS(0), xW = xS(bm.p_warn), xF = xS(bm.p_flag), xMax = xS(maxRef);
      el("rect", { x: x0, y: bandY, width: Math.max(0, xW - x0), height: bandH, fill: "#eef8f1", stroke: "#b9e0c5" }, svg);
      el("rect", { x: xW, y: bandY, width: Math.max(0, xF - xW), height: bandH, fill: "#fef7e6", stroke: "#ebd194" }, svg);
      el("rect", { x: xF, y: bandY, width: Math.max(0, xMax - xF), height: bandH, fill: "#fdf0f0", stroke: "#ecc1c1" }, svg);

      const wp = Math.round(bm.warn_percentile), fp = Math.round(bm.flag_percentile);
      const closeLabels = Math.abs(xF - xW) < 88;
      el("line", { x1: xW, y1: bandY - 4, x2: xW, y2: bandY + bandH + 6, stroke: "#b45309", "stroke-width": 1.5, "stroke-dasharray": "4 3" }, svg);
      el("text", { x: closeLabels ? xW - 4 : xW, y: bandY + bandH + 20, "text-anchor": closeLabels ? "end" : "middle", fill: "#92400e", "font-size": 10.5, "font-family": "Cascadia Mono, Consolas, monospace" }, svg).textContent = `P${wp} ${fmtMoney(bm.p_warn, cur)}`;

      el("line", { x1: xF, y1: bandY - 4, x2: xF, y2: bandY + bandH + 6, stroke: "#991b1b", "stroke-width": 1.5, "stroke-dasharray": "4 3" }, svg);
      el("text", { x: closeLabels ? xF + 4 : xF, y: bandY + bandH + 20, "text-anchor": closeLabels ? "start" : (xF > W - 110 ? "end" : "middle"), fill: "#991b1b", "font-size": 10.5, "font-family": "Cascadia Mono, Consolas, monospace" }, svg).textContent = `P${fp} ${fmtMoney(bm.p_flag, cur)}`;

      const buckets = new Map();
      (priceData.peer_rows || []).forEach((r) => {
        const key = Math.round(Number(r.amount) / Math.max(maxRef * 0.015, 1));
        const idx = buckets.get(key) || 0;
        buckets.set(key, idx + 1);
        const cx = xS(Number(r.amount)) + ((idx % 2 === 0 ? 1 : -1) * Math.floor(idx / 5) * 4);
        const cy = bandY + 8 + (idx % 5) * ((bandH - 16) / 4);
        const dot = el("circle", { cx, cy, r: 3.8, fill: "#27272a", "fill-opacity": 0.78, stroke: "#fff", "stroke-width": 0.9 }, svg);
        bindTip(dot, `<strong>${r.hospital}</strong><br/>${fmtMoney(r.amount, cur)} (${r.status})<br/>Collected: ${r.date_collected}`);
      });

      if (claim !== null) {
        const xC = xS(claim);
        const col = claim < bm.p_warn ? "#166534" : claim <= bm.p_flag ? "#b45309" : "#991b1b";
        el("line", { x1: xC, y1: bandY - 22, x2: xC, y2: bandY + bandH + 8, stroke: col, "stroke-width": 2.6 }, svg);
        el("circle", { cx: xC, cy: bandY + bandH / 2, r: 6.5, fill: col, stroke: "#fff", "stroke-width": 2 }, svg);
        el("text", { x: xC, y: 18, "text-anchor": xC > W - 110 ? "end" : xC < 100 ? "start" : "middle", fill: col, "font-size": 12, "font-weight": 700, "font-family": "Cascadia Mono, Consolas, monospace" }, svg).textContent = `Claim ${fmtMoney(claim, cur)}`;
      }
      el("text", { x: x0, y: H - 10, fill: "#71717a", "font-size": 10 }, svg).textContent = fmtMoney(0, cur);
      el("text", { x: xMax, y: H - 10, "text-anchor": "end", fill: "#71717a", "font-size": 10, "font-family": "Cascadia Mono, Consolas, monospace" }, svg).textContent = fmtMoney(maxRef, cur);
      return;
    }

    // Case B: India < 8 eligible prices -> CGHS reference bar (NO percentile, green <= ref, amber > ref — never red!)
    if (bm.method === "india_cghs_reference" && bm.reference_rate !== null) {
      const ref = Number(bm.reference_rate);
      const maxRef = Math.max(ref * 2.0, claim ? claim * 1.18 : 0, 1000);
      const xS = (v) => padL + (Math.max(0, v) / maxRef) * (W - padL - padR);
      const x0 = xS(0), xR = xS(ref), xMax = xS(maxRef);

      el("rect", { x: x0, y: bandY, width: Math.max(0, xR - x0), height: bandH, fill: "#eef8f1", stroke: "#b9e0c5" }, svg);
      el("rect", { x: xR, y: bandY, width: Math.max(0, xMax - xR), height: bandH, fill: "#fef7e6", stroke: "#ebd194" }, svg);
      el("text", { x: (x0 + xR) / 2, y: bandY + 23, "text-anchor": "middle", fill: "#166534", "font-size": 10.5, "font-weight": 600 }, svg).textContent = "≤ CGHS ref";
      if (xMax - xR > 120) {
        el("text", { x: (xR + xMax) / 2, y: bandY + 23, "text-anchor": "middle", fill: "#92400e", "font-size": 10.5, "font-weight": 600 }, svg).textContent = "Above ref (Umpire's Call)";
      }

      el("line", { x1: xR, y1: bandY - 4, x2: xR, y2: bandY + bandH + 14, stroke: "#1e3a5f", "stroke-width": 1.8 }, svg);
      el("text", { x: xR, y: bandY + bandH + 28, "text-anchor": "middle", fill: "#1e3a5f", "font-size": 10.5, "font-weight": 600, "font-family": "Cascadia Mono, Consolas, monospace" }, svg).textContent = `${bm.reference_label}: ${fmtMoney(ref, cur)}`;

      if (claim !== null) {
        const xC = xS(claim);
        const col = claim <= ref ? "#166534" : "#b45309";
        el("line", { x1: xC, y1: bandY - 22, x2: xC, y2: bandY + bandH + 8, stroke: col, "stroke-width": 2.6 }, svg);
        el("circle", { cx: xC, cy: bandY + bandH / 2, r: 6.5, fill: col, stroke: "#fff", "stroke-width": 2 }, svg);
        el("text", { x: xC, y: 18, "text-anchor": xC > W - 120 ? "end" : xC < 100 ? "start" : "middle", fill: col, "font-size": 12, "font-weight": 700, "font-family": "Cascadia Mono, Consolas, monospace" }, svg).textContent = `Claim ${fmtMoney(claim, cur)}`;
      }
      el("text", { x: x0, y: H - 10, fill: "#71717a", "font-size": 10 }, svg).textContent = "₹0 (No percentile shown while n < 8)";
      el("text", { x: xMax, y: H - 10, "text-anchor": "end", fill: "#71717a", "font-size": 10, "font-family": "Cascadia Mono, Consolas, monospace" }, svg).textContent = fmtMoney(maxRef, cur);
      return;
    }

    // Case C: No price data (separate from Umpire's Call!) vs too few prices (0 < n < min_prices)
    el("rect", { x: padL, y: bandY, width: W - padL - padR, height: bandH, rx: 4, fill: "#f4f3ef", stroke: "#cfcdc4", "stroke-dasharray": "4 3" }, svg);
    el("text", { x: W / 2, y: bandY + 23, "text-anchor": "middle", fill: "#334155", "font-size": 12, "font-weight": 600 }, svg).textContent =
      bm.peer_count === 0
        ? `Price not assessed: no data — no comparable ${cur} prices loaded for this slice.`
        : `Too few eligible ${cur} prices (n=${bm.peer_count} < ${bm.min_prices_required}) — no percentile computed.`;
  }

  function renderBatchCharts(overallEl, schemeEl, batch) {
    overallEl.innerHTML = "";
    schemeEl.innerHTML = "";
    const noDataKey = "Price not assessed: no data";
    const order = (batch.verdict_counts[noDataKey] || 0) > 0
      ? ["Fair", "Umpire's Call", "Flagged", noDataKey]
      : ["Fair", "Umpire's Call", "Flagged"];
    const shortLbl = { Fair: "Fair", "Umpire's Call": "Umpire's Call", Flagged: "Flagged", [noDataKey]: "No data" };
    const colors = { Fair: "#166534", "Umpire's Call": "#b45309", Flagged: "#991b1b", [noDataKey]: "#64748b" };

    {
      const W = 440, H = 220, padL = 52, padR = 20, padT = 22, padB = 38;
      const plotW = W - padL - padR, plotH = H - padT - padB;
      const vals = order.map((k) => batch.verdict_counts[k] || 0);
      const { top: yMax, ticks } = niceIntegerTicks(Math.max(...vals, 1), 4);
      const yS = (v) => padT + plotH - (v / yMax) * plotH;
      const svg = el("svg", { viewBox: `0 0 ${W} ${H}` }, overallEl);
      ticks.forEach((val) => {
        const y = yS(val);
        el("line", { x1: padL, y1: y, x2: W - padR, y2: y, stroke: "#eceae4" }, svg);
        el("text", { x: padL - 7, y: y + 3.5, "text-anchor": "end", fill: "#71717a", "font-size": 10, "font-family": "Cascadia Mono, Consolas, monospace" }, svg).textContent = val.toLocaleString();
      });
      const slot = plotW / order.length, bw = Math.min(68, slot - 24);
      order.forEach((lbl, i) => {
        const v = batch.verdict_counts[lbl] || 0, x = padL + slot * i + (slot - bw) / 2, y = yS(v);
        const r = el("rect", { x, y, width: bw, height: Math.max(0, padT + plotH - y), rx: 3, fill: colors[lbl] }, svg);
        bindTip(r, `<strong>${lbl}</strong><br/>${v.toLocaleString()} simulated claims`);
        el("text", { x: x + bw / 2, y: Math.max(14, y - 6), "text-anchor": "middle", fill: "#18181b", "font-size": 11, "font-weight": 700, "font-family": "Cascadia Mono, Consolas, monospace" }, svg).textContent = v.toLocaleString();
        el("text", { x: x + bw / 2, y: H - 12, "text-anchor": "middle", fill: "#4b4b52", "font-size": 11 }, svg).textContent = shortLbl[lbl];
      });
    }

    {
      const W = 440, H = 220, padL = 52, padR = 20, padT = 28, padB = 38;
      const plotW = W - padL - padR, plotH = H - padT - padB;
      const rows = batch.scheme_verdict_counts || [];
      const totals = rows.map((r) => order.reduce((s, k) => s + (r[k] || 0), 0));
      const { top: yMax, ticks } = niceIntegerTicks(Math.max(...totals, 1), 4);
      const yS = (v) => padT + plotH - (v / yMax) * plotH;
      const svg = el("svg", { viewBox: `0 0 ${W} ${H}` }, schemeEl);
      ticks.forEach((val) => {
        const y = yS(val);
        el("line", { x1: padL, y1: y, x2: W - padR, y2: y, stroke: "#eceae4" }, svg);
        el("text", { x: padL - 7, y: y + 3.5, "text-anchor": "end", fill: "#71717a", "font-size": 10, "font-family": "Cascadia Mono, Consolas, monospace" }, svg).textContent = val.toLocaleString();
      });
      if (rows.length) {
        const slot = plotW / rows.length, bw = Math.min(68, slot - 28);
        rows.forEach((row, i) => {
          const x = padL + slot * i + (slot - bw) / 2;
          let acc = 0;
          order.forEach((k) => {
            const v = row[k] || 0;
            if (!v) return;
            const r = el("rect", { x, y: yS(acc + v), width: bw, height: Math.max(0, yS(acc) - yS(acc + v)), fill: colors[k] }, svg);
            bindTip(r, `<strong>${row.scheme} · ${k}</strong><br/>${v.toLocaleString()} claims`);
            acc += v;
          });
          const short = row.scheme.replace(" (Tamil Nadu)", "").replace(" (IRDAI)", "");
          el("text", { x: x + bw / 2, y: H - 12, "text-anchor": "middle", fill: "#4b4b52", "font-size": 11 }, svg).textContent = short;
        });
      }
      const legStep = order.length > 3 ? 92 : 108;
      order.forEach((k, i) => {
        el("rect", { x: padL + i * legStep, y: 5, width: 9, height: 9, rx: 2, fill: colors[k] }, svg);
        el("text", { x: padL + i * legStep + 14, y: 13, fill: "#4b4b52", "font-size": 10.5 }, svg).textContent = shortLbl[k];
      });
    }
  }

  return { renderPriceChart, renderBatchCharts, fmtMoney };
})();
