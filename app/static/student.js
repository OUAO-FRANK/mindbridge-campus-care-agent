const state = {
  sessionId: null,
  turn: null,
  request: null
};

const els = {
  serviceState: document.querySelector("#serviceState"),
  modelState: document.querySelector("#modelState"),
  activeAccount: document.querySelector("#activeAccount"),
  switchAccount: document.querySelector("#switchAccount"),
  messages: document.querySelector("#messages"),
  chatForm: document.querySelector("#chatForm"),
  messageInput: document.querySelector("#messageInput"),
  sendButton: document.querySelector("#sendButton"),
  newSession: document.querySelector("#newSession"),
  sessionBadge: document.querySelector("#sessionBadge"),
  studentGreeting: document.querySelector("#studentGreeting"),
  charCount: document.querySelector("#charCount")
};

function studentDisplayName(profile) {
  return profile.displayName === "Demo Student" ? "Student" : (profile.displayName || profile.username || "Student");
}

function greetingForNow() {
  const hour = new Date().getHours();
  if (hour < 6) return "夜深了";
  if (hour < 11) return "早上好";
  if (hour < 14) return "中午好";
  if (hour < 18) return "下午好";
  return "晚上好";
}

function updateCharCount() {
  els.charCount.textContent = `${els.messageInput.value.length} / ${els.messageInput.maxLength}`;
}

async function loadProfile() {
  try {
    const response = await api("/api/profile");
    const profile = await response.json();
    if (isAdmin(profile)) {
      window.location.replace("/admin.html");
      return null;
    }
    const displayName = studentDisplayName(profile);
    els.activeAccount.textContent = displayName;
    els.studentGreeting.textContent = `${greetingForNow()}，${displayName}`;
    return profile;
  } catch {
    clearAuth();
    window.location.replace("/");
    return null;
  }
}

function clearWelcome() {
  const empty = els.messages.querySelector(".empty");
  if (empty) empty.remove();
}

function addMessage(role, content) {
  clearWelcome();
  const row = document.createElement("article");
  row.className = `message ${role}`;
  const roleLabel = document.createElement("div");
  roleLabel.className = "message-role";
  roleLabel.textContent = role === "user" ? "我" : "MindBridge";
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.textContent = content;
  row.append(roleLabel, bubble);

  let runSummary = null;
  if (role === "assistant") {
    runSummary = document.createElement("details");
    runSummary.className = "run-summary";
    runSummary.hidden = true;

    const summary = document.createElement("summary");
    summary.className = "run-summary-title";
    summary.textContent = "本次处理";

    const steps = document.createElement("ol");
    steps.className = "run-summary-steps";

    const evidence = document.createElement("section");
    evidence.className = "knowledge-evidence";

    runSummary.append(summary, steps, evidence);
    row.append(runSummary);
  }

  els.messages.append(row);
  els.messages.scrollTop = els.messages.scrollHeight;
  return { row, bubble, runSummary };
}

function renderRunSummary(message, summary, knowledge) {
  if (!message?.runSummary || !summary?.steps?.length) return;
  const steps = message.runSummary.querySelector(".run-summary-steps");
  const evidence = message.runSummary.querySelector(".knowledge-evidence");
  const title = message.runSummary.querySelector(".run-summary-title");
  const safeKnowledge = Array.isArray(knowledge) ? knowledge : [];

  title.textContent = `本次处理 · ${summary.steps.length} 个步骤 · ${safeKnowledge.length} 条参考资料`;
  steps.replaceChildren();
  for (const step of summary.steps) {
    const item = document.createElement("li");
    item.textContent = step;
    steps.append(item);
  }

  evidence.replaceChildren();
  if (!safeKnowledge.length) {
    const empty = document.createElement("p");
    empty.className = "knowledge-empty";
    empty.textContent = "本次未匹配到相关校园资料";
    evidence.append(empty);
  } else {
    const label = document.createElement("p");
    label.className = "knowledge-label";
    label.textContent = "参考资料";
    evidence.append(label);
    for (const item of safeKnowledge) {
      const source = document.createElement("details");
      source.className = "knowledge-source";
      const sourceTitle = document.createElement("summary");
      sourceTitle.textContent = item.source || "校园知识资料";
      const excerpt = document.createElement("p");
      excerpt.textContent = item.excerpt || "暂无命中片段";
      source.append(sourceTitle, excerpt);
      evidence.append(source);
    }
  }

  message.runSummary.hidden = false;
}

async function readSse(body, onEvent) {
  if (!body) throw new Error("服务未返回回复");
  const reader = body.getReader();
  const decoder = new TextDecoder();
  const data = [];
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      let start = 0;
      for (const separator of buffer.matchAll(/\r\n|\r|\n/g)) {
        const end = separator.index + separator[0].length;
        // A CRLF pair can span two reads.
        if (!done && separator[0] === "\r" && end === buffer.length) break;
        const line = buffer.slice(start, separator.index);
        start = end;
        if (line.startsWith("data:")) {
          data.push(line.slice(5).replace(/^ /, ""));
        } else if (!line && data.length) {
          const payload = data.join("\n");
          data.length = 0;
          if (payload && onEvent(JSON.parse(payload))) return;
        }
      }
      buffer = buffer.slice(start);
      if (done) throw new Error("回复连接已中断");
    }
  } finally {
    reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

function sendMessage(event) {
  event.preventDefault();
  if (state.request) return;
  const message = els.messageInput.value.trim();
  if (!message) return;
  if (state.turn) state.turn.retry.hidden = true;
  els.messageInput.value = "";
  updateCharCount();
  addMessage("user", message);
  const assistant = addMessage("assistant", "");
  const status = document.createElement("p");
  status.className = "hint turn-status";
  status.setAttribute("role", "status");
  const retry = document.createElement("button");
  retry.type = "button";
  retry.className = "ghost retry-turn";
  retry.textContent = "重试回复";
  assistant.row.append(status, retry);
  const turn = {
    assistant,
    status,
    retry,
    payload: {
      sessionId: state.sessionId,
      turnId: globalThis.crypto?.randomUUID?.() || `turn-${Date.now()}-${Math.random().toString(16).slice(2)}`,
      message
    }
  };
  state.turn = turn;
  retry.addEventListener("click", () => requestReply(turn));
  return requestReply(turn);
}

async function requestReply(turn) {
  if (state.request || state.turn !== turn) return;
  const controller = new AbortController();
  state.request = controller;
  els.sendButton.disabled = true;
  setPill(els.sessionBadge, "THINKING", "warn");
  const { assistant, status, retry } = turn;
  assistant.bubble.hidden = false;
  assistant.bubble.textContent = "";
  assistant.runSummary.hidden = true;
  status.textContent = "";
  status.hidden = true;
  retry.hidden = true;
  let raw = "";

  try {
    const response = await api("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(turn.payload),
      signal: controller.signal
    });
    if (state.request !== controller) {
      await response.body?.cancel();
      return;
    }
    await readSse(response.body, (eventData) => {
      if (state.request !== controller) return true;
      if (eventData.sessionId) state.sessionId = eventData.sessionId;
      if (eventData.type === "meta") {
        renderRunSummary(assistant, eventData.runSummary, eventData.knowledge);
      }
      if (eventData.type === "token") {
        raw += eventData.content || "";
        const nearBottom = els.messages.scrollHeight - els.messages.scrollTop - els.messages.clientHeight < 40;
        assistant.bubble.textContent = raw;
        if (nearBottom) els.messages.scrollTop = els.messages.scrollHeight;
      }
      if (eventData.type === "error") {
        throw new Error(eventData.content || eventData.message || "回复暂时中断");
      }
      return eventData.type === "done";
    });
    if (state.request === controller) setPill(els.sessionBadge, "DONE");
  } catch (error) {
    if (state.request !== controller) return;
    assistant.bubble.hidden = !raw;
    status.textContent = error.message;
    status.hidden = false;
    retry.hidden = false;
    setPill(els.sessionBadge, "ERROR", "danger");
  } finally {
    if (state.request === controller) {
      state.request = null;
      els.sendButton.disabled = false;
    }
  }
}

function cancelReply() {
  state.request?.abort();
  state.request = null;
}

function resetSession() {
  cancelReply();
  state.sessionId = null;
  state.turn = null;
  els.sendButton.disabled = false;
  els.messages.innerHTML = `
    <div class="empty student-welcome">
      <span class="welcome-kicker">A FRESH START</span>
      <strong>新会话已经准备好</strong>
      <p>不用延续刚才的话题，你可以从此刻最想说的一件事重新开始。</p>
    </div>
  `;
  els.messageInput.value = "";
  updateCharCount();
  els.messageInput.focus();
  setPill(els.sessionBadge, "READY");
}

function logout() {
  cancelReply();
  clearAuth();
  window.location.assign("/");
}

document.querySelectorAll("[data-quick]").forEach((button) => {
  button.addEventListener("click", () => {
    els.messageInput.value = button.dataset.quick;
    updateCharCount();
    els.messageInput.focus();
  });
});
els.messageInput.addEventListener("input", updateCharCount);
els.chatForm.addEventListener("submit", sendMessage);
els.newSession.addEventListener("click", resetSession);
els.switchAccount.addEventListener("click", logout);

checkHealth(els.serviceState);
loadProfile().then((profile) => {
  if (profile) loadAgentStatus(els.modelState);
});
updateCharCount();
