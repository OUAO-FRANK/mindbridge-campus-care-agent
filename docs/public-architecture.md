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

Routes authenticate the request, enforce student/admin boundaries, validate request sizes, and return DTOs or SSE events. A synchronous worker prepares the turn before the response starts. After successful generation, assistant-message persistence opens a short-lived database session. A failed stream emits an error event and leaves the partial response out of the transcript.

### Application orchestration

`MindBridgeAgentHarness` owns input sanitization, session resolution, runtime invocation, message/report/trace persistence, and tool planning. A per-user turn reservation, the user message, any report, and the trace commit together. A retry can recover its session and replay a completed answer from SQL. Reusing the identifier for a different message or session returns HTTP 409.

### Domain policies

Safety hard guards evaluate the original input before model assessment. Non-crisis turns can carry bounded, sanitized conversation history. Confirmed high-risk turns bypass knowledge retrieval and stream a built-in safety response without a generation call. With the queue enabled, the application saves the report and attempts to enqueue follow-up work before streaming. It logs enqueue failures and retries the job insertion when the turn is retried.

### Infrastructure adapters

AI providers, embedding, Redis, MCP, SQLAlchemy, Chroma, and Excel/email integrations remain replaceable adapters. `app/core/ports.py` documents the capability contracts used by the application layer.

Knowledge imports commit the corpus revision with the chunk replacement. Each process caches the BM25 postings for a revision, so warm queries read a single revision row and score matching postings. The SQL corpus is authoritative. Chroma results with stale identifiers, source metadata or contents are discarded, and startup reconciles the persistent collection. Vector imports and index repair use bounded batches. Administrators can create a snapshot through the backup endpoint. Hybrid queries fuse rank positions before reranking and spread results across sources.

## Runtime semantics

The runtime is event-driven in its coordination model: agents claim open tasks, publish immutable artifacts, and the coordinator accepts a response only after a SafetyAgent review. The current implementation executes claims sequentially inside one process; it should not be described as a distributed or parallel actor system.

## Reliability boundaries

- `ToolJob(report_id, kind)` is unique and queue insertion is idempotent.
- Workers claim only as many jobs as their execution pools can accept. MySQL skips rows locked by other workers. SQLite uses a conditional update.
- Each running job has a database lease and an ownership token. Workers renew active leases and recover expired jobs. Final status changes require the current token.
- Failed jobs retry with backoff and become dead letters after the configured attempt limit. Jobs with a failed terminal dependency also move to the dead-letter queue.
- Workers coordinate across processes that share the same database. Replicas that write one Excel ledger need a shared filesystem that honors file locking and atomic replacement. Email rate limits apply per worker replica. An SMTP call can overlap a replacement worker after lease expiration, and a crash after acceptance can still cause a retry.
