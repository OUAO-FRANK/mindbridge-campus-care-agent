# Public Architecture

## Four Layers

```mermaid
flowchart LR
    API[FastAPI routes / SSE] --> APP[Application orchestration\nMindBridgeAgentHarness]
    APP --> DOMAIN[Domain policies\nSafety / assessment / tool governance]
    APP --> RUNTIME[Claim-based event-driven runtime\nappend-only blackboard]
    DOMAIN --> ADAPTERS[Infrastructure adapters]
    RUNTIME --> ADAPTERS
    ADAPTERS --> DB[(MySQL / SQLite)]
    ADAPTERS --> REDIS[(Redis short-term memory)]
    ADAPTERS --> AI[Ollama / OpenAI-compatible / DeepSeek]
    ADAPTERS --> RAG[Chroma + BM25 + local reranker]
    ADAPTERS --> MCP[MCP tool server]
```

### API layer

Routes authenticate the request, enforce student/admin boundaries, validate request sizes, and return stable DTOs or SSE events. They do not own risk decisions or persistence workflows.

### Application orchestration

`MindBridgeAgentHarness` owns one chat turn: input sanitization, session resolution, runtime invocation, idempotent message/report/trace persistence, and tool planning. A client-provided `turnId` is reused for safe retries.

### Domain policies

Safety hard guards run before model assessment. Tool governance authorizes Excel, case, and alert actions by risk level. Risk cases move through an explicit state machine and record acknowledgement/resolve notes.

### Infrastructure adapters

AI providers, embedding, Redis, MCP, SQLAlchemy, Chroma, and Excel/email integrations remain replaceable adapters. `app/core/ports.py` documents the capability contracts used by the application layer.

## Runtime semantics

The runtime is event-driven in its coordination model: agents claim open tasks, publish immutable artifacts, and the coordinator accepts a response only after a SafetyAgent review. The current implementation executes claims sequentially inside one process; it should not be described as a distributed or parallel actor system.

## Reliability boundaries

- `ToolJob(report_id, kind)` is unique and queue insertion is idempotent.
- Pending jobs are claimed with a conditional database update, so two workers cannot both transition the same pending row to `RUNNING`.
- Failed jobs retry with backoff and become dead letters after the configured attempt limit.
- The default worker is process-local. External queueing or distributed locking is required before horizontal scaling.
