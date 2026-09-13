# MindBridge 本地 DeepSeek 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 在 Windows 宿主机运行 MindBridge，使用 Docker MySQL/Redis 和 `deepseek-v4-flash`，完全不依赖 Ollama。

**架构：** 新增独立 `deepseek` 配置，同时复用 OpenAI-compatible Chat Completions 请求和 SSE 解析。PowerShell 启动脚本为本地进程注入非敏感默认值、启动 Compose 数据服务，再启动 Uvicorn；DeepSeek Key 只从环境变量或用户维护的 `.env` 读取。

**技术栈：** Python 3.12、FastAPI、Pydantic Settings、httpx、unittest、PowerShell、Docker Compose、MySQL、Redis

---

## 文件结构

- 修改 `app/core/config.py`：定义 DeepSeek base URL、API Key 和模型配置。
- 修改 `app/services/ai.py`：路由 DeepSeek Provider，并复用 OpenAI-compatible 请求实现。
- 修改 `app/services/agent_models.py`：让逐 Agent 模型注册表识别 DeepSeek。
- 修改 `app/api/routes.py`：在状态接口报告 DeepSeek 模型与真实模型状态。
- 创建 `tests/test_deepseek_provider.py`：覆盖同步调用、流式解析、Agent 模型和状态接口。
- 创建 `scripts/run-local-deepseek.ps1`：启动本地 MySQL/Redis 和 FastAPI。
- 创建 `requirements-local-deepseek.txt`：提供不安装 Chroma 的 Windows DeepSeek/BM25 依赖集。
- 修改 `.env.example`：给出无密钥的本地 DeepSeek 配置模板。
- 修改 `README.md`：记录 Windows 本地启动、停止和验证步骤。

当前目录没有 `.git` 元数据，且用户未授权提交，因此本计划不包含 `git commit`。

### 任务 1：DeepSeek 同步与流式客户端

**文件：**
- 修改：`app/core/config.py`
- 修改：`app/services/ai.py`
- 创建：`tests/test_deepseek_provider.py`

- [x] **步骤 1：编写同步请求失败测试**

在 `tests/test_deepseek_provider.py` 创建 `DeepSeekAiClientTests`，用 `unittest.mock.patch` 替换 `app.services.ai.httpx.post`。使用：

```python
settings = Settings(
    ai_provider="deepseek",
    deepseek_base_url="https://api.deepseek.com",
    deepseek_api_key="test-key",
    deepseek_model="deepseek-v4-flash",
)
result = AiClient(settings).complete([AiMessage(role="user", content="hello")])
```

断言 URL 为 `https://api.deepseek.com/chat/completions`，Authorization 为 `Bearer test-key`，payload 的 model 为 `deepseek-v4-flash`、stream 为 `False`，并返回响应 content。

- [x] **步骤 2：运行同步测试验证失败**

运行：

```powershell
python -m unittest tests.test_deepseek_provider.DeepSeekAiClientTests.test_complete_uses_deepseek_chat_completions -v
```

预期：FAIL，因为 `Settings` 尚无 `deepseek_*` 配置且 `AiClient` 尚未路由 `deepseek`。

- [x] **步骤 3：添加 DeepSeek 配置和最小请求实现**

在 `Settings` 中添加：

```python
deepseek_base_url: str = "https://api.deepseek.com"
deepseek_api_key: str = ""
deepseek_model: str = "deepseek-v4-flash"
```

在 `AiClient.complete()` 中路由 `deepseek`。把 OpenAI 请求体拼装抽成接收 `base_url`、`api_key`、`model` 的私有方法；`_openai()` 和 `_deepseek()` 只负责传入对应配置。拼接 URL 前执行 `base_url.rstrip("/")`。

- [x] **步骤 4：运行同步测试验证通过**

运行同一步骤 2，预期：PASS。

- [x] **步骤 5：编写流式请求失败测试**

在同一测试类中增加异步测试，使用实现了异步上下文管理器的轻量 fake 替换 `httpx.AsyncClient`，让 `aiter_lines()` 依次产生：

```text
data: {"choices":[{"delta":{"content":"你"}}]}
data: {"choices":[{"delta":{"content":"好"}}]}
data: [DONE]
```

断言收集结果为 `["你", "好"]`，请求 URL、Bearer Header、模型和 `stream=True` 均正确。

- [x] **步骤 6：运行流式测试验证失败**

运行：

```powershell
python -m unittest tests.test_deepseek_provider.DeepSeekAiClientTests.test_stream_parses_deepseek_sse -v
```

预期：FAIL，因为 `AiClient.stream()` 尚未路由 DeepSeek。

- [x] **步骤 7：实现最小流式路由并验证**

新增 `_deepseek_stream()`，复用接收连接参数的 OpenAI-compatible 流式私有方法；在 `stream()` 的 `deepseek` 分支中逐 token 转发。

运行：

```powershell
python -m unittest tests.test_deepseek_provider.DeepSeekAiClientTests -v
```

预期：同步和流式测试全部 PASS。

### 任务 2：Agent 模型注册与状态接口

**文件：**
- 修改：`app/services/agent_models.py`
- 修改：`app/api/routes.py`
- 修改：`tests/test_deepseek_provider.py`

- [x] **步骤 1：编写 Agent 模型失败测试**

创建 `DeepSeekAgentModelTests`，构造：

```python
settings = Settings(ai_provider="deepseek", deepseek_model="deepseek-v4-flash")
registry = AgentModelRegistry(settings)
profile = registry.profile_for("ResponseAgent")
client = registry.client_for("ResponseAgent")
```

断言 `profile.provider == "deepseek"`、`profile.model == "deepseek-v4-flash"`，且 `client.settings.deepseek_model == "deepseek-v4-flash"`。

- [x] **步骤 2：运行测试验证失败**

运行：

```powershell
python -m unittest tests.test_deepseek_provider.DeepSeekAgentModelTests.test_registry_uses_deepseek_model -v
```

预期：FAIL，当前 registry 对非 OpenAI Provider 会写入 Ollama 模型。

- [x] **步骤 3：实现 DeepSeek 模型分支并验证**

在 `client_for()` 和 `_default_model()` 中分别增加 `provider == "deepseek"` 分支，读取或写入 `deepseek_model`。

运行同一步骤 2，预期：PASS。

- [x] **步骤 4：编写状态接口失败测试**

在 `DeepSeekAgentStatusTests` 中 patch `app.api.routes.get_settings` 返回 DeepSeek Settings，直接调用 `agent_status()`。断言：

```python
self.assertEqual(result["provider"], "deepseek")
self.assertEqual(result["model"], "deepseek-v4-flash")
self.assertTrue(result["realModelEnabled"])
```

- [x] **步骤 5：运行状态测试验证失败**

运行：

```powershell
python -m unittest tests.test_deepseek_provider.DeepSeekAgentStatusTests.test_status_reports_deepseek -v
```

预期：FAIL，当前状态接口把 DeepSeek 识别为 Mock。

- [x] **步骤 6：实现状态映射并验证**

在 `agent_status()` 中加入 DeepSeek 模型选择，并将 `deepseek` 加入 `realModelEnabled` Provider 集合。

运行：

```powershell
python -m unittest tests.test_deepseek_provider -v
```

预期：任务 1、2 的测试全部 PASS。

### 任务 3：Windows 本地启动脚本

**文件：**
- 创建：`scripts/run-local-deepseek.ps1`

- [x] **步骤 1：创建最小启动脚本**

脚本必须：

```powershell
$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot

if (-not $env:AI_PROVIDER) { $env:AI_PROVIDER = "deepseek" }
if (-not $env:DEEPSEEK_BASE_URL) { $env:DEEPSEEK_BASE_URL = "https://api.deepseek.com" }
if (-not $env:DEEPSEEK_MODEL) { $env:DEEPSEEK_MODEL = "deepseek-v4-flash" }
if (-not $env:DATABASE_URL) { $env:DATABASE_URL = "mysql+pymysql://mindbridge:mindbridge@127.0.0.1:13306/mindbridge?charset=utf8mb4" }
if (-not $env:REDIS_URL) { $env:REDIS_URL = "redis://127.0.0.1:16379/0" }
$env:KNOWLEDGE_VECTOR_ENABLED = "false"
$env:KNOWLEDGE_VECTOR_REQUIRED = "false"
```

优先使用 `.venv\Scripts\python.exe`，不存在时使用 PATH 中的 `python`。通过一个不输出密钥的 Python 配置检查确认 `deepseek_api_key` 非空；随后执行 `docker compose up -d --wait mysql redis` 和 `python -m uvicorn app.main:app --host 127.0.0.1 --port 8080`。

- [x] **步骤 2：验证 PowerShell 语法**

运行：

```powershell
$errors = $null
[System.Management.Automation.Language.Parser]::ParseFile(
  (Resolve-Path 'scripts/run-local-deepseek.ps1'),
  [ref]$null,
  [ref]$errors
) | Out-Null
if ($errors.Count) { $errors | Format-List; exit 1 }
```

预期：退出码 0，无解析错误。

- [x] **步骤 3：验证缺少 Key 时快速失败**

在不设置 `DEEPSEEK_API_KEY` 且不存在有效 `.env` 的隔离进程中运行脚本，预期：在启动 Docker 前非零退出，错误信息说明需要配置 `DEEPSEEK_API_KEY`，且不包含任何 Key 值。

### 任务 4：本地配置和使用文档

**文件：**
- 创建：`requirements-local-deepseek.txt`
- 修改：`.env.example`
- 修改：`README.md`

- [x] **步骤 1：增加 Windows 本地依赖集**

从 `requirements.txt` 复制现有依赖版本，但不包含 `chromadb==0.5.23`。DeepSeek 本地模式关闭向量检索，因此不需要 Chroma；原 `requirements.txt` 保持不变。

- [x] **步骤 2：更新无密钥配置示例**

`.env.example` 使用：

```env
AI_PROVIDER=deepseek
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_API_KEY=
DEEPSEEK_MODEL=deepseek-v4-flash
DATABASE_URL=mysql+pymysql://mindbridge:mindbridge@127.0.0.1:13306/mindbridge?charset=utf8mb4
REDIS_URL=redis://127.0.0.1:16379/0
KNOWLEDGE_VECTOR_ENABLED=false
KNOWLEDGE_VECTOR_REQUIRED=false
```

保留现有 Ollama/OpenAI 示例字段以维持兼容，但不填入任何真实 Key。

- [x] **步骤 3：补充 Windows 本地快速启动文档**

README 说明使用 `pip install -r requirements-local-deepseek.txt` 一次性安装依赖、配置 `DEEPSEEK_API_KEY`、运行 `scripts/run-local-deepseek.ps1`、访问 `http://127.0.0.1:8080`、调用状态接口，以及用以下命令停止数据服务：

```powershell
docker compose stop mysql redis
```

明确 DeepSeek 模式关闭 embeddings 并使用本地 BM25 + reranker。

- [x] **步骤 4：检查敏感信息和文档一致性**

运行：

```powershell
rg -n "DEEPSEEK_(BASE_URL|API_KEY|MODEL)|deepseek-v4-flash|13306|16379|KNOWLEDGE_VECTOR_ENABLED" .env.example README.md scripts/run-local-deepseek.ps1
```

预期：三处配置一致，`DEEPSEEK_API_KEY` 均为空值或变量引用。

### 任务 5：全量验证与本地启动

**文件：**
- 不新增文件

- [x] **步骤 1：运行完整测试套件**

运行：

```powershell
python -m unittest discover -s tests -v
```

预期：全部 PASS，无新增 traceback。

- [x] **步骤 2：验证 Docker Compose 配置**

运行：

```powershell
docker compose config --quiet
```

预期：退出码 0。

- [x] **步骤 3：启动 MySQL 和 Redis 并检查健康状态**

运行：

```powershell
docker compose up -d --wait mysql redis
docker compose ps mysql redis
```

预期：两个服务均为 running/healthy，宿主机端口分别为 `13306` 和 `16379`。

- [x] **步骤 4：执行无真实 Key 的可验证边界**

未获得用户真实 DeepSeek Key 时，不发起计费 API 请求，也不修改 `.env`。验证 FastAPI 导入和 Provider 单元测试即可；最终明确说明真实聊天端到端验证仍需用户在本机设置 `DEEPSEEK_API_KEY` 后运行启动脚本。
