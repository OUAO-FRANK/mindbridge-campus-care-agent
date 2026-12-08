import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.entities import ChatSession, ExcelRecord, PsychologicalReport, UserAccount
from app.services.tools import ToolOrchestrationService


class ExcelAtomicWriteTests(unittest.TestCase):
    def test_partial_workbook_write_leaves_previous_ledger_usable(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "ledger.xlsx"
            settings = Settings(_env_file=None, excel_path=str(path))
            engine = create_engine("sqlite://")
            self.addCleanup(engine.dispose)
            ExcelRecord.metadata.create_all(engine)

            with Session(engine) as db:
                user = UserAccount(username="benchmark", display_name="Synthetic", password_hash="fixture")
                db.add(user)
                db.flush()
                session = ChatSession(user_id=user.id, public_id="benchmark", title="Synthetic")
                db.add(session)
                db.flush()
                db.add_all([
                    PsychologicalReport(
                        id=report_id, user_id=user.id, session_id=session.id, content="Synthetic",
                        intent="RISK", emotion="HIGH_RISK", emotion_score=4, risk_level="HIGH",
                        confidence=0.95, summary="Synthetic",
                    )
                    for report_id in (1, 2)
                ])
                db.commit()
                tools = ToolOrchestrationService(db, settings)
                tools.write_excel(db.get(PsychologicalReport, 1))

                def interrupted_save(workbook, target):
                    if hasattr(target, "write"):
                        target.write(b"partial zip archive")
                    else:
                        Path(target).write_bytes(b"partial zip archive")
                    raise OSError("simulated write interruption")

                with patch.object(Workbook, "save", interrupted_save), self.assertRaises(OSError):
                    tools.write_excel(db.get(PsychologicalReport, 2))

                self.assertEqual(db.query(ExcelRecord).count(), 1)
                with path.open("rb") as source:
                    workbook = load_workbook(source)
                    try:
                        self.assertEqual([row[0] for row in list(workbook.active.values)[1:]], [1])
                    finally:
                        workbook.close()
