from __future__ import annotations

import smtplib
import ssl
from datetime import datetime, timezone
from email.message import EmailMessage
from os import replace
from pathlib import Path
from tempfile import NamedTemporaryFile

from filelock import FileLock
from openpyxl import Workbook, load_workbook
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.enums import RiskCaseStatus, ToolStatus
from app.models.entities import AlertRecord, CaseNote, ExcelRecord, PsychologicalReport, RiskCase, UserAccount
from app.services.skills import MindBridgeSkillLibrary


_CASE_TRANSITIONS = {
    RiskCaseStatus.OPEN.value: {RiskCaseStatus.OPEN.value, RiskCaseStatus.ALERT_SENT.value, RiskCaseStatus.ACKNOWLEDGED.value, RiskCaseStatus.RESOLVED.value},
    RiskCaseStatus.ALERT_SENT.value: {RiskCaseStatus.ALERT_SENT.value, RiskCaseStatus.ACKNOWLEDGED.value, RiskCaseStatus.RESOLVED.value},
    RiskCaseStatus.ACKNOWLEDGED.value: {RiskCaseStatus.ACKNOWLEDGED.value, RiskCaseStatus.RESOLVED.value},
    RiskCaseStatus.RESOLVED.value: {RiskCaseStatus.RESOLVED.value},
}


def ensure_case_transition(current: str, target: str) -> None:
    allowed = _CASE_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise ValueError(f"不允许将个案状态从 {current} 变更为 {target}")


class ToolOrchestrationService:
    def __init__(self, db: Session, settings: Settings):
        self.db = db
        self.settings = settings

    def write_excel(self, report: PsychologicalReport) -> ExcelRecord:
        path = Path(self.settings.excel_path)
        workbook_path = path.resolve()
        workbook_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = workbook_path.with_name(f"{workbook_path.name}.lock")
        with FileLock(lock_path).acquire(timeout=30, poll_interval=0.01):
            existing = (
                self.db.query(ExcelRecord)
                .filter(ExcelRecord.report_id == report.id, ExcelRecord.status == ToolStatus.SUCCESS.value)
                .with_for_update()
                .first()
            )
            if existing is not None:
                self.db.commit()
                return existing
            if workbook_path.exists():
                with workbook_path.open("rb") as source:
                    workbook = load_workbook(source)
                sheet = workbook.active
            else:
                workbook = Workbook()
                sheet = workbook.active
                sheet.title = "MindBridge Risk Ledger"
                sheet.append(["reportId", "riskLevel", "emotion", "confidence", "summary", "createdAt"])
            try:
                rows = sheet.iter_rows(min_row=2, max_col=1, values_only=True)
                if not any(existing_id == report.id for (existing_id,) in rows):
                    sheet.append([report.id, report.risk_level, report.emotion, report.confidence, report.summary, report.created_at.isoformat()])
                    sheet.cell(row=sheet.max_row, column=5).data_type = "s"
                    self._save_workbook(workbook, workbook_path)
            finally:
                workbook.close()
            record = ExcelRecord(report_id=report.id, file_path=str(path), status=ToolStatus.SUCCESS.value, message="Excel 台账已写入")
            self.db.add(record)
            self.db.commit()
            return record

    @staticmethod
    def _save_workbook(workbook: Workbook, path: Path) -> None:
        staging_path = None
        try:
            with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False) as output:
                staging_path = Path(output.name)
                workbook.save(output)
            replace(staging_path, path)
        finally:
            if staging_path is not None:
                staging_path.unlink(missing_ok=True)

    def create_case(self, report: PsychologicalReport) -> RiskCase:
        existing = self.db.query(RiskCase).filter(RiskCase.report_id == report.id).first()
        if existing is not None:
            return existing
        user = self.db.get(UserAccount, report.user_id)
        case = RiskCase(
            report_id=report.id,
            risk_level=report.risk_level,
            status=RiskCaseStatus.OPEN.value,
            owner=self._primary_owner(),
            summary=report.summary,
            handoff_summary=MindBridgeSkillLibrary.counselor_handoff_summary(report, user),
        )
        self.db.add(case)
        self.db.commit()
        return case

    def send_case_alert(self, case: RiskCase) -> AlertRecord:
        report = self.db.get(PsychologicalReport, case.report_id)
        if report is None:
            raise RuntimeError(f"report {case.report_id} not found")
        record = self.notify(report, case)
        if record.status == ToolStatus.SUCCESS.value and case.status == RiskCaseStatus.OPEN.value:
            ensure_case_transition(case.status, RiskCaseStatus.ALERT_SENT.value)
            case.status = RiskCaseStatus.ALERT_SENT.value
        case.updated_at = datetime.now(timezone.utc)
        self.db.add(case)
        self.db.commit()
        return record

    def acknowledge_case(self, case_id: int, actor: str, note: str = "") -> RiskCase:
        case = self.db.get(RiskCase, case_id)
        if case is None:
            raise RuntimeError(f"case {case_id} not found")
        actor_name = actor.strip() or "unknown"
        ensure_case_transition(case.status, RiskCaseStatus.ACKNOWLEDGED.value)
        case.status = RiskCaseStatus.ACKNOWLEDGED.value
        case.acknowledged_by = actor_name
        case.acknowledged_at = datetime.now(timezone.utc)
        case.updated_at = datetime.now(timezone.utc)
        self.db.add(case)
        self._add_case_note(case.id, actor_name, note.strip() or "已确认接手该个案")
        self.db.commit()
        return case

    def resolve_case(self, case_id: int, actor: str, note: str = "") -> RiskCase:
        case = self.db.get(RiskCase, case_id)
        if case is None:
            raise RuntimeError(f"case {case_id} not found")
        actor_name = actor.strip() or "unknown"
        ensure_case_transition(case.status, RiskCaseStatus.RESOLVED.value)
        case.status = RiskCaseStatus.RESOLVED.value
        case.acknowledged_by = case.acknowledged_by or actor_name
        case.acknowledged_at = case.acknowledged_at or datetime.now(timezone.utc)
        case.updated_at = datetime.now(timezone.utc)
        self.db.add(case)
        self._add_case_note(case.id, actor_name, note.strip() or "已完成个案处理")
        self.db.commit()
        return case

    def add_case_note(self, case_id: int, actor: str, note: str) -> CaseNote:
        case = self.db.get(RiskCase, case_id)
        if case is None:
            raise RuntimeError(f"case {case_id} not found")
        case.updated_at = datetime.now(timezone.utc)
        self.db.add(case)
        record = self._add_case_note(case.id, actor.strip() or "unknown", note.strip())
        self.db.commit()
        return record

    def notify(self, report: PsychologicalReport, case: RiskCase | None = None) -> AlertRecord:
        existing = (
            self.db.query(AlertRecord)
            .filter(AlertRecord.report_id == report.id, AlertRecord.status == ToolStatus.SUCCESS.value)
            .first()
        )
        if existing is not None:
            return existing
        recipient = self.settings.alert_email_to.strip() or "unconfigured"
        mode = self.settings.alert_email_delivery_mode.strip().lower()
        if mode == "log":
            return self._save_alert(
                report,
                recipient if recipient != "unconfigured" else "log",
                ToolStatus.SUCCESS.value,
                f"高风险预警已记录：reportId={report.id}，caseId={case.id if case else 'none'}，deliveryMode=log",
            )
        if mode != "smtp":
            return self._save_alert(
                report,
                recipient,
                ToolStatus.FAILED.value,
                f"高风险预警邮件未发送：未知投递模式 {self.settings.alert_email_delivery_mode}",
            )
        missing = self._missing_email_config()
        if missing:
            return self._save_alert(
                report,
                recipient,
                ToolStatus.FAILED.value,
                f"高风险预警邮件未发送：缺少配置 {', '.join(missing)}",
            )
        try:
            refused_count = self._send_alert_email(report, case)
        except Exception as exc:
            return self._save_alert(
                report,
                recipient,
                ToolStatus.FAILED.value,
                f"高风险预警邮件发送失败：{type(exc).__name__}: {exc}",
            )
        message = f"高风险预警邮件已发送：reportId={report.id}"
        if refused_count:
            message += f"，{refused_count} 个收件地址被服务器拒绝"
        return self._save_alert(report, recipient, ToolStatus.SUCCESS.value, message)

    def _save_alert(self, report: PsychologicalReport, recipient: str, status: str, message: str) -> AlertRecord:
        record = AlertRecord(
            report_id=report.id,
            channel="email",
            recipient=recipient,
            status=status,
            message=message,
        )
        self.db.add(record)
        self.db.commit()
        return record

    def _add_case_note(self, case_id: int, actor: str, note: str) -> CaseNote:
        if not note:
            raise RuntimeError("case note cannot be empty")
        record = CaseNote(case_id=case_id, actor=actor, note=note)
        self.db.add(record)
        return record

    def _missing_email_config(self) -> list[str]:
        missing = []
        if not self.settings.smtp_host.strip():
            missing.append("SMTP_HOST")
        if not self._sender():
            missing.append("ALERT_EMAIL_FROM 或 SMTP_USERNAME")
        if not self._recipients():
            missing.append("ALERT_EMAIL_TO")
        return missing

    def _send_alert_email(self, report: PsychologicalReport, case: RiskCase | None = None) -> int:
        message = EmailMessage()
        message["Subject"] = f"{self.settings.alert_email_subject_prefix} reportId={report.id}"
        message["From"] = self._sender()
        message["To"] = ", ".join(self._recipients())
        message.set_content(self._email_body(report, case))

        context = ssl.create_default_context()
        if self.settings.smtp_use_ssl:
            connection = smtplib.SMTP_SSL(
                self.settings.smtp_host,
                self.settings.smtp_port,
                timeout=self.settings.smtp_timeout_seconds,
                context=context,
            )
        else:
            connection = smtplib.SMTP(self.settings.smtp_host, self.settings.smtp_port, timeout=self.settings.smtp_timeout_seconds)
        refused = None
        try:
            with connection as server:
                if not self.settings.smtp_use_ssl and self.settings.smtp_use_tls:
                    server.starttls(context=context)
                if self.settings.smtp_username:
                    server.login(self.settings.smtp_username, self.settings.smtp_password)
                refused = server.send_message(message)
        except OSError:
            # A failed QUIT does not undo an SMTP server's acceptance of the message.
            if refused is None:
                raise
        return len(refused)

    def _email_body(self, report: PsychologicalReport, case: RiskCase | None = None) -> str:
        user = self.db.get(UserAccount, report.user_id)
        username = user.username if user else f"userId={report.user_id}"
        display_name = user.display_name if user else ""
        handoff = case.handoff_summary if case else MindBridgeSkillLibrary.counselor_handoff_summary(report, user)
        return "\n".join(
            [
                "MindBridge 检测到一条高风险心理预警，请尽快安排辅导员或管理员跟进。",
                "",
                f"个案ID：{case.id}" if case else "个案ID：未创建",
                f"报告ID：{report.id}",
                f"学生：{display_name} ({username})" if display_name else f"学生：{username}",
                f"风险等级：{report.risk_level}",
                f"情绪标签：{report.emotion}",
                f"置信度：{report.confidence}",
                f"摘要：{report.summary}",
                f"创建时间：{report.created_at.isoformat()}",
                "",
                "交接摘要：",
                handoff,
            ]
        )

    def _primary_owner(self) -> str:
        recipients = self._recipients()
        if recipients:
            return recipients[0]
        return "unassigned"

    def _sender(self) -> str:
        return self.settings.alert_email_from.strip() or self.settings.smtp_username.strip()

    def _recipients(self) -> list[str]:
        normalized = self.settings.alert_email_to.replace(";", ",")
        return [recipient.strip() for recipient in normalized.split(",") if recipient.strip()]
