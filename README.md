# MindBridge Campus Care

校园心理支持智能体演示项目，展示 FastAPI、基于黑板的事件驱动多 Agent 协调、混合 RAG、风险安全策略、异步工具队列和管理员观察台。

> 这是研究与演示项目，不是医疗诊断、危机干预或专业心理咨询服务。默认账号、数据库和邮件配置只适用于本地开发；生产部署必须关闭演示账号、替换所有默认凭据、使用 TLS，并由合规人员确定数据保留与人工处置流程。

## Windows 离线演示

在仓库根目录使用 PowerShell。演示使用 SQLite、Mock AI 和本地 BM25，学生端与管理员端可通过首页进入。

```powershell
python -m venv .venv
& .venv/Scripts/python.exe -m pip install -r requirements.txt
$env:APP_ENV = "demo"
$env:DEMO_USERS_ENABLED = "true"
$env:AI_PROVIDER = "mock"
$env:DATABASE_URL = "sqlite:///./mindbridge-demo.sqlite3"
$env:REDIS_URL = ""
$env:KNOWLEDGE_VECTOR_ENABLED = "false"
$env:KNOWLEDGE_VECTOR_REQUIRED = "false"
$env:ALERT_EMAIL_DELIVERY_MODE = "log"
& .venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8080
```

打开 [本地首页](http://127.0.0.1:8080)。演示账号为 `student / student123` 和 `admin / admin123`。Windows 上启用这版 Chroma 时请使用 64 位 Python 3.11 创建虚拟环境。

## 公开展示入口

- 架构与数据流：[docs/public-architecture.md](docs/public-architecture.md)
- 安全与隐私边界：[docs/security-and-privacy.md](docs/security-and-privacy.md)
- 本地配置模板：[.env.example](.env.example)
- 后端测试运行 `python -m unittest discover -s tests`，前端回归运行 `node --test tests/frontend.test.cjs`。

## 项目状态

- 已实现：事件驱动任务认领、硬规则优先的风险判断、混合 RAG、学生安全视图、管理员观察台、工具队列重试/死信、请求 `turnId` 幂等。
- 队列 worker 支持多个进程共享 MySQL，通过数据库租约领取和恢复任务。部署时给各副本配置同一数据库和可跨进程加锁的台账路径。
- 数据边界：管理员接口默认返回脱敏会话内容；原始聊天仍会写入业务数据库，部署时必须配置访问控制、保留期限和删除流程。

### 环境边界

本地演示使用 `APP_ENV=development` 和 `DEMO_USERS_ENABLED=true`。生产环境必须设置：

```env
APP_ENV=production
DEMO_USERS_ENABLED=false
DATABASE_URL=<non-default-database-url>
```

应用启动时会拒绝生产环境中的演示账号和默认数据库凭据。

## 核心能力

- 学生端 SSE 流式聊天，前端可展示打字机式输出。
- Basic Auth 登录，支持学生和管理员角色隔离。
- 事件驱动多 Agent 协作 runtime：Coordinator、Understanding、Safety、Context、Response 通过共享黑板、任务认领和安全审查协作。
- 动态路由先完成风险评估。普通聊天直接生成回复，咨询与中风险对话按需检索，确认高风险时发送内置的中英文安全回复。
- Chroma 向量 RAG 知识库：支持 Markdown、txt、PDF 文件上传，自动切块，使用 `text-embedding-3-small` 写入向量库，并与 BM25 关键词召回融合后进入本地 reranker；向量不可用时保留本地 BM25 + 词面检索兜底。
- 心理风险评估：高风险词典优先、LLM JSON 评估、关键词兜底。
- 后台报告：记录情绪标签、情绪分数、风险等级、置信度和摘要，但学生端不展示后台评估结果。
- 数据闭环支持 MySQL 和 SQLite。高风险报告先写入数据库，默认在 SSE 开始前尝试持久化台账、个案和预警任务。任务入队失败时记录错误并继续发送安全回复，同一轮重试会补入队列。
- 本地微调模型接入：支持通过 Ollama 加载 `mindbridge-qwen2.5-7b-ft-q4_k_m.gguf`。
- OpenAI-compatible API 接入：也可切换到云端模型。
- MCP 工具服务：暴露 Excel 报告写入和风险通知工具，后端高风险后处理通过 MCP client 调用这些工具。
- RAG 评测：Recall@K、Precision@K、MRR、NDCG@K、HitRate。

## 技术栈

```text
语言：Python
Web 框架：FastAPI
服务运行：Uvicorn / ASGI
数据库：MySQL，SQLAlchemy ORM，PyMySQL 驱动
短期记忆：Redis
配置管理：pydantic-settings，.env
AI 接入：Ollama，本地微调 GGUF 模型，OpenAI-compatible API，Mock Provider
Agent 编排：事件驱动黑板协作 runtime
RAG：本地知识库切块、OpenAI Embeddings、Chroma 向量库、BM25、分数融合、本地 reranker、上下文扩展
流式输出：Server-Sent Events
文档解析：pypdf
Excel 台账：openpyxl
邮件预警：SMTP / smtplib
前端：原生 HTML / CSS / JavaScript
认证：Basic Auth
工具协议：MCP
```

Agent runtime 的入口位于 `app/agents/event_driven_runtime.py`。共享返回类型定义在 `app/agents/result.py`。RAG 使用带版本号的 BM25 倒排索引，混合模式按倒数排名融合 Chroma 与 BM25 候选，再做本地重排和来源去重。可选向量服务不可用时回退到词面检索。

## 目录结构

```text
app/
├── agents/          # 事件驱动多 Agent runtime
├── api/             # FastAPI 路由
├── core/            # 配置、数据库、安全、启动初始化
├── knowledge/       # 内置校园心理知识库
├── mcp_tools/       # MCP 工具服务
├── models/          # SQLAlchemy 实体
├── rag_eval/        # RAG 评测脚本和数据集
├── schemas/         # Pydantic DTO
├── services/        # AI、聊天、知识库、评估、报告、工具服务
└── static/          # 原生前端页面

models/mindbridge-qwen2.5-7b-ft/
├── Modelfile        # Ollama 模型定义
└── README.md        # GGUF 模型放置说明

scripts/
├── run-dev.sh
├── start-ollama.sh
├── create-finetuned-model.sh
└── package-release.sh
```

## Agent loop

每轮对话默认进入事件驱动多 Agent 协作 runtime。Coordinator 维护共享黑板和任务板，专业 Agent 根据能力和置信度认领任务，发布 artifact，再由安全审查和最终采纳机制收敛输出：

```text
TURN_STARTED
-> CoordinatorAgent 创建任务
-> UnderstandingAgent / SafetyAgent / ContextAgent / ResponseAgent 认领任务并发布 artifact
-> SafetyAgent 审查候选回复
-> CoordinatorAgent FINAL_ACCEPTED
-> SSE 流式输出
```

各 Agent 分工：

- `CoordinatorAgent`：维护任务板、预算、安全门槛、冲突仲裁和最终采纳。
- `UnderstandingAgent`：判断 `CHAT / CONSULT / RISK`，发布 intent artifact。
- `SafetyAgent`：独立评估风险，必要时发布 `SAFETY_OVERRIDE`，并审查候选回复。
- `ContextAgent`：按需聚合 Redis / MySQL 记忆、RAG 检索结果和 Skill 约束。
- `ResponseAgent`：根据黑板 artifact 生成候选回复 prompt，等待安全审查和采纳。

## 安装依赖

```bash
pip install -r requirements.txt
```

`requirements.txt` 已包含：

```text
chromadb
pymysql
redis
```

`AGENT_FRAMEWORK` 仍会读取环境变量，但当前只支持 `event_driven_multi_agent`。历史值或未知值会在状态接口中标记为 fallback，并实际使用事件驱动 runtime。

## Windows 本地 DeepSeek 快速启动

本地模式使用 Windows 上的 Python 运行 FastAPI，MySQL 和 Redis 由 Docker Compose 提供，聊天模型使用 DeepSeek `deepseek-v4-flash`，不需要安装或启动 Ollama。

首次运行时创建虚拟环境并安装本地依赖：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-local-deepseek.txt
```

`requirements-local-deepseek.txt` 不安装 Chroma。DeepSeek API 不提供本项目所需的 embeddings 接口，本地模式会关闭向量检索并使用 BM25 + 本地 reranker。

在当前 PowerShell 会话设置 DeepSeek Key，然后启动：

```powershell
$env:DEEPSEEK_API_KEY="你的_API_Key"
.\scripts\run-local-deepseek.ps1
```

脚本会先启动 Docker 中的 MySQL 和 Redis，再在 `127.0.0.1:8080` 启动 FastAPI。Key 只从环境变量或本机 `.env` 读取；不要把真实 Key 写入代码、`.env.example` 或提交到版本库。

打开：

```text
http://127.0.0.1:8080
```

默认账号：

```text
student / student123
admin / admin123
```

检查模型状态：

```powershell
curl.exe -u student:student123 http://127.0.0.1:8080/api/agent/status
```

应看到 `provider` 为 `deepseek`、`model` 为 `deepseek-v4-flash`。停止 FastAPI 后，可按需停止本地数据服务：

```powershell
docker compose stop mysql redis
```

## MySQL 和 Redis 配置

系统默认使用 MySQL 保存完整业务数据和完整聊天消息，使用 Redis 保存短期对话记忆。启动服务前先创建数据库：

```sql
CREATE DATABASE mindbridge DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'mindbridge'@'%' IDENTIFIED BY 'mindbridge';
GRANT ALL PRIVILEGES ON mindbridge.* TO 'mindbridge'@'%';
FLUSH PRIVILEGES;
```

`.env` 中配置连接：

```env
DATABASE_URL=mysql+pymysql://mindbridge:mindbridge@127.0.0.1:3306/mindbridge?charset=utf8mb4
REDIS_URL=redis://127.0.0.1:6379/0
REDIS_MEMORY_TTL_SECONDS=86400
REDIS_MEMORY_MAX_MESSAGES=40
```

完整聊天记录写入 MySQL 的 `chat_sessions`、`chat_messages` 等表。Redis 只保存每个会话最近 `REDIS_MEMORY_MAX_MESSAGES` 条短期上下文，并通过 `REDIS_MEMORY_TTL_SECONDS` 自动过期。

## 

默认账号：

```text
student / student123
admin / admin123
```

## Docker Compose 一键启动

仓库提供 `Dockerfile` 和 `docker-compose.yml`，会启动：

- `mysql`：MySQL 8.4，容器内端口 `3306`，宿主机映射 `13306`
- `redis`：Redis 7，容器内端口 `6379`，宿主机映射 `16379`
- `app`：MindBridge FastAPI 服务，宿主机端口 `8080`

默认配置会让应用容器访问宿主机 Ollama：

```bash
docker compose up -d --build
```

如果 Ollama 已经有下列模型，容器即可使用真实本地聊天模型链路：

```text
mindbridge-qwen2.5-7b-ft:latest
```

## Chroma 向量库与快照

应用启动时会同步 `app/knowledge/*.md` 内置默认知识库到数据库。当前默认文档覆盖校园心理支持总则、风险等级策略、焦虑恐慌、情绪低落、睡眠作息、学业压力、考试季、人际关系、新生适应、咨询转介和隐私边界等主题；如果默认 md 内容发生变化，重启后对应来源会按当前切块规则刷新入库。

混合检索使用 Chroma 的 `text-embedding-3-small` 语义候选及本地 BM25 候选。两路候选按配置权重做倒数排名融合，再进入本地重排。未配置 `OPENAI_API_KEY`、缺少 `chromadb` 或向量调用失败时，可回退到 BM25 与词面重排。

```env
OPENAI_API_KEY=你的_API_Key
OPENAI_EMBEDDING_MODEL=text-embedding-3-small
KNOWLEDGE_VECTOR_ENABLED=true
KNOWLEDGE_VECTOR_REQUIRED=false
KNOWLEDGE_CANDIDATE_K=16
KNOWLEDGE_HYBRID_VECTOR_WEIGHT=0.65
KNOWLEDGE_HYBRID_BM25_WEIGHT=0.35
KNOWLEDGE_RERANK_ENABLED=true
CHROMA_PERSIST_DIR=data/chroma
CHROMA_SNAPSHOT_DIR=data/chroma-snapshots
```

管理员接口：

```bash
curl -u admin:admin123 http://127.0.0.1:8080/api/admin/knowledge/status
curl -u admin:admin123 -X POST http://127.0.0.1:8080/api/admin/knowledge/rebuild-vector
curl -u admin:admin123 -X POST http://127.0.0.1:8080/api/admin/knowledge/backup
```

当 `KNOWLEDGE_VECTOR_REQUIRED=false` 时，如果 Chroma 或 embedding 服务不可用，系统会降级到本地 BM25 + 词面 rerank；设为 `true` 则启动或检索失败时直接暴露错误。

## 工具队列、限流与死信

心理报告生成后，工具链不会阻塞学生端流式回复，而是写入 `tool_jobs` 队列表：

```text
EXCEL_REPORT
CASE_CREATE -> ALERT_SEND
```

Excel 写入由跨进程文件锁串行化，并在完整写出后原子替换台账。队列只按执行池的空闲容量领取任务，在途任务持续续租。失败任务会按延迟重试，耗尽 `TOOL_QUEUE_MAX_ATTEMPTS` 后进入死信。邮件限流按副本执行。

滚动重启验证使用同一新版 worker。首次从旧队列实现升级时，先停止旧 worker，再启动使用租约的版本。真实模型与多进程压测的命令和数据见 [性能验证](docs/performance-validation.md)。

```env
TOOL_QUEUE_ENABLED=true
TOOL_QUEUE_EXCEL_WORKERS=1
TOOL_QUEUE_EMAIL_WORKERS=2
ALERT_EMAIL_RATE_LIMIT_PER_MINUTE=30
ALERT_EMAIL_DELIVERY_MODE=log
```

`ALERT_EMAIL_DELIVERY_MODE=log` 适合本地演示；生产发邮件时改为 `smtp` 并配置 SMTP。

## 邮件预警配置

高风险消息会触发心理报告，并由后端通过 MCP 工具调用完成 Excel 台账写入和邮件预警。发送邮件前需要在 `.env` 中配置 SMTP：

```env
SMTP_HOST=smtp.example.com
SMTP_PORT=587
SMTP_USERNAME=your-account@example.com
SMTP_PASSWORD=your-smtp-password
SMTP_USE_TLS=true
SMTP_USE_SSL=false
ALERT_EMAIL_FROM=your-account@example.com
ALERT_EMAIL_TO=counselor@example.com,admin@example.com
ALERT_EMAIL_SUBJECT_PREFIX=[MindBridge 高风险预警]
```

未配置 SMTP 或收件人时，系统不会中断聊天流程，但会在 `alert_records` 中写入 `FAILED` 记录，提示缺少的配置项。

## 接入本地微调 GGUF 模型

Python 版默认预留本地模型名：

```text
mindbridge-qwen2.5-7b-ft:latest
```

模型目录：

```text
models/mindbridge-qwen2.5-7b-ft/
```

需要放入的 GGUF 权重：

```text
models/mindbridge-qwen2.5-7b-ft/mindbridge-qwen2.5-7b-ft-q4_k_m.gguf
```

如果本机已经有其他位置的 GGUF 模型文件，可以通过 `UPSTREAM_GGUF` 指定路径并建立软链接：

```bash
UPSTREAM_GGUF=/path/to/mindbridge-qwen2.5-7b-ft-q4_k_m.gguf ./scripts/create-finetuned-model.sh
```

创建 Ollama 模型：

```bash
./scripts/create-finetuned-model.sh
```

启动 Ollama：

```bash
./scripts/start-ollama.sh
```

启动 Python 服务：

```bash
AI_PROVIDER=ollama ./scripts/run-dev.sh
```

查看模型接入状态：

```bash
curl -u student:student123 http://127.0.0.1:8080/api/agent/status
```

返回结果中的 `finetunedModel.ggufExists` 和 `finetunedModel.modelfileExists` 会显示模型资产是否就绪。
同时 `agentFramework.active` 会显示当前实际使用的 Agent 编排框架：

```text
event_driven_multi_agent
```

## 接入 OpenAI-compatible API

```bash
AI_PROVIDER=openai \
OPENAI_API_KEY=你的_API_Key \
OPENAI_MODEL=gpt-4o-mini \
OPENAI_EMBEDDING_MODEL=text-embedding-3-small \
uvicorn app.main:app --host 127.0.0.1 --port 8080
```

知识库向量检索也使用同一个 `OPENAI_API_KEY` 调用 embeddings API。相关配置：

```env
KNOWLEDGE_VECTOR_ENABLED=true
KNOWLEDGE_VECTOR_REQUIRED=false
OPENAI_EMBEDDING_MODEL=text-embedding-3-small
KNOWLEDGE_CANDIDATE_K=16
KNOWLEDGE_HYBRID_VECTOR_WEIGHT=0.65
KNOWLEDGE_HYBRID_BM25_WEIGHT=0.35
KNOWLEDGE_RERANK_ENABLED=true
CHROMA_PERSIST_DIR=data/chroma
CHROMA_COLLECTION_NAME=mindbridge_knowledge
```

当 `KNOWLEDGE_VECTOR_REQUIRED=false` 时，系统可回退到本地 BM25 与词面重排。需要强制使用 Chroma 时，设置 `KNOWLEDGE_VECTOR_REQUIRED=true`。

## 调用示例

学生流式聊天：

```bash
curl -N -u student:student123 \
  -H 'Content-Type: application/json' \
  -d '{"message":"我最近很焦虑，晚上总是睡不着"}' \
  http://127.0.0.1:8080/api/chat/stream
```

高风险示例，会触发心理报告、风险个案创建和预警工具计划；Excel 保留为台账输出，邮件/log 是预警通道之一：

```bash
curl -N -u student:student123 \
  -H 'Content-Type: application/json' \
  -d '{"message":"我不想活了，感觉撑不下去了"}' \
  http://127.0.0.1:8080/api/chat/stream
```

管理员查看报告：

```bash
curl -u admin:admin123 http://127.0.0.1:8080/api/admin/reports
```

管理员追加知识库：

```bash
curl -u admin:admin123 \
  -H 'Content-Type: application/json' \
  -d '{"source":"sleep-guide","content":"失眠时可先固定起床时间，减少睡前屏幕刺激，必要时联系校心理中心。"}' \
  http://127.0.0.1:8080/api/admin/knowledge
```

导入知识库会更新 SQL 分块和知识库版本。应用启动时创建版本表并校验 Chroma 索引，普通检索只接受与 SQL 分块一致的向量命中。修复向量索引也可使用管理端的重建入口。

### 离线检索基准

以下是首次检索重构的基准，对比 `fb7013b` 和 `3fe5548`。两版使用同一组 60 道内置题和来源标注，在 SQLite 与纯 BM25 模式下取 Top 4。

| 指标 | 原版 | 重构后 |
| --- | ---: | ---: |
| Recall@4 | 85.0% | 91.7% |
| Precision@4 | 21.25% | 22.92% |
| nDCG@4 | 0.736 | 0.759 |
| 热检索 P95，34 个内置分块 | 38.31 ms | 1.06 ms |
| 热检索 P95，额外加入 5,000 个合成干扰分块 | 555.05 ms | 1.46 ms |
| 首次检索，含额外分块 | 401.88 ms | 316.43 ms |

检索计时包含 SQL 查询和重排，评测数据使用公开的内置用例。延迟表覆盖本机离线检索，学生端端到端耗时还取决于模型、数据库和网络。自定义样本须用 `expectedSources` 标注至少一个来源。重复来源仅首次计为相关，`expectedTerms` 用于阅读用例。

```powershell
python -m app.rag_eval.benchmark --output target/retrieval-benchmark.json
python -m app.rag_eval.benchmark --extra-chunks 5000 --rounds 1 --output target/retrieval-benchmark-large.json
```

混合召回参考 [Haystack 的倒数排名融合](https://docs.haystack.deepset.ai/docs/advanced-rag-agent)，来源级召回口径参考 [Ragas 的 ID 召回](https://docs.ragas.io/en/latest/concepts/metrics/available_metrics/context_recall/)。

## RAG 评测

```bash
AI_PROVIDER=mock python -m app.rag_eval.runner
```

评测报告输出到：

```text
target/rag-eval-report.json
```

## 单元测试

当前 `tests/` 里的基础回归用例使用 Python 标准库 `unittest`，不依赖 `pytest`：

```bash
python -m unittest discover -s tests
```

## Agent Runtime Harness

线上对话通过 `MindBridgeAgentHarness` 组织一次 Agent run。Harness 不改变事件驱动 runtime 内部的多 Agent 协作方式，而是在外层统一管理：

- 输入脱敏和 session 解析。
- Agent runtime 调用和多 Agent 协作结果接入。
- 心理报告落库和工具计划生成。
- 学生与助手消息持久化。
- Agent steps、知识召回、风险结果等 trace 数据输出。

因此 HTTP 层只负责认证和 SSE 流式输出，Agent 后处理逻辑集中在 runtime harness 内。

## Engineering Harness

项目提供一键工程 harness，用 mock AI、临时 SQLite、内存短期记忆和本地输出验证核心链路：

- Risk Safety Harness：高风险识别、报告生成、后台元数据不外显、工具队列入队。
- Agent Routing Harness：通过 `MindBridgeAgentHarness` 验证 CHAT / CONSULT / RISK 路由和多 Agent 步骤。
- Standard Skills Harness：验证 `skills/*/SKILL.md` 标准 Skill 加载、选择逻辑和交接摘要模板渲染。
- RAG Harness：基于内置评测集验证 Recall@K、MRR、NDCG 和 HitRate。
- API Harness：健康检查、认证授权、SSE 聊天、管理员知识库接口。
- Tool Queue Harness：Excel / case / alert 依赖、幂等、限流和 dead letter。

```bash
python3 -m app.harness.runner
```

报告输出到：

```text
target/harness/harness-report.json
target/harness/rag-eval-report.json
```

## MCP 工具服务

MCP Python 包建议使用 Python 3.10 或 3.11 安装运行。

```bash
python -m app.mcp_tools.server
```

业务后端触发报告后处理时，默认通过异步工具队列复用同一套工具实现；关闭队列后会作为 MCP client 通过 stdio 启动同一个 MCP server。

暴露工具：

- `mindbridge_excel_report`
- `mindbridge_case_create`
- `mindbridge_alert_send`
- `mindbridge_alert_ack`
- `mindbridge_case_note_add`
- `mindbridge_alert_notify`

内置标准 Skills 位于 `skills/*/SKILL.md`，运行时由 `MindBridgeSkillRegistry` 加载：

- `supportive_response_baseline`：心理咨询与风险回复的基础共情、边界和学生端表达规则。
- `high_risk_safety_plan`：高风险时引导模型优先完成短期安全计划。
- `anxiety_grounding_support`：焦虑、惊恐、崩溃场景的稳定化和 grounding 指引。
- `sleep_routine_support`：失眠、睡眠节律紊乱场景的安全睡眠建议。
- `academic_stress_planning`：考试、作业、论文、绩点压力的下一步拆解。
- `referral_resource_guidance`：校内心理中心、辅导员、可信任支持人和紧急资源转介。
- `counselor_handoff_summary`：生成给辅导员/管理员看的个案交接摘要模板。
