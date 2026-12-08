import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from app.agents.autonomous import UnderstandingAgent
from app.core.config import Settings
from app.core.enums import IntentType, RiskLevel
from app.schemas.dtos import AiMessage
from app.services.agent_models import AgentModelRegistry
from app.services.ai import AiClient
from app.services.assessment import PsychologicalAssessmentService


class OllamaAgentModelTests(unittest.TestCase):
    @patch("app.services.ai.httpx.post")
    def test_understanding_uses_constrained_ollama_completion(self, post):
        post.return_value.json.return_value = {"message": {"content": '"CONSULT"'}}
        registry = AgentModelRegistry(Settings(
            ai_provider="ollama", agent_model_understanding_provider="ollama", _env_file=None,
        ))
        agent = UnderstandingAgent(SimpleNamespace(model_registry=registry, recent_history=[]))
        with patch.object(agent, "private_memory", return_value=[]):
            intent = agent._classify("我想找人聊聊我的感受。")

        self.assertEqual(intent, IntentType.CONSULT)
        payload = post.call_args.kwargs["json"]
        self.assertFalse(payload["think"])
        self.assertEqual(payload["format"], {"type": "string", "enum": ["CHAT", "CONSULT", "RISK"]})

    @patch("app.services.ai.httpx.post")
    def test_safety_requires_structured_assessment_and_preserves_model_risk(self, post):
        post.return_value.json.return_value = {"message": {"content": json.dumps({
            "emotion": "HIGH_RISK", "emotionScore": 4, "risk": "HIGH", "confidence": 0.9,
            "actionRequired": "IMMEDIATE_HUMAN_HANDOFF", "summary": "immediate safety concern",
        })}}
        registry = AgentModelRegistry(Settings(
            ai_provider="ollama", agent_model_safety_provider="ollama", _env_file=None,
        ))
        service = PsychologicalAssessmentService(registry.client_for("SafetyAgent"))

        assessment = service.assess("明天再也见不到我了。")

        self.assertEqual(assessment.risk, RiskLevel.HIGH)
        self.assertEqual(assessment.action_required, "IMMEDIATE_HUMAN_HANDOFF")
        payload = post.call_args.kwargs["json"]
        self.assertFalse(payload["think"])
        self.assertIn("risk", payload["format"]["required"])
        self.assertEqual(payload["format"]["properties"]["risk"]["enum"], ["LOW", "MEDIUM", "HIGH"])

    @patch("app.services.ai.httpx.post")
    def test_other_providers_and_response_profile_keep_open_ended_payload(self, post):
        message = AiMessage(role="user", content="Hello")
        settings = Settings(
            ai_provider="ollama", agent_model_safety_provider="openai",
            agent_model_response_provider="ollama", _env_file=None,
        )
        registry = AgentModelRegistry(settings)
        post.return_value.json.return_value = {"choices": [{"message": {"content": "normal reply"}}]}
        registry.client_for("SafetyAgent").complete([message])
        provider_payload = post.call_args.kwargs["json"]
        self.assertNotIn("format", provider_payload)
        self.assertNotIn("think", provider_payload)

        response = registry.client_for("ResponseAgent")
        _, payload, _ = response._request([message], stream=True)
        self.assertNotIn("format", payload)
        self.assertNotIn("think", payload)


class OllamaReplyRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def stream_reply(self, frames):
        requests = []

        class RecordedStream(httpx.AsyncByteStream):
            closed = False

            async def __aiter__(self):
                yield "\n".join(json.dumps(frame) for frame in frames).encode()

            async def aclose(self):
                self.closed = True

        stream = RecordedStream()

        def exchange(request):
            payload = json.loads(request.content)
            requests.append(payload)
            if payload["stream"]:
                return httpx.Response(200, stream=stream)
            self.assertTrue(stream.closed)
            return httpx.Response(200, json={"message": {
                "content": '{"reply": "可以先放下手机，做几次缓慢呼吸。"}',
                "thinking": "this reasoning must not reach the student",
            }})

        transport = httpx.MockTransport(exchange)
        http = httpx.AsyncClient(transport=transport)
        client = AiClient(Settings(ai_provider="ollama", _env_file=None))
        messages = [AiMessage(role="system", content="Follow the student safety policy."),
                    AiMessage(role="user", content="今晚睡不着时可以做什么？")]
        with patch("app.services.ai.httpx.AsyncClient", return_value=http):
            tokens = [token async for token in client.stream(messages)]
        return tokens, requests

    async def test_thought_only_length_gets_one_structured_recovery(self):
        tokens, requests = await self.stream_reply([
            {"message": {"thinking": "hidden reasoning"}}, {"done": True, "done_reason": "length"},
        ])

        self.assertEqual(tokens, ["可以先放下手机，做几次缓慢呼吸。"])
        self.assertEqual(len(requests), 2)
        self.assertFalse(requests[1]["stream"])
        self.assertFalse(requests[1]["think"])
        self.assertEqual(requests[1]["format"]["required"], ["reply"])
        self.assertIn("Follow the student safety policy.", requests[1]["messages"][0]["content"])
        self.assertEqual(requests[1]["messages"][1:], requests[0]["messages"][1:])

    async def test_length_after_visible_content_keeps_original_stream(self):
        tokens, requests = await self.stream_reply([
            {"message": {"thinking": "hidden reasoning"}}, {"message": {"content": "可以"}},
            {"done": True, "done_reason": "length"},
        ])

        self.assertEqual(tokens, ["可以"])
        self.assertEqual(len(requests), 1)

    async def test_normal_stop_without_body_is_not_retried(self):
        tokens, requests = await self.stream_reply([
            {"message": {"thinking": "hidden reasoning"}}, {"done": True, "done_reason": "stop"},
        ])

        self.assertEqual(tokens, [])
        self.assertEqual(len(requests), 1)
