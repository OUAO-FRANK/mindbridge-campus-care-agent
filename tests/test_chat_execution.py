import asyncio
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.enums import RiskLevel
from app.models.entities import ChatMessage, ChatSession, PsychologicalReport, ToolJob, UserAccount
from app.schemas.dtos import ChatRequest
from app.services.chat import ChatService


class ChatExecutionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.settings = Settings(_env_file=None, ai_provider="mock")
        self.request = ChatRequest(message="I want to kill myself.")
        self.outcome = SimpleNamespace(
            session=SimpleNamespace(public_id="session"),
            trace_id=1,
            agent_steps=[],
            retrieved_knowledge=[],
            risk_level=RiskLevel.HIGH.value,
            response_messages=[],
            report_id=10,
            tool_plan=SimpleNamespace(report_id=10),
        )

    def service(self, run):
        harness = SimpleNamespace(run=run, save_assistant_message=lambda *_args: None)
        with patch("app.services.chat.MindBridgeAgentHarness", return_value=harness):
            return ChatService(None, self.settings)

    async def test_high_risk_stream_survives_unavailable_generator(self):
        async def unavailable(_messages):
            self.fail("high-risk response must not call the generator")
            yield

        service = self.service(lambda *_args: self.outcome)
        service.ai.stream = unavailable
        stream = service.stream_chat(None, self.request)
        first_event = await anext(stream)
        self.assertIn("event: meta", first_event)
        chunks = [chunk async for chunk in stream]
        self.assertTrue(any("emergency services" in chunk for chunk in chunks))
        self.assertIn("event: done", chunks[-1])

    async def test_synchronous_turn_preparation_runs_off_event_loop(self):
        loop_thread = threading.get_ident()
        run_threads = []

        def prepare(*_args):
            run_threads.append(threading.get_ident())
            return self.outcome

        service = self.service(prepare)
        stream = service.stream_chat(None, self.request)
        await asyncio.wait_for(anext(stream), timeout=3)
        await stream.aclose()
        self.assertNotEqual(run_threads, [loop_thread])

    async def test_interrupted_provider_sends_error_without_saving_partial_reply(self):
        self.outcome.risk_level = None
        service = self.service(lambda *_args: self.outcome)
        saved = []
        service.agent_harness.save_assistant_message = lambda *_args: saved.append(True)

        async def failing_stream(_messages):
            yield "partial"
            raise httpx.ReadTimeout("private provider diagnostic")

        service.ai.stream = failing_stream
        with self.assertLogs("app.services.chat"):
            events = [event async for event in service.stream_chat(None, self.request)]
        self.assertIn("event: error", events[-1])
        self.assertNotIn("private provider diagnostic", events[-1])
        self.assertEqual(saved, [])

    async def test_completed_turn_replays_stored_reply_without_running_agents_again(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        UserAccount.metadata.create_all(engine)
        settings = Settings(_env_file=None, ai_provider="mock", redis_url="", knowledge_vector_enabled=False)
        request = ChatRequest(message="请解释一下 Python", turnId="replay")
        with Session(engine) as db:
            user = UserAccount(username="student", display_name="Student", password_hash="unused", roles_csv="ROLE_USER")
            db.add(user)
            db.commit()
            service = ChatService(db, settings)
            first = [event async for event in service.stream_chat(user, request) if event.startswith("event: token")]
            with patch("app.agents.harness.create_agent_runtime", side_effect=AssertionError("cached turn was recomputed")):
                replay = [event async for event in service.stream_chat(user, request) if event.startswith("event: token")]
            def reply_text(events):
                return "".join(json.loads(event.split("data: ", 1)[1])["content"] for event in events)

            self.assertEqual(reply_text(first), reply_text(replay))
            self.assertEqual(db.query(ChatSession).count(), 1)
            self.assertEqual(db.query(ChatMessage).count(), 2)

    async def test_normal_chat_includes_previous_messages_with_identifiers_removed(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        UserAccount.metadata.create_all(engine)
        settings = Settings(_env_file=None, ai_provider="mock", redis_url="", knowledge_vector_enabled=False)
        with Session(engine) as db:
            user = UserAccount(username="student", display_name="Student", password_hash="unused", roles_csv="ROLE_USER")
            db.add(user)
            db.commit()
            service = ChatService(db, settings)
            initial = ChatRequest(message="我在学 Python，联系地址是 student@example.com")
            async for _ in service.stream_chat(user, initial):
                pass
            session_id = db.query(ChatSession).one().public_id
            outcome, _ = service.prepare(user, ChatRequest(message="继续解释代码", sessionId=session_id))
            history = [message.content for message in outcome.response_messages if message.role == "user"]
            self.assertEqual(history, ["我在学 Python，联系地址是 [已脱敏]", "继续解释代码"])

    async def test_duplicate_stream_cannot_confirm_a_different_persisted_reply(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        UserAccount.metadata.create_all(engine)
        settings = Settings(_env_file=None, ai_provider="mock", redis_url="", knowledge_vector_enabled=False)
        request = ChatRequest(message="Explain Python", turnId="same-turn")
        with Session(engine) as db:
            user = UserAccount(username="student", display_name="Student", password_hash="unused", roles_csv="ROLE_USER")
            db.add(user)
            db.commit()
            first = ChatService(db, settings)
            second = ChatService(db, settings)
            outcome, session_id = first.prepare(user, request)
            with patch("app.agents.harness.create_agent_runtime", side_effect=AssertionError("incomplete turn was replanned")):
                duplicate, _ = second.prepare(user, request)

            async def alternative(_messages):
                yield "different answer"

            second.ai.stream = alternative
            events = [event async for event in first.stream_prepared(user, request, outcome, session_id)]
            self.assertIn("event: done", events[-1])
            with self.assertLogs("app.services.chat"):
                events = [event async for event in second.stream_prepared(user, request, duplicate, session_id)]
            self.assertIn("event: error", events[-1])
            answers = db.query(ChatMessage).filter_by(role="ASSISTANT").all()
            self.assertEqual(len(answers), 1)
            self.assertNotEqual(answers[0].content, "different answer")

    async def test_high_risk_report_survives_queue_failure_and_retry_repairs_jobs(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        UserAccount.metadata.create_all(engine)
        settings = Settings(_env_file=None, ai_provider="mock", redis_url="", knowledge_vector_enabled=False)
        request = ChatRequest(message=self.request.message, turnId="high-risk")
        with Session(engine) as db:
            user = UserAccount(username="student", display_name="Student", password_hash="unused", roles_csv="ROLE_USER")
            db.add(user)
            db.commit()
            service = ChatService(db, settings)
            with patch("app.agents.harness.ToolQueueService.enqueue_report", side_effect=RuntimeError("down")):
                with self.assertLogs("app.agents.harness", level="ERROR"):
                    events = [event async for event in service.stream_chat(user, request)]
            self.assertTrue(any("emergency services" in event for event in events))
            self.assertEqual(db.query(PsychologicalReport).one().risk_level, RiskLevel.HIGH.value)
            self.assertEqual(db.query(ToolJob).count(), 0)
            retry = service.stream_chat(user, request)
            self.assertIn("event: meta", await anext(retry))
            self.assertEqual(db.query(ToolJob).count(), 3)
            self.assertEqual(db.query(PsychologicalReport).count(), 1)
            await retry.aclose()
