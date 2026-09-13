# MindBridge Agent 运行观察与知识证据实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [x]`）语法来跟踪进度。

**目标：** 让学生在每条回答中看到安全的 Agent 处理摘要和知识证据，让管理员在独立观察台审阅完整的 Agent run、报告和工具结果。

**架构：** 新增一个纯映射服务，将 `AgentHarnessOutcome` 转成面向学生的运行摘要和知识证据；聊天 SSE 的 `meta` 事件携带该安全视图与 `traceId`。学生端只渲染安全视图，管理员端复用现有 `/api/admin/agent-traces`、工具任务和工具审计接口，在独立双栏观察台渲染完整 trace。

**技术栈：** FastAPI、Pydantic、SQLAlchemy、unittest、原生 HTML/CSS/JavaScript、SSE、Playwright

---

## 文件结构

- 创建 `app/services/observability.py`：将 Harness 结果映射为学生安全摘要与来源片段；不读取数据库、不执行模型调用。
- 修改 `app/schemas/dtos.py`：为 SSE `meta` 定义 `traceId`、学生运行摘要和知识证据 DTO。
- 修改 `app/services/chat.py`：在现有 `meta` SSE 事件中发送映射后的可见数据。
- 创建 `tests/test_observability.py`：覆盖摘要映射、敏感字段排除和证据截断。
- 修改 `app/static/student.html`：为每条助手消息预留可展开的运行摘要和来源证据容器。
- 修改 `app/static/student.js`：消费 `meta` 的安全视图并用 DOM API 渲染可展开详情。
- 修改 `app/static/admin.html`：新增独立“运行观察台”双栏工作区和风险过滤控件。
- 修改 `app/static/admin.js`：加载 traces、工具任务、工具审计，渲染列表、时间线和报告/个案关联入口。
- 修改 `app/static/styles.css`：定义学生摘要、证据折叠区和管理员观察台的响应式布局。
- 修改 `app/harness/runner.py`：扩展 API Harness，验证学生 SSE 不泄露内部 trace、管理员 trace 需要管理员权限。

当前目录没有 `.git` 元数据，且用户未授权提交，因此本计划不包含 `git commit`。

### 任务 1：学生安全观察数据映射

**文件：**
- 创建：`app/services/observability.py`
- 创建：`tests/test_observability.py`

- [x] **步骤 1：编写安全摘要失败测试**

在 `tests/test_observability.py` 构造带有 `UnderstandingAgent`、`SafetyAgent`、`ContextAgent`、`ResponseAgent`、`CoordinatorAgent` 的 `AgentStep` 列表和两条 `SearchResult`，调用尚不存在的 `student_run_view(trace_id, steps, knowledge)`：

```python
view = student_run_view(
    trace_id=12,
    steps=[
        AgentStep(1, "UnderstandingAgent", "ARTIFACT_PUBLISHED", "intent artifact"),
        AgentStep(2, "SafetyAgent", "SAFETY_OVERRIDE", "risk=HIGH"),
        AgentStep(3, "ContextAgent", "ARTIFACT_PUBLISHED", "context artifact"),
        AgentStep(4, "ResponseAgent", "ARTIFACT_PUBLISHED", "response artifact"),
        AgentStep(5, "CoordinatorAgent", "FINAL_ACCEPTED", "accepted"),
    ],
    knowledge=[SearchResult(1, "exam-season-guidance.md", "考试期间要保证睡眠和规律进食。", 0.9)],
)

self.assertEqual(view.trace_id, 12)
self.assertEqual(view.steps, ["理解当前问题", "完成安全检查", "查阅校园心理资料", "生成并复审建议"])
self.assertEqual(view.knowledge[0].source, "exam-season-guidance.md")
serialized = json.dumps(asdict(view), ensure_ascii=False)
self.assertNotIn("HIGH", serialized)
self.assertNotIn("risk=", serialized)
```

- [x] **步骤 2：运行测试确认失败**

运行：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_observability.StudentRunViewTests.test_builds_safe_summary_and_evidence -v
```

预期：FAIL，提示 `ModuleNotFoundError` 或 `student_run_view` 未定义。

- [x] **步骤 3：实现最小映射服务**

在 `app/services/observability.py` 定义不可变 DTO 和唯一公开函数：

```python
@dataclass(frozen=True)
class StudentKnowledgeEvidence:
    source: str
    excerpt: str

@dataclass(frozen=True)
class StudentRunView:
    trace_id: int | None
    steps: list[str]
    knowledge: list[StudentKnowledgeEvidence]

def student_run_view(trace_id: int | None, steps: list[AgentStep], knowledge: list[SearchResult]) -> StudentRunView:
    ...
```

只按 Agent 名称生成固定的中文阶段文案，去重且保持既定展示顺序；任何 `SafetyAgent` 步骤统一映射为“完成安全检查”。来源片段通过空白压缩后限制为 180 字，并限制最多 3 条；不返回事件 message、artifact、评分或风险等级。

- [x] **步骤 4：运行映射测试确认通过**

运行同一步骤 2 的命令。

预期：PASS，安全摘要与来源片段正确，序列化输出不含风险标签。

- [x] **步骤 5：补充空数据和截断测试**

增加两个测试：`trace_id=None` 时保留空摘要；超过 180 字的来源内容以 `...` 截断且最多返回 3 条。运行：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_observability -v
```

预期：全部 PASS。

### 任务 2：把学生安全视图接入聊天 SSE

**文件：**
- 修改：`app/schemas/dtos.py:14-18`
- 修改：`app/services/chat.py:25-44`
- 修改：`tests/test_observability.py`

- [x] **步骤 1：编写 SSE meta 失败测试**

在 `tests/test_observability.py` 用假的 `MindBridgeAgentHarness` 结果和假的异步 `AiClient.stream()` 调用 `ChatService.stream_chat()`，解析第一段 SSE。断言：

```python
self.assertEqual(meta["type"], "meta")
self.assertEqual(meta["traceId"], 12)
self.assertEqual(meta["runSummary"]["steps"], ["理解当前问题", "完成安全检查"])
self.assertEqual(meta["knowledge"][0]["source"], "exam-season-guidance.md")
self.assertNotIn("riskLevel", meta)
self.assertNotIn("agentSteps", meta)
```

- [x] **步骤 2：运行 SSE 测试确认失败**

运行：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_observability.ChatMetaTests.test_meta_exposes_only_student_safe_observability -v
```

预期：FAIL，因为当前 `ChatStreamEvent` 只有 `sessionId` 和 `type`。

- [x] **步骤 3：定义 SSE DTO 并发送安全视图**

在 `app/schemas/dtos.py` 增加：

```python
class StudentRunSummary(BaseModel):
    steps: list[str]
    knowledgeCount: int

class StudentKnowledgeEvidenceResponse(BaseModel):
    source: str
    excerpt: str
```

扩展 `ChatStreamEvent`：

```python
traceId: Optional[int] = None
runSummary: Optional[StudentRunSummary] = None
knowledge: Optional[list[StudentKnowledgeEvidenceResponse]] = None
```

在 `ChatService.stream_chat()` 中，在现有 Harness 运行完成后调用 `student_run_view(outcome.trace_id, outcome.agent_steps, outcome.retrieved_knowledge)`；使用 `StudentRunSummary(steps=view.steps, knowledgeCount=len(view.knowledge))` 和 `StudentKnowledgeEvidenceResponse` 将 dataclass 转成 Pydantic DTO，并只在 `meta` 事件写入 `traceId`、`runSummary` 与 `knowledge`。`token` 和 `done` 事件不携带这些字段。

- [x] **步骤 4：运行 SSE 测试确认通过**

运行同一步骤 2 的命令。

预期：PASS，学生 SSE meta 得到安全视图，完整 trace 不会泄露。

### 任务 3：学生端运行摘要与回复内知识证据

**文件：**
- 修改：`app/static/student.html:96-133`
- 修改：`app/static/student.js:112-191`
- 修改：`app/static/styles.css:1385-1489`

- [x] **步骤 1：为助手消息设计固定 DOM 容器**

将 `addMessage()` 改为返回 `{ row, bubble }`，并仅为 `assistant` 消息添加一个初始隐藏的 `details`：

```html
<details class="run-summary" hidden>
  <summary>本次处理</summary>
  <ol class="run-summary-steps"></ol>
  <section class="knowledge-evidence"></section>
</details>
```

不要用 `innerHTML` 填充来源标题和片段；后续使用 `textContent`，以保证数据库知识内容不能成为 HTML。

- [x] **步骤 2：消费 meta 并渲染安全视图**

在 `sendMessage()` 的 `meta` 分支调用新函数：

```javascript
if (eventData.type === "meta") {
  state.sessionId = eventData.sessionId;
  renderRunSummary(assistant.row, eventData.runSummary, eventData.knowledge || []);
}
```

`renderRunSummary()` 在 `runSummary.steps` 非空时去掉 `hidden`，把步骤写入 `<li>`；知识条目使用来源作为按钮文字、`excerpt` 作为可展开的段落。没有来源时只显示“本次未匹配到相关校园资料”，不渲染空的来源列表。

- [x] **步骤 3：实现响应式样式**

在 `styles.css` 添加 `.run-summary`、`.run-summary-steps`、`.knowledge-evidence` 和 `.knowledge-evidence details` 样式。摘要必须位于助手气泡之后、消息卡片内部；桌面端最大宽度与消息一致，窄屏下单列排列。使用现有学生端绿色和中性色，不添加新的页面卡片或装饰性渐变。

- [x] **步骤 4：启动应用并浏览器验证学生端**

运行：

```powershell
.\scripts\run-local-deepseek.ps1
```

在浏览器以 `student / student123` 登录，提交一条咨询类输入。验证回复下显示运行摘要和可展开知识来源；提交普通闲聊时不会渲染虚假的来源；检查页面源代码和网络 SSE meta 不含 `riskLevel`、`agentSteps`、`artifact` 或 Prompt。

### 任务 4：管理端独立运行观察台

**文件：**
- 修改：`app/static/admin.html`
- 修改：`app/static/admin.js`
- 修改：`app/static/styles.css`
- 修改：`app/harness/runner.py:467-507`

- [x] **步骤 1：扩展 API Harness 的权限断言**

在 `run_api_harness()` 中，使用已有 `student_auth` 与 `admin_auth` 增加：

```python
student_traces = client.get("/api/admin/agent-traces", headers=student_auth)
expect(student_traces.status_code == 403, f"student trace access should be forbidden, got {student_traces.status_code}")

admin_traces = client.get("/api/admin/agent-traces", headers=admin_auth)
expect(admin_traces.status_code == 200, f"admin traces failed: {admin_traces.status_code}")
expect(isinstance(admin_traces.json(), list), "admin traces should return a list")
```

- [x] **步骤 2：运行 API Harness 确认基线**

运行：

```powershell
.\.venv\Scripts\python.exe -m app.harness.runner --suite api
```

预期：现有管理员接口和新增权限断言全部 PASS。

- [x] **步骤 3：增加观察台 HTML 工作区**

在 `admin.html` 的数据洞察区之后增加全宽 `<section class="runtime-observatory">`。它包含风险过滤 `<select id="traceRiskFilter">`、左侧 `<div id="traceList">` 和右侧 `<div id="traceDetail">`。初始详情状态为“选择一条运行记录以查看 Agent 协作过程”。

报告和个案卡片中的“查看运行”使用带 `data-report-id` 的独立按钮；保留原会话档案点击行为。

- [x] **步骤 4：加载和渲染完整 trace**

在 `admin.js` 扩展状态：

```javascript
dashboard: { reports: [], cases: [], excel: [], alerts: [], traces: [], toolJobs: [], toolAudits: [] },
selectedTraceId: null,
```

在 `loadAdminDashboard()` 的 `Promise.all` 中加入 `/api/admin/agent-traces`、`/api/admin/tool-jobs`、`/api/admin/tool-audits`。新增 `renderTraceList()`、`renderTraceDetail()`、`selectTraceByReportId()`；详情按 `agentSteps` 的 `agent_event`、`agent_task`、`agent_artifact` 条目渲染时间线，同时将 `retrievedKnowledge`、关联报告和同 `reportId` 的工具任务/审计作为独立区块显示。

所有数据库内容都用 `textContent` 创建节点；筛选只在内存的最近 100 条 trace 上运行。查询失败时不影响已有报告、个案和知识库面板，只在观察台显示错误状态。

- [x] **步骤 5：增加观察台样式与窄屏规则**

增加 `runtime-observatory` 双栏网格：左栏固定在 300-360px，右栏使用剩余空间；列表与详情分别滚动。时间线使用 8px 以下圆角、清晰的状态色和等宽 ID/JSON 块。小于 900px 时改为单列，保持列表在详情之前。

- [x] **步骤 6：运行 API Harness 确认通过**

运行同一步骤 2 的命令。

预期：PASS，学生仍不能读取 trace，管理员可以读取 trace 列表。

- [x] **步骤 7：启动应用并浏览器验证管理员端**

以 `admin / admin123` 登录，验证观察台显示最近运行、风险筛选、Agent 时间线、知识片段和对应工具记录；从报告和风险个案点击“查看运行”后，右侧详情选中同 `reportId` 的 trace。缩放到 390px 宽度，确认列表和详情不重叠。

### 任务 5：完整回归、隐私检查与交付验证

**文件：**
- 修改：`tests/test_observability.py`
- 修改：`docs/superpowers/plans/2026-08-16-agent-observability.md`

- [x] **步骤 1：增加 SSE 隐私回归测试**

向 `ChatMetaTests` 增加断言，序列化所有 `meta` 字段后不包含：

```python
forbidden = ["HIGH", "MEDIUM", "LOW", "agentSteps", "artifact", "privateMemory", "prompt"]
for field in forbidden:
    self.assertNotIn(field, json.dumps(meta, ensure_ascii=False))
```

测试输入使用包含高风险内部事件的 fake outcome，确认映射仍只产生通用学生文案。

- [x] **步骤 2：运行定向测试套件**

运行：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_observability tests.test_event_driven_multi_agent tests.test_privacy_and_assessment -v
```

预期：全部 PASS。

- [x] **步骤 3：运行完整测试与配置检查**

运行：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
docker compose config --quiet
```

预期：测试退出码为 0，Compose 配置退出码为 0。

- [x] **步骤 4：执行浏览器最终检查**

在 1440px 和 390px 两种视口下分别检查学生端和管理员端：文本不溢出、学生摘要与证据可展开、普通聊天无伪来源、管理端观察台筛选和跳转可用、学生访问管理员接口为 403。保留截图作为验证证据。

- [x] **步骤 5：更新计划勾选并报告验证结果**

只在所有命令通过且浏览器检查完成后，将本计划每个完成步骤标记为 `[x]`。最终报告必须说明：首版展示的是运行完成后的摘要，不是逐 Agent 实时 SSE；未修改 `.env`、未发起未经用户触发的模型聊天请求。
