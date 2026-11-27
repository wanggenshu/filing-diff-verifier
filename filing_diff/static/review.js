let currentReport = null;
let currentReviews = {};
let selectedCheckId = null;
let activeFilter = "all";

const verdictLabel = {
  evidence_supports_change: ["支持变化", "change"],
  evidence_supports_no_change: ["支持无变化", "no_change"],
  insufficient_evidence: ["证据不足", "unknown"],
};

const reviewLabel = {
  pending: "PO 待复核",
  confirmed: "PO 已确认",
  false_positive: "PO 标误报",
  needs_followup: "PO 需补查",
};

async function init() {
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
      activeFilter = btn.dataset.filter;
      renderCheckList();
    });
  });
  if (data.reports.length > 0) {
    await loadReport(data.reports[0].report_id);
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
    if (activeFilter !== "all" && item.system_verdict !== activeFilter) continue;
    const [vText, vClass] = verdictLabel[item.system_verdict] || [item.system_verdict, "unknown"];
    const rev = currentReviews[item.check_id]?.status || "pending";
    const div = document.createElement("div");
    div.className = "check-item" + (item.check_id === selectedCheckId ? " selected" : "");
    div.innerHTML = `
      <div class="check-title">${escapeHtml(item.title)}</div>
      <div class="badges">
        <span class="badge ${vClass}">${vText}</span>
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

function renderEvidenceList(validations, filing) {
  if (!validations || validations.length === 0) {
    return `<div class="quote-meta">无引文证据</div>`;
  }
  return validations
    .map((v) => {
      const ok = !v.error ? "✅ 逐字命中" : `⚠️ ${escapeHtml(v.error)}`;
      return `
        <div class="quote-box">
          <div class="quote-meta">${escapeHtml(filing.filing_id)} · anchor=${escapeHtml(v.ref.anchor_id)} · ${ok}</div>
          <div>${escapeHtml(v.ref.exact_quote)}</div>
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

  pane.innerHTML = `
    <div class="card">
      <h2 style="margin:0 0 8px;font-size:16px;">${escapeHtml(item.title)}</h2>
      <div style="font-size:13px;color:#cbd5e1;margin-bottom:6px;">
        <strong>系统判定：</strong>${escapeHtml(item.system_verdict)} |
        <strong>类型：</strong>${escapeHtml(item.change_type)} |
        <strong>引文校验：</strong>${item.quote_grounding_passed ? "通过" : "未通过"}
      </div>
      <div style="font-size:13px;color:#94a3b8;">
        <strong>说明：</strong>${escapeHtml(item.summary)} — ${escapeHtml(item.rationale)}
      </div>
      ${
        nc
          ? `<div style="margin-top:8px;font-size:12px;color:#cbd5e1;">
               <strong>数值核对 (${escapeHtml(nc.historical_period || "-")})：</strong>
               可比性=${escapeHtml(nc.comparability)} |
               旧期=${escapeHtml(nc.old_value ?? "N/A")} ${escapeHtml(nc.old_unit || "")} |
               新期=${escapeHtml(nc.new_value ?? "N/A")} ${escapeHtml(nc.new_unit || "")} |
               重分类风险=${nc.is_reclassification_risk ? "是" : "否"}
               <div style="color:#94a3b8;margin-top:3px;">${escapeHtml(nc.reason)}</div>
             </div>`
          : ""
      }
    </div>

    <div class="dual-pane">
      <div class="card">
        <h3 style="margin:0 0 6px;font-size:14px;">旧期报告：${escapeHtml(currentReport.old_filing.filing_id)}</h3>
        <div class="quote-meta">Accession: ${escapeHtml(currentReport.old_filing.accession_number)}</div>
        ${renderEvidenceList(item.old_evidence_validations, currentReport.old_filing)}
      </div>
      <div class="card">
        <h3 style="margin:0 0 6px;font-size:14px;">新期报告：${escapeHtml(currentReport.new_filing.filing_id)}</h3>
        <div class="quote-meta">Accession: ${escapeHtml(currentReport.new_filing.accession_number)}</div>
        ${renderEvidenceList(item.new_evidence_validations, currentReport.new_filing)}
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
