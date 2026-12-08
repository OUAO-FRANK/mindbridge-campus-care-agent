import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.agents.factory import create_agent_runtime
from app.agents.harness import MindBridgeAgentHarness
from app.core.config import Settings
from app.schemas.dtos import ChatRequest
from app.models.entities import AgentRunTrace, ChatMessage, ChatSession, PsychologicalReport, UserAccount


class TurnIdempotencyTests(unittest.TestCase):
    def test_chat_request_accepts_turn_id(self):
        request = ChatRequest(message="hello", turnId="turn-123")

        self.assertEqual(request.turnId, "turn-123")

    def test_persistence_models_have_turn_id_columns(self):
        self.assertIn("turn_id", ChatMessage.__table__.columns)
        self.assertIn("turn_id", PsychologicalReport.__table__.columns)
        self.assertIn("turn_id", AgentRunTrace.__table__.columns)

    def test_concurrent_first_turns_share_one_persisted_session(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = (Path(temporary.name) / "turns.sqlite3").as_posix()
        engine = create_engine(f"sqlite:///{path}")
        self.addCleanup(engine.dispose)
        UserAccount.metadata.create_all(engine)
        settings = Settings(_env_file=None, ai_provider="mock", redis_url="", knowledge_vector_enabled=False)
        request = ChatRequest(message="Explain Python closures", turnId="shared-turn")
        with Session(engine) as db:
            user = UserAccount(username="student", display_name="Student", password_hash="unused", roles_csv="ROLE_USER")
            db.add(user)
            db.commit()
            user_id = user.id

        ready = Barrier(2)

        def synchronized_runtime(db, settings):
            ready.wait(timeout=5)
            return create_agent_runtime(db, settings)

        def prepare():
            with Session(engine) as db:
                outcome = MindBridgeAgentHarness(db, settings).run(db.get(UserAccount, user_id), request)
                return outcome.session.public_id, outcome.trace_id

        with patch("app.agents.harness.create_agent_runtime", side_effect=synchronized_runtime):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first, second = list(pool.map(lambda _: prepare(), range(2)))
        self.assertEqual(first, second)
        with Session(engine) as db:
            self.assertEqual(db.query(ChatSession).count(), 1)
            self.assertEqual(db.query(AgentRunTrace).count(), 1)
            self.assertEqual(db.query(ChatMessage).count(), 1)


if __name__ == "__main__":
    unittest.main()
