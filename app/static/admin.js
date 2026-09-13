const AUTH_KEY = "mindbridge.auth";

const state = {
  profile: null,
  modelName: "mock",
  dashboard: {
    reports: [],
    cases: [],
    excel: [],
    alerts: [],
    traces: [],
    toolJobs: [],
    toolAudits: []
  },
  selectedTraceId: null
};

const els = {
  serviceState: document.querySelector("#serviceState"),
  modelState: document.querySelector("#modelState"),
  activeAccount: document.querySelector("#activeAccount"),
  switchAccount: document.querySelector("#switchAccount"),
  refreshAdmin: document.querySelector("#refreshAdmin"),
  metricReports: document.querySelector("#metricReports"),
  metricHigh: document.querySelector("#metricHigh"),
  metricCases: document.querySelector("#metricCases"),
  metricExcel: document.querySelector("#metricExcel"),
  metricAlerts: document.querySelector("#metricAlerts"),
  metricHighMeta: document.querySelector("#metricHighMeta"),
  metricCasesMeta: document.querySelector("#metricCasesMeta"),
  metricExcelMeta: document.querySelector("#metricExcelMeta"),
  metricAlertsMeta: document.querySelector("#metricAlertsMeta"),
  lastUpdated: document.querySelector("#lastUpdated"),
  trendTotal: document.querySelector("#trendTotal"),
  activityTrend: document.querySelector("#activityTrend"),
  riskDistribution: document.querySelector("#riskDistribution"),
  emotionDistribution: document.querySelector("#emotionDistribution"),
  intentDistribution: document.querySelector("#intentDistribution"),
  toolDistribution: document.querySelector("#toolDistribution"),
  casesCount: document.querySelector("#casesCount"),
  reportsCount: document.querySelector("#reportsCount"),
  excelCount: document.querySelector("#excelCount"),
  alertCount: document.querySelector("#alertCount"),
  cases: document.querySelector("#cases"),
  caseStatusFilter: document.querySelector("#caseStatusFilter"),
  caseDateFilter: document.querySelector("#caseDateFilter"),
  reports: document.querySelector("#reports"),
  excelRecords: document.querySelector("#excelRecords"),
  alertRecords: document.querySelector("#alertRecords"),
  traceRiskFilter: document.querySelector("#traceRiskFilter"),
  traceCount: document.querySelector("#traceCount"),
  traceList: document.querySelector("#traceList"),
  traceDetail: document.querySelector("#traceDetail"),
  traceDetailTitle: document.querySelector("#traceDetailTitle"),
  traceDetailState: document.querySelector("#traceDetailState"),
  conversationState: document.querySelector("#conversationState"),
  conversationDetail: document.querySelector("#conversationDetail"),
  knowledgeState: document.querySelector("#knowledgeState"),
  knowledgeUploadForm: document.querySelector("#knowledgeUploadForm"),
  knowledgeFile: document.querySelector("#knowledgeFile"),
  knowledgeUploadState: document.querySelector("#knowledgeUploadState"),
  rebuildVector: document.querySelector("#rebuildVector"),
  backupVector: document.querySelector("#backupVector")
};

function readAuth() {
  try {
    return JSON.parse(sessionStorage.getItem(AUTH_KEY) || "null");
  } catch {
    return null;
  }
}

function clearAuth() {
  sessionStorage.removeItem(AUTH_KEY);
}

function authHeader() {
  const auth = readAuth();
  if (!auth?.token) {
    window.location.replace("/");
    return "";
  }
  return `Basic ${auth.token}`;
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}), Authorization: authHeader() };
  const response = await fetch(path, { ...options, headers });
  if (!response.ok) {
    const text = await response.text();
    throw new Error(text || `${response.status} ${response.statusText}`);
  }
  return response;
}

function setPill(el, text, tone = "ok") {
  el.textContent = text;
  el.className = `pill ${tone}`;
}

function isAdmin(profile) {
  return profile.roles?.some((role) => role.authority === "ROLE_ADMIN");
}

function displayModel(model) {
  return (model || "").includes("mindbridge-qwen2.5-7b-ft") ? "微调 Qwen2.5-7B" : model;
}

function displayTime(value) {
  return value ? new Date(value).toLocaleString() : "";
}

function formatShortDate(value) {
  return new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric" }).format(value);
}

function percentage(value, total) {
  return total ? Math.round((value / total) * 100) : 0;
}

function statusLabel(status) {
  const labels = {
    SUCCESS: "成功",
    FAILED: "失败",
    OPEN: "待跟进",
    ALERT_SENT: "已预警",
    ACKNOWLEDGED: "已确认",
    RESOLVED: "已完成"
  };
  return labels[(status || "").toUpperCase()] || status || "未知";
}

async function updateCase(caseId, action) {
  const label = action === "acknowledge" ? "确认接手这个案子" : "将这个案子标记为已完成";
  if (!window.confirm(`${label}？`)) return;
  try {
    const actor = state.profile?.username || "admin";
    await api(`/api/admin/cases/${caseId}/${action}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ actor, note: "" })
    });
    await loadDashboard();
  } catch (error) {
    window.alert(`操作失败：${error.message}`);
  }
}

function roleLabel(role) {
  const value = (role || "").toUpperCase();
  if (value === "USER") return "学生";
  if (value === "ASSISTANT") return "MindBridge";
  if (value === "SYSTEM") return "系统";
  return role || "未知角色";
}

async function checkHealth() {
  try {
    const response = await fetch("/actuator/health");
    const body = await response.json();
    setPill(els.serviceState, body.status === "UP" ? "服务正常" : "服务异常", body.status === "UP" ? "ok" : "danger");
  } catch {
    setPill(els.serviceState, "后端未连接", "warn");
  }
}

async function loadProfile() {
  try {
    const response = await api("/api/profile");
    const profile = await response.json();
    if (!isAdmin(profile)) {
      window.location.replace("/student.html");
      return null;
    }
    state.profile = profile;
    els.activeAccount.textContent = profile.displayName || profile.username;
    return profile;
  } catch {
    clearAuth();
    window.location.replace("/");
    return null;
  }
}

async function loadAgentStatus() {
  const response = await api("/api/agent/status");
  const status = await response.json();
  state.modelName = status.model || "mock";
  if (status.realModelEnabled) {
    setPill(els.modelState, `${status.provider} / ${displayModel(state.modelName)}`, "ok");
  } else {
    setPill(els.modelState, "mock 演示", "warn");
  }
}

async function loadAdminDashboard() {
  els.refreshAdmin.disabled = true;
  els.refreshAdmin.textContent = "刷新中";
  try {
    const [reportsRes, casesRes, excelRes, alertsRes, tracesRes, toolJobsRes, toolAuditsRes] = await Promise.all([
      api("/api/admin/reports"),
      api("/api/admin/cases"),
      api("/api/admin/excel-records"),
      api("/api/admin/alerts"),
      api("/api/admin/agent-traces"),
      api("/api/admin/tool-jobs"),
      api("/api/admin/tool-audits")
    ]);
    const reports = await reportsRes.json();
    const cases = await casesRes.json();
    const excel = await excelRes.json();
    const alerts = await alertsRes.json();
    const traces = await tracesRes.json();
    const toolJobs = await toolJobsRes.json();
    const toolAudits = await toolAuditsRes.json();
    state.dashboard = { reports, cases, excel, alerts, traces, toolJobs, toolAudits };

    const highRisk = reports.filter((item) => item.riskLevel === "HIGH").length;
    const openCases = cases.filter((item) => item.status === "OPEN").length;
    const excelSuccess = excel.filter((item) => item.status === "SUCCESS").length;
    const alertSuccess = alerts.filter((item) => item.status === "SUCCESS").length;

    els.metricReports.textContent = reports.length;
    els.metricHigh.textContent = highRisk;
    els.metricCases.textContent = cases.length;
    els.metricExcel.textContent = excel.length;
    els.metricAlerts.textContent = alerts.length;
    els.metricHighMeta.textContent = `占比 ${percentage(highRisk, reports.length)}%`;
    els.metricCasesMeta.textContent = `待跟进 ${openCases}`;
    els.metricExcelMeta.textContent = `成功 ${excelSuccess}`;
    els.metricAlertsMeta.textContent = `发送成功 ${alertSuccess}`;
    els.lastUpdated.textContent = `更新于 ${new Date().toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}`;
    els.casesCount.textContent = `${cases.length} 个个案`;
    els.reportsCount.textContent = `${reports.length} 条报告`;
    els.excelCount.textContent = `${excel.length} 条`;
    els.alertCount.textContent = `${alerts.length} 条`;

    renderTrend(reports);
    renderAnalytics(reports, excel, alerts);
    renderCases(filteredCases());
    renderReports(reports);
    renderToolRecords(els.excelRecords, excel, "excel");
    renderToolRecords(els.alertRecords, alerts, "alert");
    renderTraceList();
    renderTraceDetail();
  } catch (error) {
    els.lastUpdated.textContent = `刷新失败：${error.message}`;
  } finally {
    els.refreshAdmin.disabled = false;
    els.refreshAdmin.textContent = "刷新数据";
  }
}

function filteredCases() {
  const status = els.caseStatusFilter?.value || "ALL";
  const days = Number(els.caseDateFilter?.value || "0");
  const threshold = days ? Date.now() - days * 24 * 60 * 60 * 1000 : 0;
  return state.dashboard.cases.filter((item) => {
    const matchesStatus = status === "ALL" || item.status === status;
    const timestamp = item.updatedAt ? new Date(item.updatedAt).getTime() : 0;
    return matchesStatus && (!threshold || timestamp >= threshold);
  });
}

async function loadKnowledgeStatus() {
  try {
    const response = await api("/api/admin/knowledge/status");
    const status = await response.json();
    const vector = status.vectorAvailable ? `向量 ${status.vectorChunks ?? 0}` : "向量不可用";
    els.knowledgeState.textContent = `DB ${status.databaseChunks} 片段 · ${vector}`;
  } catch (error) {
    els.knowledgeState.textContent = `读取失败：${error.message}`;
  }
}

function localDateKey(value) {
  const date = new Date(value);
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function renderTrend(reports) {
  const days = [];
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  for (let offset = 6; offset >= 0; offset -= 1) {
    const date = new Date(today);
    date.setDate(today.getDate() - offset);
    days.push({
      date,
      key: localDateKey(date),
      count: 0
    });
  }
  const dayMap = new Map(days.map((item) => [item.key, item]));
  for (const report of reports) {
    const day = dayMap.get(localDateKey(report.createdAt));
    if (day) day.count += 1;
  }
  const max = Math.max(1, ...days.map((item) => item.count));
  const total = days.reduce((sum, item) => sum + item.count, 0);
  els.trendTotal.textContent = `共 ${total} 条`;
  els.activityTrend.innerHTML = "";

  for (const item of days) {
    const column = document.createElement("div");
    column.className = "trend-column";
    column.title = `${formatShortDate(item.date)}：${item.count} 条报告`;

    const value = document.createElement("strong");
    value.textContent = item.count;
    const track = document.createElement("div");
    track.className = "trend-track";
    const bar = document.createElement("span");
    bar.style.height = `${item.count ? Math.max(12, (item.count / max) * 100) : 4}%`;
    track.append(bar);
    const label = document.createElement("small");
    label.textContent = formatShortDate(item.date);

    column.append(value, track, label);
    els.activityTrend.append(column);
  }
}

function countBy(items, key) {
  return items.reduce((result, item) => {
    const value = String(item[key] || "UNKNOWN").toUpperCase();
    result[value] = (result[value] || 0) + 1;
    return result;
  }, {});
}

function renderDistribution(container, definitions, counts) {
  container.innerHTML = "";
  const total = definitions.reduce((sum, item) => sum + (counts[item.key] || 0), 0);
  for (const item of definitions) {
    const count = counts[item.key] || 0;
    const row = document.createElement("div");
    row.className = "distribution-row";

    const label = document.createElement("span");
    label.textContent = item.label;
    const track = document.createElement("div");
    track.className = "distribution-track";
    const fill = document.createElement("span");
    fill.className = `distribution-fill tone-${item.tone}`;
    fill.style.width = `${percentage(count, total)}%`;
    track.append(fill);
    const value = document.createElement("strong");
    value.textContent = count;

    row.append(label, track, value);
    container.append(row);
  }
}

function renderAnalytics(reports, excel, alerts) {
  renderDistribution(els.riskDistribution, [
    { key: "LOW", label: "低风险", tone: "teal" },
    { key: "MEDIUM", label: "中风险", tone: "amber" },
    { key: "HIGH", label: "高风险", tone: "red" }
  ], countBy(reports, "riskLevel"));

  renderDistribution(els.emotionDistribution, [
    { key: "NORMAL", label: "平稳", tone: "teal" },
    { key: "ANXIETY", label: "焦虑", tone: "amber" },
    { key: "DEPRESSED", label: "低落", tone: "orange" },
    { key: "HIGH_RISK", label: "高风险", tone: "red" }
  ], countBy(reports, "emotion"));

  renderDistribution(els.intentDistribution, [
    { key: "CHAT", label: "日常交流", tone: "blue" },
    { key: "CONSULT", label: "心理咨询", tone: "amber" },
    { key: "RISK", label: "风险干预", tone: "red" }
  ], countBy(reports, "intent"));

  const toolCounts = {
    EXCEL_SUCCESS: excel.filter((item) => item.status === "SUCCESS").length,
    EXCEL_FAILED: excel.filter((item) => item.status === "FAILED").length,
    ALERT_SUCCESS: alerts.filter((item) => item.status === "SUCCESS").length,
    ALERT_FAILED: alerts.filter((item) => item.status === "FAILED").length
  };
  renderDistribution(els.toolDistribution, [
    { key: "EXCEL_SUCCESS", label: "台账成功", tone: "teal" },
    { key: "EXCEL_FAILED", label: "台账失败", tone: "red" },
    { key: "ALERT_SUCCESS", label: "预警成功", tone: "blue" },
    { key: "ALERT_FAILED", label: "预警失败", tone: "red" }
  ], toolCounts);
}

function renderToolRecords(container, records, kind) {
  container.innerHTML = "";
  if (!records.length) {
    const empty = document.createElement("div");
    empty.className = "delivery-empty";
    empty.textContent = kind === "excel" ? "暂无 Excel 写入记录" : "暂无预警发送记录";
    container.append(empty);
    return;
  }
  for (const item of records.slice(0, 4)) {
    const card = document.createElement("article");
    card.className = "delivery-record";

    const head = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = `报告 #${item.reportId}`;
    const badge = document.createElement("span");
    badge.className = `status-badge status-${String(item.status || "").toLowerCase()}`;
    badge.textContent = statusLabel(item.status);
    head.append(title, badge);

    const meta = document.createElement("small");
    meta.textContent = kind === "excel"
      ? `${displayTime(item.createdAt)}${item.filePath ? ` · ${item.filePath}` : ""}`
      : `${item.channel || "通知"} · ${item.recipient || "未配置接收人"} · ${displayTime(item.createdAt)}`;
    const message = document.createElement("p");
    message.textContent = item.message || "无附加信息";
    card.append(head, meta, message);
    container.append(card);
  }
}

function filteredTraces() {
  const risk = els.traceRiskFilter.value;
  return state.dashboard.traces.filter((item) => risk === "ALL" || item.riskLevel === risk);
}

function renderTraceList() {
  const traces = filteredTraces();
  els.traceCount.textContent = `${traces.length} 次`;
  els.traceList.replaceChildren();
  if (!traces.length) {
    const empty = document.createElement("div");
    empty.className = "empty small";
    empty.innerHTML = "<strong>暂无运行记录</strong><p>完成一轮学生对话后，Agent trace 会出现在这里。</p>";
    els.traceList.append(empty);
    return;
  }

  for (const trace of traces) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = `trace-card${trace.id === state.selectedTraceId ? " active" : ""}`;
    card.addEventListener("click", () => selectTrace(trace.id));

    const head = document.createElement("div");
    head.className = "trace-card-head";
    const title = document.createElement("strong");
    title.textContent = `运行 #${trace.id}`;
    const risk = document.createElement("span");
    risk.className = `risk-badge risk-${String(trace.riskLevel || "low").toLowerCase()}`;
    risk.textContent = trace.riskLevel || "LOW";
    head.append(title, risk);

    const meta = document.createElement("small");
    meta.textContent = `${trace.username || "未知学生"} · ${trace.intent || "CHAT"} · ${displayTime(trace.createdAt)}`;
    const evidence = document.createElement("p");
    evidence.textContent = `${Array.isArray(trace.retrievedKnowledge) ? trace.retrievedKnowledge.length : 0} 条知识证据${trace.reportId ? ` · 报告 #${trace.reportId}` : ""}`;
    card.append(head, meta, evidence);
    els.traceList.append(card);
  }
}

function selectTrace(traceId) {
  state.selectedTraceId = traceId;
  renderTraceList();
  renderTraceDetail();
}

function selectTraceByReportId(reportId) {
  const trace = state.dashboard.traces.find((item) => String(item.reportId) === String(reportId));
  if (!trace) {
    els.traceDetailState.textContent = "该报告暂无运行记录";
    return;
  }
  selectTrace(trace.id);
  document.querySelector("#observatoryTitle")?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function appendTraceText(container, label, value) {
  const row = document.createElement("div");
  row.className = "trace-field";
  const title = document.createElement("span");
  title.textContent = label;
  const content = document.createElement("p");
  content.textContent = value || "无";
  row.append(title, content);
  container.append(row);
}

function appendTraceJson(container, value) {
  const code = document.createElement("pre");
  code.className = "trace-json";
  code.textContent = JSON.stringify(value ?? {}, null, 2);
  container.append(code);
}

function traceStepLabel(item) {
  if (item.kind === "agent_event") return `${item.actor || "Agent"} · ${item.type || "事件"}`;
  if (item.kind === "agent_task") return `${item.createdBy || "CoordinatorAgent"} · 任务 ${item.title || item.id || ""}`;
  if (item.kind === "agent_artifact") return `${item.owner || "Agent"} · Artifact ${item.artifactKind || ""}`;
  return item.agent ? `${item.agent} · ${item.action || "步骤"}` : "运行步骤";
}

function traceStepDetail(item) {
  if (item.kind === "agent_event") return item.message || item.metadata;
  if (item.kind === "agent_task") return { status: item.status, priority: item.priority, claimedBy: item.claimedBy };
  if (item.kind === "agent_artifact") return item.payload;
  return item.observation;
}

function renderTraceDetail() {
  const trace = state.dashboard.traces.find((item) => item.id === state.selectedTraceId);
  if (!trace) {
    els.traceDetailTitle.textContent = "运行详情";
    els.traceDetailState.textContent = "选择一条运行记录";
    els.traceDetail.replaceChildren();
    const empty = document.createElement("div");
    empty.className = "empty small";
    const title = document.createElement("strong");
    title.textContent = "未选择运行";
    const text = document.createElement("p");
    text.textContent = "选择左侧记录查看 Agent 协作、知识证据和工具结果。";
    empty.append(title, text);
    els.traceDetail.append(empty);
    return;
  }

  els.traceDetailTitle.textContent = `运行 #${trace.id}`;
  els.traceDetailState.textContent = `${trace.intent || "CHAT"} · ${trace.riskLevel || "LOW"} · ${displayTime(trace.createdAt)}`;
  els.traceDetail.replaceChildren();

  const overview = document.createElement("section");
  overview.className = "trace-overview";
  appendTraceText(overview, "学生输入（脱敏）", trace.sanitizedInput);
  appendTraceText(overview, "记忆摘要", trace.memoryBrief);
  if (trace.reportId) appendTraceText(overview, "关联报告", `报告 #${trace.reportId}`);
  els.traceDetail.append(overview);

  const timeline = document.createElement("section");
  timeline.className = "trace-section";
  const timelineTitle = document.createElement("h4");
  timelineTitle.textContent = "Agent 时间线";
  timeline.append(timelineTitle);
  const steps = Array.isArray(trace.agentSteps) ? trace.agentSteps : [];
  if (!steps.length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent = "暂无步骤记录";
    timeline.append(empty);
  }
  for (const item of steps) {
    const event = document.createElement("details");
    event.className = "trace-event";
    const summary = document.createElement("summary");
    summary.textContent = traceStepLabel(item);
    const detail = document.createElement("div");
    detail.className = "trace-event-detail";
    const value = traceStepDetail(item);
    if (typeof value === "string") detail.textContent = value;
    else appendTraceJson(detail, value);
    event.append(summary, detail);
    timeline.append(event);
  }
  els.traceDetail.append(timeline);

  const knowledge = document.createElement("section");
  knowledge.className = "trace-section";
  const knowledgeTitle = document.createElement("h4");
  knowledgeTitle.textContent = "知识证据";
  knowledge.append(knowledgeTitle);
  const sources = Array.isArray(trace.retrievedKnowledge) ? trace.retrievedKnowledge : [];
  if (!sources.length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent = "本轮未检索到知识片段";
    knowledge.append(empty);
  }
  for (const source of sources) {
    const card = document.createElement("article");
    card.className = "trace-source";
    const name = document.createElement("strong");
    name.textContent = source.source || "未命名资料";
    const excerpt = document.createElement("p");
    excerpt.textContent = source.content || "暂无片段";
    card.append(name, excerpt);
    knowledge.append(card);
  }
  els.traceDetail.append(knowledge);

  const jobs = document.createElement("section");
  jobs.className = "trace-section";
  const jobsTitle = document.createElement("h4");
  jobsTitle.textContent = "工具任务与审计";
  jobs.append(jobsTitle);
  const toolJobs = state.dashboard.toolJobs.filter((item) => String(item.reportId) === String(trace.reportId));
  const audits = state.dashboard.toolAudits.filter((item) => String(item.reportId) === String(trace.reportId));
  if (!toolJobs.length && !audits.length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent = "本轮没有关联工具任务";
    jobs.append(empty);
  }
  for (const job of toolJobs) {
    appendTraceText(jobs, `${job.kind || "工具"} · ${statusLabel(job.status)}`, `任务 #${job.id} · 尝试 ${job.attempts}/${job.maxAttempts}${job.lastError ? ` · ${job.lastError}` : ""}`);
  }
  for (const audit of audits) {
    appendTraceText(jobs, `${audit.toolName || "工具审计"} · ${audit.allowed ? "允许" : "拦截"}`, audit.reason || audit.status);
  }
  els.traceDetail.append(jobs);
}

function renderCases(cases) {
  els.cases.innerHTML = "";
  if (!cases.length) {
    els.cases.innerHTML = `<div class="empty small"><strong>暂无个案</strong><p>中高风险报告会自动创建风险个案。</p></div>`;
    return;
  }
  for (const item of cases) {
    const card = document.createElement("article");
    card.className = `case-card risk-${item.riskLevel.toLowerCase()}`;

    const head = document.createElement("div");
    head.className = "case-head";
    const titleLine = document.createElement("div");
    titleLine.className = "record-title-line";
    const title = document.createElement("strong");
    title.textContent = `个案 #${item.id}`;
    const badge = document.createElement("span");
    badge.className = `status-badge case-status-${String(item.status || "").toLowerCase()}`;
    badge.textContent = statusLabel(item.status);
    titleLine.append(title, badge);
    const time = document.createElement("span");
    time.textContent = displayTime(item.updatedAt);
    head.append(titleLine, time);

    const meta = document.createElement("small");
    meta.textContent = `报告 #${item.reportId} · ${item.riskLevel} · 负责人：${item.owner || "未分配"}`;
    const summary = document.createElement("p");
    summary.textContent = item.summary || "";
    const handoff = document.createElement("pre");
    handoff.textContent = item.handoffSummary || "";

    const action = document.createElement("button");
    action.type = "button";
    action.className = "trace-link";
    action.textContent = "查看运行";
    action.addEventListener("click", () => selectTraceByReportId(item.reportId));

    const actions = document.createElement("div");
    actions.className = "record-actions";
    actions.append(action);
    if (["OPEN", "ALERT_SENT"].includes(item.status)) {
      const acknowledge = document.createElement("button");
      acknowledge.type = "button";
      acknowledge.className = "ghost";
      acknowledge.textContent = "确认接手";
      acknowledge.addEventListener("click", () => updateCase(item.id, "acknowledge"));
      actions.append(acknowledge);
    }
    if (item.status === "ACKNOWLEDGED") {
      const resolve = document.createElement("button");
      resolve.type = "button";
      resolve.className = "primary";
      resolve.textContent = "标记完成";
      resolve.addEventListener("click", () => updateCase(item.id, "resolve"));
      actions.append(resolve);
    }

    card.append(head, meta, summary, handoff, actions);
    els.cases.append(card);
  }
}

function renderReports(reports) {
  els.reports.innerHTML = "";
  if (!reports.length) {
    els.reports.innerHTML = `<div class="empty small"><strong>暂无报告</strong><p>学生咨询或风险场景会在这里沉淀记录。</p></div>`;
    return;
  }
  for (const item of reports) {
    const card = document.createElement("article");
    card.className = `report risk-${item.riskLevel.toLowerCase()}`;
    card.dataset.sessionId = item.sessionId;

    const head = document.createElement("div");
    head.className = "report-head";
    const titleLine = document.createElement("div");
    titleLine.className = "record-title-line";
    const title = document.createElement("strong");
    title.textContent = item.displayName || item.username || "未知学生";
    const badge = document.createElement("span");
    badge.className = `risk-badge risk-${String(item.riskLevel || "low").toLowerCase()}`;
    badge.textContent = item.riskLevel || "LOW";
    titleLine.append(title, badge);
    const time = document.createElement("span");
    time.textContent = displayTime(item.createdAt);
    head.append(titleLine, time);

    const summary = document.createElement("p");
    summary.textContent = item.summary;
    const content = document.createElement("small");
    content.textContent = `${item.emotion || "NORMAL"} / ${item.intent || "CHAT"} · ${item.content}`;
    const actions = document.createElement("div");
    actions.className = "record-actions";
    const conversationAction = document.createElement("button");
    conversationAction.type = "button";
    conversationAction.className = "report-action";
    conversationAction.textContent = "查看会话档案";
    conversationAction.addEventListener("click", () => loadConversation(item.sessionId));
    const traceAction = document.createElement("button");
    traceAction.type = "button";
    traceAction.className = "report-action trace-link";
    traceAction.textContent = "查看运行";
    traceAction.addEventListener("click", () => selectTraceByReportId(item.id));
    actions.append(conversationAction, traceAction);

    card.append(head, summary, content, actions);
    els.reports.append(card);
  }
}

async function loadConversation(sessionId) {
  if (!sessionId) {
    els.conversationState.textContent = "该报告缺少会话 ID";
    return;
  }
  els.conversationState.textContent = "正在读取...";
  els.conversationDetail.innerHTML = `<div class="empty small"><strong>加载中</strong><p>正在读取历史消息。</p></div>`;
  for (const card of els.reports.querySelectorAll(".report")) {
    card.classList.toggle("active", card.dataset.sessionId === sessionId);
  }
  try {
    const response = await api(`/api/admin/conversations/${encodeURIComponent(sessionId)}`);
    const conversation = await response.json();
    renderConversation(conversation);
  } catch (error) {
    els.conversationState.textContent = "读取失败";
    els.conversationDetail.innerHTML = "";
    const empty = document.createElement("div");
    empty.className = "empty small";
    const title = document.createElement("strong");
    title.textContent = "无法查看档案";
    const detail = document.createElement("p");
    detail.textContent = error.message;
    empty.append(title, detail);
    els.conversationDetail.append(empty);
  }
}

function renderConversation(conversation) {
  const messages = conversation.messages || [];
  els.conversationState.textContent = `${conversation.title || conversation.sessionId} · ${messages.length} 条消息`;
  els.conversationDetail.innerHTML = "";
  if (!messages.length) {
    els.conversationDetail.innerHTML = `<div class="empty small"><strong>暂无消息</strong><p>这个会话还没有写入消息记录。</p></div>`;
    return;
  }
  for (const message of messages) {
    const role = (message.role || "").toLowerCase();
    const row = document.createElement("article");
    row.className = `conversation-message ${role}`;

    const meta = document.createElement("div");
    meta.className = "conversation-meta";
    const label = document.createElement("strong");
    label.textContent = roleLabel(message.role);
    const time = document.createElement("span");
    time.textContent = displayTime(message.createdAt);
    meta.append(label, time);

    const bubble = document.createElement("div");
    bubble.className = "conversation-bubble";
    bubble.textContent = message.content || "";

    row.append(meta, bubble);
    els.conversationDetail.append(row);
  }
}

async function uploadKnowledgeFile(event) {
  event.preventDefault();
  const file = els.knowledgeFile.files?.[0];
  if (!file) {
    els.knowledgeUploadState.textContent = "请先选择文件";
    return;
  }
  const data = new FormData();
  data.append("file", file);
  els.knowledgeUploadState.textContent = "正在切分入库...";
  try {
    const response = await api("/api/admin/knowledge/file", { method: "POST", body: data });
    const result = await response.json();
    els.knowledgeUploadState.textContent = `${result.source} 已入库 ${result.chunks} 个片段`;
    els.knowledgeFile.value = "";
    loadKnowledgeStatus();
  } catch (error) {
    els.knowledgeUploadState.textContent = `上传失败：${error.message}`;
  }
}

async function runKnowledgeAction(kind) {
  const isBackup = kind === "backup";
  const button = isBackup ? els.backupVector : els.rebuildVector;
  const endpoint = isBackup ? "/api/admin/knowledge/backup" : "/api/admin/knowledge/rebuild-vector";
  const original = button.textContent;
  button.disabled = true;
  els.knowledgeUploadState.textContent = isBackup ? "正在备份向量索引..." : "正在重建向量索引...";
  try {
    const response = await api(endpoint, { method: "POST" });
    const result = await response.json();
    els.knowledgeUploadState.textContent = isBackup
      ? `备份完成：${result.snapshot}`
      : `重建完成：${result.indexedChunks} 个片段`;
    loadKnowledgeStatus();
  } catch (error) {
    els.knowledgeUploadState.textContent = `操作失败：${error.message}`;
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

function logout() {
  clearAuth();
  window.location.assign("/");
}

els.switchAccount.addEventListener("click", logout);
els.refreshAdmin.addEventListener("click", () => {
  loadAdminDashboard();
  loadKnowledgeStatus();
});
els.traceRiskFilter.addEventListener("change", () => {
  const visible = filteredTraces().some((item) => item.id === state.selectedTraceId);
  if (!visible) state.selectedTraceId = null;
  renderTraceList();
  renderTraceDetail();
});
els.caseStatusFilter.addEventListener("change", () => {
  const visible = filteredCases();
  els.casesCount.textContent = `${visible.length} / ${state.dashboard.cases.length} 个个案`;
  renderCases(visible);
});
els.caseDateFilter.addEventListener("change", () => {
  const visible = filteredCases();
  els.casesCount.textContent = `${visible.length} / ${state.dashboard.cases.length} 个个案`;
  renderCases(visible);
});
els.knowledgeUploadForm.addEventListener("submit", uploadKnowledgeFile);
els.rebuildVector.addEventListener("click", () => runKnowledgeAction("rebuild"));
els.backupVector.addEventListener("click", () => runKnowledgeAction("backup"));

checkHealth();
loadProfile().then((profile) => {
  if (!profile) return;
  loadAgentStatus();
  loadAdminDashboard();
  loadKnowledgeStatus();
});
