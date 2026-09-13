# MindBridge 本地 DeepSeek 运行设计

## 目标

让 MindBridge 在 Windows 本机运行，不部署服务器、不依赖 Ollama。FastAPI 应用运行在宿主机，MySQL 和 Redis 由 Docker Compose 提供，所有聊天模型请求使用 DeepSeek API 的 `deepseek-v4-flash`。

## 非目标

- 不删除或重构现有 Ollama、OpenAI、Mock Provider。
- 不把 FastAPI 应用改为必须在 Docker 中运行。
- 不接入额外的 embedding 服务。
- 不修改或生成包含真实密钥的 `.env`。
- 不调整前端功能和视觉样式。

## 方案

### DeepSeek Provider

新增独立的 `deepseek` Provider 配置：

```env
AI_PROVIDER=deepseek
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_API_KEY=
DEEPSEEK_MODEL=deepseek-v4-flash
```

DeepSeek 使用 OpenAI-compatible Chat Completions 协议。`AiClient` 继续复用相同的请求与 SSE 解析逻辑，但根据 Provider 选择独立的 base URL、API Key 和模型。普通请求和流式请求均调用：

```text
POST https://api.deepseek.com/chat/completions
```

不在日志、状态接口、异常信息或示例文件中输出 API Key。

### Agent 模型选择

全局 `AI_PROVIDER=deepseek` 时，每个未单独覆盖模型配置的 Agent 继承 `DEEPSEEK_MODEL`。`AgentModelRegistry` 需要识别 `deepseek`，避免把模型名错误写入 Ollama 配置。

本次不增加新的逐 Agent DeepSeek 密钥；所有 Agent 共用全局 DeepSeek 连接配置。

### 状态接口

`GET /api/agent/status` 在 DeepSeek 模式下返回：

```json
{
  "provider": "deepseek",
  "model": "deepseek-v4-flash",
  "realModelEnabled": true
}
```

原有 Ollama、OpenAI 和 Mock 状态保持不变。

### 本地数据服务

MySQL 和 Redis 使用现有 `docker-compose.yml` 中的服务，但 FastAPI 在 Windows 宿主机启动，因此连接宿主机映射端口：

```env
DATABASE_URL=mysql+pymysql://mindbridge:mindbridge@127.0.0.1:13306/mindbridge?charset=utf8mb4
REDIS_URL=redis://127.0.0.1:16379/0
```

本地启动脚本只启动 `mysql` 和 `redis`，不启动 Compose 中的 `app` 服务，避免同时启动两个 FastAPI 实例。

### 知识库检索

DeepSeek 官方 API 不提供项目当前所需的 embeddings 接口。本地 DeepSeek 配置固定使用：

```env
KNOWLEDGE_VECTOR_ENABLED=false
KNOWLEDGE_VECTOR_REQUIRED=false
```

知识库继续使用现有本地 BM25 + `hybrid_score` reranker。该降级不会阻断聊天、风险识别、报告或工具队列。

### 本地启动体验

新增 PowerShell 脚本，职责保持最小：

1. 检查 `DEEPSEEK_API_KEY` 是否已通过环境变量或 `.env` 提供；缺失时立即退出并给出明确提示。
2. 执行 `docker compose up -d mysql redis`。
3. 等待 MySQL 和 Redis 健康检查通过；失败时退出，不启动应用。
4. 使用当前 Python 环境执行 `uvicorn app.main:app --host 127.0.0.1 --port 8080`。

依赖安装仍由 README 中的一次性命令完成，不在每次启动时自动执行 `pip install`。

启动后访问 `http://127.0.0.1:8080`。停止 FastAPI 不自动停止 MySQL/Redis，避免每次调试都重建服务状态；README 提供显式停止命令。

### 配置与文档

更新 `.env.example`，加入 DeepSeek 配置项，并给出本地宿主机连接 Compose 端口的说明。真实 `.env` 保持由用户本机维护且继续被 `.gitignore` 忽略。

README 增加 Windows 本地 DeepSeek 快速启动章节，并明确：

- DeepSeek Key 的获取与充值由用户在 DeepSeek 平台完成。
- Key 不应提交到仓库。
- 本地模式不使用 Ollama。
- 向量检索关闭后使用 BM25 本地检索。
- 默认账号仍为 `student / student123` 和 `admin / admin123`。

## 错误处理

- 缺少 `DEEPSEEK_API_KEY`：启动脚本在调用模型前失败。
- Docker 不可用或 Compose 服务未健康：启动脚本返回非零状态。
- DeepSeek 返回 401、余额不足、限流或网络错误：沿用 `httpx.raise_for_status()`，请求失败，不静默回退到 Mock。
- Redis 暂时不可用：沿用现有短期记忆降级行为，数据库聊天记录仍保留。
- DeepSeek 不可用：不自动切换 Ollama，保证用户明确知道真实模型请求失败。

## 测试与验收

自动化测试按以下行为编写并先观察失败：

1. `AiClient.complete()` 在 `deepseek` 模式下向 DeepSeek `/chat/completions` 发送正确模型、Bearer 认证和非流式请求。
2. `AiClient.stream()` 能解析 DeepSeek 的 SSE token 和 `[DONE]`。
3. `AgentModelRegistry` 为 DeepSeek 返回并应用 `deepseek-v4-flash`。
4. `/api/agent/status` 正确报告 DeepSeek Provider、模型和真实模型启用状态。
5. 原有测试全部通过。

人工验收：

1. Docker 中 MySQL、Redis 健康。
2. 本机 FastAPI 在 `127.0.0.1:8080` 启动。
3. 使用学生账号发送普通问题后收到 DeepSeek 的流式回复。
4. 状态接口显示 `deepseek` 和 `deepseek-v4-flash`。
5. 管理端知识库状态显示向量检索关闭，BM25 检索可用。

## 约束说明

当前工作目录没有 `.git` 元数据，因此本设计文档不会创建 Git commit。任何真实 `.env`、API Key、token 或证书都不在本次修改范围内。
