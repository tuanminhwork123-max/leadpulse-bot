(() => {
  const state = {
    allLeads: [],
    filteredLeads: [],
    alerts: [],
    stats: null,
    profile: null,
    activePriority: "ALL",
    searchQuery: "",
    selectedLeadId: null,
  };

  const els = {
    btnRunScan: document.getElementById("btnRunScan"),
    btnExportCsv: document.getElementById("btnExportCsv"),
    btnSendTestAlert: document.getElementById("btnSendTestAlert"),
    btnSaveProfile: document.getElementById("btnSaveProfile"),
    pipelineStatusText: document.getElementById("pipelineStatusText"),
    kpiTotalLeads: document.getElementById("kpiTotalLeads"),
    kpiHighLeads: document.getElementById("kpiHighLeads"),
    kpiHighMeta: document.getElementById("kpiHighMeta"),
    kpiPriorityBar: document.getElementById("kpiPriorityBar"),
    kpiDuplicates: document.getElementById("kpiDuplicates"),
    kpiAlertsReady: document.getElementById("kpiAlertsReady"),
    countAll: document.getElementById("countAll"),
    countHigh: document.getElementById("countHigh"),
    countMedium: document.getElementById("countMedium"),
    countLow: document.getElementById("countLow"),
    searchInput: document.getElementById("searchInput"),
    leadsTableBody: document.getElementById("leadsTableBody"),
    tgModeBadge: document.getElementById("tgModeBadge"),
    tgScoreChip: document.getElementById("tgScoreChip"),
    tgCardBody: document.getElementById("tgCardBody"),
    tgInlineLink: document.getElementById("tgInlineLink"),
    profileForm: document.getElementById("profileForm"),
    targetKeywordsInput: document.getElementById("targetKeywordsInput"),
    negativeKeywordsInput: document.getElementById("negativeKeywordsInput"),
    minAlertScoreInput: document.getElementById("minAlertScoreInput"),
    thresholdDisplay: document.getElementById("thresholdDisplay"),
    toastBanner: document.getElementById("toastBanner"),
  };

  const tabButtons = Array.from(document.querySelectorAll(".tab-btn"));

  const GAUGE_RADIUS = 16;
  const GAUGE_CIRCUMFERENCE = +(2 * Math.PI * GAUGE_RADIUS).toFixed(2);

  const SKILL_LABEL_MAP = {
    ai: "AI",
    api: "API",
    aws: "AWS",
    b2b: "B2B",
    crm: "CRM",
    csv: "CSV",
    erp: "ERP",
    etl: "ETL",
    fastapi: "FastAPI",
    gcp: "GCP",
    graphql: "GraphQL",
    hubspot: "HubSpot",
    javascript: "JavaScript",
    llm: "LLM",
    n8n: "n8n",
    "node.js": "Node.js",
    nodejs: "Node.js",
    ocr: "OCR",
    pdf: "PDF",
    rag: "RAG",
    saas: "SaaS",
    sql: "SQL",
    typescript: "TypeScript",
    ui: "UI",
    ux: "UX",
    wordpress: "WordPress",
  };

  let toastTimer = null;
  function showToast(msg, isError = false) {
    if (!els.toastBanner) return;
    els.toastBanner.textContent = msg;
    els.toastBanner.classList.toggle("is-error", Boolean(isError));
    els.toastBanner.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      if (els.toastBanner) {
        els.toastBanner.classList.add("hidden");
      }
    }, 4500);
  }

  function escapeHtml(text) {
    return String(text ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function sanitizeUrl(url) {
    const raw = String(url || "").trim();
    if (/^https?:\/\//i.test(raw)) {
      return raw;
    }
    return "#";
  }

  function formatSkillName(tag) {
    const cleaned = String(tag || "").trim();
    if (!cleaned) return "";
    const lower = cleaned.toLowerCase();
    if (SKILL_LABEL_MAP[lower]) {
      return SKILL_LABEL_MAP[lower];
    }
    return cleaned
      .split(/[\s_-]+/)
      .filter(Boolean)
      .map((word) => {
        const wl = word.toLowerCase();
        if (SKILL_LABEL_MAP[wl]) return SKILL_LABEL_MAP[wl];
        return wl.charAt(0).toUpperCase() + wl.slice(1);
      })
      .join(" ");
  }

  async function parseJsonSafe(res) {
    return res.json().catch(() => ({}));
  }

  function setButtonBusy(btn, busy, busyLabel) {
    if (!btn) return;
    const labelEl = btn.querySelector(".btn-label");
    if (busy) {
      if (labelEl && !btn.dataset.originalLabel) {
        btn.dataset.originalLabel = labelEl.textContent;
      }
      if (labelEl && busyLabel) {
        labelEl.textContent = busyLabel;
      }
      btn.disabled = true;
      btn.setAttribute("aria-busy", "true");
    } else {
      if (labelEl && btn.dataset.originalLabel) {
        labelEl.textContent = btn.dataset.originalLabel;
      }
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
    }
  }

  function updateSliderTrack() {
    const input = els.minAlertScoreInput;
    if (!input) return;
    const min = Number(input.min) || 45;
    const max = Number(input.max) || 95;
    const val = Number(input.value) || 75;
    const pct = Math.max(0, Math.min(100, ((val - min) / (max - min)) * 100));
    input.style.setProperty("--range-pct", `${pct.toFixed(1)}%`);
  }

  function getPriorityClass(priority) {
    if (priority === "HIGH" || priority === "MEDIUM" || priority === "LOW") {
      return priority;
    }
    return "LOW";
  }

  function renderScoreGaugeSvg(score, priorityClass) {
    const clamped = Math.max(0, Math.min(100, Number(score) || 0));
    const offset = +(GAUGE_CIRCUMFERENCE * (1 - clamped / 100)).toFixed(2);
    return `
      <div class="score-gauge" aria-label="Match score ${clamped} out of 100">
        <svg viewBox="0 0 40 40" aria-hidden="true">
          <circle class="gauge-track" cx="20" cy="20" r="${GAUGE_RADIUS}"></circle>
          <circle
            class="gauge-progress gauge-${priorityClass}"
            cx="20"
            cy="20"
            r="${GAUGE_RADIUS}"
            stroke-dasharray="${GAUGE_CIRCUMFERENCE}"
            stroke-dashoffset="${offset}"
          ></circle>
        </svg>
        <span class="score-gauge-value mono">${clamped}</span>
      </div>
    `;
  }

  function renderPriorityDistribution(s) {
    if (!els.kpiPriorityBar) return;
    const total = Math.max(0, Number(s.total_leads) || 0);
    const high = Math.max(0, Number(s.high_priority_count) || 0);
    const medium = Math.max(0, Number(s.medium_priority_count) || 0);
    const low = Math.max(0, Number(s.low_priority_count) || 0);

    const highPct = total > 0 ? (high / total) * 100 : 0;
    const medPct = total > 0 ? (medium / total) * 100 : 0;
    const lowPct = total > 0 ? (low / total) * 100 : 0;

    const segHigh = els.kpiPriorityBar.querySelector(".dist-high");
    const segMed = els.kpiPriorityBar.querySelector(".dist-medium");
    const segLow = els.kpiPriorityBar.querySelector(".dist-low");

    if (segHigh) segHigh.style.width = `${highPct.toFixed(1)}%`;
    if (segMed) segMed.style.width = `${medPct.toFixed(1)}%`;
    if (segLow) segLow.style.width = `${lowPct.toFixed(1)}%`;

    const summary = `Match breakdown: ${high} top (${Math.round(highPct)}%), ${medium} medium (${Math.round(medPct)}%), ${low} low (${Math.round(lowPct)}%)`;
    els.kpiPriorityBar.setAttribute("aria-label", summary);
    els.kpiPriorityBar.setAttribute("title", summary);
  }

  function renderStats() {
    const s = state.stats || {
      total_leads: 0,
      high_priority_count: 0,
      medium_priority_count: 0,
      low_priority_count: 0,
      duplicates_filtered: 0,
      alerts_count: 0,
      total_scans: 0,
    };
    const threshold = state.profile ? state.profile.min_alert_score : 75;

    if (els.kpiTotalLeads) els.kpiTotalLeads.textContent = s.total_leads;
    if (els.kpiHighLeads) els.kpiHighLeads.textContent = s.high_priority_count;
    if (els.kpiHighMeta) els.kpiHighMeta.textContent = `Score ${threshold} or higher`;
    renderPriorityDistribution(s);

    if (els.kpiDuplicates) els.kpiDuplicates.textContent = s.duplicates_filtered;
    if (els.kpiAlertsReady) els.kpiAlertsReady.textContent = s.alerts_count;

    if (els.countAll) els.countAll.textContent = s.total_leads;
    if (els.countHigh) els.countHigh.textContent = s.high_priority_count;
    if (els.countMedium) els.countMedium.textContent = s.medium_priority_count;
    if (els.countLow) els.countLow.textContent = s.low_priority_count;
  }

  function renderTelegramCard() {
    const lead =
      state.allLeads.find((item) => item.id === state.selectedLeadId) ||
      state.filteredLeads[0] ||
      state.allLeads[0];

    if (!lead) {
      if (els.tgScoreChip) {
        els.tgScoreChip.textContent = "Match --";
        els.tgScoreChip.classList.remove("is-medium", "is-low");
      }
      if (els.tgCardBody) {
        els.tgCardBody.innerHTML =
          '<p class="tg-empty-copy">No leads yet. Click Scan Now to check job boards.</p>';
      }
      if (els.tgModeBadge) {
        els.tgModeBadge.textContent = "Preview";
        els.tgModeBadge.classList.remove("sent");
      }
      if (els.tgInlineLink) {
        els.tgInlineLink.setAttribute("href", "#");
        els.tgInlineLink.setAttribute("aria-disabled", "true");
      }
      return;
    }

    state.selectedLeadId = lead.id;
    const matchingAlert = state.alerts.find((a) => a.lead_id === lead.id);

    if (els.tgScoreChip) {
      els.tgScoreChip.textContent = `Match ${lead.score}/100`;
      els.tgScoreChip.classList.toggle("is-medium", lead.priority === "MEDIUM");
      els.tgScoreChip.classList.toggle("is-low", lead.priority === "LOW");
    }

    if (els.tgCardBody) {
      const budgetLabel = lead.budget_hint ? lead.budget_hint : "Budget not listed";
      const budgetClass = lead.budget_hint ? "tg-meta-pill tg-meta-budget" : "tg-meta-pill";
      const pitchText = lead.pitch_angle || "Review the full job post to tailor your proposal.";

      els.tgCardBody.innerHTML = `
        <h3 class="tg-lead-title">${escapeHtml(lead.title)}</h3>
        <div class="tg-meta-row">
          <span class="tg-meta-pill">${escapeHtml(lead.source)}</span>
          <span class="${budgetClass}">${escapeHtml(budgetLabel)}</span>
        </div>
        <div class="tg-pitch-block">
          <div class="tg-pitch-label">Suggested Pitch</div>
          <p class="tg-pitch-text">${escapeHtml(pitchText)}</p>
        </div>
      `;
    }

    if (els.tgInlineLink) {
      const safeHref = sanitizeUrl(lead.url);
      els.tgInlineLink.setAttribute("href", safeHref);
      els.tgInlineLink.setAttribute("aria-disabled", safeHref === "#" ? "true" : "false");
    }

    if (els.tgModeBadge) {
      const isSent = Boolean(matchingAlert && matchingAlert.mode === "live" && matchingAlert.status === "sent");
      els.tgModeBadge.textContent = isSent ? "Sent" : "Preview";
      els.tgModeBadge.classList.toggle("sent", isSent);
    }
  }

  function applyFiltersAndRenderTable(restoreFocusLeadId = null) {
    if (!els.leadsTableBody) return;

    const q = state.searchQuery.trim().toLowerCase();
    state.filteredLeads = state.allLeads.filter((lead) => {
      if (state.activePriority !== "ALL" && lead.priority !== state.activePriority) {
        return false;
      }
      if (!q) return true;
      const hay = `${lead.title} ${lead.summary} ${lead.source} ${(lead.matched_tags || []).join(" ")}`.toLowerCase();
      return hay.includes(q);
    });

    if (!state.filteredLeads.length) {
      els.leadsTableBody.innerHTML =
        '<tr><td colspan="4" class="empty-state">No leads match your current filter.</td></tr>';
      return;
    }

    const extIconSvg =
      '<svg class="lead-ext-icon" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>';

    const rowsHtml = state.filteredLeads
      .map((lead) => {
        const isSelected = lead.id === state.selectedLeadId;
        const priorityCls = getPriorityClass(lead.priority);
        const safeHref = escapeHtml(sanitizeUrl(lead.url));

        const tags = Array.isArray(lead.matched_tags) ? lead.matched_tags : [];
        let tagsHtml = '<span class="tag-chip empty">—</span>';
        if (tags.length > 0) {
          const visibleChips = tags
            .slice(0, 3)
            .map((tag) => `<span class="tag-chip">${escapeHtml(formatSkillName(tag))}</span>`)
            .join("");
          const extraCount = tags.length - 3;
          const extraChip =
            extraCount > 0 ? `<span class="tag-chip tag-more mono">+${extraCount}</span>` : "";
          tagsHtml = visibleChips + extraChip;
        }

        const budgetHtml = lead.budget_hint
          ? `<span class="budget-chip">${escapeHtml(lead.budget_hint)}</span>`
          : '<span class="budget-chip muted">Not listed</span>';

        return `
          <tr
            class="lead-row ${isSelected ? "selected" : ""}"
            data-lead-id="${escapeHtml(lead.id)}"
            tabindex="0"
            aria-selected="${isSelected ? "true" : "false"}"
          >
            <td>
              ${renderScoreGaugeSvg(lead.score, priorityCls)}
            </td>
            <td>
              <div class="job-cell">
                <a class="lead-title-link" href="${safeHref}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(lead.title)}">
                  <span class="lead-title-text">${escapeHtml(lead.title)}</span>
                  ${extIconSvg}
                </a>
                <div class="lead-source">${escapeHtml(lead.source)}</div>
              </div>
            </td>
            <td>
              ${budgetHtml}
            </td>
            <td>
              <div class="tags-wrap">${tagsHtml}</div>
            </td>
          </tr>
        `;
      })
      .join("");

    els.leadsTableBody.innerHTML = rowsHtml;

    if (restoreFocusLeadId) {
      const targetRow = els.leadsTableBody.querySelector(
        `tr.lead-row[data-lead-id="${CSS.escape(restoreFocusLeadId)}"]`
      );
      if (targetRow) {
        targetRow.focus({ preventScroll: true });
      }
    }
  }

  function renderProfileForm() {
    if (!state.profile) return;
    if (els.targetKeywordsInput) {
      els.targetKeywordsInput.value = (state.profile.target_keywords || []).join(", ");
    }
    if (els.negativeKeywordsInput) {
      els.negativeKeywordsInput.value = (state.profile.negative_keywords || []).join(", ");
    }
    if (els.minAlertScoreInput) {
      els.minAlertScoreInput.value = state.profile.min_alert_score;
    }
    if (els.thresholdDisplay) {
      els.thresholdDisplay.textContent = state.profile.min_alert_score;
    }
    updateSliderTrack();
  }

  async function refreshAll() {
    try {
      const [leadsRes, profileRes, alertsRes] = await Promise.all([
        fetch("/api/leads"),
        fetch("/api/profile"),
        fetch("/api/alerts?limit=30"),
      ]);

      const [leadsData, profileData, alertsData] = await Promise.all([
        parseJsonSafe(leadsRes),
        parseJsonSafe(profileRes),
        parseJsonSafe(alertsRes),
      ]);

      if (!leadsRes.ok || !profileRes.ok || !alertsRes.ok) {
        throw new Error("Could not load leads from the server.");
      }

      state.allLeads = leadsData.leads || [];
      state.stats = leadsData.stats || null;
      state.profile = profileData;
      state.alerts = alertsData.alerts || [];

      if (!state.selectedLeadId && state.allLeads.length > 0) {
        state.selectedLeadId = state.allLeads[0].id;
      }

      renderStats();
      renderProfileForm();
      applyFiltersAndRenderTable();
      renderTelegramCard();

      if (els.pipelineStatusText && state.stats && state.stats.last_scan_at) {
        const parsed = new Date(state.stats.last_scan_at);
        if (!Number.isNaN(parsed.getTime())) {
          const localTime = parsed.toLocaleTimeString([], {
            hour: "2-digit",
            minute: "2-digit",
          });
          els.pipelineStatusText.textContent = `Updated ${localTime}`;
        } else {
          const hhmm = String(state.stats.last_scan_at).slice(11, 16);
          els.pipelineStatusText.textContent = hhmm ? `Updated ${hhmm} UTC` : "Ready";
        }
      }
    } catch (err) {
      showToast(err.message || "Unable to refresh leads.", true);
    }
  }

  async function runScan() {
    setButtonBusy(els.btnRunScan, true, "Scanning...");
    if (els.pipelineStatusText) els.pipelineStatusText.textContent = "Scanning...";
    try {
      const res = await fetch("/api/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ include_fixtures: true, custom_rss_urls: [], use_llm: false }),
      });
      const result = await parseJsonSafe(res);
      if (!res.ok) {
        throw new Error(result.detail || `Scan failed (HTTP ${res.status})`);
      }
      await refreshAll();
      showToast(
        `Scan finished: ${result.new_count} new lead${result.new_count === 1 ? "" : "s"}, ${result.duplicate_count} duplicates skipped.`
      );
    } catch (err) {
      if (els.pipelineStatusText) els.pipelineStatusText.textContent = "Scan failed";
      showToast(err.message || "Scan failed. Please try again.", true);
    } finally {
      setButtonBusy(els.btnRunScan, false);
    }
  }

  async function sendTestAlert() {
    setButtonBusy(els.btnSendTestAlert, true, "Sending...");
    try {
      const res = await fetch("/api/notify/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ lead_id: state.selectedLeadId }),
      });
      const data = await parseJsonSafe(res);
      if (!res.ok) {
        throw new Error(data.detail || `Could not send alert (HTTP ${res.status})`);
      }
      await refreshAll();
      const dispatch = data.dispatch || {};
      const channelLabel = dispatch.channel === "webhook" ? "webhook" : "Telegram";
      if (dispatch.mode === "live") {
        if (dispatch.status === "sent") {
          showToast(`Test alert sent to ${channelLabel}.`);
        } else {
          showToast(
            `Live ${channelLabel} delivery failed (${dispatch.status || "unknown error"}).`,
            true
          );
        }
      } else {
        showToast(
          "Test alert preview ready (connect Telegram or webhook credentials to send live)."
        );
      }
    } catch (err) {
      showToast(err.message || "Could not send test alert.", true);
    } finally {
      setButtonBusy(els.btnSendTestAlert, false);
    }
  }

  async function saveProfile(event) {
    event.preventDefault();
    setButtonBusy(els.btnSaveProfile, true, "Saving...");

    const parseCsvList = (val) =>
      String(val || "")
        .split(",")
        .map((s) => s.trim().toLowerCase())
        .filter(Boolean);

    const payload = {
      target_keywords: parseCsvList(els.targetKeywordsInput ? els.targetKeywordsInput.value : ""),
      negative_keywords: parseCsvList(els.negativeKeywordsInput ? els.negativeKeywordsInput.value : ""),
      min_alert_score: Number(els.minAlertScoreInput ? els.minAlertScoreInput.value : 75),
    };

    try {
      const res = await fetch("/api/profile", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await parseJsonSafe(res);
      if (!res.ok) {
        throw new Error(data.detail || `Could not save filters (HTTP ${res.status})`);
      }
      await refreshAll();
      showToast(`Filters saved. Updated ${data.rescored_count} leads.`);
    } catch (err) {
      showToast(err.message || "Could not save filters.", true);
    } finally {
      setButtonBusy(els.btnSaveProfile, false);
    }
  }

  function exportCsv() {
    const params = new URLSearchParams();
    if (state.activePriority !== "ALL") {
      params.set("priority", state.activePriority);
    }
    if (state.searchQuery.trim()) {
      params.set("q", state.searchQuery.trim());
    }
    const qs = params.toString();
    window.location.href = qs ? `/api/export/csv?${qs}` : "/api/export/csv";
  }

  function selectPriorityTab(btn) {
    tabButtons.forEach((b) => {
      const isActive = b === btn;
      b.classList.toggle("active", isActive);
      b.setAttribute("aria-selected", isActive ? "true" : "false");
    });
    state.activePriority = btn.dataset.priority || "ALL";
    applyFiltersAndRenderTable();
  }

  function selectLeadRow(leadId, restoreFocus = false) {
    if (!leadId) return;
    state.selectedLeadId = leadId;
    applyFiltersAndRenderTable(restoreFocus ? leadId : null);
    renderTelegramCard();
  }

  // Event wiring
  if (els.btnRunScan) els.btnRunScan.addEventListener("click", runScan);
  if (els.btnExportCsv) els.btnExportCsv.addEventListener("click", exportCsv);
  if (els.btnSendTestAlert) els.btnSendTestAlert.addEventListener("click", sendTestAlert);
  if (els.profileForm) els.profileForm.addEventListener("submit", saveProfile);

  if (els.minAlertScoreInput) {
    els.minAlertScoreInput.addEventListener("input", () => {
      if (els.thresholdDisplay) {
        els.thresholdDisplay.textContent = els.minAlertScoreInput.value;
      }
      updateSliderTrack();
    });
  }

  tabButtons.forEach((btn, idx) => {
    btn.addEventListener("click", () => selectPriorityTab(btn));
    btn.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        e.preventDefault();
        const dir = e.key === "ArrowRight" ? 1 : -1;
        const nextBtn = tabButtons[(idx + dir + tabButtons.length) % tabButtons.length];
        nextBtn.focus();
        selectPriorityTab(nextBtn);
      }
    });
  });

  if (els.searchInput) {
    els.searchInput.addEventListener("input", (e) => {
      state.searchQuery = e.target.value || "";
      applyFiltersAndRenderTable();
    });
  }

  if (els.leadsTableBody) {
    els.leadsTableBody.addEventListener("click", (e) => {
      if (e.target.closest("a.lead-title-link")) return;
      const row = e.target.closest("tr.lead-row");
      if (!row) return;
      selectLeadRow(row.dataset.leadId, false);
    });

    els.leadsTableBody.addEventListener("keydown", (e) => {
      if (e.target.closest("a.lead-title-link")) return;
      const row = e.target.closest("tr.lead-row");
      if (!row) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        selectLeadRow(row.dataset.leadId, true);
      }
    });
  }

  // Boot
  updateSliderTrack();
  refreshAll();
})();
