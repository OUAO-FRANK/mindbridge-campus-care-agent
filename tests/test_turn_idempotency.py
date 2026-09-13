import unittest

from app.schemas.dtos import ChatRequest
from app.models.entities import AgentRunTrace, ChatMessage, PsychologicalReport


class TurnIdempotencyTests(unittest.TestCase):
    def test_chat_request_accepts_turn_id(self):
        request = ChatRequest(message="hello", turnId="turn-123")

        self.assertEqual(request.turnId, "turn-123")

    def test_persistence_models_have_turn_id_columns(self):
        self.assertIn("turn_id", ChatMessage.__table__.columns)
        self.assertIn("turn_id", PsychologicalReport.__table__.columns)
        self.assertIn("turn_id", AgentRunTrace.__table__.columns)


if __name__ == "__main__":
    unittest.main()
