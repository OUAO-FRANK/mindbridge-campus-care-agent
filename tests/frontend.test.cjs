const assert = require("node:assert/strict");
const { existsSync, readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const staticDir = join(__dirname, "../app/static");

class Element {
  constructor() {
    this.children = [];
    this.dataset = {};
    this.listeners = {};
    this.style = {};
    this.value = "";
    this.textContent = "";
    this.classList = {
      toggle: (name, enabled) => {
        const classes = new Set((this.className || "").split(" "));
        if (enabled) classes.add(name);
        else classes.delete(name);
        this.className = [...classes].join(" ").trim();
      }
    };
  }

  addEventListener(name, callback) { this.listeners[name] = callback; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  set innerHTML(_value) { this.replaceChildren(); }
  setAttribute(name, value) { this[name] = value; }
  focus() {}
  scrollIntoView() {}

  querySelectorAll(selector) {
    const name = selector.slice(1);
    return this.children.flatMap((child) => [
      ...((child.className || "").split(" ").includes(name) ? [child] : []),
      ...child.querySelectorAll(selector)
    ]);
  }

  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  submit() { return this.listeners.submit({ preventDefault() {} }); }
  click() { return this.listeners.click({ target: this }); }
}

function page(script, fetchHandler) {
  const nodes = new Map();
  const storage = new Map();
  const alerts = [];
  const navigation = [];
  const run = (source) => vm.runInContext(source, context);
  const node = (id) => {
    if (!nodes.has(id)) nodes.set(id, new Element());
    return nodes.get(id);
  };
  node("#traceRiskFilter").value = "ALL";
  node("#caseStatusFilter").value = "ALL";
  node("#caseDateFilter").value = "ALL";
  node("#messageInput").maxLength = 1000;
  const context = vm.createContext({
    AbortController, Headers, TextDecoder, TextEncoder, FormData, btoa, crypto, console,
    fetch: fetchHandler,
    sessionStorage: {
      getItem: (key) => storage.get(key),
      setItem: (key, value) => storage.set(key, value),
      removeItem: (key) => storage.delete(key)
    },
    window: {
      alert: (value) => alerts.push(value),
      confirm: () => true,
      location: { assign: (value) => navigation.push(value), replace: (value) => navigation.push(value) }
    },
    document: {
      createElement: () => new Element(),
      querySelector: node,
      querySelectorAll: () => []
    }
  });
  // Run the scripts in their HTML loading order, without starting network requests at page load.
  const html = readFileSync(join(staticDir, `${script === "app" ? "index" : script}.html`), "utf8");
  for (const [, file] of html.matchAll(/<script src="\/([^"?]+)(?:\?[^"]*)?">/g)) {
    const path = join(staticDir, file);
    assert(existsSync(path), `Missing browser script: ${file}`);
    const source = readFileSync(path, "utf8");
    run(source.split("\ncheckHealth(")[0]);
  }
  if (script !== "app") storage.set("mindbridge.auth", JSON.stringify({ token: "local-test" }));
  return { alerts, navigation, node, run };
}

const frame = (type, fields = {}) => `data: ${JSON.stringify({ type, ...fields })}\n\n`;
const stream = (chunks) => new Response(new ReadableStream({
  start(controller) {
    for (const chunk of chunks) controller.enqueue(chunk);
    controller.close();
  }
}));
const encoder = new TextEncoder();
const encodedStream = (...chunks) => stream(chunks.map((chunk) => encoder.encode(chunk)));
const json = (body) => Response.json(body);

function deferred() {
  let resolve;
  const promise = new Promise((next) => { resolve = next; });
  return { promise, resolve };
}

test("login sends UTF-8 credentials and only one profile request", async () => {
  const pending = deferred();
  const requests = [];
  const portal = page("app", (path, options) => {
    requests.push({ path, options });
    return pending.promise;
  });
  portal.node("#username").value = "学生";
  portal.node("#password").value = "密码";
  const first = portal.node("#loginForm").submit();
  const second = portal.node("#loginForm").submit();
  pending.resolve(json({ username: "学生", roles: [] }));
  await Promise.all([first, second]);

  assert.equal(requests.length, 1);
  const headers = new Headers(requests[0].options.headers);
  assert.equal(headers.get("Authorization"), `Basic ${Buffer.from("学生:密码", "utf8").toString("base64")}`);
  assert.deepEqual(portal.navigation, ["/student.html"]);
});

test("student accepts split Unicode and CRLF multiline SSE records", async () => {
  const bytes = encoder.encode(': heartbeat\r\n\r\ndata:{"type":"token",\r\ndata: "content":"你好"}\r\n\r\n' + frame("done"));
  const character = bytes.indexOf(0xe4);
  const student = page("student", () => stream([bytes.slice(0, character + 1), bytes.slice(character + 1)]));
  student.node("#messageInput").value = "hello";
  await student.node("#chatForm").submit();

  assert.equal(student.node("#messages").querySelectorAll(".bubble").at(-1).textContent, "你好");
  assert.equal(student.node("#sessionBadge").textContent, "DONE");
});

test("student retains partial text and retries interrupted streams with the same turn ID", async () => {
  const requests = [];
  const student = page("student", (_path, options) => {
    requests.push(JSON.parse(options.body));
    if (requests.length === 1) {
      return encodedStream(frame("meta", { sessionId: "session-1" }), frame("token", { content: "第一段" }));
    }
    return encodedStream(frame("token", { content: "完整回复" }), frame("done"));
  });
  student.node("#messageInput").value = "hello";
  await student.node("#chatForm").submit();

  assert.equal(student.node("#sessionBadge").textContent, "ERROR");
  assert.equal(student.node("#messages").querySelectorAll(".bubble").at(-1).textContent, "第一段");
  student.node("#messageInput").value = "new draft";
  await student.node("#messages").querySelector(".retry-turn").click();
  assert.deepEqual(requests[0], requests[1]);
  assert.equal(student.node("#messages").querySelectorAll(".bubble").length, 2);
  assert.equal(student.node("#messages").querySelectorAll(".bubble").at(-1).textContent, "完整回复");
  assert.equal(student.node("#messageInput").value, "new draft");
});

test("student shows the server error event content", async () => {
  const student = page("student", () => encodedStream(frame("error", { content: "回复暂时中断" })));
  student.node("#messageInput").value = "hello";
  await student.node("#chatForm").submit();

  assert.equal(student.node("#sessionBadge").textContent, "ERROR");
  assert.equal(student.node("#messages").querySelector(".turn-status").textContent, "回复暂时中断");
});

test("student reset aborts the pending request and ignores an old response", async () => {
  const old = deferred();
  const requests = [];
  const student = page("student", (_path, options) => {
    requests.push(options);
    return requests.length === 1 ? old.promise : encodedStream(frame("done"));
  });
  student.node("#messageInput").value = "old";
  const sending = student.node("#chatForm").submit();
  student.node("#newSession").click();
  try {
    assert.equal(requests[0].signal?.aborted, true);
    assert.equal(student.node("#sessionBadge").textContent, "READY");
    student.node("#messageInput").value = "new";
    await student.node("#chatForm").submit();
  } finally {
    old.resolve(encodedStream(frame("meta", { sessionId: "old-session" }), frame("done")));
    await sending;
  }
  assert.equal(requests.length, 2);
  assert.equal(JSON.parse(requests[1].body).sessionId, null);
  assert.equal(student.run("state.sessionId"), null);
  assert.equal(student.node("#sessionBadge").textContent, "DONE");
});

test("administrator case updates reload dashboard data", async () => {
  const requests = [];
  const admin = page("admin", (path, options) => {
    requests.push([path, options.method]);
    return json([]);
  });
  await admin.run('updateCase(7, "acknowledge")');

  assert.deepEqual(requests[0], ["/api/admin/cases/7/acknowledge", "POST"]);
  assert(requests.some(([path]) => path === "/api/admin/cases"));
  assert.deepEqual(admin.alerts, []);
});

test("administrator switches conversations without showing a stale response", async () => {
  const old = deferred();
  const requests = [];
  const admin = page("admin", (path, options) => {
    requests.push(options);
    return path.endsWith("/old") ? old.promise : json({ title: "当前会话", messages: [] });
  });
  const previous = admin.run('loadConversation("old")');
  await admin.run('loadConversation("current")');
  old.resolve(json({ title: "旧会话", messages: [] }));
  await previous;

  assert.equal(admin.node("#conversationState").textContent, "当前会话 · 0 条消息");
  assert.equal(requests[0].signal?.aborted, true);
});

test("administrator opens a linked run outside the current risk filter", () => {
  const admin = page("admin", () => json([]));
  admin.node("#traceRiskFilter").value = "HIGH";
  admin.run('state.dashboard.traces = [{ id: 3, reportId: 7, riskLevel: "LOW" }]');
  admin.run("selectTraceByReportId(7)");

  assert.equal(admin.node("#traceRiskFilter").value, "ALL");
  assert.equal(admin.node("#traceDetailTitle").textContent, "运行 #3");
  assert(admin.node("#traceList").querySelector(".active"));
  admin.run("selectTraceByReportId(8)");
  assert.equal(admin.node("#traceDetailTitle").textContent, "运行详情");
  assert.equal(admin.node("#traceDetailState").textContent, "该报告暂无运行记录");
});

test("administrator serializes knowledge maintenance actions in the same console", async () => {
  const pending = deferred();
  const posts = [];
  const admin = page("admin", (path, options) => {
    if (options.method !== "POST") return json({ databaseChunks: 0 });
    posts.push(path);
    return pending.promise;
  });
  const first = admin.run('runKnowledgeAction("rebuild")');
  const second = admin.run('runKnowledgeAction("backup")');
  pending.resolve(json({ indexedChunks: 1 }));
  await Promise.all([first, second]);

  assert.deepEqual(posts, ["/api/admin/knowledge/rebuild-vector"]);
  assert.equal(admin.node("#backupVector").disabled, false);
  assert.equal(admin.node("#knowledgeUploadState").textContent, "重建完成：1 个片段");
});
