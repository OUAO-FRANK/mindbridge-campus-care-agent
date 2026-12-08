from app.core.bootstrap import create_schema
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.enums import ToolStatus
from app.models.entities import PsychologicalReport, RiskCase
from app.services.tools import ToolOrchestrationService

try:
    from mcp.server.fastmcp import FastMCP
except Exception as exc:  # pragma: no cover
    raise RuntimeError("请先安装 requirements.txt 中的 mcp 依赖") from exc


mcp = FastMCP("mindbridge-python-tools")


@mcp.tool()
def mindbridge_excel_report(report_id: int) -> str:
    """Write one psychological risk report into the MindBridge Excel ledger."""
    create_schema()
    db = SessionLocal()
    try:
        report = db.get(PsychologicalReport, report_id)
        if report is None:
            raise RuntimeError(f"report {report_id} not found")
        record = ToolOrchestrationService(db, get_settings()).write_excel(report)
        if record.status != ToolStatus.SUCCESS.value:
            raise RuntimeError(record.message)
        return f"success: {record.file_path}"
    finally:
        db.close()


@mcp.tool()
def mindbridge_case_create(report_id: int) -> str:
    """Create or return the active MindBridge risk case for one psychological report."""
    create_schema()
    db = SessionLocal()
    try:
        report = db.get(PsychologicalReport, report_id)
        if report is None:
            raise RuntimeError(f"report {report_id} not found")
        case = ToolOrchestrationService(db, get_settings()).create_case(report)
        return f"success: caseId={case.id}, reportId={case.report_id}, status={case.status}"
    finally:
        db.close()


@mcp.tool()
def mindbridge_alert_send(case_id: int) -> str:
    """Send or record the counselor alert for one MindBridge risk case."""
    create_schema()
    db = SessionLocal()
    try:
        case = db.get(RiskCase, case_id)
        if case is None:
            raise RuntimeError(f"case {case_id} not found")
        record = ToolOrchestrationService(db, get_settings()).send_case_alert(case)
        if record.status != ToolStatus.SUCCESS.value:
            raise RuntimeError(record.message)
        return f"{record.status}: caseId={case_id}, {record.channel} -> {record.recipient}: {record.message}"
    finally:
        db.close()


@mcp.tool()
def mindbridge_alert_ack(case_id: int, actor: str, note: str = "") -> str:
    """Mark a MindBridge risk case as acknowledged by a counselor or administrator."""
    create_schema()
    db = SessionLocal()
    try:
        case = ToolOrchestrationService(db, get_settings()).acknowledge_case(case_id, actor, note)
        return f"success: caseId={case.id}, status={case.status}, acknowledgedBy={case.acknowledged_by}"
    finally:
        db.close()


@mcp.tool()
def mindbridge_case_resolve(case_id: int, actor: str, note: str = "") -> str:
    """Mark a MindBridge risk case resolved and append the follow-up note."""
    create_schema()
    db = SessionLocal()
    try:
        case = ToolOrchestrationService(db, get_settings()).resolve_case(case_id, actor, note)
        return f"success: caseId={case.id}, status={case.status}, resolvedBy={case.acknowledged_by}"
    finally:
        db.close()


@mcp.tool()
def mindbridge_case_note_add(case_id: int, actor: str, note: str) -> str:
    """Append a follow-up note to a MindBridge risk case."""
    create_schema()
    db = SessionLocal()
    try:
        record = ToolOrchestrationService(db, get_settings()).add_case_note(case_id, actor, note)
        return f"success: noteId={record.id}, caseId={record.case_id}"
    finally:
        db.close()


@mcp.tool()
def mindbridge_alert_notify(report_id: int) -> str:
    """Send a high-risk alert email and record the notification result for one psychological report."""
    create_schema()
    db = SessionLocal()
    try:
        report = db.get(PsychologicalReport, report_id)
        if report is None:
            raise RuntimeError(f"report {report_id} not found")
        record = ToolOrchestrationService(db, get_settings()).notify(report)
        if record.status != ToolStatus.SUCCESS.value:
            raise RuntimeError(record.message)
        return f"{record.status}: {record.channel} -> {record.recipient}: {record.message}"
    finally:
        db.close()


if __name__ == "__main__":
    mcp.run()
