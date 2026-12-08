import unittest
from unittest.mock import patch

from app.api.routes import agent_status
from app.core.config import Settings
from app.schemas.dtos import AiMessage
from app.services.agent_models import AgentModelRegistry
from app.services.ai import AiClient


class FakeStreamResponse:
    def __init__(self, lines):
        self.lines = lines

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    def raise_for_status(self):
        return None

    async def aiter_lines(self):
        for line in self.lines:
            yield line


class FakeAsyncClient:
    def __init__(self, response):
        self.response = response
        self.request = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    def stream(self, method, url, **kwargs):
        self.request = (method, url, kwargs)
        return self.response


class DeepSeekAiClientTests(unittest.IsolatedAsyncioTestCase):
    @patch("app.services.ai.httpx.post")
    def test_complete_uses_deepseek_chat_completions(self, post):
        response = post.return_value
        response.json.return_value = {"choices": [{"message": {"content": "你好"}}]}
        settings = Settings(
            ai_provider="deepseek",
            deepseek_base_url="https://api.deepseek.com/",
            deepseek_api_key="test-key",
            deepseek_model="deepseek-v4-flash",
        )

        result = AiClient(settings).complete([AiMessage(role="user", content="hello")])

        self.assertEqual(result, "你好")
        post.assert_called_once()
        url = post.call_args.args[0]
        kwargs = post.call_args.kwargs
        self.assertEqual(url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(kwargs["json"]["model"], "deepseek-v4-flash")
        self.assertFalse(kwargs["json"]["stream"])

    async def test_stream_parses_deepseek_sse(self):
        response = FakeStreamResponse([
            ': keepalive',
            'data:{"choices":[{"delta":{"content":"你"}}]}',
            '',
            'data: {"choices":[{"delta":{"content":"好"}}]}',
            '',
            'data: {"choices":[],"usage":{"completion_tokens":2}}',
            '',
            "data: [DONE]",
        ])
        client = FakeAsyncClient(response)
        settings = Settings(
            ai_provider="deepseek",
            deepseek_base_url="https://api.deepseek.com/",
            deepseek_api_key="test-key",
            deepseek_model="deepseek-v4-flash",
        )

        with patch("app.services.ai.httpx.AsyncClient", return_value=client):
            tokens = [token async for token in AiClient(settings).stream([
                AiMessage(role="user", content="hello"),
            ])]

        self.assertEqual(tokens, ["你", "好"])
        method, url, kwargs = client.request
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(kwargs["json"]["model"], "deepseek-v4-flash")
        self.assertTrue(kwargs["json"]["stream"])


class DeepSeekAgentModelTests(unittest.TestCase):
    def test_registry_uses_deepseek_model(self):
        settings = Settings(
            ai_provider="deepseek",
            deepseek_model="deepseek-v4-flash",
        )
        registry = AgentModelRegistry(settings)

        profile = registry.profile_for("ResponseAgent")
        client = registry.client_for("ResponseAgent")

        self.assertEqual(profile.provider, "deepseek")
        self.assertEqual(profile.model, "deepseek-v4-flash")
        self.assertEqual(client.settings.deepseek_model, "deepseek-v4-flash")

    def test_agent_provider_override_is_case_insensitive(self):
        settings = Settings(ai_provider="mock", agent_model_response_provider=" OpenAI ")
        profile = AgentModelRegistry(settings).profile_for("ResponseAgent")
        self.assertEqual((profile.provider, profile.model), ("openai", settings.openai_model))


class DeepSeekAgentStatusTests(unittest.TestCase):
    @patch("app.api.routes.get_settings")
    def test_status_reports_deepseek(self, get_settings):
        get_settings.return_value = Settings(
            ai_provider="deepseek",
            deepseek_model="deepseek-v4-flash",
        )

        result = agent_status(None)

        self.assertEqual(result["provider"], "deepseek")
        self.assertEqual(result["model"], "deepseek-v4-flash")
        self.assertTrue(result["realModelEnabled"])


if __name__ == "__main__":
    unittest.main()
