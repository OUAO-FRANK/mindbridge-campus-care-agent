from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.core.config import Settings
from app.core.database import SessionLocal
from app.core.enums import RiskLevel, ToolJobKind, ToolJobStatus, ToolStatus
from app.models.entities import DeadLetterRecord, ExcelRecord, PsychologicalReport, ToolJob, ToolJobLease
from app.services.tools import ToolOrchestrationService


logger = logging.getLogger(__name__)


class ToolQueueService:
    def __init__(self, db: Session, settings: Settings):
        self.db = db
        self.settings = settings

    def enqueue_report(self, report_id: int, risk_level: str | None) -> list[ToolJob]:
        excel_job = self._find_or_create(ToolJobKind.EXCEL_REPORT.value, report_id)
        jobs = [excel_job]
        case_job = None
        if risk_level in {RiskLevel.MEDIUM.value, RiskLevel.HIGH.value}:
            case_job = self._find_or_create(ToolJobKind.CASE_CREATE.value, report_id)
            jobs.append(case_job)
        if risk_level == RiskLevel.HIGH.value:
            alert_job = self._find_or_create(ToolJobKind.ALERT_SEND.value, report_id, case_job.id if case_job else None)
            jobs.append(alert_job)
        self.db.commit()
        return jobs

    def _find_or_create(self, kind: str, report_id: int, depends_on_job_id: int | None = None) -> ToolJob:
        existing = (
            self.db.query(ToolJob)
            .filter(ToolJob.report_id == report_id, ToolJob.kind == kind)
            .filter(ToolJob.status.in_([ToolJobStatus.PENDING.value, ToolJobStatus.RUNNING.value, ToolJobStatus.SUCCESS.value]))
            .first()
        )
        if existing is not None:
            return existing
        job = ToolJob(
            report_id=report_id,
            kind=kind,
            status=ToolJobStatus.PENDING.value,
            attempts=0,
            max_attempts=self.settings.tool_queue_max_attempts,
            depends_on_job_id=depends_on_job_id,
            run_after=datetime.now(timezone.utc),
            last_error="",
        )
        try:
            with self.db.begin_nested():
                self.db.add(job)
                self.db.flush()
        except IntegrityError:
            existing = (
                self.db.query(ToolJob)
                .filter(ToolJob.report_id == report_id, ToolJob.kind == kind)
                .first()
            )
            if existing is None:
                raise
            return existing
        return job


class RateLimiter:
    def __init__(self, limit_per_minute: int):
        self.limit = max(0, limit_per_minute)
        self.events: deque[float] = deque()
        self.lock = threading.Lock()

    def allow(self) -> tuple[bool, float]:
        if self.limit <= 0:
            return True, 0.0
        now_ts = time.monotonic()
        with self.lock:
            while self.events and now_ts - self.events[0] >= 60.0:
                self.events.popleft()
            if len(self.events) < self.limit:
                self.events.append(now_ts)
                return True, 0.0
            retry_after = max(1.0, 60.0 - (now_ts - self.events[0]))
            return False, retry_after


class ToolQueueWorker:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.dispatcher: threading.Thread | None = None
        self.excel_capacity = max(1, settings.tool_queue_excel_workers)
        self.email_capacity = max(1, settings.tool_queue_email_workers)
        self.email_first = False
        self.lease_duration = timedelta(seconds=max(1.0, settings.tool_queue_lease_seconds))
        self.maintenance_interval = self.lease_duration.total_seconds() / 3
        self.next_maintenance = 0.0
        self.excel_tasks: dict[Future, tuple[int, str]] = {}
        self.email_tasks: dict[Future, tuple[int, str]] = {}
        self.excel_executor = ThreadPoolExecutor(
            max_workers=self.excel_capacity,
            thread_name_prefix="mindbridge-excel",
        )
        self.email_executor = ThreadPoolExecutor(
            max_workers=self.email_capacity,
            thread_name_prefix="mindbridge-email",
        )
        self.email_limiter = RateLimiter(settings.alert_email_rate_limit_per_minute)

    def start(self) -> None:
        if not self.settings.tool_queue_enabled or self.dispatcher is not None:
            return
        dispatcher = threading.Thread(target=self._loop, name="mindbridge-tool-dispatcher", daemon=True)
        dispatcher.start()
        self.dispatcher = dispatcher

    def stop(self) -> None:
        self.stop_event.set()
        self.wake_event.set()
        if self.dispatcher is not None:
            self.dispatcher.join(timeout=5)
        else:
            self._shutdown_executors()

    def _shutdown_executors(self) -> None:
        self.excel_executor.shutdown(wait=False)
        self.email_executor.shutdown(wait=False)

    def _loop(self) -> None:
        try:
            while True:
                self.wake_event.clear()
                stopping = self.stop_event.is_set()
                if stopping and all(future.done() for tasks in (self.excel_tasks, self.email_tasks) for future in tasks):
                    return
                try:
                    if time.monotonic() >= self.next_maintenance:
                        self._renew_leases()
                        if not stopping:
                            self._recover_running_jobs()
                        self.next_maintenance = time.monotonic() + self.maintenance_interval
                    if not stopping:
                        self._dispatch_once()
                except Exception:
                    logger.exception("Tool queue dispatch failed")
                self.wake_event.wait(min(self.settings.tool_queue_poll_interval_seconds, self.maintenance_interval))
        finally:
            self._shutdown_executors()

    def _dispatch_once(self) -> None:
        remaining = self.settings.tool_queue_batch_size
        ledger_kinds = [ToolJobKind.EXCEL_REPORT.value, ToolJobKind.CASE_CREATE.value]
        lanes = (
            (ToolJob.kind.in_(ledger_kinds), self.excel_executor, self.excel_tasks, self.excel_capacity),
            (ToolJob.kind.notin_(ledger_kinds), self.email_executor, self.email_tasks, self.email_capacity),
        )
        if remaining < self.excel_capacity + self.email_capacity:
            # Keep alerts eligible when the shared batch is smaller than the worker pools.
            if self.email_first:
                lanes = lanes[::-1]
            self.email_first = not self.email_first
        for kind_filter, executor, tasks, capacity in lanes:
            for future in list(tasks):
                if future.done():
                    del tasks[future]
            available = min(capacity - len(tasks), remaining)
            if available <= 0:
                continue
            with SessionLocal() as db:
                claims = self._claim_jobs(db, kind_filter, available)
            for job_id, token in claims:
                future = executor.submit(self._run_job, job_id, token)
                tasks[future] = (job_id, token)
                future.add_done_callback(lambda _: self.wake_event.set())
            remaining -= len(claims)

    def _claim_jobs(self, db: Session, kind_filter, available: int) -> list[tuple[int, str]]:
        mysql = db.get_bind().dialect.name == "mysql"
        now = datetime.now(timezone.utc)
        dependency = aliased(ToolJob)
        waiting = db.query(dependency.id).filter(
            dependency.id == ToolJob.depends_on_job_id,
            dependency.status.in_([ToolJobStatus.PENDING.value, ToolJobStatus.RUNNING.value]),
        ).exists()
        pending = ToolJob.status == ToolJobStatus.PENDING.value
        candidates = db.query(ToolJob.id).filter(pending, ToolJob.run_after <= now, kind_filter, ~waiting)
        candidates = candidates.order_by(ToolJob.run_after, ToolJob.id).limit(max(available, self.settings.tool_queue_batch_size))
        ids = [job_id for (job_id,) in candidates]
        if not ids:
            return []

        claimable = db.query(ToolJob.id).filter(ToolJob.id.in_(ids), pending, ToolJob.run_after <= now)
        if mysql:
            locked = claimable.with_hint(ToolJob, "FORCE INDEX (PRIMARY)", "mysql").order_by(ToolJob.id)
            ids = [job_id for (job_id,) in locked.limit(available).with_for_update(skip_locked=True)]
            if not ids:
                return []
            db.query(ToolJob).filter(ToolJob.id.in_(ids)).update(
                {ToolJob.status: ToolJobStatus.RUNNING.value, ToolJob.updated_at: now}, synchronize_session=False,
            )
        else:
            # Start the write transaction after the non-locking candidate read.
            db.rollback()

        claims = []
        for job_id in ids:
            if not mysql:
                changed = db.query(ToolJob).filter(
                    ToolJob.id == job_id, pending, ToolJob.run_after <= now,
                ).update({ToolJob.status: ToolJobStatus.RUNNING.value, ToolJob.updated_at: now}, synchronize_session=False)
                if not changed:
                    continue
            token = uuid4().hex
            db.add(ToolJobLease(job_id=job_id, token=token, expires_at=now + self.lease_duration))
            claims.append((job_id, token))
            if len(claims) == available:
                break
        db.commit()
        return claims

    def _run_job(self, job_id: int, token: str) -> None:
        db = SessionLocal(expire_on_commit=False)
        try:
            lease = self._active_lease(db, job_id, token)
            live_until = datetime.now(timezone.utc) + self.lease_duration
            if not lease.update({ToolJobLease.expires_at: live_until}, synchronize_session=False):
                return
            job = db.get(ToolJob, job_id)
            if job is None or job.status != ToolJobStatus.RUNNING.value:
                return
            if not self._dependency_ready(db, job):
                failure_reason = self._dependency_failure(db, job)
                lease.delete(synchronize_session=False)
                if failure_reason:
                    self._dead_letter(db, job, failure_reason)
                    db.commit()
                else:
                    self._requeue(db, job, self._dependency_wait_reason(job), 2.0)
                return
            if job.kind in {ToolJobKind.RISK_ALERT.value, ToolJobKind.ALERT_SEND.value}:
                allowed, retry_after = self.email_limiter.allow()
                if not allowed:
                    lease.delete(synchronize_session=False)
                    self._requeue(db, job, "邮件预警限流中，稍后重试", retry_after)
                    return
            job.attempts += 1
            job.updated_at = datetime.now(timezone.utc)
            db.add(job)
            db.commit()
            self._execute(db, job)
            if not self._active_lease(db, job_id, token).delete(synchronize_session=False):
                return
            job.status = ToolJobStatus.SUCCESS.value
            job.last_error = ""
            job.updated_at = datetime.now(timezone.utc)
            db.add(job)
            db.commit()
        except Exception as exc:
            try:
                db.rollback()
                if self._active_lease(db, job_id, token).delete(synchronize_session=False):
                    self._fail_or_dead_letter(db, job_id, exc)
            except Exception:
                logger.exception("Failed to record tool job failure")
        finally:
            db.close()

    def _execute(self, db: Session, job: ToolJob) -> None:
        report = db.get(PsychologicalReport, job.report_id)
        if report is None:
            raise RuntimeError(f"report {job.report_id} not found")
        tools = ToolOrchestrationService(db, self.settings)
        if job.kind == ToolJobKind.EXCEL_REPORT.value:
            record = tools.write_excel(report)
            if record.status != ToolStatus.SUCCESS.value:
                raise RuntimeError(record.message)
            return
        if job.kind == ToolJobKind.CASE_CREATE.value:
            tools.create_case(report)
            return
        if job.kind == ToolJobKind.ALERT_SEND.value:
            case = tools.create_case(report)
            record = tools.send_case_alert(case)
            if record.status != ToolStatus.SUCCESS.value:
                raise RuntimeError(record.message)
            return
        if job.kind == ToolJobKind.RISK_ALERT.value:
            record = tools.notify(report)
            if record.status != ToolStatus.SUCCESS.value:
                raise RuntimeError(record.message)
            return
        raise RuntimeError(f"unknown tool job kind: {job.kind}")

    def _dependency_ready(self, db: Session, job: ToolJob) -> bool:
        if job.kind not in {ToolJobKind.RISK_ALERT.value, ToolJobKind.ALERT_SEND.value}:
            return True
        if job.depends_on_job_id:
            dependency = db.get(ToolJob, job.depends_on_job_id)
            return dependency is not None and dependency.status == ToolJobStatus.SUCCESS.value
        if job.kind == ToolJobKind.ALERT_SEND.value:
            from app.models.entities import RiskCase

            return db.query(RiskCase).filter(RiskCase.report_id == job.report_id).first() is not None
        return (
            db.query(ExcelRecord)
            .filter(ExcelRecord.report_id == job.report_id, ExcelRecord.status == ToolStatus.SUCCESS.value)
            .first()
            is not None
        )

    def _dependency_wait_reason(self, job: ToolJob) -> str:
        if job.kind == ToolJobKind.ALERT_SEND.value:
            return "等待风险个案创建成功后再发送预警"
        return "等待 Excel 台账写入成功后再发送预警"

    def _dependency_failure(self, db: Session, job: ToolJob) -> str:
        if job.depends_on_job_id is not None:
            dependency = db.get(ToolJob, job.depends_on_job_id)
            if dependency is None:
                return f"未找到前置工具任务 {job.depends_on_job_id}"
        else:
            kind = ToolJobKind.CASE_CREATE if job.kind == ToolJobKind.ALERT_SEND.value else ToolJobKind.EXCEL_REPORT
            dependency = db.query(ToolJob).filter_by(report_id=job.report_id, kind=kind.value).first()
        if dependency is not None and dependency.status == ToolJobStatus.DEAD.value:
            return f"前置工具任务 {dependency.id} 已进入死信"
        return ""

    def _requeue(self, db: Session, job: ToolJob, reason: str, delay_seconds: float) -> None:
        job.status = ToolJobStatus.PENDING.value
        job.last_error = reason
        job.run_after = datetime.now(timezone.utc) + timedelta(seconds=max(1.0, delay_seconds))
        job.updated_at = datetime.now(timezone.utc)
        db.add(job)
        db.commit()

    def _fail_or_dead_letter(self, db: Session, job_id: int, exc: Exception) -> None:
        job = db.get(ToolJob, job_id)
        if job is None or job.status != ToolJobStatus.RUNNING.value:
            return
        message = f"{type(exc).__name__}: {exc}"
        if job.attempts >= job.max_attempts:
            self._dead_letter(db, job, message)
        else:
            job.last_error = message
            job.updated_at = datetime.now(timezone.utc)
            job.status = ToolJobStatus.PENDING.value
            job.run_after = datetime.now(timezone.utc) + timedelta(seconds=self.settings.tool_queue_retry_delay_seconds * max(1, job.attempts))
        db.commit()

    def _dead_letter(self, db: Session, job: ToolJob, reason: str) -> None:
        job.status = ToolJobStatus.DEAD.value
        job.last_error = reason
        job.updated_at = datetime.now(timezone.utc)
        db.add(
            DeadLetterRecord(
                job_id=job.id,
                report_id=job.report_id,
                kind=job.kind,
                reason=reason,
                payload=json.dumps({"reportId": job.report_id, "kind": job.kind, "attempts": job.attempts}),
            )
        )

    def _active_lease(self, db: Session, job_id: int, token: str):
        return db.query(ToolJobLease).filter(
            ToolJobLease.job_id == job_id, ToolJobLease.token == token,
            ToolJobLease.expires_at > datetime.now(timezone.utc),
        )

    def _renew_leases(self) -> None:
        active = [(job_id, token) for tasks in (self.excel_tasks, self.email_tasks)
                  for future, (job_id, token) in tasks.items() if not future.done()]
        if not active:
            return
        job_ids, tokens = zip(*active)
        now = datetime.now(timezone.utc)
        with SessionLocal.begin() as db:
            db.query(ToolJobLease).filter(
                ToolJobLease.job_id.in_(job_ids), ToolJobLease.token.in_(tokens), ToolJobLease.expires_at > now,
            ).update({ToolJobLease.expires_at: now + self.lease_duration}, synchronize_session=False)

    def _recover_running_jobs(self) -> None:
        now = datetime.now(timezone.utc)
        stale_at = now - self.lease_duration
        running = ToolJob.status == ToolJobStatus.RUNNING.value
        with SessionLocal() as db:
            expired = db.query(ToolJobLease.job_id, ToolJobLease.token).filter(ToolJobLease.expires_at <= now).all()
            # A pre-upgrade RUNNING job has no lease. Give it a full lease period before taking it over.
            legacy = (db.query(ToolJob.id).outerjoin(ToolJobLease, ToolJobLease.job_id == ToolJob.id)
                      .filter(running, ToolJob.updated_at <= stale_at, ToolJobLease.job_id.is_(None)).all())
            db.rollback()
            for job_id, token in expired:
                removed = db.query(ToolJobLease).filter(
                    ToolJobLease.job_id == job_id, ToolJobLease.token == token, ToolJobLease.expires_at <= now,
                ).delete(synchronize_session=False)
                if removed:
                    self._recover_job(db, job_id, now)
            for (job_id,) in legacy:
                changed = db.query(ToolJob).filter(ToolJob.id == job_id, running, ToolJob.updated_at <= stale_at).update(
                    {ToolJob.updated_at: now}, synchronize_session=False,
                )
                if changed:
                    self._recover_job(db, job_id, now)
            db.commit()

    def _recover_job(self, db: Session, job_id: int, now: datetime) -> None:
        job = db.get(ToolJob, job_id)
        if job is None or job.status != ToolJobStatus.RUNNING.value:
            return
        reason = "执行租约过期，恢复未完成任务"
        if job.attempts >= job.max_attempts:
            self._dead_letter(db, job, reason)
        else:
            job.status = ToolJobStatus.PENDING.value
            job.last_error = reason
            job.run_after = now
            job.updated_at = now


_worker: ToolQueueWorker | None = None


def get_tool_queue_worker(settings: Settings) -> ToolQueueWorker:
    global _worker
    if _worker is None:
        _worker = ToolQueueWorker(settings)
    return _worker
