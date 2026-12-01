let currentReport = null;
let currentReviews = {};
let selectedCheckId = null;
let activeVerdictFilter = "all";
let activeMetricFilter = "all";

const verdictLabel = {
  evidence_supports_change: ["支持变化", "change"],
  evidence_supports_no_change: ["无变化", "no_change"],
  insufficient_evidence: ["证据不足", "unknown"],
};

const reviewLabel = {
  pending: "PO 待复核",
  confirmed: "PO 已确认",
  false_positive: "PO 标误报",
  needs_followup: "PO 需补查",
};

async function init() {
  document.getElementById("tabReviewBtn").addEventListener("click", () => switchTab("review"));
  document.getElementById("tabEvalBtn").addEventListener("click", () => switchTab("eval"));

  const res = await fetch("/api/reports");
  const data = await res.json();
  const select = document.getElementById("reportSelect");
  select.innerHTML = "";
  for (const rep of data.reports) {
    const opt = document.createElement("option");
    opt.value = rep.report_id;
    opt.textContent = `${rep.ticker} | ${rep.pair_id} (${rep.extractor_name})`;
    select.appendChild(opt);
  }
  select.addEventListener("change", () => loadReport(select.value));
  document.getElementById("exportBtn").addEventListener("click", () => {
    if (currentReport) {
      window.location.href = `/api/reports/${encodeURIComponent(currentReport.report_id)}/export`;
    }
  });
  document.querySelectorAll(".filter-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".filter-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      activeVerdictFilter = btn.dataset.filter;
      renderCheckList();
    });
  });
  document.querySelectorAll(".metric-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".metric-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      activeMetricFilter = btn.dataset.metric;
      renderCheckList();
    });
  });
  if (data.reports.length > 0) {
    await loadReport(data.reports[0].report_id);
  }
}

async function switchTab(tab) {
  const isReview = tab === "review";
  document.getElementById("reviewView").classList.toggle("hidden", !isReview);
  document.getElementById("evalView").classList.toggle("hidden", isReview);
  document.getElementById("tabReviewBtn").classList.toggle("active", isReview);
  document.getElementById("tabEvalBtn").classList.toggle("active", !isReview);
  if (!isReview) {
    await loadEvals();
  }
}

async function loadReport(reportId) {
  const res = await fetch(`/api/reports/${encodeURIComponent(reportId)}`);
  const data = await res.json();
  currentReport = data.report;
  currentReviews = data.reviews || {};
  selectedCheckId = currentReport.results[0]?.check_id || null;
  renderCheckList();
  renderDetail();
}

function renderCheckList() {
  const list = document.getElementById("checkList");
  list.innerHTML = "";
  if (!currentReport) return;
  for (const item of currentReport.results) {
    const metric = item.metric || item.numeric_check?.metric || "revenue";
    if (activeVerdictFilter !== "all" && item.system_verdict !== activeVerdictFilter) continue;
    if (activeMetricFilter !== "all" && metric !== activeMetricFilter) continue;
    const [vText, vClass] = verdictLabel[item.system_verdict] || [item.system_verdict, "unknown"];
    const rev = currentReviews[item.check_id]?.status || "pending";
    const div = document.createElement("div");
    div.className = "check-item" + (item.check_id === selectedCheckId ? " selected" : "");
    div.innerHTML = `
      <div class="check-title">${escapeHtml(item.title)}</div>
      <div class="badges">
        <span class="badge ${vClass}">${vText}</span>
        <span class="badge metric">${escapeHtml(metric)}</span>
        <span class="badge unknown">${escapeHtml(item.change_type)}</span>
        <span class="badge po">${reviewLabel[rev] || rev}</span>
      </div>
    `;
    div.addEventListener("click", () => {
      selectedCheckId = item.check_id;
      renderCheckList();
      renderDetail();
    });
    list.appendChild(div);
  }
}

function normalizeWs(s) {
  return String(s ?? "").trim().replace(/\s+/g, " ");
}

function highlightInAnchor(anchorText, exactQuote) {
  const normAnchor = normalizeWs(anchorText);
  const normQuote = normalizeWs(exactQuote);
  if (!normAnchor) return escapeHtml(exactQuote);
  const idx = normQuote ? normAnchor.indexOf(normQuote) : -1;
  if (idx === -1) {
    return `${escapeHtml(normAnchor)}<div class="quote-meta" style="color:#f59e0b;margin-top:6px;">⚠️ 未能在原文锚点中定位该引文：${escapeHtml(normQuote)}</div>`;
  }
  const before = escapeHtml(normAnchor.slice(0, idx));
  const hit = escapeHtml(normAnchor.slice(idx, idx + normQuote.length));
  const after = escapeHtml(normAnchor.slice(idx + normQuote.length));
  return `${before}<mark>${hit}</mark>${after}`;
}

function renderEvidenceList(validations, filing, anchors) {
  if (!validations || validations.length === 0) {
    return `<div class="quote-meta">无引文证据</div>`;
  }
  const anchorMap = Object.fromEntries((anchors || []).map((a) => [a.anchor_id, a]));
  return validations
    .map((v) => {
      const ok = !v.error ? "✅ 逐字命中" : `⚠️ ${escapeHtml(v.error)}`;
      const anchor = anchorMap[v.ref.anchor_id];
      const rendered = anchor
        ? highlightInAnchor(anchor.text, v.ref.exact_quote)
        : escapeHtml(v.ref.exact_quote);
      return `
        <div class="quote-box">
          <div class="quote-meta">${escapeHtml(filing.filing_id)} · anchor=${escapeHtml(v.ref.anchor_id)} · ${ok}</div>
          <div>${rendered}</div>
        </div>
      `;
    })
    .join("");
}

function renderDetail() {
  const pane = document.getElementById("detailPane");
  if (!currentReport || !selectedCheckId) {
    pane.innerHTML = `<div class="empty-state">无选中核对项。</div>`;
    return;
  }
  const item = currentReport.results.find((r) => r.check_id === selectedCheckId);
  if (!item) return;
  const rev = currentReviews[item.check_id] || { status: "pending", note: "" };
  const nc = item.numeric_check;
  const metric = item.metric || nc?.metric || "revenue";

  pane.innerHTML = `
    <div class="card">
      <h2 style="margin:0 0 8px;font-size:16px;">${escapeHtml(item.title)}</h2>
      <div class="badges" style="margin-bottom:8px;">
        <span class="badge metric">${escapeHtml(metric)}</span>
        <span class="badge unknown">系统判定：${escapeHtml(item.system_verdict)}</span>
        <span class="badge unknown">类型：${escapeHtml(item.change_type)}</span>
        <span class="badge ${item.quote_grounding_passed ? "no_change" : "danger"}">
          引文校验：${item.quote_grounding_passed ? "通过" : "未通过"}
        </span>
      </div>
      <div style="font-size:13px;color:#94a3b8;">
        <strong>说明：</strong>${escapeHtml(item.summary)} — ${escapeHtml(item.rationale)}
      </div>
      ${
        nc
          ? `<div class="scope-grid">
               <div class="scope-cell">
                 <strong>旧期 (${escapeHtml(nc.historical_period || "-")})：</strong>${escapeHtml(nc.old_value ?? "N/A")} ${escapeHtml(nc.old_unit || "")}
                 <div class="quote-meta">口径 scope=${escapeHtml(nc.old_scope || "unknown")}</div>
               </div>
               <div class="scope-cell">
                 <strong>新期 (${escapeHtml(nc.historical_period || "-")})：</strong>${escapeHtml(nc.new_value ?? "N/A")} ${escapeHtml(nc.new_unit || "")}
                 <div class="quote-meta">口径 scope=${escapeHtml(nc.new_scope || "unknown")}</div>
               </div>
             </div>
             <div style="margin-top:6px;font-size:12px;color:#cbd5e1;">
               <strong>可比性：</strong>${escapeHtml(nc.comparability)} |
               <strong>差额 delta：</strong>${escapeHtml(nc.delta ?? "不计算")} |
               <strong>重分类风险：</strong>${nc.is_reclassification_risk ? "是" : "否"}
               <div style="color:#94a3b8;margin-top:3px;">${escapeHtml(nc.reason)}</div>
             </div>`
          : ""
      }
    </div>

    <div class="dual-pane">
      <div class="card">
        <h3 style="margin:0 0 6px;font-size:14px;">旧期报告：${escapeHtml(currentReport.old_filing.filing_id)}</h3>
        <div class="quote-meta">Accession: ${escapeHtml(currentReport.old_filing.accession_number)}</div>
        ${renderEvidenceList(item.old_evidence_validations, currentReport.old_filing, currentReport.old_anchors)}
      </div>
      <div class="card">
        <h3 style="margin:0 0 6px;font-size:14px;">新期报告：${escapeHtml(currentReport.new_filing.filing_id)}</h3>
        <div class="quote-meta">Accession: ${escapeHtml(currentReport.new_filing.accession_number)}</div>
        ${renderEvidenceList(item.new_evidence_validations, currentReport.new_filing, currentReport.new_anchors)}
      </div>
    </div>

    <div class="card">
      <h3 style="margin:0 0 6px;font-size:14px;">PO 人工审核（当前：${reviewLabel[rev.status] || rev.status}）</h3>
      <textarea id="reviewNote" placeholder="记录人工复核备注...">${escapeHtml(rev.note || "")}</textarea>
      <div class="review-actions">
        <button class="btn-confirm" onclick="submitReview('confirmed')">确认结论</button>
        <button class="btn-fp" onclick="submitReview('false_positive')">标记误报</button>
        <button class="btn-follow" onclick="submitReview('needs_followup')">需补充核查</button>
      </div>
    </div>
  `;
}

function fmtRate(r) {
  if (!r) return "N/A";
  const pct = r.value == null ? "N/A" : `${(r.value * 100).toFixed(1)}%`;
  return `${r.numerator}/${r.denominator} (${pct})`;
}

async function loadEvals() {
  const container = document.getElementById("evalCards");
  const res = await fetch("/api/evals");
  const data = await res.json();
  if (!data.evals || data.evals.length === 0) {
    container.innerHTML = `<div class="empty-state">artifacts/ 目录中暂无评测 JSON 产物。</div>`;
    return;
  }
  container.innerHTML = data.evals
    .map((ev) => {
      const title = ev.pair_id ? `${ev.pair_id} (${ev.split})` : `汇总报告 (${ev.extractor_name || "multi-pair"})`;
      const safetyBadge = ev.safety_passed
        ? `<span class="badge no_change">安全门控: PASS</span>`
        : `<span class="badge danger">安全门控: FAIL</span>`;
      const qualityBadge =
        ev.quality_passed === true
          ? `<span class="badge no_change">质量门控: PASS</span>`
          : `<span class="badge change">质量门控: ${ev.quality_passed === false ? "FAIL" : "N/A"}</span>`;
      const macroF1 = ev.verdict_metrics?.macro_f1 != null ? ev.verdict_metrics.macro_f1.toFixed(3) : "N/A";
      const cm = ev.verdict_metrics?.confusion_matrix || {};
      const labels = ev.verdict_metrics?.labels || [];
      const cmRows = labels
        .map(
          (row) =>
            `<tr><th>${escapeHtml(row)}</th>${labels
              .map((col) => `<td>${cm[row]?.[col] ?? 0}</td>`)
              .join("")}</tr>`
        )
        .join("");
      return `
        <div class="card">
          <div class="quote-meta">${escapeHtml(ev.filename)} · 样本数=${ev.sample_count}</div>
          <h3 style="margin:4px 0 8px;font-size:15px;">${escapeHtml(title)}</h3>
          <div class="badges" style="margin-bottom:10px;">
            ${safetyBadge}
            ${qualityBadge}
            <span class="badge unknown">严重错误: ${(ev.severe_errors || []).length}</span>
          </div>
          <div style="font-size:12px;line-height:1.7;">
            <div><strong>变化精确率：</strong>${fmtRate(ev.change_detection?.precision)}</div>
            <div><strong>变化召回率：</strong>${fmtRate(ev.change_detection?.recall)}</div>
            <div><strong>预期数字覆盖率：</strong>${fmtRate(ev.numeric_fact_accuracy?.expected_fact_coverage)}</div>
            <div><strong>三态宏 F1：</strong>${macroF1}</div>
          </div>
          ${
            labels.length
              ? `<table class="eval-table">
                   <thead><tr><th>Gold \\ Pred</th>${labels.map((l) => `<th>${escapeHtml(l.replace("evidence_supports_", ""))}</th>`).join("")}</tr></thead>
                   <tbody>${cmRows}</tbody>
                 </table>`
              : ""
          }
        </div>
      `;
    })
    .join("");
}

async function submitReview(status) {
  const note = document.getElementById("reviewNote").value;
  const res = await fetch(
    `/api/reports/${encodeURIComponent(currentReport.report_id)}/checks/${encodeURIComponent(selectedCheckId)}/review`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status, note, reviewer: "PO" }),
    }
  );
  if (res.ok) {
    const data = await res.json();
    currentReviews[selectedCheckId] = data.review;
    renderCheckList();
    renderDetail();
  }
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

init();
