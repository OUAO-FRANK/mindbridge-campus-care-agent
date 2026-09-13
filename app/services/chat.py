from __future__ import annotations

import json
import logging

from sqlalchemy.orm import Session

from app.agents.harness import MindBridgeAgentHarness
from app.core.config import Settings
from app.models.entities import UserAccount
from app.schemas.dtos import ChatRequest, ChatStreamEvent, StudentKnowledgeEvidenceResponse, StudentRunSummary
from app.services.ai import AiClient
from app.services.observability import student_run_view


logger = logging.getLogger(__name__)


class ChatService:
    def __init__(self, db: Session, settings: Settings):
        self.db = db
        self.settings = settings
        self.ai = AiClient(settings)
        self.agent_harness = MindBridgeAgentHarness(db, settings)

    async def stream_chat(self, user: UserAccount, request: ChatRequest):
        outcome = self.agent_harness.run(user, request)
        run_view = student_run_view(outcome.trace_id, outcome.agent_steps, outcome.retrieved_knowledge)
        yield sse(
            "meta",
            ChatStreamEvent(
                type="meta",
                sessionId=outcome.session.public_id,
                traceId=run_view.trace_id,
                runSummary=StudentRunSummary(steps=run_view.steps, knowledgeCount=len(run_view.knowledge)),
                knowledge=[
                    StudentKnowledgeEvidenceResponse(source=item.source, excerpt=item.excerpt)
                    for item in run_view.knowledge
                ],
            ).model_dump(by_alias=True),
        )
        assistant = []
        async for token in self.ai.stream(outcome.response_messages):
            assistant.append(token)
            yield sse("token", ChatStreamEvent(type="token", sessionId=outcome.session.public_id, content=token).model_dump())
        if assistant:
            self.agent_harness.save_assistant_message(
                user,
                outcome.session,
                "".join(assistant),
                getattr(outcome, "turn_id", None),
            )
        try:
            await self.agent_harness.dispatch_tools(outcome.tool_plan)
        except Exception as exc:
            logger.warning(
                "Post-response tool dispatch failed for session=%s report_id=%s: %s",
                outcome.session.public_id,
                outcome.report_id,
                exc,
                exc_info=True,
            )
        yield sse("done", ChatStreamEvent(type="done", sessionId=outcome.session.public_id).model_dump())


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"
