from __future__ import annotations

import json

from sqlalchemy.orm import Session

from app.models.entities import AlertRecord, AgentRunTrace, CaseNote, ChatMessage, ChatSession, DeadLetterRecord, ExcelRecord, PsychologicalReport, RiskCase, ToolAuditRecord, ToolJob, UserAccount
from app.schemas.dtos import AgentRunTraceResponse, CaseNoteResponse, ConversationMessageResponse, ConversationResponse, DeadLetterResponse, ReportResponse, RiskCaseResponse, ToolAuditResponse, ToolJobResponse, ToolRecordResponse
from app.services.observability import admin_trace_steps
from app.services.privacy import PrivacySanitizer


class ReportService:
    def __init__(self, db: Session):
        self.db = db
        self.privacy = PrivacySanitizer()

    def latest_reports(self, user_id: int | None = None) -> list[ReportResponse]:
        query = (
            self.db.query(PsychologicalReport, UserAccount.username, UserAccount.display_name, ChatSession.public_id)
            .outerjoin(UserAccount, UserAccount.id == PsychologicalReport.user_id)
            .outerjoin(ChatSession, ChatSession.id == PsychologicalReport.session_id)
            .order_by(PsychologicalReport.created_at.desc(), PsychologicalReport.id.desc())
        )
        if user_id is not None:
            query = query.filter(PsychologicalReport.user_id == user_id)
        return [self._report_response(report, username, name, session_id) for report, username, name, session_id in query.limit(100)]

    def excel_records(self) -> list[ToolRecordResponse]:
        rows = self.db.query(ExcelRecord).order_by(ExcelRecord.created_at.desc()).limit(100).all()
        return [
            ToolRecordResponse(id=row.id, reportId=row.report_id, status=row.status, message=row.message, createdAt=row.created_at, filePath=row.file_path)
            for row in rows
        ]

    def alert_records(self) -> list[ToolRecordResponse]:
        rows = self.db.query(AlertRecord).order_by(AlertRecord.created_at.desc()).limit(100).all()
        return [
            ToolRecordResponse(
                id=row.id,
                reportId=row.report_id,
                status=row.status,
                message=row.message,
                createdAt=row.created_at,
                channel=row.channel,
                recipient=row.recipient,
            )
            for row in rows
        ]

    def risk_cases(self) -> list[RiskCaseResponse]:
        rows = self.db.query(RiskCase).order_by(RiskCase.updated_at.desc()).limit(100).all()
        return [
            RiskCaseResponse(
                id=row.id,
                reportId=row.report_id,
                riskLevel=row.risk_level,
                status=row.status,
                owner=row.owner,
                summary=self.privacy.sanitize(row.summary),
                handoffSummary=self.privacy.sanitize(row.handoff_summary),
                acknowledgedBy=row.acknowledged_by,
                acknowledgedAt=row.acknowledged_at,
                createdAt=row.created_at,
                updatedAt=row.updated_at,
            )
            for row in rows
        ]

    def risk_case(self, case_id: int) -> RiskCaseResponse:
        row = self.db.get(RiskCase, case_id)
        if row is None:
            raise ValueError("Case not found")
        return RiskCaseResponse(
            id=row.id,
            reportId=row.report_id,
            riskLevel=row.risk_level,
            status=row.status,
            owner=row.owner,
            summary=self.privacy.sanitize(row.summary),
            handoffSummary=self.privacy.sanitize(row.handoff_summary),
            acknowledgedBy=row.acknowledged_by,
            acknowledgedAt=row.acknowledged_at,
            createdAt=row.created_at,
            updatedAt=row.updated_at,
        )

    def case_notes(self, case_id: int) -> list[CaseNoteResponse]:
        rows = self.db.query(CaseNote).filter(CaseNote.case_id == case_id).order_by(CaseNote.created_at.asc()).all()
        return [
            CaseNoteResponse(id=row.id, caseId=row.case_id, actor=row.actor, note=row.note, createdAt=row.created_at)
            for row in rows
        ]

    def tool_jobs(self) -> list[ToolJobResponse]:
        rows = self.db.query(ToolJob).order_by(ToolJob.created_at.desc()).limit(100).all()
        return [
            ToolJobResponse(
                id=row.id,
                reportId=row.report_id,
                kind=row.kind,
                status=row.status,
                attempts=row.attempts,
                maxAttempts=row.max_attempts,
                dependsOnJobId=row.depends_on_job_id,
                runAfter=row.run_after,
                lastError=row.last_error,
                createdAt=row.created_at,
                updatedAt=row.updated_at,
            )
            for row in rows
        ]

    def dead_letters(self) -> list[DeadLetterResponse]:
        rows = self.db.query(DeadLetterRecord).order_by(DeadLetterRecord.created_at.desc()).limit(100).all()
        return [
            DeadLetterResponse(
                id=row.id,
                jobId=row.job_id,
                reportId=row.report_id,
                kind=row.kind,
                reason=row.reason,
                payload=row.payload,
                createdAt=row.created_at,
            )
            for row in rows
        ]

    def agent_run_traces(self) -> list[AgentRunTraceResponse]:
        rows = (
            self.db.query(
                AgentRunTrace.id,
                ChatSession.public_id,
                AgentRunTrace.report_id,
                UserAccount.username,
                AgentRunTrace.intent,
                AgentRunTrace.risk_level,
                AgentRunTrace.sanitized_input,
                (AgentRunTrace.memory_brief != "").label("has_memory"),
                AgentRunTrace.agent_steps_json,
                AgentRunTrace.retrieved_knowledge_json,
                AgentRunTrace.created_at,
            )
            .select_from(AgentRunTrace)
            .outerjoin(UserAccount, UserAccount.id == AgentRunTrace.user_id)
            .outerjoin(ChatSession, ChatSession.id == AgentRunTrace.session_id)
            .order_by(AgentRunTrace.created_at.desc(), AgentRunTrace.id.desc())
            .limit(100)
        )
        return [
            AgentRunTraceResponse(
                id=row.id,
                sessionId=row.public_id or "",
                reportId=row.report_id,
                username=row.username or "",
                intent=row.intent,
                riskLevel=row.risk_level,
                sanitizedInput=row.sanitized_input,
                memoryBrief="会话记忆已在运行时注入，详情不对观察台公开。" if row.has_memory else "无相关历史记忆。",
                agentSteps=admin_trace_steps(_objects(row.agent_steps_json)),
                retrievedKnowledge=_objects(row.retrieved_knowledge_json),
                createdAt=row.created_at,
            )
            for row in rows
        ]

    def tool_audits(self) -> list[ToolAuditResponse]:
        rows = self.db.query(ToolAuditRecord).order_by(ToolAuditRecord.created_at.desc()).limit(100).all()
        return [
            ToolAuditResponse(
                id=row.id,
                jobId=row.job_id,
                reportId=row.report_id,
                toolName=row.tool_name,
                policy=row.policy,
                allowed=row.allowed,
                status=row.status,
                reason=row.reason,
                payload=_loads(row.payload, {}),
                createdAt=row.created_at,
                updatedAt=row.updated_at,
            )
            for row in rows
        ]

    def conversation(self, public_id: str) -> ConversationResponse:
        session = self.db.query(ChatSession).filter(ChatSession.public_id == public_id).first()
        if session is None:
            raise ValueError("Session not found")
        rows = self.db.query(ChatMessage).filter(ChatMessage.session_id == session.id).order_by(ChatMessage.created_at.asc()).all()
        return ConversationResponse(
            sessionId=session.public_id,
            title=self.privacy.sanitize(session.title),
            messages=[
                ConversationMessageResponse(
                    role=row.role,
                    content=self.privacy.sanitize(row.content),
                    createdAt=row.created_at,
                )
                for row in rows
            ],
        )

    def _report_response(
        self, report: PsychologicalReport, username: str | None, display_name: str | None, session_id: str | None
    ) -> ReportResponse:
        return ReportResponse(
            id=report.id,
            sessionId=session_id or "",
            username=username or "",
            displayName=display_name or "",
            content=self.privacy.sanitize(report.content),
            intent=report.intent,
            emotion=report.emotion,
            emotionScore=report.emotion_score,
            riskLevel=report.risk_level,
            confidence=report.confidence,
            actionRequired=report.action_required,
            summary=self.privacy.sanitize(report.summary),
            createdAt=report.created_at,
        )


def _loads(raw: str, default):
    try:
        value = json.loads(raw or "")
    except (ValueError, RecursionError):
        return default
    return value if isinstance(value, type(default)) else default


def _objects(raw: str) -> list[dict]:
    return [item for item in _loads(raw, []) if isinstance(item, dict)]
