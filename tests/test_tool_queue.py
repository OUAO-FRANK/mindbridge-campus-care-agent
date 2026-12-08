import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.core.database import Base
from app.core.enums import ToolJobKind, ToolJobStatus
from app.models.entities import DeadLetterRecord, ToolJob, ToolJobLease
from app.services.tool_queue import ToolQueueWorker


class ToolQueueTests(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "queue.sqlite"
        engine = create_engine(f"sqlite:///{path.as_posix()}")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        self.enterContext(patch("app.services.tool_queue.SessionLocal", self.sessions))
        self.settings = Settings(_env_file=None, tool_queue_excel_workers=1)

    def add_job(self, report_id=1, kind=ToolJobKind.EXCEL_REPORT, **fields):
        with self.sessions.begin() as db:
            job = ToolJob(report_id=report_id, kind=kind.value, status=ToolJobStatus.PENDING.value, **fields)
            db.add(job)
            db.flush()
            return job.id

    def blocking_worker(self):
        worker = ToolQueueWorker(self.settings)
        started, release = Event(), Event()

        def execute(_db, _job):
            started.set()
            release.wait(10)

        self.enterContext(patch.object(worker, "_execute", execute))
        self.addCleanup(worker.stop)
        self.addCleanup(worker.excel_executor.shutdown)
        self.addCleanup(release.set)
        worker._dispatch_once()
        self.assertTrue(started.wait(2))
        return worker

    def test_starting_another_worker_preserves_active_claim(self):
        job_id = self.add_job()
        self.blocking_worker()
        another_worker = ToolQueueWorker(self.settings)
        self.addCleanup(another_worker.stop)

        another_worker._recover_running_jobs()

        with self.sessions() as db:
            self.assertEqual(db.get(ToolJob, job_id).status, ToolJobStatus.RUNNING.value)

    def test_dispatch_only_claims_available_executor_capacity(self):
        for report_id in range(3):
            self.add_job(report_id)
        worker = self.blocking_worker()

        worker._dispatch_once()

        with self.sessions() as db:
            self.assertEqual(db.query(ToolJob).filter_by(status=ToolJobStatus.RUNNING.value).count(), 1)
            self.assertEqual(db.query(ToolJob).filter_by(status=ToolJobStatus.PENDING.value).count(), 2)

    def test_single_job_batch_gives_the_alert_pool_a_turn(self):
        for report_id in range(1, 6):
            self.add_job(report_id)
        self.add_job(6, kind=ToolJobKind.ALERT_SEND)
        self.settings.tool_queue_batch_size = 1
        worker = ToolQueueWorker(self.settings)
        self.addCleanup(worker.stop)
        executed = []
        with patch.object(worker, "_dependency_ready", return_value=True), patch.object(
            worker, "_execute", side_effect=lambda db, job: executed.append(job.kind),
        ):
            for _ in range(2):
                worker._dispatch_once()
                for future in (*worker.excel_tasks, *worker.email_tasks):
                    future.result(timeout=2)
        self.assertEqual(executed, [ToolJobKind.EXCEL_REPORT.value, ToolJobKind.ALERT_SEND.value])

    def test_recovery_dead_letters_an_expired_final_attempt(self):
        job_id = self.add_job(attempts=3, max_attempts=3)
        with self.sessions.begin() as db:
            job = db.get(ToolJob, job_id)
            job.status = ToolJobStatus.RUNNING.value
            job.updated_at = datetime.now(timezone.utc) - timedelta(hours=1)
        worker = ToolQueueWorker(self.settings)
        self.addCleanup(worker.stop)

        worker._recover_running_jobs()

        with self.sessions() as db:
            self.assertEqual(db.get(ToolJob, job_id).status, ToolJobStatus.DEAD.value)
            self.assertEqual(db.query(DeadLetterRecord).filter_by(job_id=job_id).count(), 1)

    def test_expired_worker_cannot_finalize_a_reassigned_job(self):
        job_id = self.add_job()
        worker = ToolQueueWorker(self.settings)
        replacement = ToolQueueWorker(self.settings)
        self.addCleanup(worker.stop)
        self.addCleanup(replacement.stop)
        with self.sessions() as db:
            [(_, token)] = worker._claim_jobs(db, ToolJob.id == job_id, 1)

        def expire_and_reassign(db, _job):
            with self.sessions.begin() as admin:
                admin.get(ToolJobLease, job_id).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            replacement._recover_running_jobs()
            replacement._claim_jobs(db, ToolJob.id == job_id, 1)

        with patch.object(worker, "_execute", expire_and_reassign):
            worker._run_job(job_id, token)

        with self.sessions() as db:
            job = db.get(ToolJob, job_id)
            self.assertEqual(job.status, ToolJobStatus.RUNNING.value)
            self.assertEqual(job.attempts, 1)
            self.assertNotEqual(db.get(ToolJobLease, job_id).token, token)

    def test_graceful_stop_keeps_renewing_a_running_job(self):
        job_id = self.add_job()
        self.settings.tool_queue_lease_seconds = 1
        self.settings.tool_queue_poll_interval_seconds = 0.05
        worker = ToolQueueWorker(self.settings)
        started, release, renewed = Event(), Event(), Event()
        renew_leases = worker._renew_leases

        def execute(_db, _job):
            started.set()
            release.wait(5)

        def renew():
            renew_leases()
            if worker.stop_event.is_set():
                renewed.set()

        self.enterContext(patch.object(worker, "_execute", execute))
        self.enterContext(patch.object(worker, "_renew_leases", renew))
        self.addCleanup(worker.stop)
        self.addCleanup(release.set)
        worker.start()
        self.assertTrue(started.wait(2))
        with self.sessions() as db:
            initial_expiry = db.get(ToolJobLease, job_id).expires_at
        stopper = Thread(target=worker.stop)
        stopper.start()
        self.assertTrue(renewed.wait(2))
        with self.sessions() as db:
            self.assertGreater(db.get(ToolJobLease, job_id).expires_at, initial_expiry)
        release.set()
        stopper.join(2)
        self.assertFalse(stopper.is_alive())
        with self.sessions() as db:
            self.assertEqual(db.get(ToolJob, job_id).status, ToolJobStatus.SUCCESS.value)
