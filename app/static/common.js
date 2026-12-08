const AUTH_KEY = "mindbridge.auth";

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

async function api(path, { token = readAuth()?.token, ...options } = {}) {
  if (!token) throw new Error("请先登录");
  const headers = new Headers(options.headers);
  headers.set("Authorization", `Basic ${token}`);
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

async function checkHealth(el) {
  try {
    const response = await fetch("/actuator/health");
    const body = await response.json();
    const healthy = response.ok && body.status === "UP";
    setPill(el, healthy ? "服务正常" : "服务异常", healthy ? "ok" : "danger");
  } catch {
    setPill(el, "后端未连接", "warn");
  }
}

async function loadAgentStatus(el) {
  try {
    const response = await api("/api/agent/status");
    const status = await response.json();
    const model = status.model || "mock";
    const name = model.includes("mindbridge-qwen2.5-7b-ft") ? "微调 Qwen2.5-7B" : model;
    if (status.realModelEnabled) {
      setPill(el, `${status.provider} / ${name}`);
    } else {
      setPill(el, "mock 演示", "warn");
    }
  } catch {
    setPill(el, "模型状态不可用", "warn");
  }
}
