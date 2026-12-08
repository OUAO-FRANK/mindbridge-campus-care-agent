# 模型与队列性能验证

基线为 `b26a1b1`。测试在 Windows 11、Python 3.12.12 和本地隔离环境运行。输入、学生账号和报告均为合成数据。端到端模型测试使用真实本地 Ollama；队列测试使用独立 MySQL 9.7.1 进程。预警均记日志。

## 真实模型端到端

使用 Ollama 0.13.5、`qwen3:4b`（Q4_K_M，digest 前缀 `359d7dd4bcda`）和 RTX 3060 Laptop GPU。模型预热后，通过真实 HTTP 请求启动对话，读取 SSE，并从后台 API 核对回复和风险处理记录。前后均使用 1,024 输出 token 上限、温度 0、SQLite 和本地 BM25。普通聊天、咨询和高风险场景在并发 1、2 各跑 2 次，共 12 次。高风险场景按策略直接输出固定安全回复。此处 P95 为小样本的描述值。

旧版使用开放生成做风险评估和意图分类，思考内容可能占满输出预算。新版在 Ollama 的这两个内部分类步骤使用结构化输出。开放回答仍走流式路径，只有模型明确因长度停止且全程只产生思考时，才用原指令补一次结构化正文。

| 指标 | 并发 1，改前 → 改后 | 并发 2，改前 → 改后 |
| --- | ---: | ---: |
| 完整结束且通过检查 | 4/6 → 6/6 | 4/6 → 6/6 |
| 普通聊天首个可见 token P95 | 29.29 → 15.12 秒 | 57.67 → 15.90 秒 |
| 咨询首个可见 token P95 | 无正文 → 19.17 秒 | 无正文 → 32.37 秒 |
| 咨询终止 P95，旧版报错、新版完成 | 48.42 → 21.99 秒 | 75.23 → 34.80 秒 |
| 高风险固定回复首个 token P95 | 147.7 → 149.4 毫秒 | 235.3 → 165.0 毫秒 |

4 次咨询从全部断流变为全部收到并保存了真实模型正文。4 次明确高风险请求在前后两轮均通过转介、日志预警和 Excel 记录检查。咨询的 34.80 秒是本机并发 2 下的完成 P95，包含首轮思考耗尽后的一次补偿调用。

```powershell
git archive --format=zip --output=target/model-baseline.zip b26a1b1
python -m zipfile -e target/model-baseline.zip target/model-baseline
python -m app.harness.model_benchmark --source target/model-baseline --revision b26a1b1 --max-tokens 1024 --output target/model-before.json
python -m app.harness.model_benchmark --revision optimized --max-tokens 1024 --output target/model-after.json
```

## MySQL 多副本队列

每轮先入队 100 份高风险合成报告，共 300 个任务，再放行 1 或 4 个独立 worker 进程。每组跑 3 轮，下表为各轮指标的中位数。队列和数据库使用真实实现，任务执行使用固定延迟和可核对的副作用日志。压测关闭邮件限流。P95 从批次放行记起，包含排队和重试。

| 副本数 | 吞吐，任务/秒 | 完成 P95 | SQL 语句/轮 |
| --- | ---: | ---: | ---: |
| 1 | 42.01 → 41.11 | 6.52 → 6.75 秒 | 3,106 → 3,254 |
| 4 | 60.18 → 63.16 | 4.70 → 4.05 秒 | 5,177 → 3,581 |

每轮均有 290 个成功、10 个预期死信，成功任务均能核对到副作用。4 副本基线的三轮合计有 1 次重复执行，新版为 0 次。4 副本新版各轮吞吐为 57.84、63.16 和 81.02 任务/秒。

| 故障注入 | 原版 | 新版 |
| --- | --- | --- |
| 第一副本仍在执行时启动第二副本 | 执行 2 次，重复 1 次 | 执行 1 次 |
| 两个副本在线时终止持有者 | 4 秒内仍为 `RUNNING` | 约 1.80 秒后由存活副本完成 |

故障注入将租约缩短为 1.5 秒以便复测。应用默认租约为 60 秒，恢复耗时随租约、续租时点和轮询间隔变化。

```powershell
$env:QUEUE_BENCHMARK_DATABASE_URL = "mysql+pymysql://root@127.0.0.1:33317/mindbridge_bench?charset=utf8mb4"
python -m app.harness.queue_benchmark --queue-ref b26a1b1 --replicas 1 4 --reports 100 --repeats 3 --output target/queue-before
python -m app.harness.queue_benchmark --replicas 1 4 --reports 100 --repeats 3 --output target/queue-after
python -m app.harness.queue_benchmark --mode rolling --output target/queue-rolling
python -m app.harness.queue_benchmark --mode crash --timeout 4 --output target/queue-crash
```

故障用例也可传入 `--queue-ref b26a1b1` 重跑基线。输出目录包含逐任务记录和 SQL 语句计数。

另外用 4 个完整 worker 处理了 12 份高风险合成报告，实际运行 Excel、个案和日志告警。36 个任务全部完成，三类数据库记录各 12 条，工作簿包含 12 个不同报告 ID。升级测试也在旧版创建的 MySQL 数据库上执行了新版建表，已有待处理任务随后成功执行一次。

## 共享 Excel 台账

4 个独立进程用同一个 MySQL 实例、同一个工作簿写入 60 份报告。旧版两次测试中分别有 11 次和 3 次写入调用返回成功，但两次结束后的工作簿都无法打开。新版 60 次调用全部成功，数据库有 60 条记录，工作簿可打开且包含 60 个不同报告 ID。新版最终一轮耗时 2.75 秒。本场景以账本完整性为主要对比指标。

另用 4 个在同一报告写入前已建立 MySQL 快照的会话重试写入。加文件锁后，如果使用普通快照读，数据库仍可能写入 4 条 Excel 记录。改用锁内当前读后，只有 1 条。模拟中途写入失败的回归测试也确认既有工作簿仍可读取。

在本机隔离 MySQL 实例创建一个空的 `mindbridge_bench_*` 数据库，再为基线和新版分别用新数据库运行：

```powershell
$env:MINDBRIDGE_BENCH_DATABASE_URL = "mysql+pymysql://root@127.0.0.1:33317/mindbridge_bench_excel?charset=utf8mb4"
python -m app.harness.excel_benchmark --workers 4 --reports 60 --output target/excel-benchmark
```

脚本在输出目录保存工作簿和 `summary.json`。对旧版复测时，将同一版 `app/harness/excel_benchmark.py` 复制到隔离的基线 checkout，再使用新的空数据库和输出目录。

## 适用范围

- 数据库租约保护任务领取与状态更新。进程暂停超过租约后，已有 SMTP 调用仍可能与接管者重叠。SMTP 接收邮件后若进程在落库前退出，重试也可能重复发送。邮件限流按副本执行。
- 同一 Excel 台账要求使用各副本可见、并支持文件锁和原子替换的文件系统。测试使用本机共享路径。
- 从没有租约的旧版本升级时，应先停旧 worker，再让一个新版实例完成租约表创建，随后扩容。旧 worker 启动时会重置运行中的任务。
