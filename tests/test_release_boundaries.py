import asyncio
import unittest
from types import SimpleNamespace
from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.core.enums import RiskCaseStatus
from app.core.security import hash_password, require_admin, verify_password
from app.core.bootstrap import demo_users_enabled
from app.core.database import Base, get_db
from app.main import create_app
from app.models.entities import ToolJob
from app.core.enums import ToolJobKind, ToolJobStatus
from app.services.knowledge import validate_knowledge_upload
from app.services.tools import ensure_case_transition
from app.services.tool_queue import ToolQueueWorker


class ReleaseBoundaryTests(unittest.TestCase):
    DEFAULT_DEVELOPMENT_DATABASE = "mysql+pymysql://mindbridge:mindbridge@127.0.0.1:3306/mindbridge?charset=utf8mb4"

    def test_password_hash_is_salted_and_verifiable(self):
        first = hash_password("correct horse battery staple")
        second = hash_password("correct horse battery staple")

        self.assertNotEqual(first, second)
        self.assertTrue(first.startswith("pbkdf2_sha256$"))
        self.assertTrue(verify_password("correct horse battery staple", first))
        self.assertFalse(verify_password("wrong", first))

    def test_production_rejects_demo_defaults(self):
        settings = Settings(app_env="production", demo_users_enabled=True)

        with self.assertRaises(ValueError):
            settings.validate_runtime()

        settings = Settings(
            app_env="production",
            demo_users_enabled=False,
            database_url=self.DEFAULT_DEVELOPMENT_DATABASE,
        )
        with self.assertRaises(ValueError):
            settings.validate_runtime()

    def test_demo_users_are_disabled_outside_development(self):
        self.assertTrue(demo_users_enabled(Settings(app_env="development")))
        self.assertTrue(demo_users_enabled(Settings(app_env="demo")))
        self.assertFalse(demo_users_enabled(Settings(app_env="production", demo_users_enabled=False)))

    def test_tool_jobs_have_report_kind_uniqueness_constraint(self):
        constraints = ToolJob.__table__.constraints

        self.assertTrue(
            any(
                getattr(constraint, "columns", None)
                and {column.name for column in constraint.columns} == {"report_id", "kind"}
                for constraint in constraints
            )
        )

    def test_upload_validation_rejects_unsupported_and_oversized_files(self):
        with self.assertRaises(ValueError):
            validate_knowledge_upload("payload.exe", b"hello", max_bytes=100)

        with self.assertRaises(ValueError):
            validate_knowledge_upload("notes.md", b"x" * 101, max_bytes=100)

        self.assertEqual(validate_knowledge_upload("notes.md", b"hello", max_bytes=100), "notes.md")

    def test_risk_case_statuses_include_resolution(self):
        self.assertEqual(RiskCaseStatus.RESOLVED.value, "RESOLVED")

    def test_case_state_machine_rejects_backwards_transition(self):
        ensure_case_transition(RiskCaseStatus.OPEN.value, RiskCaseStatus.ALERT_SENT.value)
        ensure_case_transition(RiskCaseStatus.ALERT_SENT.value, RiskCaseStatus.ACKNOWLEDGED.value)
        ensure_case_transition(RiskCaseStatus.ACKNOWLEDGED.value, RiskCaseStatus.RESOLVED.value)

        with self.assertRaises(ValueError):
            ensure_case_transition(RiskCaseStatus.RESOLVED.value, RiskCaseStatus.OPEN.value)

    def test_pending_job_can_only_be_claimed_once(self):
        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(engine)
        session = sessionmaker(bind=engine)()
        try:
            job = ToolJob(
                report_id=1,
                kind=ToolJobKind.EXCEL_REPORT.value,
                status=ToolJobStatus.PENDING.value,
                run_after=datetime.now(timezone.utc),
            )
            session.add(job)
            session.commit()
            worker = ToolQueueWorker(Settings(_env_file=None))
            self.addCleanup(worker.stop)

            self.assertEqual(len(worker._claim_jobs(session, ToolJob.id == job.id, 1)), 1)
            self.assertEqual(worker._claim_jobs(session, ToolJob.id == job.id, 1), [])
        finally:
            session.close()
            engine.dispose()


class UploadRouteTests(unittest.TestCase):
    def setUp(self):
        app = create_app()
        app.dependency_overrides[require_admin] = lambda: None
        app.dependency_overrides[get_db] = lambda: None
        self.client = TestClient(app)

    def test_rejects_oversized_upload_before_constructing_ingest_service(self):
        with patch("app.api.routes.get_settings", return_value=Settings(knowledge_upload_max_bytes=5)), patch(
            "app.api.routes.KnowledgeService", side_effect=AssertionError("oversized upload reached ingest service")
        ):
            response = self.client.post("/api/admin/knowledge/file", files={"file": ("notes.md", b"sample")})

        self.assertEqual(response.status_code, 413)

    def test_processes_file_at_limit_outside_request_event_loop(self):
        def ingest_file(filename, data):
            with self.assertRaises(RuntimeError):
                asyncio.get_running_loop()
            self.assertEqual((filename, data), ("notes.md", b"hello"))
            return 1

        with patch("app.api.routes.get_settings", return_value=Settings(knowledge_upload_max_bytes=5)), patch(
            "app.api.routes.KnowledgeService", return_value=SimpleNamespace(ingest_file=ingest_file)
        ):
            response = self.client.post("/api/admin/knowledge/file", files={"file": ("notes.md", b"hello")})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"source": "notes.md", "chunks": 1})


class AppLifespanTests(unittest.TestCase):
    def test_each_startup_uses_a_fresh_worker(self):
        app = create_app()
        with patch("app.main.get_settings", return_value=Settings()), patch("app.main.create_schema"), patch(
            "app.main.seed_data"
        ), patch.object(ToolQueueWorker, "start", autospec=True) as start, patch.object(
            ToolQueueWorker, "stop", autospec=True
        ) as stop:
            for _ in range(2):
                with TestClient(app) as client:
                    self.assertEqual(client.get("/actuator/health").json(), {"status": "UP"})

        self.assertEqual(start.call_count, 2)
        self.assertEqual(start.call_args_list, stop.call_args_list)
        self.assertIsNot(start.call_args_list[0].args[0], start.call_args_list[1].args[0])


if __name__ == "__main__":
    unittest.main()
