"""Exercise simultaneous writes to one real workbook using isolated MySQL data."""

import argparse
import json
import math
import multiprocessing
import os
import time
from collections import Counter
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.enums import EmotionLabel, IntentType, RiskLevel
from app.models.entities import ChatSession, ExcelRecord, PsychologicalReport, UserAccount
from app.services.tools import ToolOrchestrationService


def excel_worker(url, ledger, ids, ready, output):
    engine = create_engine(url)
    settings = Settings(_env_file=None, excel_path=str(ledger), alert_email_delivery_mode="log")
    timings = []
    errors = Counter()
    ready.wait(timeout=20)
    for report_id in ids:
        started = time.perf_counter()
        try:
            with Session(engine) as db:
                report = db.get(PsychologicalReport, report_id)
                ToolOrchestrationService(db, settings).write_excel(report)
        except Exception as exc:
            errors[f"{type(exc).__module__}.{type(exc).__name__}"] += 1
        else:
            timings.append((time.perf_counter() - started) * 1000)
    output.put((timings, dict(errors)))
    engine.dispose()


def run(url: str, root: Path, workers: int, jobs: int) -> dict:
    database = make_url(url)
    if (
        database.get_backend_name() != "mysql"
        or database.host not in {"localhost", "127.0.0.1", "::1"}
        or not (database.database or "").startswith("mindbridge_bench_")
    ):
        raise ValueError("Use a local MySQL schema named mindbridge_bench_*")
    if not 1 <= workers <= jobs:
        raise ValueError("Use at least one report per worker")
    engine = create_engine(database)
    if inspect(engine).get_table_names():
        raise ValueError("The benchmark requires an empty schema")
    root = root.resolve()
    root.mkdir(parents=True)
    ledger = root / "ledger.xlsx"
    UserAccount.metadata.create_all(engine)
    with Session(engine) as db:
        user = UserAccount(username="benchmark", display_name="Benchmark", password_hash="fixture")
        db.add(user)
        db.flush()
        session = ChatSession(user_id=user.id, title="Synthetic queue test", public_id="benchmark")
        db.add(session)
        db.flush()
        reports = [
            PsychologicalReport(
                user_id=user.id, session_id=session.id, turn_id=f"bench-{index}", content="synthetic",
                intent=IntentType.RISK.value, emotion=EmotionLabel.HIGH_RISK.value, emotion_score=4,
                risk_level=RiskLevel.HIGH.value, confidence=0.95, action_required="NONE", summary=f"synthetic {index}",
            )
            for index in range(jobs)
        ]
        db.add_all(reports)
        db.flush()
        ids = [report.id for report in reports]
        db.commit()
    ctx = multiprocessing.get_context("spawn")
    ready = ctx.Barrier(workers + 1)
    output = ctx.Queue()
    processes = [
        ctx.Process(target=excel_worker, args=(url, ledger, ids[index::workers], ready, output))
        for index in range(workers)
    ]
    for process in processes:
        process.start()
    timings, errors = [], Counter()
    try:
        ready.wait(timeout=20)
        started = time.perf_counter()
        for _ in processes:
            samples, failures = output.get(timeout=90)
            timings.extend(samples)
            errors.update(failures)
        elapsed = time.perf_counter() - started
    finally:
        for process in processes:
            process.join(timeout=2)
            if process.is_alive():
                process.terminate()
                process.join()
    if any(process.exitcode != 0 for process in processes):
        raise RuntimeError("An Excel benchmark process did not complete")
    with Session(engine) as db:
        records = db.scalar(select(func.count()).select_from(ExcelRecord))
    ledger_error = None
    rows = []
    try:
        workbook = load_workbook(ledger, read_only=True)
        try:
            rows = [report_id for (report_id,) in workbook.active.iter_rows(min_row=2, max_col=1, values_only=True)]
        finally:
            workbook.close()
    except Exception as exc:
        ledger_error = f"{type(exc).__module__}.{type(exc).__name__}"
    report = {
        "workers": workers,
        "reports": jobs,
        "seconds": round(elapsed, 2),
        "successful_calls": len(timings),
        "recorded": records,
        "ledger_rows": len(rows),
        "unique_rows": len(set(rows)),
        "missing_rows": len(set(ids) - set(rows)),
        "ledger_error": ledger_error,
        "errors": errors,
        "successful_p95_ms": round(sorted(timings)[math.ceil(len(timings) * 0.95) - 1], 1) if timings else None,
    }
    (root / "summary.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    engine.dispose()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New directory for ledger and result")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--reports", type=int, default=60)
    args = parser.parse_args()
    url = os.environ.get("MINDBRIDGE_BENCH_DATABASE_URL")
    if not url:
        parser.error("set MINDBRIDGE_BENCH_DATABASE_URL to an empty loopback MySQL schema")
    result = run(url, args.output, args.workers, args.reports)
    print(json.dumps(result, indent=2))
