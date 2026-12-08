import json
import unittest
from dataclasses import asdict
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from app.agents.result import AgentStep
from app.core.config import Settings
from app.schemas.dtos import AiMessage, ChatRequest
from app.services.chat import ChatService
from app.services.knowledge import SearchResult
from app.services.observability import admin_trace_steps, student_run_view
from app.services.report import ReportService


class StudentRunViewTests(unittest.TestCase):
    def test_builds_safe_summary_and_evidence(self):
        view = student_run_view(
            trace_id=12,
            steps=[
                AgentStep(1, "UnderstandingAgent", "ARTIFACT_PUBLISHED", "intent artifact"),
                AgentStep(2, "SafetyAgent", "SAFETY_OVERRIDE", "risk=HIGH"),
                AgentStep(3, "ContextAgent", "ARTIFACT_PUBLISHED", "context artifact"),
                AgentStep(4, "ResponseAgent", "ARTIFACT_PUBLISHED", "response artifact"),
                AgentStep(5, "CoordinatorAgent", "FINAL_ACCEPTED", "accepted"),
            ],
            knowledge=[SearchResult(1, "exam-season-guidance.md", "考试期间要保证睡眠和规律进食。", 0.9)],
        )

        self.assertEqual(view.trace_id, 12)
        self.assertEqual(view.steps, ["理解当前问题", "完成安全检查", "查阅校园心理资料", "生成并复审建议"])
        self.assertEqual(view.knowledge[0].source, "exam-season-guidance.md")
        serialized = json.dumps(asdict(view), ensure_ascii=False)
        self.assertNotIn("HIGH", serialized)
        self.assertNotIn("risk=", serialized)

    def test_limits_evidence_and_handles_missing_trace(self):
        knowledge = [
            SearchResult(index, f"source-{index}.md", "  长文本  " * 100, 0.9)
            for index in range(5)
        ]

        view = student_run_view(None, [], knowledge)

        self.assertIsNone(view.trace_id)
        self.assertEqual(view.steps, [])
        self.assertEqual(len(view.knowledge), 3)
        self.assertLessEqual(len(view.knowledge[0].excerpt), 183)
        self.assertTrue(view.knowledge[0].excerpt.endswith("..."))


class AdminTraceViewTests(unittest.TestCase):
    def test_strips_private_agent_payloads_from_admin_trace(self):
        steps = admin_trace_steps(
            [
                {
                    "kind": "agent_event",
                    "type": "MESSAGE_SENT",
                    "actor": "ContextAgent",
                    "message": "private memory content",
                    "metadata": {"privateMemoryKey": "redis:key"},
                },
                {
                    "kind": "agent_task",
                    "id": "task-1",
                    "title": "Build response",
                    "status": "CLOSED",
                    "metadata": {"prompt": "hidden"},
                },
                {
                    "kind": "agent_artifact",
                    "id": "artifact-1",
                    "owner": "ResponseAgent",
                    "artifactKind": "response_proposal",
                    "confidence": 0.9,
                    "payload": {"messages": [{"role": "system", "content": "private prompt"}]},
                },
            ]
        )

        serialized = json.dumps(steps, ensure_ascii=False)
        self.assertIn("MESSAGE_SENT", serialized)
        self.assertIn("response_proposal", serialized)
        for field in ["private memory content", "privateMemoryKey", "redis:key", "hidden", "prompt", "messages"]:
            self.assertNotIn(field, serialized)

    def test_report_trace_response_has_no_private_payload_fields(self):
        row = SimpleNamespace(
            id=1,
            user_id=2,
            session_id=3,
            report_id=None,
            intent="CONSULT",
            risk_level="LOW",
            sanitized_input="masked input",
            memory_brief="private memory summary",
            agent_steps_json=json.dumps([{"kind": "agent_artifact", "payload": {"prompt": "secret"}}]),
            retrieved_knowledge_json="[]",
            response_messages_json=json.dumps([{"role": "system", "content": "secret"}]),
            assessment_json=json.dumps({"privateMemoryKey": "secret"}),
            created_at=datetime.now(),
        )

        class Rows:
            def order_by(self, *_args):
                return self

            def limit(self, *_args):
                return self

            def all(self):
                return [row]

        class FakeDb:
            def query(self, *_args):
                return Rows()

            def get(self, model, identifier):
                return SimpleNamespace(username="student", public_id="session-1")

        trace = ReportService(FakeDb()).agent_run_traces()[0].model_dump(mode="json")
        serialized = json.dumps(trace, ensure_ascii=False)
        self.assertEqual(trace["agentSteps"], [{"kind": "agent_artifact"}])
        for field in ["originalInput", "responseMessages", "assessment", "secret", "prompt"]:
            self.assertNotIn(field, serialized)

    def test_admin_conversation_masks_personal_identifiers(self):
        session = SimpleNamespace(id=4, public_id="session-1", title="咨询")
        rows = [
            SimpleNamespace(role="USER", content="电话 13800138000，邮箱 a@example.com", created_at=datetime.now()),
        ]

        class Query:
            def first(self):
                return session

            def filter(self, *_args):
                return self

            def order_by(self, *_args):
                return self

            def all(self):
                return rows

        class FakeDb:
            def query(self, *_args):
                return Query()

            def get(self, model, identifier):
                return session

        conversation = ReportService(FakeDb()).conversation("session-1")

        self.assertNotIn("13800138000", conversation.messages[0].content)
        self.assertNotIn("a@example.com", conversation.messages[0].content)


class ChatMetaTests(unittest.IsolatedAsyncioTestCase):
    async def test_meta_exposes_only_student_safe_observability(self):
        async def fake_stream(_messages):
            yield "建议"

        outcome = SimpleNamespace(
            session=SimpleNamespace(public_id="session-1"),
            trace_id=12,
            agent_steps=[
                AgentStep(1, "UnderstandingAgent", "ARTIFACT_PUBLISHED", "intent artifact"),
                AgentStep(2, "SafetyAgent", "SAFETY_OVERRIDE", "risk=HIGH"),
                AgentStep(3, "ContextAgent", "ARTIFACT_PUBLISHED", "context artifact"),
            ],
            retrieved_knowledge=[SearchResult(1, "exam-season-guidance.md", "先保证规律睡眠。", 0.9)],
            response_messages=[AiMessage(role="user", content="hello")],
            risk_level=None,
            tool_plan=SimpleNamespace(report_id=None),
        )
        harness = SimpleNamespace(
            run=lambda _user, _request: outcome,
            save_assistant_message=lambda *_args: None,
            dispatch_tools=lambda _plan: _empty_async_list(),
        )
        ai = SimpleNamespace(stream=fake_stream)

        with patch("app.services.chat.MindBridgeAgentHarness", return_value=harness), patch(
            "app.services.chat.AiClient", return_value=ai
        ):
            chunks = [
                chunk
                async for chunk in ChatService(None, Settings(ai_provider="mock")).stream_chat(
                    SimpleNamespace(), ChatRequest(message="hello")
                )
            ]

        meta = json.loads(chunks[0].split("data: ", 1)[1].strip())
        self.assertEqual(meta["type"], "meta")
        self.assertEqual(meta["traceId"], 12)
        self.assertEqual(meta["runSummary"]["steps"], ["理解当前问题", "完成安全检查", "查阅校园心理资料"])
        self.assertEqual(meta["knowledge"][0]["source"], "exam-season-guidance.md")
        self.assertNotIn("riskLevel", meta)
        self.assertNotIn("agentSteps", meta)
        serialized = json.dumps(meta, ensure_ascii=False)
        for field in ["HIGH", "MEDIUM", "LOW", "agentSteps", "artifact", "privateMemory", "prompt"]:
            self.assertNotIn(field, serialized)


async def _empty_async_list():
    return []


if __name__ == "__main__":
    unittest.main()
