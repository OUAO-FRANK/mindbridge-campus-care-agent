"""Exercise real tool queue workers in independent processes against disposable databases."""

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import platform
import subprocess
from threading import Event, Lock
import time
from types import ModuleType
from uuid import uuid4

from sqlalchemy import create_engine, event, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.core.database import Base
from app.core.enums import ToolJobKind, ToolJobStatus
from app.models.entities import ChatSession, DeadLetterRecord, PsychologicalReport, ToolJob, UserAccount
from app.services import tool_queue


DELAYS = {"EXCEL_REPORT": 0.005, "CASE_CREATE": 0.002, "ALERT_SEND": 0.003}
TERMINAL = {ToolJobStatus.SUCCESS.value, ToolJobStatus.DEAD.value}


def _queue_module(source):
    if source is None:
        return tool_queue
    module = ModuleType("queue_benchmark_baseline")
    exec(compile(source, "<baseline tool_queue.py>", "exec"), module.__dict__)
    return module


def _worker(url, source, directory, gate, ready, stop, release, mode, poll, lease):
    engine = create_engine(url)
    statements = 0

    @event.listens_for(engine, "before_cursor_execute")
    def count_statements(*_):
        nonlocal statements
        statements += 1

    module = _queue_module(source)
    module.SessionLocal = sessionmaker(bind=engine, autoflush=False)
    config = Settings(
        _env_file=None, tool_queue_poll_interval_seconds=poll, tool_queue_lease_seconds=lease,
        tool_queue_retry_delay_seconds=0.025, alert_email_rate_limit_per_minute=0,
    )
    worker = module.ToolQueueWorker(config)
    log = Path(directory) / f"{os.getpid()}.jsonl"
    log_lock = Lock()
    started_execution = Event()
    dispatch = worker._dispatch_once

    def dispatch_rolling():
        if not started_execution.is_set():
            dispatch()

    def record(phase, job):
        with log_lock, log.open("a", encoding="utf-8") as out:
            out.write(json.dumps([phase, job.id, job.attempts, job.kind, os.getpid(), time.monotonic()]) + "\n")

    def execute(_db, job):
        started_execution.set()
        record("start", job)
        if mode == "rolling" or (mode == "crash" and job.attempts == 1):
            if not _await(release.exists, 30):
                raise TimeoutError("benchmark control event did not arrive")
        if mode == "load":
            time.sleep(DELAYS[job.kind])
            if job.kind == ToolJobKind.CASE_CREATE.value and job.report_id % 20 == 0:
                raise RuntimeError("synthetic permanent failure")
            if job.kind == ToolJobKind.EXCEL_REPORT.value and job.report_id % 10 == 0 and job.attempts == 1:
                raise RuntimeError("synthetic first-attempt failure")
        record("effect", job)

    worker._execute = execute
    if mode == "rolling":
        # Hold each replica's first execution open and leave lease maintenance running.
        worker._dispatch_once = dispatch_rolling
    ready.set()
    gate.wait()
    worker.start()
    (Path(directory) / f"{os.getpid()}.started").touch()
    while not stop.exists():
        time.sleep(0.01)
    worker.stop()
    worker.excel_executor.shutdown()
    worker.email_executor.shutdown()
    (Path(directory) / f"{os.getpid()}.sql").write_text(str(statements), encoding="utf-8")
    engine.dispose()


def _fresh_database(url, directory):
    if not url:
        return f"sqlite:///{(directory / 'queue.sqlite').as_posix()}"
    server = make_url(url)
    if (server.get_backend_name() != "mysql" or server.host not in {"127.0.0.1", "localhost"}
            or not (server.database or "").startswith("mindbridge_bench")):
        raise ValueError("Use a disposable localhost MySQL server and a mindbridge_bench database prefix")
    database = f"mindbridge_bench_{uuid4().hex[:12]}"
    admin = create_engine(server.set(database=None))
    with admin.connect() as db:
        db.exec_driver_sql(f"CREATE DATABASE {database} CHARACTER SET utf8mb4")
    admin.dispose()
    return server.set(database=database).render_as_string(hide_password=False)


def _enqueue(sessions, source, reports, single):
    with sessions.begin() as db:
        user = UserAccount(username="synthetic", display_name="Synthetic", password_hash="unused")
        db.add(user)
        db.flush()
        chat = ChatSession(public_id="benchmark", title="Synthetic benchmark", user_id=user.id)
        db.add(chat)
        db.flush()
        rows = [PsychologicalReport(
            user_id=user.id, session_id=chat.id, content="synthetic", intent="RISK", emotion="HIGH_RISK",
            emotion_score=4.0, risk_level="HIGH", confidence=0.9, summary="synthetic",
        ) for _ in range(reports)]
        db.add_all(rows)
        db.flush()
        ids = [row.id for row in rows]
    settings = Settings(_env_file=None)
    queue = _queue_module(source)
    with sessions() as db:
        service = queue.ToolQueueService(db, settings)
        for report_id in ids:
            service.enqueue_report(report_id, "LOW" if single else "HIGH")
    return reports if single else reports * 3


def _logs(directory, phase):
    records = []
    for path in directory.glob("*.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue  # A process may still be writing this line.
            if record[0] == phase:
                records.append(record)
    return records


def _await(check, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        outcome = check()
        if outcome:
            return outcome
        time.sleep(0.01)
    return None


@contextmanager
def _replicas(url, source, directory, args):
    context = mp.get_context("spawn")
    stop, release = directory / "stop", directory / "release"
    children = []

    def spawn():
        gate, ready = context.Event(), context.Event()
        process = context.Process(target=_worker, args=(
            url, source, directory, gate, ready, stop, release, args.mode, args.poll, args.lease,
        ))
        process.start()
        children.append(process)
        if not ready.wait(30):
            raise RuntimeError(f"replica {process.pid} failed to initialize")
        return process, gate

    try:
        yield spawn, release, children
    finally:
        release.touch()
        stop.touch()
        for child in children:
            child.join(10)
            if child.is_alive():
                child.kill()
                child.join()


def _run(args, source, directory, count):
    directory.mkdir(parents=True)
    url = _fresh_database(os.environ.get("QUEUE_BENCHMARK_DATABASE_URL"), directory)
    engine = create_engine(url)
    if engine.dialect.name == "sqlite":
        with engine.connect() as db:
            db.exec_driver_sql("PRAGMA journal_mode=WAL")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False)
    terminal = {}
    killed = None
    with _replicas(url, source, directory, args) as (spawn, release, children):
        if args.mode == "rolling":
            _, gate = spawn()
            total = _enqueue(sessions, source, 1, single=True)
            started = time.monotonic()
            gate.set()
            if not _await(lambda: _logs(directory, "start"), 10):
                raise RuntimeError("first replica did not claim the rolling test job")
            second, gate = spawn()
            gate.set()
            if not _await(lambda: (directory / f"{second.pid}.started").exists(), 10):
                raise RuntimeError("second replica did not start")
            _await(lambda: len(_logs(directory, "start")) > 1, args.lease * 1.5)
            release.touch()
        else:
            replicas = [spawn() for _ in range(count)]
            if args.mode == "crash":
                for _, gate in replicas:
                    gate.set()
                if not _await(lambda: all((directory / f"{p.pid}.started").exists() for p, _ in replicas), 10):
                    raise RuntimeError("crash test replicas did not start")
            started = time.monotonic()
            total = _enqueue(sessions, source, 1, single=True) if args.mode == "crash" else _enqueue(
                sessions, source, args.reports, single=False,
            )
            if args.mode == "load":
                started = time.monotonic()
                for _, gate in replicas:
                    gate.set()
            else:
                execution = _await(lambda: _logs(directory, "start"), 10)
                if not execution:
                    raise RuntimeError("no replica claimed the crash test job")
                killed = execution[0][4]
                crashed = next(p for p, _ in replicas if p.pid == killed)
                crashed.kill()
                crashed.join(10)
                crash_time = time.monotonic()

        def sample():
            with sessions() as db:
                rows = db.execute(select(ToolJob.id, ToolJob.status).where(ToolJob.status.in_(TERMINAL))).all()
            sample_time = time.monotonic()
            for job_id, _ in rows:
                terminal.setdefault(job_id, sample_time - started)
            return len(terminal) == total

        completed = bool(_await(sample, args.timeout))
        elapsed = time.monotonic() - started
        exit_codes = {str(child.pid): child.exitcode for child in children}
    with sessions() as db:
        jobs = db.execute(select(ToolJob.id, ToolJob.status, ToolJob.attempts, ToolJob.kind)).all()
        dead_letters = [list(row) for row in db.execute(select(DeadLetterRecord.job_id, DeadLetterRecord.reason))]
    engine.dispose()
    effects = Counter(record[1] for record in _logs(directory, "effect"))
    observed = sorted(terminal.values())
    return {
        "backend": engine.dialect.name, "server_version": engine.dialect.server_version_info,
        "mode": args.mode, "replicas": count, "replica_pids": list(exit_codes), "killed_pid": killed,
        "completed": completed, "total_jobs": total, "statuses": Counter(row.status for row in jobs),
        "elapsed_seconds": elapsed, "jobs_per_second": len(terminal) / elapsed,
        "p95_ms": observed[math.ceil(len(observed) * .95) - 1] * 1000 if observed else None,
        "crash_recovery_ms": (started + max(observed) - crash_time) * 1000 if killed and observed else None,
        "duplicate_effects": sum(count - 1 for count in effects.values()),
        "successful_jobs_without_effect": sum(row.status == "SUCCESS" and not effects[row.id] for row in jobs),
        "sql_statements_by_pid": {path.stem: int(path.read_text(encoding="utf-8")) for path in directory.glob("*.sql")},
        "jobs": [list(row) for row in jobs], "terminal_seconds_by_job": terminal, "dead_letters": dead_letters,
        "executions": _logs(directory, "start"), "effects": _logs(directory, "effect"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New directory for raw results and process logs")
    parser.add_argument("--queue-ref", help="Git ref supplying only the baseline queue module")
    parser.add_argument("--mode", choices=("load", "rolling", "crash"), default="load")
    parser.add_argument("--replicas", type=int, nargs="+", default=[1, 4])
    parser.add_argument("--reports", type=int, default=100)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--poll", type=float, default=0.025)
    parser.add_argument("--lease", type=float, default=1.5)
    parser.add_argument("--timeout", type=float, default=15)
    args = parser.parse_args()
    if min(args.replicas) < 1 or args.reports < 1 or args.repeats < 1:
        parser.error("replicas, reports and repeats must be positive")
    source = subprocess.check_output(
        ["git", "show", f"{args.queue_ref}:app/services/tool_queue.py"], encoding="utf-8",
    ) if args.queue_ref else None
    args.output.mkdir(parents=True)
    results = []
    for count in args.replicas if args.mode == "load" else [2]:
        for repeat in range(1, args.repeats + 1):
            run = _run(args, source, args.output / f"{count}-replicas-{repeat}", count)
            results.append(run)
            print(json.dumps({key: run[key] for key in (
                "mode", "replicas", "completed", "statuses", "elapsed_seconds", "jobs_per_second",
                "p95_ms", "crash_recovery_ms", "duplicate_effects",
            )}), flush=True)
    (args.output / "results.json").write_text(json.dumps({
        "time": datetime.now(timezone.utc).isoformat(), "platform": platform.platform(),
        "python": platform.python_version(), "logical_cpus": os.cpu_count(), "queue_ref": args.queue_ref or "working tree",
        "reports": args.reports, "repeats": args.repeats, "poll_seconds": args.poll,
        "lease_seconds": args.lease, "timeout_seconds": args.timeout, "synthetic_delay_seconds": DELAYS, "runs": results,
    }, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
