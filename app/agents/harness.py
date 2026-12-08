from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.agents.factory import create_agent_runtime
from app.agents.result import AgentStep
from app.core.config import Settings
from app.core.enums import IntentType, MessageRole, RiskLevel
from app.core.ports import ToolGateway
from app.models.entities import AgentRunTrace, ChatMessage, ChatSession, PsychologicalReport, UserAccount
from app.schemas.dtos import AiMessage, ChatRequest
from app.services.assessment import PsychologyAssessment
from app.services.knowledge import SearchResult
from app.services.mcp_client import MindBridgeMcpToolClient
from app.services.memory import RedisShortTermMemoryStore
from app.services.privacy import PrivacySanitizer
from app.services.tool_queue import ToolQueueService
from app.services.trace import AgentTraceService


logger = logging.getLogger(__name__)


class TurnConflict(ValueError):
    pass


@dataclass
class AgentToolPlan:
    report_id: int | None
    risk_level: str | None

    @property
    def requires_tools(self) -> bool:
        return self.report_id is not None


@dataclass
class AgentHarnessOutcome:
    session: ChatSession
    turn_id: str
    original_input: str
    model_input: str
    intent: IntentType
    risk_level: str | None
    assessment: PsychologyAssessment | None
    response_messages: list[AiMessage]
    agent_steps: list[AgentStep]
    retrieved_knowledge: list[SearchResult]
    report_id: int | None
    tool_plan: AgentToolPlan
    trace_id: int | None


class MindBridgeAgentHarness:
    """Runtime harness for one MindBridge agent turn.

    The harness owns business orchestration around the agent runtime. HTTP/SSE
    code can stay thin while this class manages input preparation, persistence,
    risk report creation, tool planning, and trace data.
    """

    def __init__(self, db: Session, settings: Settings, tool_gateway: ToolGateway | None = None):
        self.db = db
        self.settings = settings
        self.privacy = PrivacySanitizer()
        self.memory = RedisShortTermMemoryStore(settings)
        self.tool_gateway = tool_gateway or MindBridgeMcpToolClient(settings)

    def run(self, user: UserAccount, request: ChatRequest) -> AgentHarnessOutcome:
        original_input = request.message.strip()
        model_input = self.privacy.sanitize(original_input)
        turn_id = request.turnId or uuid.uuid4().hex
        session_id = request.sessionId
        if request.turnId:
            previous = self.db.query(AgentRunTrace).filter_by(user_id=user.id, turn_id=turn_id).first()
            if previous is not None:
                previous_session = self.db.get(ChatSession, previous.session_id)
                if (
                    previous.original_input != original_input or previous_session is None
                    or (session_id and session_id != previous_session.public_id)
                ):
                    raise TurnConflict("This turnId already belongs to a different message or session.")
                session_id = previous_session.public_id
        session = self._resolve_session(user, session_id, original_input)
        agent_run = create_agent_runtime(self.db, self.settings).run(user, session, original_input, model_input)
        self.save_message(user, session, MessageRole.USER, original_input, turn_id)

        report = self._create_report(user, session, original_input, agent_run, turn_id)
        risk_level = report.risk_level if report is not None else None
        report_id = report.id if report is not None else None
        trace = AgentTraceService(self.db).save_run(
            user=user,
            session=session,
            turn_id=turn_id,
            original_input=original_input,
            sanitized_input=model_input,
            memory_brief=agent_run.memory_brief,
            agent_run=agent_run,
            report_id=report_id,
        )
        trace_id = trace.id
        if report_id is not None and self.settings.tool_queue_enabled:
            try:
                ToolQueueService(self.db, self.settings).enqueue_report(report_id, risk_level)
            except Exception:
                self.db.rollback()
                logger.exception("Failed to enqueue work for report_id=%s", report_id)
        tool_plan = AgentToolPlan(report_id=report_id, risk_level=risk_level)
        return AgentHarnessOutcome(
            session=session,
            turn_id=turn_id,
            original_input=original_input,
            model_input=model_input,
            intent=agent_run.intent,
            risk_level=risk_level,
            assessment=agent_run.assessment,
            response_messages=agent_run.response_messages,
            agent_steps=agent_run.steps,
            retrieved_knowledge=agent_run.retrieved_knowledge,
            report_id=report_id,
            tool_plan=tool_plan,
            trace_id=trace_id,
        )

    def save_assistant_message(self, user: UserAccount, session: ChatSession, content: str, turn_id: str | None = None) -> None:
        self.save_message(user, session, MessageRole.ASSISTANT, content, turn_id)

    async def dispatch_tools(self, tool_plan: AgentToolPlan) -> list[str]:
        if tool_plan.report_id is None:
            return []
        if self.settings.tool_queue_enabled:
            return []
        return await self.tool_gateway.handle_report(tool_plan.report_id, tool_plan.risk_level)

    def save_message(self, user: UserAccount, session: ChatSession, role: MessageRole, content: str, turn_id: str | None = None) -> None:
        if turn_id:
            existing = (
                self.db.query(ChatMessage)
                .filter(
                    ChatMessage.user_id == user.id,
                    ChatMessage.session_id == session.id,
                    ChatMessage.turn_id == turn_id,
                    ChatMessage.role == role.value,
                )
                .first()
            )
            if existing is not None:
                return
        self.db.add(ChatMessage(user_id=user.id, session_id=session.id, role=role.value, content=content, turn_id=turn_id))
        session.touch()
        self.db.add(session)
        self.db.commit()
        self.memory.append(session.public_id, role.value, content)

    def _resolve_session(self, user: UserAccount, public_id: str | None, text: str) -> ChatSession:
        if public_id:
            session = self.db.query(ChatSession).filter(ChatSession.public_id == public_id, ChatSession.user_id == user.id).first()
            if session is None:
                raise ValueError("Session not found")
            return session
        session = ChatSession(public_id=uuid.uuid4().hex, user_id=user.id, title=text[:36])
        self.db.add(session)
        self.db.commit()
        self.db.refresh(session)
        return session

    def _create_report(self, user: UserAccount, session: ChatSession, text: str, agent_run, turn_id: str) -> PsychologicalReport | None:
        existing = (
            self.db.query(PsychologicalReport)
            .filter(PsychologicalReport.user_id == user.id, PsychologicalReport.turn_id == turn_id)
            .first()
        )
        assessment = agent_run.assessment
        if not agent_run.requires_report or assessment is None:
            return existing
        if existing is not None:
            if assessment.risk == RiskLevel.HIGH and existing.risk_level != RiskLevel.HIGH.value:
                existing.intent = agent_run.intent.value
                existing.emotion = assessment.emotion.value
                existing.emotion_score = assessment.emotion_score
                existing.risk_level = assessment.risk.value
                existing.confidence = assessment.confidence
                existing.action_required = assessment.action_required
                existing.summary = assessment.summary
                self.db.commit()
            return existing
        report = PsychologicalReport(
            user_id=user.id,
            session_id=session.id,
            turn_id=turn_id,
            content=text,
            intent=agent_run.intent.value,
            emotion=agent_run.assessment.emotion.value,
            emotion_score=agent_run.assessment.emotion_score,
            risk_level=agent_run.assessment.risk.value,
            confidence=agent_run.assessment.confidence,
            action_required=agent_run.assessment.action_required,
            summary=agent_run.assessment.summary,
        )
        self.db.add(report)
        self.db.commit()
        self.db.refresh(report)
        return report
