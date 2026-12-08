import asyncio
import smtplib
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from anyio import create_task_group
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.core.database import Base
from app.core.enums import RiskLevel, ToolJobKind, ToolJobStatus, ToolStatus
from app.models.entities import DeadLetterRecord, PsychologicalReport, ToolJob
from app.services.mcp_client import McpToolError, MindBridgeMcpToolClient
from app.services.tool_queue import ToolQueueService, ToolQueueWorker
from app.services.tools import ToolOrchestrationService


class ToolExecutionTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        self.db = self.sessions()
        self.addCleanup(self.db.close)
        self.settings = Settings(_env_file=None, alert_email_delivery_mode="log")
        self.report = PsychologicalReport(
            user_id=1,
            session_id=1,
            content="synthetic report",
            intent="RISK",
            emotion="HIGH_RISK",
            emotion_score=4.0,
            risk_level=RiskLevel.HIGH.value,
            confidence=0.9,
            summary="test summary",
        )
        self.db.add(self.report)
        self.db.commit()

    def test_alert_with_dead_case_job_moves_to_dead_letter(self):
        _, case, alert = ToolQueueService(self.db, self.settings).enqueue_report(self.report.id, self.report.risk_level)
        case.status = ToolJobStatus.DEAD.value
        self.db.commit()

        worker = ToolQueueWorker(self.settings)
        self.addCleanup(worker.stop)
        with patch("app.services.tool_queue.SessionLocal", self.sessions):
            [(job_id, token)] = worker._claim_jobs(self.db, ToolJob.id == alert.id, 1)
            worker._run_job(job_id, token)

        self.db.refresh(alert)
        self.assertEqual(alert.status, ToolJobStatus.DEAD.value)
        self.assertEqual(alert.attempts, 0)
        dead_letter = self.db.query(DeadLetterRecord).filter_by(job_id=alert.id).one()
        self.assertIn(str(case.id), dead_letter.reason)

    def test_database_error_can_be_recorded_after_failed_transaction(self):
        job, *_ = ToolQueueService(self.db, self.settings).enqueue_report(self.report.id, self.report.risk_level)
        job.max_attempts = 1
        self.db.commit()

        def fail_commit(db, running):
            db.add(ToolJob(report_id=running.report_id, kind=running.kind))
            db.commit()

        worker = ToolQueueWorker(self.settings)
        self.addCleanup(worker.stop)
        with patch("app.services.tool_queue.SessionLocal", self.sessions), patch.object(worker, "_execute", fail_commit):
            [(job_id, token)] = worker._claim_jobs(self.db, ToolJob.id == job.id, 1)
            with patch("app.services.tool_queue.logger"):
                worker._run_job(job_id, token)

        self.db.refresh(job)
        self.assertEqual(job.status, ToolJobStatus.DEAD.value)
        self.assertEqual(job.attempts, 1)
        dead_letter = self.db.query(DeadLetterRecord).filter_by(job_id=job.id).one()
        self.assertIn("IntegrityError", dead_letter.reason)

    def test_excel_retry_reconciles_workbook_written_before_database_failure(self):
        with TemporaryDirectory() as directory:
            self.settings.excel_path = str(Path(directory) / "ledger.xlsx")
            tools = ToolOrchestrationService(self.db, self.settings)
            with patch.object(self.db, "commit", side_effect=RuntimeError("database unavailable")):
                with self.assertRaisesRegex(RuntimeError, "database unavailable"):
                    tools.write_excel(self.report)
            self.db.rollback()

            record = tools.write_excel(self.report)

            book = load_workbook(self.settings.excel_path)
            try:
                self.assertEqual(list(book.active.values)[1:], [
                    (self.report.id, self.report.risk_level, self.report.emotion,
                     self.report.confidence, self.report.summary, self.report.created_at.isoformat())
                ])
            finally:
                book.close()
        self.assertEqual(record.status, ToolStatus.SUCCESS.value)

    def test_excel_preserves_formula_like_summary_as_text(self):
        self.report.summary = "=1+1"
        self.db.commit()
        with TemporaryDirectory() as directory:
            self.settings.excel_path = str(Path(directory) / "ledger.xlsx")
            ToolOrchestrationService(self.db, self.settings).write_excel(self.report)
            book = load_workbook(self.settings.excel_path)
            try:
                self.assertEqual(book.active["E2"].value, self.report.summary)
                self.assertEqual(book.active["E2"].data_type, "s")
            finally:
                book.close()

    def test_smtp_acceptance_survives_a_failed_quit_reply(self):
        self.settings.alert_email_delivery_mode = "smtp"
        self.settings.alert_email_from = "sender@example.test"
        self.settings.alert_email_to = "recipient@example.test"
        self.settings.smtp_host = "smtp.example.test"
        self.settings.smtp_use_tls = False
        smtp = Mock()
        smtp.send_message.return_value = {}
        connection = MagicMock(__enter__=Mock(return_value=smtp), __exit__=Mock(
            side_effect=smtplib.SMTPResponseException(500, b"QUIT failed")
        ))
        with patch("app.services.tools.smtplib.SMTP", return_value=connection):
            record = ToolOrchestrationService(self.db, self.settings).notify(self.report)

        self.assertEqual(record.status, ToolStatus.SUCCESS.value)
        smtp.send_message.assert_called_once()

    def test_mcp_missing_report_is_a_protocol_error(self):
        from app.mcp_tools import server

        with patch.object(server, "create_schema"), patch.object(server, "SessionLocal", self.sessions):
            with self.assertRaisesRegex(RuntimeError, "not found"):
                server.mindbridge_excel_report(self.report.id + 1)

    def test_mcp_high_risk_alert_runs_even_if_excel_fails(self):
        client = MindBridgeMcpToolClient(self.settings)

        @asynccontextmanager
        async def session():
            async with create_task_group():
                yield None

        async def call_tool(_session, name, _arguments):
            if name == "mindbridge_excel_report":
                raise McpToolError("ledger unavailable")
            return "success: caseId=42"

        call = AsyncMock(side_effect=call_tool)
        with patch.object(client, "_session", session), patch.object(client, "_call_tool", call):
            with self.assertRaisesRegex(McpToolError, "ledger unavailable"):
                asyncio.run(client.handle_report(self.report.id, self.report.risk_level))

        call.assert_any_await(None, "mindbridge_alert_send", {"case_id": 42})
