from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agents.factory import create_agent_runtime
from app.agents.result import AgentRunResult, AgentStep
from app.core.config import Settings
from app.core.enums import IntentType, MessageRole, RiskLevel
from app.core.ports import ToolGateway
from app.models.entities import AgentRunTrace, ChatMessage, ChatSession, ChatTurnReservation, PsychologicalReport, UserAccount
from app.schemas.dtos import AiMessage, ChatRequest
from app.services.assessment import PsychologyAssessment
from app.services.knowledge import SearchResult
from app.services.mcp_client import MindBridgeMcpToolClient
from app.services.memory import RedisShortTermMemoryStore
from app.services.privacy import PrivacySanitizer
from app.services.tool_queue import ToolQueueService
from app.services.trace import AgentTraceService, read_trace_items


logger = logging.getLogger(__name__)


class TurnConflict(ValueError):
    pass


class SessionNotFound(ValueError):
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
    replayed_reply: str | None = None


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
        prior = self._previous_turn(user.id, request, original_input) if request.turnId else None
        if prior:
            trace, session = prior
            reply = self._find_message(session.id, turn_id, MessageRole.ASSISTANT)
            response_messages = read_trace_items(trace.response_messages_json, AiMessage)
            if reply or response_messages or trace.risk_level == RiskLevel.HIGH.value:
                return self._restore_outcome(trace, session, reply.content if reply else None, response_messages)
        else:
            session = self._resolve_session(user, request.sessionId, original_input)

        agent_run = create_agent_runtime(self.db, self.settings).run(user, session, original_input, model_input)
        try:
            outcome, written = self._persist_turn(
                user, session, turn_id, original_input, model_input, agent_run, prior[0] if prior else None,
            )
        except IntegrityError:
            self.db.rollback()
            prior = self._previous_turn(user.id, request, original_input) if request.turnId else None
            if prior is None:
                raise
            trace, session = prior
            reply = self._find_message(session.id, turn_id, MessageRole.ASSISTANT)
            if agent_run.risk_level != RiskLevel.HIGH or trace.risk_level == RiskLevel.HIGH.value:
                return self._restore_outcome(trace, session, reply.content if reply else None)
            outcome, written = self._persist_turn(user, session, turn_id, original_input, model_input, agent_run, trace)
        if written:
            self.memory.append(outcome.session.public_id, MessageRole.USER.value, original_input)
        self._enqueue(outcome.tool_plan)
        return outcome

    def _previous_turn(self, user_id: int, request: ChatRequest, original_input: str):
        trace = self.db.query(AgentRunTrace).filter_by(user_id=user_id, turn_id=request.turnId).first()
        if trace is None:
            return None
        session = self.db.get(ChatSession, trace.session_id)
        if (
            trace.original_input != original_input
            or session is None
            or session.user_id != user_id
            or (request.sessionId and request.sessionId != session.public_id)
        ):
            raise TurnConflict("This turnId already belongs to a different message or session.")
        return trace, session

    def _persist_turn(
        self, user: UserAccount, session: ChatSession, turn_id: str, original_input: str, model_input: str,
        agent_run: AgentRunResult, previous: AgentRunTrace | None,
    ) -> tuple[AgentHarnessOutcome, bool]:
        if previous is None:
            self.db.add(ChatTurnReservation(user_id=user.id, turn_id=turn_id))
            self.db.flush()
        self.db.add(session)
        self.db.flush()
        written = self._write_message(user, session, MessageRole.USER, original_input, turn_id)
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
            existing=previous,
        )
        trace_id = trace.id
        self.db.commit()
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
            tool_plan=AgentToolPlan(report_id, risk_level),
            trace_id=trace_id,
        ), written

    def _restore_outcome(
        self, trace: AgentRunTrace, session: ChatSession, reply: str | None, response_messages: list[AiMessage] | None = None,
    ) -> AgentHarnessOutcome:
        risk_level = trace.risk_level if trace.report_id is not None else None
        plan = AgentToolPlan(trace.report_id, risk_level)
        outcome = AgentHarnessOutcome(
            session=session,
            turn_id=trace.turn_id,
            original_input=trace.original_input,
            model_input=trace.sanitized_input,
            intent=IntentType(trace.intent),
            risk_level=risk_level,
            assessment=None,
            response_messages=(
                read_trace_items(trace.response_messages_json, AiMessage) if response_messages is None else response_messages
            ),
            agent_steps=read_trace_items(trace.agent_steps_json, AgentStep),
            retrieved_knowledge=read_trace_items(trace.retrieved_knowledge_json, SearchResult),
            report_id=trace.report_id,
            tool_plan=plan,
            trace_id=trace.id,
            replayed_reply=reply,
        )
        self._enqueue(plan)
        return outcome

    def _enqueue(self, plan: AgentToolPlan) -> None:
        if plan.report_id is not None and self.settings.tool_queue_enabled:
            try:
                ToolQueueService(self.db, self.settings).enqueue_report(plan.report_id, plan.risk_level)
            except Exception:
                self.db.rollback()
                logger.exception("Failed to enqueue work for report_id=%s", plan.report_id)

    def save_assistant_message(self, user: UserAccount, session: ChatSession, content: str, turn_id: str | None = None) -> None:
        self.save_message(user, session, MessageRole.ASSISTANT, content, turn_id)

    async def dispatch_tools(self, tool_plan: AgentToolPlan) -> list[str]:
        if tool_plan.report_id is None:
            return []
        if self.settings.tool_queue_enabled:
            return []
        return await self.tool_gateway.handle_report(tool_plan.report_id, tool_plan.risk_level)

    def save_message(self, user: UserAccount, session: ChatSession, role: MessageRole, content: str, turn_id: str | None = None) -> None:
        user_id, session_id, public_id = user.id, session.id, session.public_id
        try:
            written = self._write_message(user, session, role, content, turn_id)
            if written:
                self.db.commit()
        except IntegrityError:
            self.db.rollback()
            existing = self._find_message(session_id, turn_id, role) if turn_id else None
            if existing is None or existing.user_id != user_id:
                raise
            if existing.content != content:
                raise TurnConflict("This turn already has a different saved reply.")
            return
        if written:
            self.memory.append(public_id, role.value, content)

    def _find_message(self, session_id: int, turn_id: str, role: MessageRole) -> ChatMessage | None:
        return self.db.query(ChatMessage).filter_by(session_id=session_id, turn_id=turn_id, role=role.value).first()

    def _write_message(
        self, user: UserAccount, session: ChatSession, role: MessageRole, content: str, turn_id: str | None,
    ) -> bool:
        existing = self._find_message(session.id, turn_id, role) if turn_id else None
        if existing is not None:
            if existing.content != content:
                raise TurnConflict("This turn already has a different saved message.")
            return False
        self.db.add(ChatMessage(user_id=user.id, session_id=session.id, role=role.value, content=content, turn_id=turn_id))
        session.touch()
        return True

    def _resolve_session(self, user: UserAccount, public_id: str | None, text: str) -> ChatSession:
        if public_id:
            session = self.db.query(ChatSession).filter_by(public_id=public_id, user_id=user.id).first()
            if session is None:
                raise SessionNotFound("Session not found")
            return session
        return ChatSession(public_id=uuid.uuid4().hex, user_id=user.id, title=text[:36])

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
                self.db.flush()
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
        self.db.flush()
        return report
