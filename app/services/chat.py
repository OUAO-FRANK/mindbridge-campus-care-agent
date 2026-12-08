from __future__ import annotations

import json
import logging
import re

from starlette.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.agents.harness import MindBridgeAgentHarness
from app.core.config import Settings
from app.core.enums import RiskLevel
from app.models.entities import ChatSession, UserAccount
from app.schemas.dtos import ChatRequest, ChatStreamEvent, StudentKnowledgeEvidenceResponse, StudentRunSummary
from app.services.ai import AiClient
from app.services.observability import student_run_view


logger = logging.getLogger(__name__)


class ChatService:
    def __init__(self, db: Session, settings: Settings, session_factory=None):
        self.settings = settings
        self.session_factory = session_factory
        self.ai = AiClient(settings)
        self.agent_harness = MindBridgeAgentHarness(db, settings)

    def prepare(self, user: UserAccount, request: ChatRequest):
        outcome = self.agent_harness.run(user, request)
        # Load ORM fields while the preparation session is still open.
        session_id = outcome.session.public_id
        return outcome, session_id

    async def stream_chat(self, user: UserAccount, request: ChatRequest):
        outcome, session_id = await run_in_threadpool(self.prepare, user, request)
        async for chunk in self.stream_prepared(user, request, outcome, session_id):
            yield chunk

    async def stream_prepared(self, user: UserAccount | int, request: ChatRequest, outcome, session_id: str):
        high_risk = outcome.risk_level == RiskLevel.HIGH.value
        run_view = student_run_view(outcome.trace_id, outcome.agent_steps, outcome.retrieved_knowledge)
        yield sse(
            "meta",
            ChatStreamEvent(
                type="meta",
                sessionId=session_id,
                traceId=run_view.trace_id,
                runSummary=StudentRunSummary(steps=run_view.steps, knowledgeCount=len(run_view.knowledge)),
                knowledge=[
                    StudentKnowledgeEvidenceResponse(source=item.source, excerpt=item.excerpt)
                    for item in run_view.knowledge
                ],
            ).model_dump(by_alias=True),
        )
        assistant = []
        if high_risk:
            tokens = safety_response(request.message)
        else:
            tokens = self.ai.stream(outcome.response_messages)
        async for token in tokens:
            assistant.append(token)
            yield sse("token", ChatStreamEvent(type="token", sessionId=session_id, content=token).model_dump())
        if assistant:
            await run_in_threadpool(
                self._save_reply,
                user,
                outcome.session,
                "".join(assistant),
                getattr(outcome, "turn_id", None),
            )
        if not self.settings.tool_queue_enabled:
            await self._dispatch(outcome, session_id)
        yield sse("done", ChatStreamEvent(type="done", sessionId=session_id).model_dump())

    def _save_reply(self, user, session, text, turn_id):
        if self.session_factory is None:
            self.agent_harness.save_assistant_message(user, session, text, turn_id)
            return
        with self.session_factory() as db:
            current_session = db.get(ChatSession, session.id)
            current_user = db.get(UserAccount, user)
            if current_session is not None and current_user is not None:
                MindBridgeAgentHarness(db, self.settings).save_assistant_message(
                    current_user, current_session, text, turn_id
                )

    async def _dispatch(self, outcome, session_id: str) -> None:
        try:
            await self.agent_harness.dispatch_tools(outcome.tool_plan)
        except Exception as exc:
            logger.warning(
                "Post-response tool dispatch failed for session=%s report_id=%s: %s",
                session_id,
                outcome.report_id,
                exc,
                exc_info=True,
            )


async def safety_response(message: str):
    if re.search(r"[\u4e00-\u9fff]", message):
        yield (
            "谢谢你告诉我。现在请先保护自己和身边人的安全，尽可能远离可能造成伤害的物品或地点。"
            "如果你已经受伤，或你或他人可能马上受到伤害，请立即联系当地紧急救援服务。"
            "如果安全可行，请马上联系一位信任的人，请对方陪你或帮你求助。你现在安全吗？"
        )
    else:
        yield (
            "Thank you for telling me. If you can do so safely, move away from anything that could cause harm. "
            "If you are injured or anyone is in immediate danger, contact local emergency services now. "
            "Please reach out to someone you trust who can stay with you or help you get support. Are you safe right now?"
        )


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"
